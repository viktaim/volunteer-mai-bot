from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db import Session
from models import (
    Event, Notification, NotificationBatch, Registration, User, VolunteerHour,
    VolunteerProfile,
)


class JoinResult(str, Enum):
    OK = "ok"
    ALREADY = "already"
    FULL = "full"
    NOT_FOUND = "not_found"
    CLOSED = "closed"


class ReminderResult(str, Enum):
    OK = "ok"
    REGISTRATION_NOT_FOUND = "registration_not_found"
    INVALID_TIME = "invalid_time"


EVENT_AREAS = ("organization", "event_help", "tech_support", "charity")
VOLUNTEER_SKILLS = (
    "photography_video",
    "equipment",
    "organization",
    "first_aid",
    "team_coordinator",
)
DEFAULT_PROFILE_PREFERENCES = {
    "interests": [],
    "preferred_weekdays": [],
    "preferred_time": None,
    "language": "ru",
    "theme": "system",
    "timezone": "Europe/Moscow",
    "date_format": "dmy_24h",
    "languages": [],
    "skills": [],
    "campuses": [],
    "off_campus": False,
    "offsite": False,
    "event_modes": [],
    "goal_hours_per_semester": None,
    "goal_events_per_semester": None,
    "goal_rating": None,
    "notify_on_goal_achieved": True,
    "show_photo": True,
    "faculty": None,
    "course": None,
    "show_faculty": False,
    "show_course": False,
    "stats_visibility": "private",
}


def academic_semester_bounds(
    now: datetime | None = None, timezone_name: str = "Europe/Moscow"
) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone_name)
    local_now = (
        now.astimezone(zone)
        if now and now.tzinfo
        else (now.replace(tzinfo=zone) if now else datetime.now(zone))
    )
    if local_now.month >= 9:
        start = datetime(local_now.year, 9, 1, tzinfo=zone)
        end = datetime(local_now.year + 1, 2, 1, tzinfo=zone)
    elif local_now.month <= 1:
        start = datetime(local_now.year - 1, 9, 1, tzinfo=zone)
        end = datetime(local_now.year, 2, 1, tzinfo=zone)
    elif local_now.month <= 6:
        start = datetime(local_now.year, 2, 1, tzinfo=zone)
        end = datetime(local_now.year, 7, 1, tzinfo=zone)
    else:
        start = datetime(local_now.year, 2, 1, tzinfo=zone)
        end = datetime(local_now.year, 7, 1, tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


async def get_or_create_volunteer_profile(
    session: AsyncSession, user_id: int
) -> VolunteerProfile:
    profile = await session.get(VolunteerProfile, user_id)
    if profile:
        return profile
    profile = VolunteerProfile(user_id=user_id, preferences={})
    session.add(profile)
    await session.flush()
    return profile


def get_profile_preferences(profile: VolunteerProfile) -> dict:
    return {**DEFAULT_PROFILE_PREFERENCES, **(profile.preferences or {})}


async def queue_goal_notifications(
    session: AsyncSession, user: User, profile: VolunteerProfile | None = None
) -> None:
    if profile is None:
        profile = await session.get(VolunteerProfile, user.id)
    if not profile:
        return
    preferences = get_profile_preferences(profile)
    if not preferences["notify_on_goal_achieved"]:
        return

    start, end = academic_semester_bounds(
        timezone_name=preferences["timezone"]
    )
    start_utc = start.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end.astimezone(timezone.utc).replace(tzinfo=None)
    totals = await session.execute(
        select(
            func.coalesce(func.sum(VolunteerHour.hours_minutes), 0),
            func.count(func.distinct(VolunteerHour.event_id)),
        )
        .join(Event, Event.id == VolunteerHour.event_id)
        .where(
            VolunteerHour.user_id == user.id,
            VolunteerHour.status == "approved",
            Event.starts_at >= start_utc,
            Event.starts_at < end_utc,
        )
    )
    total_minutes, event_count = totals.one()
    semester_key = start.date().isoformat()
    goals: list[tuple[str, float, float, str]] = []
    hours_goal = preferences["goal_hours_per_semester"]
    if hours_goal is not None:
        goals.append((
            "hours",
            float(hours_goal),
            total_minutes / 60,
            f"{hours_goal:g} часов за семестр",
        ))
    events_goal = preferences["goal_events_per_semester"]
    if events_goal is not None:
        goals.append((
            "events",
            float(events_goal),
            float(event_count),
            f"{events_goal} мероприятий за семестр",
        ))
    rating_goal = preferences["goal_rating"]
    if rating_goal is not None:
        goals.append((
            "rating",
            float(rating_goal),
            float(user.score),
            f"{rating_goal:g} рейтинговых очков",
        ))

    for goal_name, target, progress, label in goals:
        if progress < target:
            continue
        period_key = "lifetime" if goal_name == "rating" else semester_key
        dedupe_key = f"goal:{user.id}:{goal_name}:{period_key}"
        exists = await session.scalar(
            select(Notification.id).where(Notification.dedupe_key == dedupe_key)
        )
        if not exists:
            session.add(Notification(
                kind="goal_achieved",
                user_id=user.id,
                message=f"Цель достигнута: {label}. Поздравляем!",
                scheduled_at=datetime.now(),
                dedupe_key=dedupe_key,
            ))


# ---------- Пользователи ----------

async def get_or_create_user(
    session: AsyncSession, telegram_id: int, username: str | None, first_name: str
) -> tuple[User, bool]:
    """Регистрация по Telegram ID. Возвращает (user, created)."""
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    if user:
        # обновляем данные, если человек сменил имя или username
        if user.username != username or user.first_name != first_name:
            user.username = username
            user.first_name = first_name
            await session.commit()
        return user, False

    user = User(telegram_id=telegram_id,
                username=username, first_name=first_name)
    session.add(user)
    try:
        await session.commit()
        return user, True
    except IntegrityError:
        await session.rollback()
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        return user, False


async def add_score(
    session: AsyncSession, telegram_id: int, delta: Decimal
) -> Decimal | None:
    """Начислить (или снять) очки. Возвращает новый счёт или None, если юзера нет."""
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    if not user:
        return None
    user.score += delta
    await queue_goal_notifications(session, user)
    await session.commit()
    return user.score


# ---------- Мероприятия ----------

async def create_event(
    session: AsyncSession,
    starts_at: datetime,
    title: str,
    description: str,
    organizer_user_id: int | None = None,
    volunteer_minutes: int = 0,
    auto_announce: bool = True,
    announcement_at: datetime | None = None,
    announcement_text: str | None = None,
    location: str | None = None,
    capacity: int | None = None,
    areas: list[str] | None = None,
) -> Event:
    event = Event(
        starts_at=starts_at,
        title=title,
        description=description,
        location=location,
        capacity=capacity,
        organizer_user_id=organizer_user_id,
        volunteer_minutes=volunteer_minutes,
        auto_announce=auto_announce,
        announcement_at=announcement_at,
        announcement_text=announcement_text,
        areas=areas or [],
    )
    session.add(event)
    await session.commit()
    if event.auto_announce:
        message = event.announcement_text or (
            f"Новое мероприятие: {event.title}\n"
            f"Дата: {event.starts_at:%d.%m.%Y %H:%M}\n"
            f"{event.description or ''}"
        )
        await create_notification_batch(
            session,
            kind="event_announcement",
            audience="all_users",
            message=message,
            scheduled_at=event.announcement_at or datetime.now(),
            event_id=event.id,
        )
    return event


async def list_events(session: AsyncSession) -> list[tuple[Event, int]]:
    """Ближайшие мероприятия + количество записавшихся."""
    stmt = (
        select(Event, func.count(Registration.id))
        .outerjoin(Registration, Registration.event_id == Event.id)
        .where(Event.starts_at >= datetime.now())
        .group_by(Event.id)
        .order_by(Event.starts_at)
    )
    result = await session.execute(stmt)
    return [(event, count) for event, count in result.all()]


def _format_event_time(event: Event, preferences: dict) -> str:
    zone = ZoneInfo(preferences.get("timezone", "Europe/Moscow"))
    starts_at = event.starts_at
    if starts_at.tzinfo is None:
        starts_at = starts_at.replace(tzinfo=timezone.utc)
    local_time = starts_at.astimezone(zone)
    formats = {
        "dmy_24h": "%d.%m.%Y %H:%M",
        "dmy_12h": "%d.%m.%Y %I:%M %p",
        "iso_24h": "%Y-%m-%d %H:%M",
    }
    return local_time.strftime(formats.get(preferences.get("date_format"), "%d.%m.%Y %H:%M"))


async def _replace_reminder_notification(
    session: AsyncSession,
    registration: Registration,
    event: Event,
    minutes_before: int | None,
    preferences: dict,
) -> None:
    await session.execute(
        delete(Notification).where(
            Notification.registration_id == registration.id,
            Notification.kind == "event_reminder",
        )
    )
    if minutes_before is None:
        return
    scheduled_at = event.starts_at - timedelta(minutes=minutes_before)
    if scheduled_at <= datetime.now():
        return
    session.add(Notification(
        kind="event_reminder",
        user_id=registration.user_id,
        event_id=event.id,
        registration_id=registration.id,
        message=(
            f"Напоминание о мероприятии: {event.title}\n"
            f"Дата: {_format_event_time(event, preferences)}"
        ),
        scheduled_at=scheduled_at,
    ))


# ---------- Запись / отмена ----------

async def join_event(session: AsyncSession, user_id: int, event_id: int) -> JoinResult:
    event = await session.get(Event, event_id)
    if not event:
        return JoinResult.NOT_FOUND
    if event.starts_at <= datetime.now():
        return JoinResult.CLOSED

    already = await session.scalar(
        select(Registration.id).where(
            Registration.user_id == user_id, Registration.event_id == event_id
        )
    )
    if already:
        return JoinResult.ALREADY

    if event.capacity is not None:
        taken = await session.scalar(
            select(func.count(Registration.id)).where(
                Registration.event_id == event_id)
        )
        if taken >= event.capacity:
            return JoinResult.FULL

    profile = await session.get(VolunteerProfile, user_id)
    reminder_minutes = (
        profile.default_reminder_before_minutes if profile else None
    )
    registration = Registration(
        user_id=user_id,
        event_id=event_id,
        reminder_before_minutes=reminder_minutes,
        reminder_is_custom=False,
    )
    session.add(registration)
    try:
        await session.flush()
        if reminder_minutes is not None:
            preferences = (
                get_profile_preferences(profile)
                if profile
                else DEFAULT_PROFILE_PREFERENCES
            )
            await _replace_reminder_notification(
                session, registration, event, reminder_minutes, preferences
            )
        await session.commit()
        return JoinResult.OK
    except IntegrityError:
        await session.rollback()
        return JoinResult.ALREADY


async def cancel_registration(session: AsyncSession, user_id: int, event_id: int) -> bool:
    """True, если запись была и удалена."""
    registration = await session.scalar(
        select(Registration).where(
            Registration.user_id == user_id, Registration.event_id == event_id
        )
    )
    if not registration:
        return False
    await session.execute(
        delete(Notification).where(Notification.registration_id == registration.id)
    )
    result = await session.execute(
        delete(Registration).where(
            Registration.user_id == user_id, Registration.event_id == event_id
        )
    )
    await session.commit()
    return result.rowcount > 0


async def set_registration_reminder(
    session: AsyncSession,
    user_id: int,
    event_id: int,
    minutes_before: int | None,
    use_default: bool = False,
) -> ReminderResult:
    registration = await session.scalar(
        select(Registration).where(
            Registration.user_id == user_id, Registration.event_id == event_id
        )
    )
    if not registration:
        return ReminderResult.REGISTRATION_NOT_FOUND

    event = await session.get(Event, event_id)
    if not event:
        return ReminderResult.REGISTRATION_NOT_FOUND
    profile = await get_or_create_volunteer_profile(session, user_id)
    effective_minutes = (
        profile.default_reminder_before_minutes if use_default else minutes_before
    )
    if effective_minutes is not None:
        if effective_minutes <= 0 or event.starts_at - timedelta(
            minutes=effective_minutes
        ) <= datetime.now():
            return ReminderResult.INVALID_TIME

    registration.reminder_is_custom = not use_default
    registration.reminder_before_minutes = effective_minutes
    await _replace_reminder_notification(
        session,
        registration,
        event,
        effective_minutes,
        get_profile_preferences(profile),
    )
    await session.commit()
    return ReminderResult.OK


async def set_default_reminder(
    session: AsyncSession, user_id: int, minutes_before: int | None
) -> int:
    profile = await get_or_create_volunteer_profile(session, user_id)
    profile.default_reminder_before_minutes = minutes_before
    registrations = await session.execute(
        select(Registration, Event)
        .join(Event, Event.id == Registration.event_id)
        .where(
            Registration.user_id == user_id,
            Registration.reminder_is_custom.is_(False),
        )
    )
    affected = 0
    for registration, event in registrations:
        registration.reminder_before_minutes = minutes_before
        await _replace_reminder_notification(
            session,
            registration,
            event,
            minutes_before,
            get_profile_preferences(profile),
        )
        affected += 1
    await session.commit()
    return affected


async def refresh_user_reminders(
    session: AsyncSession, user_id: int
) -> None:
    profile = await session.get(VolunteerProfile, user_id)
    if not profile:
        return
    preferences = get_profile_preferences(profile)
    registrations = await session.execute(
        select(Registration, Event)
        .join(Event, Event.id == Registration.event_id)
        .where(
            Registration.user_id == user_id,
            Registration.reminder_before_minutes.is_not(None),
        )
    )
    for registration, event in registrations:
        await _replace_reminder_notification(
            session,
            registration,
            event,
            registration.reminder_before_minutes,
            preferences,
        )
    await session.commit()


async def _announcement_recipients(
    session: AsyncSession, event: Event
) -> list[User]:
    event_areas = set(event.areas or [])
    rows = await session.execute(
        select(User, VolunteerProfile)
        .outerjoin(VolunteerProfile, VolunteerProfile.user_id == User.id)
        .order_by(User.id)
    )
    recipients = []
    for user, profile in rows:
        interests = (
            (profile.preferences or {}).get("interests", [])
            if profile
            else []
        )
        if (
            not event_areas
            or not interests
            or event_areas.intersection(interests)
        ):
            recipients.append(user)
    return recipients


async def reschedule_event_reminders(session: AsyncSession, event: Event) -> None:
    registrations = list(await session.scalars(
        select(Registration).where(
            Registration.event_id == event.id,
            Registration.reminder_before_minutes.is_not(None),
        )
    ))
    for registration in registrations:
        if registration.reminder_before_minutes is None:
            continue
        profile = await session.get(VolunteerProfile, registration.user_id)
        preferences = (
            get_profile_preferences(profile)
            if profile
            else DEFAULT_PROFILE_PREFERENCES
        )
        await _replace_reminder_notification(
            session,
            registration,
            event,
            registration.reminder_before_minutes,
            preferences,
        )
    await session.commit()


async def my_events(session: AsyncSession, user_id: int) -> list[Event]:
    stmt = (
        select(Event)
        .join(Registration, Registration.event_id == Event.id)
        .where(Registration.user_id == user_id, Event.starts_at >= datetime.now())
        .order_by(Event.starts_at)
    )
    return list(await session.scalars(stmt))


async def confirm_volunteer_hours(
    session: AsyncSession,
    event_id: int,
    telegram_id: int,
    approver_user_id: int,
    hours_minutes: int | None = None,
) -> VolunteerHour | None:
    event = await session.get(Event, event_id)
    user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    if not event or not user:
        return None
    registration = await session.scalar(
        select(Registration.id).where(
            Registration.user_id == user.id,
            Registration.event_id == event_id,
        )
    )
    if not registration:
        return None
    if event.starts_at > datetime.now():
        raise ValueError("Attendance cannot be confirmed before the event starts")

    awarded_minutes = (
        event.volunteer_minutes if hours_minutes is None else hours_minutes
    )
    if (
        type(awarded_minutes) is not int
        or awarded_minutes <= 0
        or awarded_minutes % 15
    ):
        raise ValueError("Hours must be a positive multiple of 15 minutes")

    record = await session.scalar(
        select(VolunteerHour).where(
            VolunteerHour.user_id == user.id,
            VolunteerHour.event_id == event.id,
        )
    )
    previous_minutes = (
        record.hours_minutes if record and record.status == "approved" else 0
    )
    if not record:
        record = VolunteerHour(user_id=user.id, event_id=event.id)
        session.add(record)

    record.hours_minutes = awarded_minutes
    record.status = "approved"
    record.approved_by_user_id = approver_user_id
    record.approved_at = datetime.now()
    user.score = Decimal(str(user.score)) + Decimal(
        awarded_minutes - previous_minutes
    ) / Decimal(60)
    await queue_goal_notifications(session, user)
    await session.commit()
    return record


async def revoke_volunteer_hours(
    session: AsyncSession, event_id: int, telegram_id: int
) -> bool:
    record = await session.scalar(
        select(VolunteerHour)
        .join(User, User.id == VolunteerHour.user_id)
        .where(
            VolunteerHour.event_id == event_id,
            User.telegram_id == telegram_id,
            VolunteerHour.status == "approved",
        )
    )
    if not record:
        return False
    user = await session.get(User, record.user_id)
    user.score = Decimal(str(user.score)) - Decimal(record.hours_minutes) / Decimal(60)
    record.status = "revoked"
    await session.commit()
    return True


async def create_notification_batch(
    session: AsyncSession,
    kind: str,
    audience: str,
    message: str,
    scheduled_at: datetime,
    event_id: int | None = None,
    created_by_user_id: int | None = None,
) -> NotificationBatch:
    if audience == "all_users":
        if event_id is not None:
            event = await session.get(Event, event_id)
            if event and (kind == "event_announcement" or event.areas):
                recipients = await _announcement_recipients(session, event)
            else:
                recipients = list(await session.scalars(select(User)))
        else:
            recipients = list(await session.scalars(select(User)))
    elif audience == "event_registrants" and event_id is not None:
        recipients = list(await session.scalars(
            select(User)
            .join(Registration, Registration.user_id == User.id)
            .where(Registration.event_id == event_id)
        ))
    else:
        raise ValueError("Unsupported notification audience")

    batch = NotificationBatch(
        id=str(uuid4()),
        kind=kind,
        audience=audience,
        message=message,
        scheduled_at=scheduled_at,
        created_by_user_id=created_by_user_id,
        event_id=event_id,
    )
    session.add(batch)
    for recipient in recipients:
        session.add(Notification(
            batch_id=batch.id,
            kind=kind,
            user_id=recipient.id,
            event_id=event_id,
            message=message,
            scheduled_at=scheduled_at,
        ))
    await session.commit()
    return batch


async def update_event_notifications(
    session: AsyncSession,
    event_id: int,
    auto_announce: bool,
    announcement_at: datetime | None,
    announcement_text: str | None,
) -> bool:
    event = await session.get(Event, event_id)
    if not event:
        return False
    was_auto_announce = event.auto_announce
    event.auto_announce = auto_announce
    event.announcement_at = announcement_at
    event.announcement_text = announcement_text

    pending = await session.scalars(
        select(NotificationBatch)
        .join(Notification, Notification.batch_id == NotificationBatch.id)
        .where(
            NotificationBatch.event_id == event_id,
            NotificationBatch.kind == "event_announcement",
            Notification.status == "pending",
        )
        .distinct()
    )
    pending_batches = list(pending)
    if not auto_announce:
        for batch in pending_batches:
            await session.execute(
                Notification.__table__.update()
                .where(
                    Notification.batch_id == batch.id,
                    Notification.status == "pending",
                )
                .values(status="cancelled")
            )
    elif pending_batches:
        scheduled_at = announcement_at or datetime.now()
        for batch in pending_batches:
            batch.message = announcement_text or (
                f"Новое мероприятие: {event.title}\n"
                f"Дата: {event.starts_at:%d.%m.%Y %H:%M}\n"
                f"{event.description or ''}"
            )
            batch.scheduled_at = scheduled_at
            sent_user_ids = set(await session.scalars(
                select(Notification.user_id).where(
                    Notification.batch_id == batch.id,
                    Notification.status == "sent",
                )
            ))
            await session.execute(
                delete(Notification)
                .where(
                    Notification.batch_id == batch.id,
                    Notification.status == "pending",
                )
            )
            for recipient in await _announcement_recipients(session, event):
                if recipient.id in sent_user_ids:
                    continue
                session.add(Notification(
                    batch_id=batch.id,
                    kind="event_announcement",
                    user_id=recipient.id,
                    event_id=event.id,
                    message=batch.message,
                    scheduled_at=scheduled_at,
                ))
    elif auto_announce and not was_auto_announce:
        message = announcement_text or (
            f"Новое мероприятие: {event.title}\n"
            f"Дата: {event.starts_at:%d.%m.%Y %H:%M}\n"
            f"{event.description or ''}"
        )
        await create_notification_batch(
            session,
            kind="event_announcement",
            audience="all_users",
            message=message,
            scheduled_at=announcement_at or datetime.now(),
            event_id=event.id,
        )
    await session.commit()
    return True


async def claim_due_notifications(
    session: AsyncSession, limit: int = 25
) -> list[tuple[int, int, str]]:
    notifications = list(await session.scalars(
        select(Notification)
        .where(
            Notification.status == "pending",
            Notification.scheduled_at <= datetime.now(),
        )
        .order_by(Notification.scheduled_at, Notification.id)
        .limit(limit)
    ))
    claimed: list[tuple[int, int, str]] = []
    for notification in notifications:
        notification.status = "sending"
        notification.attempts += 1
        user = await session.get(User, notification.user_id)
        if user:
            claimed.append((notification.id, user.telegram_id, notification.message))
        else:
            notification.status = "failed"
            notification.last_error = "Recipient does not exist"
    await session.commit()
    return claimed


async def requeue_inflight_notifications(session: AsyncSession) -> None:
    await session.execute(
        Notification.__table__.update()
        .where(Notification.status == "sending")
        .values(status="pending")
    )
    await session.commit()


async def finish_notification(
    session: AsyncSession, notification_id: int, error: str | None = None
) -> None:
    notification = await session.get(Notification, notification_id)
    if not notification:
        return
    if error is None:
        notification.status = "sent"
        notification.sent_at = datetime.now()
        notification.last_error = None
    else:
        notification.status = "failed"
        notification.last_error = error[:1000]
    await session.commit()


async def notification_batch_status(
    session: AsyncSession, batch_id: str
) -> dict[str, int] | None:
    batch = await session.get(NotificationBatch, batch_id)
    if not batch:
        return None
    counts = await session.execute(
        select(Notification.status, func.count(Notification.id))
        .where(Notification.batch_id == batch_id)
        .group_by(Notification.status)
    )
    return {status: count for status, count in counts}


# ---------- Экспорт для фронта ----------

async def export_events(session: AsyncSession) -> list[dict]:
    events = list(await session.scalars(select(Event).order_by(Event.starts_at)))
    registrations_by_event: dict[int, list[int]] = {event.id: [] for event in events}
    if registrations_by_event:
        registrations = await session.execute(
            select(Registration.event_id, User.telegram_id)
            .join(User, User.id == Registration.user_id)
            .where(Registration.event_id.in_(registrations_by_event))
            .order_by(Registration.event_id, User.telegram_id)
        )
        for event_id, telegram_id in registrations:
            registrations_by_event[event_id].append(telegram_id)

    return [
        {
            "event_id": e.id,
            "date": (
                e.starts_at.replace(tzinfo=timezone.utc).isoformat()
                if e.starts_at.tzinfo is None
                else e.starts_at.isoformat()
            ),
            "title": e.title,
            "description": e.description or "",
            "areas": e.areas or [],
            "registered_user_ids": registrations_by_event[e.id],
        }
        for e in events
    ]


async def export_users(session: AsyncSession, base_url: str) -> list[dict]:
    rows = await session.execute(
        select(User, VolunteerProfile)
        .outerjoin(VolunteerProfile, VolunteerProfile.user_id == User.id)
        .order_by(User.score.desc(), User.created_at)
    )
    exported = []
    for user, profile in rows:
        preferences = (
            get_profile_preferences(profile)
            if profile
            else DEFAULT_PROFILE_PREFERENCES
        )
        if preferences["stats_visibility"] != "public":
            continue
        exported.append({
            "user_id": user.telegram_id,
            "username": user.username,
            "first_name": user.first_name,
            "score": float(user.score),
            "photo_url": (
                f"{base_url}/avatar/{user.telegram_id}"
                if preferences["show_photo"]
                else None
            ),
            "faculty": (
                preferences["faculty"] if preferences["show_faculty"] else None
            ),
            "course": (
                preferences["course"] if preferences["show_course"] else None
            ),
        })
    return exported


# ---------- Тестовые данные ----------

async def seed_events() -> None:
    async with Session() as session:
        if await session.scalar(select(Event.id).limit(1)):
            return
        now = datetime.now().replace(second=0, microsecond=0)
        session.add_all([
            Event(title="Субботник в парке", description="Уборка территории",
                  location="Центральный парк", starts_at=now + timedelta(days=3), capacity=20),
            Event(title="Помощь приюту", description="Выгул собак и уборка",
                  location="Приют «Друг»", starts_at=now + timedelta(days=7), capacity=5),
            Event(title="Благотворительный забег", description="Волонтёры на трассе",
                  location="Набережная", starts_at=now + timedelta(days=14)),
        ])
        await session.commit()
