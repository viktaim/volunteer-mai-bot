import hashlib
import hmac
import json
import time
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from auth import verify_telegram_init_data
from db import Base
from models import (
    Event, Notification, NotificationBatch, Registration, User, VolunteerHour,
    VolunteerProfile,
)
from services import (
    JoinResult,
    ReminderResult,
    cancel_registration,
    claim_due_notifications,
    confirm_volunteer_hours,
    create_event,
    create_notification_batch,
    finish_notification,
    join_event,
    set_default_reminder,
    notification_batch_status,
    revoke_volunteer_hours,
    set_registration_reminder,
)


def _signed_init_data(user: dict, token: str) -> str:
    values = {
        "auth_date": str(int(time.time())),
        "user": json.dumps(user),
    }
    check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(values.items())
    )
    secret = hmac.new(
        b"WebAppData", token.encode(), hashlib.sha256
    ).digest()
    values["hash"] = hmac.new(
        secret, check_string.encode(), hashlib.sha256
    ).hexdigest()
    return urlencode(values)


class BackendWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session_factory = async_sessionmaker(
            self.engine, expire_on_commit=False
        )

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_init_db_migrates_existing_sqlite_tables(self):
        import db

        legacy_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with legacy_engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, "
                "telegram_id BIGINT NOT NULL UNIQUE, username VARCHAR(64), "
                "first_name VARCHAR(128) NOT NULL, score INTEGER DEFAULT 0, "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
            )
            await connection.exec_driver_sql(
                "CREATE TABLE events (id INTEGER PRIMARY KEY, "
                "title VARCHAR(200) NOT NULL, description TEXT, "
                "location VARCHAR(200), starts_at DATETIME NOT NULL, "
                "capacity INTEGER, created_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
            )
            await connection.exec_driver_sql(
                "CREATE TABLE registrations (id INTEGER PRIMARY KEY, "
                "user_id INTEGER NOT NULL, event_id INTEGER NOT NULL, "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                "UNIQUE(user_id, event_id))"
            )

        original_engine = db.engine
        db.engine = legacy_engine
        try:
            await db.init_db()
            async with legacy_engine.connect() as connection:
                event_columns = {
                    row[1] for row in (
                        await connection.exec_driver_sql("PRAGMA table_info(events)")
                    ).fetchall()
                }
                registration_columns = {
                    row[1] for row in (
                        await connection.exec_driver_sql(
                            "PRAGMA table_info(registrations)"
                        )
                    ).fetchall()
                }
                notification_columns = {
                    row[1] for row in (
                        await connection.exec_driver_sql(
                            "PRAGMA table_info(notifications)"
                        )
                    ).fetchall()
                }
            self.assertTrue({
                "organizer_user_id",
                "volunteer_minutes",
                "auto_announce",
                "announcement_at",
                "announcement_text",
            }.issubset(event_columns))
            self.assertIn("reminder_before_minutes", registration_columns)
            self.assertIn("reminder_is_custom", registration_columns)
            self.assertIn("areas", event_columns)
            self.assertIn("dedupe_key", notification_columns)
        finally:
            db.engine = original_engine
            await legacy_engine.dispose()

    async def test_join_duplicate_reminder_and_cancel(self):
        async with self.session_factory() as session:
            user = User(telegram_id=101, first_name="Volunteer")
            event = Event(
                title="Park cleanup",
                starts_at=datetime.now() + timedelta(days=3),
            )
            session.add_all([user, event])
            await session.commit()

            self.assertEqual(
                await join_event(session, user.id, event.id), JoinResult.OK
            )
            self.assertEqual(
                await join_event(session, user.id, event.id), JoinResult.ALREADY
            )
            self.assertEqual(
                await set_registration_reminder(
                    session, user.id, event.id, 4 * 1440
                ),
                ReminderResult.INVALID_TIME,
            )
            self.assertEqual(
                await set_registration_reminder(session, user.id, event.id, 1440),
                ReminderResult.OK,
            )
            reminder = await session.scalar(
                select(Notification).where(
                    Notification.registration_id == await session.scalar(
                        select(Registration.id).where(
                            Registration.user_id == user.id,
                            Registration.event_id == event.id,
                        )
                    )
                )
            )
            self.assertIsNotNone(reminder)
            self.assertEqual(reminder.scheduled_at, event.starts_at - timedelta(days=1))

            self.assertTrue(await cancel_registration(session, user.id, event.id))
            self.assertEqual(
                await session.scalar(select(func.count(Registration.id))), 0
            )
            self.assertEqual(
                await session.scalar(select(func.count(Notification.id))), 0
            )
            event.starts_at = datetime.now() - timedelta(minutes=1)
            await session.commit()
            self.assertEqual(
                await join_event(session, user.id, event.id), JoinResult.CLOSED
            )

    async def test_confirmed_hours_award_proportional_score_once(self):
        async with self.session_factory() as session:
            volunteer = User(telegram_id=202, first_name="Volunteer")
            approver = User(telegram_id=303, first_name="Organizer")
            event = Event(
                title="Food bank",
                starts_at=datetime.now() + timedelta(hours=2),
                volunteer_minutes=90,
            )
            session.add_all([volunteer, approver, event])
            await session.commit()
            await join_event(session, volunteer.id, event.id)
            event.starts_at = datetime.now() - timedelta(hours=2)
            await session.commit()

            record = await confirm_volunteer_hours(
                session, event.id, volunteer.telegram_id, approver.id
            )
            self.assertEqual(record.hours_minutes, 90)
            self.assertEqual(volunteer.score, Decimal("1.50"))

            await confirm_volunteer_hours(
                session, event.id, volunteer.telegram_id, approver.id
            )
            self.assertEqual(volunteer.score, Decimal("1.50"))

            await confirm_volunteer_hours(
                session, event.id, volunteer.telegram_id, approver.id, 120
            )
            self.assertEqual(volunteer.score, Decimal("2.00"))

            self.assertTrue(
                await revoke_volunteer_hours(
                    session, event.id, volunteer.telegram_id
                )
            )
            self.assertEqual(volunteer.score, Decimal("0.00"))

    async def test_event_announcement_and_manual_broadcast_queue(self):
        async with self.session_factory() as session:
            first = User(telegram_id=404, first_name="One")
            second = User(telegram_id=505, first_name="Two")
            session.add_all([first, second])
            await session.commit()
            event = await create_event(
                session,
                datetime(2027, 1, 15, 16, 23),
                "Community garden",
                "Planting day",
                location="Main square",
                announcement_text="Bring gloves and comfortable clothes.",
            )
            announcements = list(await session.scalars(
                select(Notification).where(
                    Notification.kind == "event_announcement"
                )
            ))
            self.assertEqual(len(announcements), 2)
            self.assertEqual(
                announcements[0].message,
                "📢 Анонс от организаторов\n\n"
                "📌 Community garden\n"
                "🗓 15.01.2027 19:23\n"
                "📍 Main square\n\n"
                "Bring gloves and comfortable clothes.\n\n"
                "Записаться можно в Mini App.",
            )

            await join_event(session, first.id, event.id)
            batch = await create_notification_batch(
                session,
                kind="manual",
                audience="event_registrants",
                message="Please arrive early",
                scheduled_at=datetime.now() - timedelta(minutes=1),
                event_id=event.id,
                created_by_user_id=second.id,
            )
            self.assertEqual(
                await notification_batch_status(session, batch.id),
                {"pending": 1},
            )
            due = await claim_due_notifications(session)
            self.assertEqual(len(due), 3)
            manual_id = next(
                row[0]
                for row in due
                if row[2] == "Please arrive early"
            )
            await finish_notification(session, manual_id)
            self.assertEqual(
                await notification_batch_status(session, batch.id),
                {"sent": 1},
            )

    async def test_default_reminders_and_per_event_overrides(self):
        async with self.session_factory() as session:
            user = User(telegram_id=818, first_name="Volunteer")
            first = Event(
                title="First event",
                starts_at=datetime.now() + timedelta(days=4),
            )
            second = Event(
                title="Second event",
                starts_at=datetime.now() + timedelta(days=5),
            )
            session.add_all([user, first, second])
            await session.commit()

            await set_default_reminder(session, user.id, 120)
            self.assertEqual(
                await join_event(session, user.id, first.id), JoinResult.OK
            )
            first_registration = await session.scalar(
                select(Registration).where(
                    Registration.user_id == user.id,
                    Registration.event_id == first.id,
                )
            )
            self.assertEqual(first_registration.reminder_before_minutes, 120)
            self.assertFalse(first_registration.reminder_is_custom)

            self.assertEqual(
                await set_registration_reminder(
                    session, user.id, first.id, 30
                ),
                ReminderResult.OK,
            )
            await set_default_reminder(session, user.id, 60)
            await session.refresh(first_registration)
            self.assertEqual(first_registration.reminder_before_minutes, 30)
            self.assertTrue(first_registration.reminder_is_custom)

            self.assertEqual(
                await join_event(session, user.id, second.id), JoinResult.OK
            )
            second_registration = await session.scalar(
                select(Registration).where(
                    Registration.user_id == user.id,
                    Registration.event_id == second.id,
                )
            )
            self.assertEqual(second_registration.reminder_before_minutes, 60)
            self.assertFalse(second_registration.reminder_is_custom)

            await set_default_reminder(session, user.id, None)
            await session.refresh(second_registration)
            self.assertIsNone(second_registration.reminder_before_minutes)
            self.assertEqual(
                await session.scalar(
                    select(func.count(Notification.id)).where(
                        Notification.registration_id == second_registration.id,
                        Notification.kind == "event_reminder",
                    )
                ),
                0,
            )

    async def test_event_announcements_filter_by_selected_areas(self):
        async with self.session_factory() as session:
            all_topics = User(telegram_id=901, first_name="All topics")
            matching = User(telegram_id=902, first_name="Matching")
            other = User(telegram_id=903, first_name="Other")
            session.add_all([all_topics, matching, other])
            await session.flush()
            session.add_all([
                VolunteerProfile(
                    user_id=matching.id,
                    preferences={"interests": ["charity"]},
                ),
                VolunteerProfile(
                    user_id=other.id,
                    preferences={"interests": ["tech_support"]},
                ),
            ])
            await session.commit()

            await create_event(
                session,
                datetime.now() + timedelta(days=3),
                "Charity event",
                "Support",
                areas=["charity"],
            )
            recipients = set(await session.scalars(
                select(Notification.user_id).where(
                    Notification.kind == "event_announcement"
                )
            ))
            self.assertEqual(recipients, {all_topics.id, matching.id})

    async def test_profile_settings_dashboard_calendar_and_privacy(self):
        import api

        token = "test-profile-token"
        volunteer_id = 919
        init_data = _signed_init_data(
            {"id": volunteer_id, "first_name": "Private Volunteer"}, token
        )
        async with self.session_factory() as session:
            volunteer = User(
                telegram_id=volunteer_id,
                first_name="Private Volunteer",
                score=Decimal("2.00"),
            )
            private_other = User(telegram_id=920, first_name="Hidden")
            public_user = User(telegram_id=921, first_name="Public")
            event = Event(
                title="Calendar event",
                starts_at=datetime.now() - timedelta(days=1),
            )
            session.add_all([volunteer, private_other, public_user, event])
            await session.flush()
            session.add_all([
                VolunteerProfile(
                    user_id=volunteer.id,
                    preferences={
                        "stats_visibility": "private",
                        "show_photo": False,
                    },
                ),
                VolunteerProfile(
                    user_id=public_user.id,
                    preferences={
                        "stats_visibility": "public",
                        "show_faculty": True,
                        "faculty": "Engineering",
                        "show_course": True,
                        "course": "1",
                    },
                ),
                Registration(user_id=volunteer.id, event_id=event.id),
                VolunteerHour(
                    user_id=volunteer.id,
                    event_id=event.id,
                    hours_minutes=120,
                    status="approved",
                ),
            ])
            await session.commit()

        original_session = api.Session
        api.Session = self.session_factory
        app = api.create_api_app(SimpleNamespace(token=token))
        headers = {"Authorization": f"tma {init_data}"}
        try:
            async with TestClient(TestServer(app)) as client:
                updated = await client.patch(
                    "/api/v1/me/settings",
                    headers=headers,
                    json={
                        "interests": ["charity"],
                        "preferred_weekdays": [0, 4],
                        "preferred_time": {"start": "09:00", "end": "17:00"},
                        "timezone": "UTC",
                        "language": "en",
                        "theme": "dark",
                        "date_format": "iso_24h",
                        "languages": ["English"],
                        "skills": ["first_aid"],
                        "campuses": ["Main"],
                        "off_campus": True,
                        "offsite": True,
                        "event_modes": ["online", "offline"],
                        "goal_hours_per_semester": 10,
                        "goal_events_per_semester": 3,
                        "goal_rating": 10,
                        "faculty": "Engineering",
                        "course": 2,
                        "show_faculty": True,
                        "show_course": False,
                        "show_photo": False,
                        "stats_visibility": "private",
                        "default_reminder_before": {
                            "days": 0,
                            "hours": 2,
                            "minutes": 0,
                        },
                    },
                )
                self.assertEqual(updated.status, 200)
                updated_data = await updated.json()
                settings = updated_data["settings"]
                self.assertEqual(settings["timezone"], "UTC")
                self.assertEqual(settings["default_reminder_before"]["hours"], 2)
                self.assertEqual(updated_data["inherited_registrations_updated"], 1)

                dashboard = await client.get(
                    "/api/v1/me/dashboard", headers=headers
                )
                dashboard_data = await dashboard.json()
                self.assertEqual(dashboard_data["hours"]["approved_minutes"], 120)
                self.assertEqual(dashboard_data["profile"]["score"], 2.0)

                activity = await client.get(
                    "/api/v1/me/activity?period=month", headers=headers
                )
                activity_data = await activity.json()
                self.assertEqual(len(activity_data["entries"]), 1)
                self.assertEqual(activity_data["approved_hours"], 2)
                week_activity = await client.get(
                    "/api/v1/me/activity?period=week", headers=headers
                )
                self.assertEqual(
                    (await week_activity.json())["period"], "week"
                )
                semester_activity = await client.get(
                    "/api/v1/me/activity?period=semester", headers=headers
                )
                self.assertEqual(
                    (await semester_activity.json())["period"], "semester"
                )

                exported = await client.get("/api/v1/me/export", headers=headers)
                self.assertEqual(exported.status, 200)
                self.assertEqual(
                    (await exported.json())["profile"]["telegram_id"],
                    volunteer_id,
                )

                rating = await client.get("/api/v1/me/rating", headers=headers)
                rating_data = await rating.json()
                self.assertEqual(
                    {item["telegram_id"] for item in rating_data},
                    {volunteer_id, 921},
                )
                rating_by_user = {
                    item["telegram_id"]: item for item in rating_data
                }
                self.assertIsNone(rating_by_user[volunteer_id]["photo_url"])
                self.assertEqual(
                    rating_by_user[921]["photo_url"], f"/avatar/{921}"
                )
                self.assertEqual(rating_by_user[921]["faculty"], "Engineering")
                self.assertEqual(rating_by_user[921]["course"], "1")

                public_users = await client.get("/volunteer_users.json")
                public_data = await public_users.json()
                self.assertEqual(
                    [item["user_id"] for item in public_data],
                    [921],
                )
                hidden_photo = await client.get(f"/avatar/{volunteer_id}")
                self.assertEqual(hidden_photo.status, 404)

                invalid_settings = await client.patch(
                    "/api/v1/me/settings",
                    headers=headers,
                    json={"timezone": "not/a-timezone"},
                )
                self.assertEqual(invalid_settings.status, 400)
        finally:
            api.Session = original_session

    async def test_goal_notifications_are_deduplicated(self):
        async with self.session_factory() as session:
            volunteer = User(telegram_id=930, first_name="Goal Volunteer")
            approver = User(telegram_id=931, first_name="Organizer")
            event = Event(
                title="Completed activity",
                starts_at=datetime.now() - timedelta(days=1),
                volunteer_minutes=60,
            )
            session.add_all([volunteer, approver, event])
            await session.flush()
            session.add_all([
                VolunteerProfile(
                    user_id=volunteer.id,
                    preferences={
                        "goal_hours_per_semester": 1,
                        "goal_events_per_semester": 1,
                        "goal_rating": 1,
                        "notify_on_goal_achieved": True,
                    },
                ),
                Registration(user_id=volunteer.id, event_id=event.id),
            ])
            await session.commit()

            await confirm_volunteer_hours(
                session, event.id, volunteer.telegram_id, approver.id
            )
            await confirm_volunteer_hours(
                session, event.id, volunteer.telegram_id, approver.id
            )
            self.assertEqual(
                await session.scalar(
                    select(func.count(Notification.id)).where(
                        Notification.kind == "goal_achieved"
                    )
                ),
                3,
            )

    def test_telegram_init_data_signature_and_expiry(self):
        token = "test-bot-token"
        values = {
            "auth_date": str(int(time.time()) - 60),
            "user": json.dumps({"id": 606, "first_name": "Mini App"}),
        }
        check_string = "\n".join(
            f"{key}={value}" for key, value in sorted(values.items())
        )
        secret = hmac.new(
            b"WebAppData", token.encode(), hashlib.sha256
        ).digest()
        values["hash"] = hmac.new(
            secret, check_string.encode(), hashlib.sha256
        ).hexdigest()
        init_data = urlencode(values)

        self.assertEqual(
            verify_telegram_init_data(init_data, token)["id"], 606
        )
        self.assertIsNone(
            verify_telegram_init_data(init_data + "&user=x", token)
        )
        self.assertIsNone(
            verify_telegram_init_data(init_data, token, max_age_seconds=30)
        )

    async def test_authenticated_miniapp_registration_and_hours_flow(self):
        import api

        token = "test-miniapp-token"
        user_data = {
            "id": 707,
            "username": "miniapp_user",
            "first_name": "Mini App User",
        }
        init_data = _signed_init_data(user_data, token)
        async with self.session_factory() as session:
            user = User(telegram_id=707, first_name="Mini App User")
            session.add(user)
            await session.flush()
            event = Event(
                title="Mini App event",
                starts_at=datetime.now() + timedelta(days=3),
                volunteer_minutes=90,
                organizer_user_id=user.id,
            )
            session.add(event)
            await session.commit()
            event_id = event.id

        original_session = api.Session
        api.Session = self.session_factory
        app = api.create_api_app(SimpleNamespace(token=token))
        headers = {"Authorization": f"tma {init_data}"}
        try:
            async with TestClient(TestServer(app)) as client:
                unauthorized = await client.get("/api/v1/me")
                self.assertEqual(unauthorized.status, 401)

                joined = await client.post(
                    f"/api/v1/events/{event_id}/registrations",
                    headers=headers,
                    json={"reminder_before": {"days": 1, "hours": 0, "minutes": 0}},
                )
                self.assertEqual(joined.status, 201)

                broadcast = await client.post(
                    "/api/v1/broadcasts",
                    headers=headers,
                    json={
                        "audience": "event_registrants",
                        "event_id": event_id,
                        "message": "Event update",
                        "send_at": (datetime.now() + timedelta(hours=1)).isoformat(),
                    },
                )
                self.assertEqual(broadcast.status, 201)
                broadcast_data = await broadcast.json()
                self.assertEqual(broadcast_data["deliveries"], 1)

                registrations = await client.get(
                    "/api/v1/me/registrations", headers=headers
                )
                self.assertEqual(
                    (await registrations.json())[0]["reminder_before_minutes"],
                    1440,
                )

                broadcast_status = await client.get(
                    f"/api/v1/broadcasts/{broadcast_data['batch_id']}",
                    headers=headers,
                )
                self.assertEqual(
                    (await broadcast_status.json())["status"],
                    {"pending": 1},
                )

                closed_event = await client.patch(
                    f"/api/v1/events/{event_id}",
                    headers=headers,
                    json={"date": (datetime.now() - timedelta(hours=2)).isoformat()},
                )
                self.assertEqual(closed_event.status, 200)

                confirmed = await client.post(
                    f"/api/v1/events/{event_id}/hours",
                    headers=headers,
                    json={"telegram_id": 707},
                )
                self.assertEqual(confirmed.status, 200)
                self.assertEqual((await confirmed.json())["hours_minutes"], 90)

                participants = await client.get(
                    f"/api/v1/events/{event_id}/hours",
                    headers=headers,
                )
                self.assertEqual(participants.status, 200)
                self.assertEqual(
                    (await participants.json())["participants"][0]["username"],
                    "miniapp_user",
                )

                hours = await client.get("/api/v1/me/hours", headers=headers)
                self.assertEqual((await hours.json())["total_hours"], 1.5)

                cancelled = await client.delete(
                    f"/api/v1/events/{event_id}/registrations",
                    headers=headers,
                )
                self.assertEqual(cancelled.status, 200)
        finally:
            api.Session = original_session

    async def test_admin_can_create_event_and_disable_auto_announcement(self):
        import api

        token = "test-admin-token"
        admin_id = 123456789
        init_data = _signed_init_data(
            {"id": admin_id, "first_name": "Admin"}, token
        )
        async with self.session_factory() as session:
            organizer = User(telegram_id=808, first_name="Organizer")
            session.add(organizer)
            await session.commit()

        original_session = api.Session
        original_admin_ids = api.ADMIN_IDS
        api.Session = self.session_factory
        api.ADMIN_IDS = {admin_id}
        app = api.create_api_app(SimpleNamespace(token=token))
        try:
            async with TestClient(TestServer(app)) as client:
                response = await client.post(
                    "/api/v1/events",
                    headers={"Authorization": f"tma {init_data}"},
                    json={
                        "title": "New event",
                        "date": (datetime.now() + timedelta(days=5)).isoformat(),
                        "description": "Volunteer work",
                        "organizer_telegram_id": 808,
                        "volunteer_minutes": 45,
                        "auto_announce": False,
                        "areas": ["charity"],
                    },
                )
                self.assertEqual(response.status, 201)
                event_data = (await response.json())["event"]
                self.assertEqual(event_data["volunteer_minutes"], 45)
                self.assertFalse(event_data["auto_announce"])
                self.assertEqual(event_data["areas"], ["charity"])

                admin_events = await client.get(
                    "/api/v1/admin/events",
                    headers={"Authorization": f"tma {init_data}"},
                )
                self.assertEqual(admin_events.status, 200)
                admin_event_data = (await admin_events.json())[0]
                self.assertEqual(admin_event_data["event_id"], event_data["event_id"])
                self.assertEqual(admin_event_data["organizer_telegram_id"], 808)

                admin_dashboard = await client.get(
                    "/api/v1/me/dashboard",
                    headers={"Authorization": f"tma {init_data}"},
                )
                self.assertTrue((await admin_dashboard.json())["is_admin"])

                volunteer_init_data = _signed_init_data(
                    {"id": 809, "first_name": "Volunteer"}, token
                )
                forbidden_events = await client.get(
                    "/api/v1/admin/events",
                    headers={"Authorization": f"tma {volunteer_init_data}"},
                )
                self.assertEqual(forbidden_events.status, 403)

                async with self.session_factory() as session:
                    self.assertEqual(
                        await session.scalar(
                            select(func.count(NotificationBatch.id))
                        ),
                        0,
                    )
        finally:
            api.Session = original_session
            api.ADMIN_IDS = original_admin_ids


if __name__ == "__main__":
    unittest.main()
