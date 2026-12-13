import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiohttp import web
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import ADMIN_IDS, verify_telegram_init_data
from db import Session
from models import (
    Event, Notification, NotificationBatch, Registration, User, VolunteerHour,
    VolunteerProfile,
)
from services import (
    DEFAULT_PROFILE_PREFERENCES,
    EVENT_AREAS,
    JoinResult,
    ReminderResult,
    VOLUNTEER_SKILLS,
    academic_semester_bounds,
    cancel_registration,
    confirm_volunteer_hours,
    create_notification_batch,
    create_event,
    export_events,
    export_users,
    get_or_create_volunteer_profile,
    get_or_create_user,
    get_profile_preferences,
    join_event,
    list_events,
    notification_batch_status,
    queue_goal_notifications,
    refresh_user_reminders,
    reschedule_event_reminders,
    revoke_volunteer_hours,
    set_default_reminder,
    set_registration_reminder,
    update_event_notifications,
)

logger = logging.getLogger(__name__)

AVATAR_DIR = Path("avatars")
AVATAR_TTL = 24 * 3600  # обновлять аватарку раз в сутки
BOT_APP_KEY = web.AppKey("bot", Bot)
BASE_URL_APP_KEY = web.AppKey("base_url", str | None)


@web.middleware
async def cors_middleware(request: web.Request, handler):
    """Разрешаем фронту ходить на API с другого домена/порта."""
    try:
        response = (
            web.Response() if request.method == "OPTIONS" else await handler(request)
        )
    except web.HTTPException as error:
        response = web.Response(
            status=error.status,
            reason=error.reason,
            body=error.body,
            headers=error.headers,
        )
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = (
        "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    )
    response.headers["Access-Control-Allow-Headers"] = (
        "Authorization, Content-Type, X-Telegram-Init-Data"
    )
    return response


async def events_json(request: web.Request):
    async with Session() as db:
        data = await export_events(db)
    return web.json_response(data, dumps=_dumps)


async def users_json(request: web.Request):
    async with Session() as db:
        base_url = request.app[BASE_URL_APP_KEY] or f"{request.scheme}://{request.host}"
        data = await export_users(db, base_url)
    return web.json_response(data, dumps=_dumps)


async def avatar(request: web.Request):
    """Отдаёт аватарку пользователя, не раскрывая токен бота."""
    try:
        user_id = int(request.match_info["user_id"])
    except ValueError:
        raise web.HTTPBadRequest()

    async with Session() as db:
        profile = await db.scalar(
            select(VolunteerProfile)
            .join(User, User.id == VolunteerProfile.user_id)
            .where(User.telegram_id == user_id)
        )
        if profile and not get_profile_preferences(profile)["show_photo"]:
            raise web.HTTPNotFound(text="Profile photo is private")

    bot: Bot = request.app[BOT_APP_KEY]
    path = AVATAR_DIR / f"{user_id}.jpg"
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)

    stale = not path.exists() or time.time() - path.stat().st_mtime > AVATAR_TTL
    if stale:
        try:
            photos = await bot.get_user_profile_photos(user_id, limit=1)
            if not photos.total_count or not photos.photos:
                if not path.is_file():
                    raise web.HTTPNotFound(text="Profile photo not found")
            else:
                sizes = photos.photos[0]
                file_id = sizes[min(1, len(sizes) - 1)].file_id  # средний размер
                await bot.download(file_id, destination=path)
        except TelegramAPIError:
            logger.exception("Telegram failed to fetch profile photo for user %s", user_id)
            if not path.exists():
                raise web.HTTPBadGateway(text="Could not fetch profile photo from Telegram")

    return web.FileResponse(path, headers={"Cache-Control": "public, max-age=3600"})


async def _payload(request: web.Request) -> dict[str, object]:
    try:
        payload = json.loads(await request.text())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise web.HTTPBadRequest(text="Invalid JSON body")
    if not isinstance(payload, dict):
        raise web.HTTPBadRequest(text="JSON body must be an object")
    return payload


async def _current_user(request: web.Request, db: AsyncSession) -> User:
    authorization = request.headers.get("Authorization", "")
    init_data = (
        authorization[4:]
        if authorization.startswith("tma ")
        else request.headers.get("X-Telegram-Init-Data", "")
    )
    user_data = verify_telegram_init_data(
        init_data, request.app[BOT_APP_KEY].token
    )
    if user_data is None:
        raise web.HTTPUnauthorized(text="Valid Telegram Mini App initData required")
    first_name = user_data.get("first_name")
    username = user_data.get("username")
    if not isinstance(first_name, str) or not first_name.strip():
        raise web.HTTPUnauthorized(text="Valid Telegram Mini App initData required")
    user, _ = await get_or_create_user(
        db,
        user_data["id"],
        username if isinstance(username, str) else None,
        first_name,
    )
    return user


def _event_data(event: Event, registrations: int, registered: bool) -> dict:
    event_time = event.starts_at
    if event_time.tzinfo is None:
        event_time = event_time.replace(tzinfo=timezone.utc)
    return {
        "event_id": event.id,
        "date": event_time.isoformat(),
        "title": event.title,
        "description": event.description or "",
        "location": event.location,
        "capacity": event.capacity,
        "registered_count": registrations,
        "registered": registered,
        "volunteer_minutes": event.volunteer_minutes,
        "auto_announce": event.auto_announce,
        "areas": event.areas or [],
    }


