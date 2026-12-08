from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

DATABASE_URL = "sqlite+aiosqlite:///./data/volunteers.db"

engine = create_async_engine(DATABASE_URL, echo=False)
Session = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def init_db() -> None:
    import models  # noqa: F401  (регистрирует таблицы)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        migrations = {
            "events": {
                "organizer_user_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
                "volunteer_minutes": "INTEGER NOT NULL DEFAULT 0",
                "auto_announce": "BOOLEAN NOT NULL DEFAULT 1",
                "announcement_at": "DATETIME",
                "announcement_text": "TEXT",
                "areas": "JSON NOT NULL DEFAULT '[]'",
            },
            "registrations": {
                "reminder_before_minutes": "INTEGER",
                "reminder_is_custom": "BOOLEAN NOT NULL DEFAULT 0",
            },
            "notifications": {
                "dedupe_key": "VARCHAR(160)",
            },
        }
        for table, columns in migrations.items():
            result = await conn.exec_driver_sql(f"PRAGMA table_info({table})")
            existing = {row[1] for row in result.fetchall()}
            for name, definition in columns.items():
                if name not in existing:
                    await conn.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
                    )
                    if table == "registrations" and name == "reminder_is_custom":
                        await conn.exec_driver_sql(
                            "UPDATE registrations SET reminder_is_custom = 1 "
                            "WHERE reminder_before_minutes IS NOT NULL"
                        )
        await conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_notifications_dedupe_key "
            "ON notifications (dedupe_key)"
        )