def _datetime_data(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _parse_datetime(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise web.HTTPBadRequest(text=f"{field} must be an ISO datetime string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise web.HTTPBadRequest(text=f"{field} must be an ISO datetime string")
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _parse_reminder(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise web.HTTPBadRequest(text="reminder_before must be an object or null")
    units = ("days", "hours", "minutes")
    if any(key not in units for key in value):
        raise web.HTTPBadRequest(text="Use days, hours, and minutes")
    numbers = [value.get(unit, 0) for unit in units]
    if any(type(number) is not int or number < 0 for number in numbers):
        raise web.HTTPBadRequest(text="Reminder units must be non-negative integers")
    total = numbers[0] * 1440 + numbers[1] * 60 + numbers[2]
    if total <= 0 or total > 365 * 1440:
        raise web.HTTPBadRequest(text="Reminder must be between 1 minute and 365 days")
    return total


def _reminder_data(minutes: int | None) -> dict[str, int] | None:
    if minutes is None:
        return None
    days, remainder = divmod(minutes, 1440)
    hours, minutes = divmod(remainder, 60)
    return {"days": days, "hours": hours, "minutes": minutes}


def _profile_settings_data(profile: VolunteerProfile) -> dict:
    return {
        **get_profile_preferences(profile),
        "default_reminder_before": _reminder_data(
            profile.default_reminder_before_minutes
        ),
    }


def _validate_profile_patch(
    payload: dict[str, object], current: dict
) -> dict:
    allowed_fields = {
        "interests",
        "preferred_weekdays",
        "preferred_time",
        "language",
        "theme",
        "timezone",
        "date_format",
        "languages",
        "skills",
        "campuses",
        "off_campus",
        "offsite",
        "event_modes",
        "goal_hours_per_semester",
        "goal_events_per_semester",
        "goal_rating",
        "notify_on_goal_achieved",
        "show_photo",
        "faculty",
        "course",
        "show_faculty",
        "show_course",
        "stats_visibility",
        "default_reminder_before",
    }
    if payload.keys() - allowed_fields:
        raise web.HTTPBadRequest(text="Request contains unsupported setting fields")

    updated = dict(current)
    if "interests" in payload:
        interests = payload["interests"]
        if (
            not isinstance(interests, list)
            or any(not isinstance(item, str) or item not in EVENT_AREAS for item in interests)
        ):
            raise web.HTTPBadRequest(text="interests must contain supported event areas")
        updated["interests"] = list(dict.fromkeys(interests))

    if "preferred_weekdays" in payload:
        weekdays = payload["preferred_weekdays"]
        if (
            not isinstance(weekdays, list)
            or any(type(day) is not int or day < 0 or day > 6 for day in weekdays)
        ):
            raise web.HTTPBadRequest(
                text="preferred_weekdays must contain integers from 0 to 6"
            )
        updated["preferred_weekdays"] = list(dict.fromkeys(weekdays))

    if "preferred_time" in payload:
        preferred_time = payload["preferred_time"]
        if preferred_time is None:
            updated["preferred_time"] = None
        elif (
            isinstance(preferred_time, dict)
            and set(preferred_time) == {"start", "end"}
            and all(
                isinstance(preferred_time[key], str)
                and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", preferred_time[key])
                for key in ("start", "end")
            )
        ):
            updated["preferred_time"] = preferred_time
        else:
            raise web.HTTPBadRequest(
                text="preferred_time must contain start/end in HH:MM format or null"
            )

    enum_settings = {
        "language": {"ru", "en"},
        "theme": {"light", "dark", "system"},
        "date_format": {"dmy_24h", "dmy_12h", "iso_24h"},
        "stats_visibility": {"private", "organizers", "public"},
    }
    for field, options in enum_settings.items():
        if field in payload:
            value = payload[field]
            if not isinstance(value, str) or value not in options:
                raise web.HTTPBadRequest(text=f"Unsupported {field} value")
            updated[field] = value

    if "timezone" in payload:
        value = payload["timezone"]
        if not isinstance(value, str) or len(value) > 64:
            raise web.HTTPBadRequest(text="timezone must be an IANA timezone name")
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise web.HTTPBadRequest(text="Unknown timezone")
        updated["timezone"] = value

    string_lists = {"languages": 50, "campuses": 100}
    for field, max_length in string_lists.items():
        if field in payload:
            values = payload[field]
            if (
                not isinstance(values, list)
                or len(values) > 30
                or any(
                    not isinstance(value, str)
                    or not value.strip()
                    or len(value.strip()) > max_length
                    for value in values
                )
            ):
                raise web.HTTPBadRequest(text=f"{field} must be a list of short strings")
            updated[field] = list(dict.fromkeys(value.strip() for value in values))

    if "skills" in payload:
        skills = payload["skills"]
        if (
            not isinstance(skills, list)
            or any(not isinstance(skill, str) or skill not in VOLUNTEER_SKILLS for skill in skills)
        ):
            raise web.HTTPBadRequest(text="skills contains an unsupported value")
        updated["skills"] = list(dict.fromkeys(skills))

    if "event_modes" in payload:
        modes = payload["event_modes"]
        if (
            not isinstance(modes, list)
            or any(mode not in ("online", "offline") for mode in modes)
        ):
            raise web.HTTPBadRequest(text="event_modes must contain online/offline")
        updated["event_modes"] = list(dict.fromkeys(modes))

    boolean_settings = {
        "off_campus",
        "offsite",
        "notify_on_goal_achieved",
        "show_photo",
        "show_faculty",
        "show_course",
    }
    for field in boolean_settings.intersection(payload):
        if type(payload[field]) is not bool:
            raise web.HTTPBadRequest(text=f"{field} must be a boolean")
        updated[field] = payload[field]

    for field in ("goal_hours_per_semester", "goal_rating"):
        if field in payload:
            value = payload[field]
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
                or value > 100000
            ):
                raise web.HTTPBadRequest(text=f"{field} must be a positive number or null")
            updated[field] = value

    if "goal_events_per_semester" in payload:
        value = payload["goal_events_per_semester"]
        if value is not None and (
            type(value) is not int or value <= 0 or value > 10000
        ):
            raise web.HTTPBadRequest(
                text="goal_events_per_semester must be a positive integer or null"
            )
        updated["goal_events_per_semester"] = value

    for field in ("faculty", "course"):
        if field in payload:
            value = payload[field]
            if field == "course" and type(value) is int:
                value = str(value)
            if value is not None and (
                not isinstance(value, str) or len(value.strip()) > 120
            ):
                raise web.HTTPBadRequest(text=f"{field} must be a short string or null")
            updated[field] = value.strip() if isinstance(value, str) else None
    return updated


async def miniapp_me(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        rank = await _rating_rank(db, user)
        return web.json_response({
            "telegram_id": user.telegram_id,
            "username": user.username,
            "first_name": user.first_name,
            "score": float(user.score),
            "rating_rank": rank,
        })


async def _rating_rank(db: AsyncSession, user: User) -> int:
    users = await db.scalars(
        select(User).order_by(User.score.desc(), User.created_at, User.id)
    )
    for rank, ranked_user in enumerate(users, start=1):
        if ranked_user.id == user.id:
            return rank
    return 0


async def miniapp_get_settings(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        profile = await get_or_create_volunteer_profile(db, user.id)
        await db.commit()
        return web.json_response(_profile_settings_data(profile))


async def miniapp_update_settings(request: web.Request):
    payload = await _payload(request)
    async with Session() as db:
        user = await _current_user(request, db)
        profile = await get_or_create_volunteer_profile(db, user.id)
        settings = _validate_profile_patch(
            payload, get_profile_preferences(profile)
        )
        profile.preferences = settings
        reminder_changed = "default_reminder_before" in payload
        reminder_minutes = (
            _parse_reminder(payload["default_reminder_before"])
            if reminder_changed
            else profile.default_reminder_before_minutes
        )
        await queue_goal_notifications(db, user, profile)
        updated_count = 0
        if reminder_changed:
            updated_count = await set_default_reminder(
                db, user.id, reminder_minutes
            )
        else:
            await db.commit()
        if {"timezone", "date_format"}.intersection(payload):
            await refresh_user_reminders(db, user.id)
        return web.json_response({
            "settings": _profile_settings_data(profile),
            "inherited_registrations_updated": updated_count,
        })


async def miniapp_dashboard(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        profile = await get_or_create_volunteer_profile(db, user.id)
        preferences = get_profile_preferences(profile)

        registration_rows = await db.execute(
            select(Registration, Event)
            .join(Event, Event.id == Registration.event_id)
            .where(
                Registration.user_id == user.id,
                Event.starts_at >= datetime.now(),
            )
            .order_by(Event.starts_at)
        )
        registration_counts = dict((await db.execute(
            select(Registration.event_id, func.count(Registration.id))
            .group_by(Registration.event_id)
        )).all())
        registrations = [
            {
                **_event_data(event, registration_counts.get(event.id, 0), True),
                "reminder_before_minutes": registration.reminder_before_minutes,
                "reminder_is_custom": registration.reminder_is_custom,
            }
            for registration, event in registration_rows
        ]
        hour_rows = await db.execute(
            select(VolunteerHour.status, func.sum(VolunteerHour.hours_minutes))
            .where(VolunteerHour.user_id == user.id)
            .group_by(VolunteerHour.status)
        )
        minutes_by_status = {status: minutes or 0 for status, minutes in hour_rows}
        approved_minutes = minutes_by_status.get("approved", 0)
        pending_minutes = minutes_by_status.get("pending", 0)
        semester_start, semester_end = academic_semester_bounds(
            timezone_name=preferences["timezone"]
        )
        semester_start_utc = semester_start.astimezone(timezone.utc).replace(
            tzinfo=None
        )
        semester_end_utc = semester_end.astimezone(timezone.utc).replace(
            tzinfo=None
        )
        semester_rows = await db.execute(
            select(
                func.coalesce(func.sum(VolunteerHour.hours_minutes), 0),
                func.count(func.distinct(VolunteerHour.event_id)),
            )
            .join(Event, Event.id == VolunteerHour.event_id)
            .where(
                VolunteerHour.user_id == user.id,
                VolunteerHour.status == "approved",
                Event.starts_at >= semester_start_utc,
                Event.starts_at < semester_end_utc,
            )
        )
        semester_minutes, semester_events = semester_rows.one()
        rank = await _rating_rank(db, user)
        await db.commit()

    return web.json_response({
        "is_admin": user.telegram_id in ADMIN_IDS,
        "profile": {
            "telegram_id": user.telegram_id,
            "username": user.username,
            "first_name": user.first_name,
            "score": float(user.score),
            "rating_rank": rank,
        },
        "registrations": registrations,
        "hours": {
            "approved_minutes": approved_minutes,
            "approved_hours": approved_minutes / 60,
            "pending_minutes": pending_minutes,
            "pending_hours": pending_minutes / 60,
        },
        "semester": {
            "start": semester_start.isoformat(),
            "end": semester_end.isoformat(),
            "hours_minutes": semester_minutes,
            "hours": semester_minutes / 60,
            "hours_goal": preferences["goal_hours_per_semester"],
            "events": semester_events,
            "events_goal": preferences["goal_events_per_semester"],
            "rating": float(user.score),
            "rating_goal": preferences["goal_rating"],
            "progress": {
                "hours": (
                    min(
                        1.0,
                        (semester_minutes / 60)
                        / preferences["goal_hours_per_semester"],
                    )
                    if preferences["goal_hours_per_semester"]
                    else None
                ),
                "events": (
                    min(
                        1.0,
                        semester_events / preferences["goal_events_per_semester"],
                    )
                    if preferences["goal_events_per_semester"]
                    else None
                ),
                "rating": (
                    min(1.0, float(user.score) / preferences["goal_rating"])
                    if preferences["goal_rating"]
                    else None
                ),
            },
        },
        "achievements": [],
    })


async def miniapp_activity(request: web.Request):
    period = request.query.get("period", "week")
    if period not in {"week", "month", "semester"}:
        raise web.HTTPBadRequest(text="period must be week, month, or semester")
    async with Session() as db:
        user = await _current_user(request, db)
        profile = await get_or_create_volunteer_profile(db, user.id)
        preferences = get_profile_preferences(profile)
        zone = ZoneInfo(preferences["timezone"])
        local_now = datetime.now(zone)
        if period == "week":
            start_local = datetime(
                local_now.year, local_now.month, local_now.day, tzinfo=zone
            ) - timedelta(days=local_now.weekday())
            end_local = start_local + timedelta(days=7)
        elif period == "month":
            start_local = datetime(local_now.year, local_now.month, 1, tzinfo=zone)
            if local_now.month == 12:
                end_local = datetime(local_now.year + 1, 1, 1, tzinfo=zone)
            else:
                end_local = datetime(local_now.year, local_now.month + 1, 1, tzinfo=zone)
        else:
            start_utc, end_utc = academic_semester_bounds(
                local_now, preferences["timezone"]
            )
            start_local = start_utc.astimezone(zone)
            end_local = end_utc.astimezone(zone)

        start_utc_naive = start_local.astimezone(timezone.utc).replace(tzinfo=None)
        end_utc_naive = end_local.astimezone(timezone.utc).replace(tzinfo=None)
        rows = await db.execute(
            select(Event, Registration, VolunteerHour)
            .join(Registration, Registration.event_id == Event.id)
            .outerjoin(
                VolunteerHour,
                (VolunteerHour.event_id == Event.id)
                & (VolunteerHour.user_id == user.id),
            )
            .where(
                Registration.user_id == user.id,
                Event.starts_at >= start_utc_naive,
                Event.starts_at < end_utc_naive,
            )
            .order_by(Event.starts_at)
        )
        entries = []
        approved_minutes = 0
        for event, registration, hour_record in rows:
            status = hour_record.status if hour_record else None
            minutes = (
                hour_record.hours_minutes
                if hour_record and status in {"approved", "pending"}
                else 0
            )
            if status == "approved":
                approved_minutes += minutes
            starts_at = event.starts_at
            if starts_at.tzinfo is None:
                starts_at = starts_at.replace(tzinfo=timezone.utc)
            entries.append({
                "event_id": event.id,
                "title": event.title,
                "date": starts_at.astimezone(zone).isoformat(),
                "areas": event.areas or [],
                "registration_created_at": registration.created_at.isoformat(),
                "hours_minutes": minutes,
                "hours_status": status,
                "score_earned": minutes / 60 if status == "approved" else 0,
            })
        await db.commit()

    return web.json_response({
        "period": period,
        "start": start_local.isoformat(),
        "end": end_local.isoformat(),
        "entries": entries,
        "approved_hours_minutes": approved_minutes,
        "approved_hours": approved_minutes / 60,
    })


async def miniapp_export_data(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        profile = await get_or_create_volunteer_profile(db, user.id)
        settings = _profile_settings_data(profile)
        registrations = await db.execute(
            select(Registration, Event)
            .join(Event, Event.id == Registration.event_id)
            .where(Registration.user_id == user.id)
            .order_by(Event.starts_at)
        )
        hours = await db.execute(
            select(VolunteerHour, Event)
            .join(Event, Event.id == VolunteerHour.event_id)
            .where(VolunteerHour.user_id == user.id)
            .order_by(Event.starts_at)
        )
        result = {
            "profile": {
                "telegram_id": user.telegram_id,
                "username": user.username,
                "first_name": user.first_name,
                "score": float(user.score),
            },
            "settings": settings,
            "registrations": [
                {
                    "event_id": event.id,
                    "title": event.title,
                    "date": (
                        event.starts_at.replace(tzinfo=timezone.utc).isoformat()
                        if event.starts_at.tzinfo is None
                        else event.starts_at.isoformat()
                    ),
                    "reminder_before_minutes": registration.reminder_before_minutes,
                    "reminder_is_custom": registration.reminder_is_custom,
                }
                for registration, event in registrations
            ],
            "hours": [
                {
                    "event_id": event.id,
                    "title": event.title,
                    "date": (
                        event.starts_at.replace(tzinfo=timezone.utc).isoformat()
                        if event.starts_at.tzinfo is None
                        else event.starts_at.isoformat()
                    ),
                    "hours_minutes": record.hours_minutes,
                    "status": record.status,
                    "approved_at": (
                        record.approved_at.isoformat() if record.approved_at else None
                    ),
                }
                for record, event in hours
            ],
        }
    return web.json_response(
        result,
        headers={"Content-Disposition": 'attachment; filename="volunteer-data.json"'},
    )


async def miniapp_events(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        events = await list_events(db)
        registered_ids = set(await db.scalars(
            select(Registration.event_id).where(Registration.user_id == user.id)
        ))
        data = [
            _event_data(event, count, event.id in registered_ids)
            for event, count in events
        ]
    return web.json_response(data)


async def miniapp_admin_events(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        if user.telegram_id not in ADMIN_IDS:
            raise web.HTTPForbidden(text="Only administrators can view admin events")
        rows = await db.execute(
            select(Event, func.count(Registration.id), User.telegram_id)
            .outerjoin(Registration, Registration.event_id == Event.id)
            .outerjoin(User, User.id == Event.organizer_user_id)
            .group_by(Event.id, User.telegram_id)
            .order_by(Event.starts_at)
        )
        data = []
        for event, registrations, organizer_telegram_id in rows:
            event_data = _event_data(event, registrations, False)
            event_data.update({
                "organizer_telegram_id": organizer_telegram_id,
                "announcement_at": (
                    _datetime_data(event.announcement_at)
                    if event.announcement_at
                    else None
                ),
                "announcement_text": event.announcement_text,
            })
            data.append(event_data)
    return web.json_response(data)


async def miniapp_create_event(request: web.Request):
    payload = await _payload(request)
    allowed_fields = {
        "title",
        "date",
        "description",
        "location",
        "capacity",
        "organizer_telegram_id",
        "volunteer_minutes",
        "auto_announce",
        "announcement_at",
        "announcement_text",
        "areas",
    }
    if payload.keys() - allowed_fields:
        raise web.HTTPBadRequest(text="Request contains unsupported event fields")
    title = payload.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        raise web.HTTPBadRequest(text="title must contain 1-200 characters")
    starts_at = _parse_datetime(payload.get("date"), "date")
    description = payload.get("description", "")
    location = payload.get("location")
    if description is not None and not isinstance(description, str):
        raise web.HTTPBadRequest(text="description must be a string or null")
    if location is not None and (
        not isinstance(location, str) or len(location) > 200
    ):
        raise web.HTTPBadRequest(text="location must be at most 200 characters")
    capacity = payload.get("capacity")
    if capacity is not None and (type(capacity) is not int or capacity <= 0):
        raise web.HTTPBadRequest(text="capacity must be a positive integer or null")
    volunteer_minutes = payload.get("volunteer_minutes", 0)
    if (
        type(volunteer_minutes) is not int
        or volunteer_minutes < 0
        or volunteer_minutes % 15
    ):
        raise web.HTTPBadRequest(
            text="volunteer_minutes must be a non-negative multiple of 15"
        )
    auto_announce = payload.get("auto_announce", True)
    if type(auto_announce) is not bool:
        raise web.HTTPBadRequest(text="auto_announce must be a boolean")
    announcement_at = (
        _parse_datetime(payload["announcement_at"], "announcement_at")
        if payload.get("announcement_at") is not None
        else None
    )
    announcement_text = payload.get("announcement_text")
    if announcement_text is not None and (
        not isinstance(announcement_text, str) or len(announcement_text) > 4000
    ):
        raise web.HTTPBadRequest(
            text="announcement_text must be at most 4000 characters"
        )
    areas = payload.get("areas", [])
    if (
        not isinstance(areas, list)
        or any(not isinstance(area, str) or area not in EVENT_AREAS for area in areas)
    ):
        raise web.HTTPBadRequest(text="areas must contain supported event areas")

    async with Session() as db:
        creator = await _current_user(request, db)
        if creator.telegram_id not in ADMIN_IDS:
            raise web.HTTPForbidden(text="Only administrators can create events")
        organizer_user_id = None
        organizer_telegram_id = payload.get("organizer_telegram_id")
        if organizer_telegram_id is not None:
            if type(organizer_telegram_id) is not int:
                raise web.HTTPBadRequest(
                    text="organizer_telegram_id must be an integer or null"
                )
            organizer = await db.scalar(
                select(User).where(User.telegram_id == organizer_telegram_id)
            )
            if not organizer:
                raise web.HTTPNotFound(text="Organizer must start the bot first")
            organizer_user_id = organizer.id
        event = await create_event(
            db,
            starts_at,
            title.strip(),
            description or "",
            organizer_user_id=organizer_user_id,
            volunteer_minutes=volunteer_minutes,
            auto_announce=auto_announce,
            announcement_at=announcement_at,
            announcement_text=announcement_text,
            location=location,
            capacity=capacity,
            areas=list(dict.fromkeys(areas)),
        )
    return web.json_response(
        {"event": _event_data(event, 0, False)}, status=201
    )


async def miniapp_event(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        event_id = int(request.match_info["event_id"])
        event = await db.get(Event, event_id)
        if not event:
            raise web.HTTPNotFound(text="Event not found")
        count = await db.scalar(
            select(func.count(Registration.id)).where(
                Registration.event_id == event_id
            )
        )
        registered = await db.scalar(
            select(Registration.id).where(
                Registration.user_id == user.id,
                Registration.event_id == event_id,
            )
        )
        return web.json_response(
            _event_data(event, count or 0, registered is not None)
        )


async def miniapp_my_registrations(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        registrations = await db.execute(
            select(Registration, Event)
            .join(Event, Event.id == Registration.event_id)
            .where(Registration.user_id == user.id)
            .order_by(Event.starts_at)
        )
        counts = dict((await db.execute(
            select(Registration.event_id, func.count(Registration.id))
            .group_by(Registration.event_id)
        )).all())
        data = [
            {
                **_event_data(event, counts[event.id], True),
                "reminder_before_minutes": registration.reminder_before_minutes,
                "reminder_is_custom": registration.reminder_is_custom,
            }
            for registration, event in registrations
        ]
    return web.json_response(data)


async def miniapp_join_event(request: web.Request):
    payload = await _payload(request)
    reminder_minutes = _parse_reminder(payload.get("reminder_before"))
    event_id = int(request.match_info["event_id"])
    async with Session() as db:
        user = await _current_user(request, db)
        result = await join_event(db, user.id, event_id)
        if result == JoinResult.NOT_FOUND:
            raise web.HTTPNotFound(text="Event not found")
        if result == JoinResult.FULL:
            raise web.HTTPConflict(text="Event is full")
        if result == JoinResult.CLOSED:
            raise web.HTTPConflict(text="Event registration is closed")
        if result == JoinResult.ALREADY:
            raise web.HTTPConflict(text="Already registered")
        if "reminder_before" in payload:
            reminder_result = await set_registration_reminder(
                db, user.id, event_id, reminder_minutes
            )
            if reminder_result != ReminderResult.OK:
                await cancel_registration(db, user.id, event_id)
                raise web.HTTPBadRequest(text="Reminder must be before event start")
    return web.json_response({"registered": True}, status=201)


async def miniapp_cancel_registration(request: web.Request):
    event_id = int(request.match_info["event_id"])
    async with Session() as db:
        user = await _current_user(request, db)
        cancelled = await cancel_registration(db, user.id, event_id)
    if not cancelled:
        raise web.HTTPNotFound(text="Registration not found")
    return web.json_response({"registered": False})


async def miniapp_set_reminder(request: web.Request):
    payload = await _payload(request)
    use_default = payload.get("use_default", False)
    if type(use_default) is not bool:
        raise web.HTTPBadRequest(text="use_default must be a boolean")
    if use_default:
        if "reminder_before" in payload:
            raise web.HTTPBadRequest(
                text="Do not combine use_default with reminder_before"
            )
        minutes = None
    else:
        if "reminder_before" not in payload:
            raise web.HTTPBadRequest(text="reminder_before is required")
        minutes = _parse_reminder(payload.get("reminder_before"))
    event_id = int(request.match_info["event_id"])
    async with Session() as db:
        user = await _current_user(request, db)
        result = await set_registration_reminder(
            db, user.id, event_id, minutes, use_default=use_default
        )
        if result == ReminderResult.REGISTRATION_NOT_FOUND:
            raise web.HTTPNotFound(text="Registration not found")
        if result == ReminderResult.INVALID_TIME:
            raise web.HTTPBadRequest(text="Reminder must be before event start")
        effective_minutes = (
            await db.scalar(
                select(Registration.reminder_before_minutes).where(
                    Registration.user_id == user.id,
                    Registration.event_id == event_id,
                )
            )
        )
    return web.json_response({
        "reminder_before_minutes": effective_minutes,
        "reminder_is_custom": not use_default,
        "use_default": use_default,
    })


async def miniapp_hours(request: web.Request):
    async with Session() as db:
        user = await _current_user(request, db)
        records = await db.execute(
            select(VolunteerHour, Event)
            .join(Event, Event.id == VolunteerHour.event_id)
            .where(
                VolunteerHour.user_id == user.id,
                VolunteerHour.status.in_(("approved", "pending")),
            )
            .order_by(Event.starts_at.desc())
        )
        data = [
            {
                "event_id": event.id,
                "title": event.title,
                "date": event.starts_at.isoformat(),
                "hours_minutes": record.hours_minutes,
                "hours": record.hours_minutes / 60,
                "status": record.status,
            }
            for record, event in records
        ]
        approved_minutes = sum(
            item["hours_minutes"] for item in data if item["status"] == "approved"
        )
        pending_minutes = sum(
            item["hours_minutes"] for item in data if item["status"] == "pending"
        )
    return web.json_response({
        "records": data,
        "total_minutes": approved_minutes,
        "total_hours": approved_minutes / 60,
        "pending_minutes": pending_minutes,
        "pending_hours": pending_minutes / 60,
    })


async def miniapp_rating(request: web.Request):
    async with Session() as db:
        current_user = await _current_user(request, db)
        rows = await db.execute(
            select(User, VolunteerProfile)
            .outerjoin(VolunteerProfile, VolunteerProfile.user_id == User.id)
            .order_by(User.score.desc(), User.created_at, User.id)
        )
        data = []
        for rank, (user, profile) in enumerate(rows, start=1):
            preferences = (
                get_profile_preferences(profile)
                if profile
                else DEFAULT_PROFILE_PREFERENCES
            )
            if (
                user.id != current_user.id
                and preferences["stats_visibility"] != "public"
            ):
                continue
            data.append({
                "rank": rank,
                "telegram_id": user.telegram_id,
                "first_name": user.first_name,
                "username": user.username,
                "score": float(user.score),
                "photo_url": (
                    f"/avatar/{user.telegram_id}"
                    if preferences["show_photo"]
                    else None
                ),
                "faculty": (
                    preferences["faculty"]
                    if preferences["show_faculty"]
                    else None
                ),
                "course": (
                    preferences["course"]
                    if preferences["show_course"]
                    else None
                ),
            })
    return web.json_response(data)


async def _event_manager(
    request: web.Request, db: AsyncSession, event_id: int
) -> tuple[User, Event]:
    user = await _current_user(request, db)
    event = await db.get(Event, event_id)
    if not event:
        raise web.HTTPNotFound(text="Event not found")
    if user.telegram_id not in ADMIN_IDS and event.organizer_user_id != user.id:
        raise web.HTTPForbidden(text="Event organizer or administrator required")
    return user, event


async def miniapp_update_event(request: web.Request):
    payload = await _payload(request)
    allowed_fields = {
        "title",
        "description",
        "location",
        "date",
        "capacity",
        "volunteer_minutes",
        "organizer_telegram_id",
        "auto_announce",
        "announcement_at",
        "announcement_text",
        "areas",
    }
    if payload.keys() - allowed_fields:
        raise web.HTTPBadRequest(text="Request contains unsupported event fields")
    event_id = int(request.match_info["event_id"])
    async with Session() as db:
        user, event = await _event_manager(request, db, event_id)
        if "title" in payload:
            title = payload["title"]
            if not isinstance(title, str) or not title.strip() or len(title) > 200:
                raise web.HTTPBadRequest(text="title must contain 1-200 characters")
            event.title = title.strip()
        if "description" in payload:
            description = payload["description"]
            if description is not None and not isinstance(description, str):
                raise web.HTTPBadRequest(text="description must be a string or null")
            event.description = description
        if "areas" in payload:
            areas = payload["areas"]
            if (
                not isinstance(areas, list)
                or any(
                    not isinstance(area, str) or area not in EVENT_AREAS
                    for area in areas
                )
            ):
                raise web.HTTPBadRequest(
                    text="areas must contain supported event areas"
                )
            event.areas = list(dict.fromkeys(areas))
        if "location" in payload:
            location = payload["location"]
            if location is not None and (
                not isinstance(location, str) or len(location) > 200
            ):
                raise web.HTTPBadRequest(text="location must be at most 200 characters")
            event.location = location
        if "date" in payload:
            event.starts_at = _parse_datetime(payload["date"], "date")
        if "capacity" in payload:
            capacity = payload["capacity"]
            if capacity is not None and (
                type(capacity) is not int or capacity <= 0
            ):
                raise web.HTTPBadRequest(text="capacity must be a positive integer or null")
            if capacity is not None:
                taken = await db.scalar(
                    select(func.count(Registration.id)).where(
                        Registration.event_id == event_id
                    )
                )
                if capacity < taken:
                    raise web.HTTPConflict(
                        text="Capacity cannot be lower than current registrations"
                    )
            event.capacity = capacity
        if "volunteer_minutes" in payload:
            minutes = payload["volunteer_minutes"]
            if type(minutes) is not int or minutes < 0 or minutes % 15:
                raise web.HTTPBadRequest(
                    text="volunteer_minutes must be a non-negative multiple of 15"
                )
            event.volunteer_minutes = minutes
        if "organizer_telegram_id" in payload:
            if user.telegram_id not in ADMIN_IDS:
                raise web.HTTPForbidden(text="Only administrators can assign organizers")
            telegram_id = payload["organizer_telegram_id"]
            if telegram_id is None:
                event.organizer_user_id = None
            elif type(telegram_id) is int:
                organizer = await db.scalar(
                    select(User).where(User.telegram_id == telegram_id)
                )
                if not organizer:
                    raise web.HTTPNotFound(text="Organizer must start the bot first")
                event.organizer_user_id = organizer.id
            else:
                raise web.HTTPBadRequest(text="organizer_telegram_id must be an integer or null")

        notification_fields = {"auto_announce", "announcement_at", "announcement_text"}
        should_update_notifications = bool(
            notification_fields.intersection(payload)
            or {"title", "description", "date", "areas"}.intersection(payload)
        )
        if should_update_notifications:
            auto_announce = payload.get("auto_announce", event.auto_announce)
            if type(auto_announce) is not bool:
                raise web.HTTPBadRequest(text="auto_announce must be a boolean")
            announcement_at = (
                _parse_datetime(payload["announcement_at"], "announcement_at")
                if "announcement_at" in payload and payload["announcement_at"] is not None
                else (
                    None if "announcement_at" in payload else event.announcement_at
                )
            )
            announcement_text = payload.get(
                "announcement_text", event.announcement_text
            )
            if announcement_text is not None and (
                not isinstance(announcement_text, str) or len(announcement_text) > 4000
            ):
                raise web.HTTPBadRequest(
                    text="announcement_text must be at most 4000 characters"
                )
            await update_event_notifications(
                db,
                event_id,
                auto_announce,
                announcement_at,
                announcement_text,
            )
        else:
            await db.commit()
        if "date" in payload:
            await reschedule_event_reminders(db, event)
        elif {"title", "description"}.intersection(payload):
            event_message = (
                f"Напоминание о мероприятии: {event.title}\n"
                f"Дата: {event.starts_at:%d.%m.%Y %H:%M}"
            )
            await db.execute(
                Notification.__table__.update()
                .where(
                    Notification.event_id == event_id,
                    Notification.kind == "event_reminder",
                    Notification.status == "pending",
                )
                .values(message=event_message)
            )
            await db.commit()
        count = await db.scalar(
            select(func.count(Registration.id)).where(
                Registration.event_id == event_id
            )
        )
        registered = await db.scalar(
            select(Registration.id).where(
                Registration.user_id == user.id,
                Registration.event_id == event_id,
            )
        )
        return web.json_response({
            "event": _event_data(event, count or 0, registered is not None)
        })


async def miniapp_event_hours(request: web.Request):
    event_id = int(request.match_info["event_id"])
    async with Session() as db:
        _, event = await _event_manager(request, db, event_id)
        rows = await db.execute(
            select(User, VolunteerHour)
            .join(Registration, Registration.user_id == User.id)
            .outerjoin(
                VolunteerHour,
                (VolunteerHour.user_id == User.id)
                & (VolunteerHour.event_id == event_id),
            )
            .where(Registration.event_id == event_id)
            .order_by(User.first_name)
        )
        data = [
            {
                "telegram_id": user.telegram_id,
                "first_name": user.first_name,
                "username": user.username,
                "hours_minutes": record.hours_minutes
                if record and record.status == "approved"
                else None,
                "approved": bool(record and record.status == "approved"),
            }
            for user, record in rows
        ]
    return web.json_response({
        "event_id": event_id,
        "volunteer_minutes": event.volunteer_minutes,
        "participants": data,
    })


async def miniapp_confirm_hours(request: web.Request):
    payload = await _payload(request)
    telegram_id = payload.get("telegram_id")
    hours_minutes = payload.get("hours_minutes")
    if type(telegram_id) is not int:
        raise web.HTTPBadRequest(text="telegram_id must be an integer")
    if hours_minutes is not None and type(hours_minutes) is not int:
        raise web.HTTPBadRequest(text="hours_minutes must be an integer")
    event_id = int(request.match_info["event_id"])
    async with Session() as db:
        approver, _ = await _event_manager(request, db, event_id)
        try:
            record = await confirm_volunteer_hours(
                db, event_id, telegram_id, approver.id, hours_minutes
            )
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error))
        if not record:
            raise web.HTTPNotFound(text="Event, user, or registration not found")
        return web.json_response({
            "telegram_id": telegram_id,
            "hours_minutes": record.hours_minutes,
            "score_awarded": record.hours_minutes / 60,
            "status": record.status,
        })


async def miniapp_revoke_hours(request: web.Request):
    event_id = int(request.match_info["event_id"])
    telegram_id = int(request.match_info["telegram_id"])
    async with Session() as db:
        await _event_manager(request, db, event_id)
        revoked = await revoke_volunteer_hours(db, event_id, telegram_id)
    if not revoked:
        raise web.HTTPNotFound(text="Approved hours not found")
    return web.json_response({"status": "revoked"})


async def miniapp_create_broadcast(request: web.Request):
    payload = await _payload(request)
    message = payload.get("message")
    audience = payload.get("audience")
    event_id = payload.get("event_id")
    send_at_value = payload.get("send_at")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise web.HTTPBadRequest(text="message must contain 1-4000 characters")
    if audience not in ("all_users", "event_registrants"):
        raise web.HTTPBadRequest(text="Unsupported audience")
    if event_id is not None and type(event_id) is not int:
        raise web.HTTPBadRequest(text="event_id must be an integer")
    if audience == "event_registrants" and type(event_id) is not int:
        raise web.HTTPBadRequest(text="event_id is required for event_registrants")
    send_at = (
        _parse_datetime(send_at_value, "send_at")
        if send_at_value is not None
        else datetime.now()
    )
    async with Session() as db:
        creator = await _current_user(request, db)
        if event_id is not None:
            await _event_manager(request, db, event_id)
        elif creator.telegram_id not in ADMIN_IDS:
            raise web.HTTPForbidden(
                text="An event organizer must select one of their events"
            )
        batch = await create_notification_batch(
            db,
            kind="manual",
            audience=audience,
            message=message.strip(),
            scheduled_at=send_at,
            event_id=event_id,
            created_by_user_id=creator.id,
        )
        status = await notification_batch_status(db, batch.id)
    return web.json_response({
        "batch_id": batch.id,
        "scheduled_at": batch.scheduled_at.isoformat(),
        "deliveries": sum(status.values()) if status else 0,
    }, status=201)


async def miniapp_broadcast_status(request: web.Request):
    batch_id = request.match_info["batch_id"]
    async with Session() as db:
        user = await _current_user(request, db)
        batch = await db.get(NotificationBatch, batch_id)
        if not batch:
            raise web.HTTPNotFound(text="Broadcast not found")
        if (
            user.telegram_id not in ADMIN_IDS
            and batch.created_by_user_id != user.id
        ):
            raise web.HTTPForbidden(text="Only the sender can view this broadcast")
        status = await notification_batch_status(db, batch_id)
    return web.json_response({"batch_id": batch_id, "status": status or {}})


def _dumps(data) -> str:
    import json
    return json.dumps(data, ensure_ascii=False)


def create_api_app(bot: Bot, base_url: str | None = None) -> web.Application:
    app = web.Application(middlewares=[cors_middleware])
    app[BOT_APP_KEY] = bot
    app[BASE_URL_APP_KEY] = base_url.rstrip("/") if base_url else None

    app.router.add_get("/volunteer_events.json", events_json)
    app.router.add_get("/volunteer_users.json", users_json)
    app.router.add_get("/avatar/{user_id}", avatar)
    app.router.add_get("/api/v1/me", miniapp_me)
    app.router.add_get("/api/v1/me/dashboard", miniapp_dashboard)
    app.router.add_get("/api/v1/me/settings", miniapp_get_settings)
    app.router.add_patch("/api/v1/me/settings", miniapp_update_settings)
    app.router.add_get("/api/v1/me/activity", miniapp_activity)
    app.router.add_get("/api/v1/me/export", miniapp_export_data)
    app.router.add_get("/api/v1/events", miniapp_events)
    app.router.add_get("/api/v1/admin/events", miniapp_admin_events)
    app.router.add_post("/api/v1/events", miniapp_create_event)
    app.router.add_get("/api/v1/events/{event_id:\\d+}", miniapp_event)
    app.router.add_get("/api/v1/me/registrations", miniapp_my_registrations)
    app.router.add_post(
        "/api/v1/events/{event_id:\\d+}/registrations", miniapp_join_event
    )
    app.router.add_delete(
        "/api/v1/events/{event_id:\\d+}/registrations",
        miniapp_cancel_registration,
    )
    app.router.add_put(
        "/api/v1/events/{event_id:\\d+}/reminder", miniapp_set_reminder
    )
    app.router.add_get("/api/v1/me/hours", miniapp_hours)
    app.router.add_get("/api/v1/me/rating", miniapp_rating)
    app.router.add_patch("/api/v1/events/{event_id:\\d+}", miniapp_update_event)
    app.router.add_get(
        "/api/v1/events/{event_id:\\d+}/hours", miniapp_event_hours
    )
    app.router.add_post(
        "/api/v1/events/{event_id:\\d+}/hours", miniapp_confirm_hours
    )
    app.router.add_delete(
        "/api/v1/events/{event_id:\\d+}/hours/{telegram_id:\\d+}",
        miniapp_revoke_hours,
    )
    app.router.add_post("/api/v1/broadcasts", miniapp_create_broadcast)
    app.router.add_get(
        "/api/v1/broadcasts/{batch_id}", miniapp_broadcast_status
    )
    return app


async def start_api(
    bot: Bot, base_url: str | None = None, host: str = "0.0.0.0", port: int = 8080
):
    app = create_api_app(bot, base_url)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner
