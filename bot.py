import os
import asyncio
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import escape
from urllib.parse import urlsplit

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from sqlalchemy import select

from api import start_api
from auth import ADMIN_IDS
from db import Session, init_db
from models import User
from services import (
    EVENT_AREAS,
    JoinResult,
    ReminderResult,
    add_score,
    cancel_registration,
    claim_due_notifications,
    create_event,
    finish_notification,
    get_or_create_user,
    join_event,
    list_events,
    my_events,
    requeue_inflight_notifications,
    seed_events,
    set_registration_reminder,
)


BOT_TOKEN = os.getenv("BOT_TOKEN")
PROXY_URL = os.getenv("PROXY_URL") or None
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()

if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN не задан. Проверь .env")

if WEBAPP_URL:
    parsed_webapp_url = urlsplit(WEBAPP_URL)
    if parsed_webapp_url.scheme != "https" or not parsed_webapp_url.hostname:
        raise SystemExit("WEBAPP_URL должен быть абсолютным HTTPS URL")


# Публичный адрес API для ссылок на аватары. Если не задан, берётся из запроса.
API_BASE_URL = os.getenv("API_BASE_URL") or WEBAPP_URL or None
API_PORT = int(os.getenv("API_PORT", "8080"))

logging.basicConfig(level=logging.INFO)

session = AiohttpSession(proxy=PROXY_URL) if PROXY_URL else AiohttpSession()

bot = Bot(
    token=BOT_TOKEN,
    session=session,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
dp = Dispatcher()


main_keyboard = [
    [KeyboardButton(text="📅 Мероприятия"),
     KeyboardButton(text="📋 Мои записи")],
    [KeyboardButton(text="⚙️ Настройки")],
]
main_kb = ReplyKeyboardMarkup(keyboard=main_keyboard, resize_keyboard=True)
webapp_kb: ReplyKeyboardMarkup | None = None
if WEBAPP_URL:
    webapp_kb = ReplyKeyboardMarkup(
        keyboard=[
            *main_keyboard,
            [
                KeyboardButton(
                    text="🌐 Открыть приложение",
                    web_app=WebAppInfo(url=WEBAPP_URL),
                )
            ],
        ],
        resize_keyboard=True,
    )


# ---------- Регистрация по Telegram ID ----------

@dp.message(CommandStart())
async def cmd_start(message: Message):
    tg = message.from_user
    async with Session() as db:
        user, created = await get_or_create_user(db, tg.id, tg.username, tg.first_name)

    name = escape(user.first_name)
    if created:
        text = f"Привет, {name}! Вы зарегистрированы как волонтёр 🎉"
    else:
        text = f"С возвращением, {name}! 👋"
    reply_markup = (
        webapp_kb
        if message.chat.type == "private" and webapp_kb is not None
        else main_kb
    )
    await message.answer(text, reply_markup=reply_markup)


# ---------- Список мероприятий ----------

@dp.message(Command("events"))
@dp.message(F.text == "📅 Мероприятия")
async def show_events(message: Message):
    async with Session() as db:
        events = await list_events(db)

    if not events:
        await message.answer("Пока нет предстоящих мероприятий.")
        return

    for event, taken in events:
        limit = (
            f"{taken}/{event.capacity}"
            if event.capacity is not None
            else f"{taken}"
        )
        text = (
            f"📌 <b>{escape(event.title)}</b>\n"
            f"🗓 {event.starts_at:%d.%m.%Y %H:%M}\n"
            f"📍 {escape(event.location or 'Не указано')}\n"
            f"👥 Записано: {limit}\n\n"
            f"{escape(event.description or '')}"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Записаться",
                                 callback_data=f"join:{event.id}")
        ]])
        await message.answer(text, reply_markup=kb)


# ---------- Запись на мероприятие ----------

@dp.callback_query(F.data.startswith("join:"))
async def cb_join(call: CallbackQuery):
    event_id = int(call.data.split(":")[1])
    tg = call.from_user

    async with Session() as db:
        user, _ = await get_or_create_user(db, tg.id, tg.username, tg.first_name)
        result = await join_event(db, user.id, event_id)

    answers = {
        JoinResult.OK: "Вы записаны на мероприятие ✅",
        JoinResult.ALREADY: "Вы уже записаны на это мероприятие",
        JoinResult.FULL: "Мест больше нет 😔",
        JoinResult.NOT_FOUND: "Мероприятие не найдено",
        JoinResult.CLOSED: "Запись на мероприятие закрыта",
    }
    await call.answer(answers[result], show_alert=result != JoinResult.OK)
    if result == JoinResult.OK:
        await call.message.answer(
            "Чтобы настроить напоминание, отправьте:\n"
            f"<code>/reminder {event_id} ДНИ ЧАСЫ МИНУТЫ</code>\n"
            "Например: <code>/reminder 1 1 0 0</code>"
        )


@dp.message(Command("reminder"))
async def cmd_reminder(message: Message, command: CommandObject):
    parts = (command.args or "").split()
    if len(parts) not in (2, 4):
        await message.answer(
            "Формат: <code>/reminder ID_МЕРОПРИЯТИЯ ДНИ ЧАСЫ МИНУТЫ</code>\n"
            "Отключить: <code>/reminder ID_МЕРОПРИЯТИЯ off</code>"
        )
        return

    try:
        event_id = int(parts[0])
        if len(parts) == 2 and parts[1].lower() == "off":
            minutes_before = None
        elif len(parts) == 4:
            days, hours, minutes = (int(value) for value in parts[1:])
            if min(days, hours, minutes) < 0:
                raise ValueError
            minutes_before = days * 1440 + hours * 60 + minutes
            if minutes_before <= 0 or minutes_before > 365 * 1440:
                raise ValueError
        else:
            raise ValueError
    except ValueError:
        await message.answer("Укажите ID и неотрицательные дни/часы/минуты.")
        return

    tg = message.from_user
    async with Session() as db:
        user, _ = await get_or_create_user(db, tg.id, tg.username, tg.first_name)
        result = await set_registration_reminder(
            db, user.id, event_id, minutes_before
        )

    if result == ReminderResult.REGISTRATION_NOT_FOUND:
        await message.answer("Сначала запишитесь на это мероприятие.")
    elif result == ReminderResult.INVALID_TIME:
        await message.answer("Время напоминания должно быть до начала мероприятия.")
    elif minutes_before is None:
        await message.answer("Напоминание отключено.")
    else:
        await message.answer("Напоминание настроено.")


# ---------- Мои записи и отмена ----------

@dp.message(Command("my"))
@dp.message(F.text == "📋 Мои записи")
async def show_my_events(message: Message):
    tg = message.from_user
    async with Session() as db:
        user, _ = await get_or_create_user(db, tg.id, tg.username, tg.first_name)
        events = await my_events(db, user.id)

    if not events:
        await message.answer("У вас пока нет записей. Загляните в «📅 Мероприятия».")
        return

    for event in events:
        text = f"📌 <b>{escape(event.title)}</b>\n🗓 {event.starts_at:%d.%m.%Y %H:%M}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="❌ Отменить запись",
                                 callback_data=f"cancel:{event.id}")
        ]])
        await message.answer(text, reply_markup=kb)


@dp.callback_query(F.data.startswith("cancel:"))
async def cb_cancel(call: CallbackQuery):
    event_id = int(call.data.split(":")[1])
    tg = call.from_user

    async with Session() as db:
        user, _ = await get_or_create_user(db, tg.id, tg.username, tg.first_name)
        ok = await cancel_registration(db, user.id, event_id)

    if ok:
        await call.message.edit_text("Запись отменена ❌")
        await call.answer("Запись отменена")
    else:
        await call.answer("Вы не были записаны", show_alert=True)


# ---------- Админ-команды ----------

@dp.message(Command("addevent"))
async def cmd_addevent(message: Message, command: CommandObject):
    if message.from_user.id not in ADMIN_IDS:
        return
    usage = (
        "Формат:\n"
        "<code>/addevent 2026-12-01T12:00 | Название | Описание"
        " | ID_ОРГАНИЗАТОРА | ЧАСЫ | НАПРАВЛЕНИЯ</code>\n"
        "Организатор, часы и направления необязательны; часы задаются шагом 0,25."
    )
    try:
        parts = [part.strip() for part in (command.args or "").split("|")]
        if len(parts) not in (3, 4, 5, 6):
            raise ValueError
        date_s, title, desc = parts[:3]
        starts_at = datetime.fromisoformat(date_s)
        if starts_at.tzinfo is not None:
            starts_at = starts_at.astimezone(timezone.utc).replace(tzinfo=None)
        organizer_telegram_id = (
            int(parts[3]) if len(parts) >= 4 and parts[3] else None
        )
        volunteer_minutes = 0
        if len(parts) >= 5 and parts[4]:
            volunteer_hours = Decimal(parts[4].replace(",", "."))
            minute_count = volunteer_hours * 60
            if (
                volunteer_hours < 0
                or minute_count != minute_count.to_integral_value()
                or int(minute_count) % 15
            ):
                raise ValueError
            volunteer_minutes = int(minute_count)
        areas = []
        if len(parts) == 6 and parts[5]:
            areas = [area.strip() for area in parts[5].split(",")]
            if any(area not in EVENT_AREAS for area in areas):
                raise ValueError
            areas = list(dict.fromkeys(areas))
    except (ValueError, InvalidOperation):
        await message.answer(usage)
        return

    async with Session() as db:
        organizer = None
        if organizer_telegram_id is not None:
            organizer = await db.scalar(
                select(User).where(User.telegram_id == organizer_telegram_id)
            )
            if not organizer:
                await message.answer("Организатор должен сначала запустить бота.")
                return
        event = await create_event(
            db,
            starts_at,
            title,
            desc,
            organizer_user_id=organizer.id if organizer else None,
            volunteer_minutes=volunteer_minutes,
            areas=areas,
        )
    await message.answer(f"Мероприятие создано, ID: {event.id} ✅")


@dp.message(Command("score"))
async def cmd_score(message: Message, command: CommandObject):
    """/score <telegram_id> <очки>, очки можно отрицательные."""
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (command.args or "").split()
    try:
        if len(parts) != 2:
            raise ValueError
        tg_id = int(parts[0])
        delta = Decimal(parts[1])
    except (ValueError, InvalidOperation):
        await message.answer("Формат: <code>/score 123456789 10</code>")
        return

    async with Session() as db:
        new_score = await add_score(db, tg_id, delta)
    if new_score is None:
        await message.answer("Пользователь не найден")
    else:
        await message.answer(f"Новый счёт: {new_score:.2f}")


# ---------- Настройки ----------

@dp.message(F.text == "⚙️ Настройки")
async def open_settings(message: Message):
    await message.answer("Тут будут настройкии")


async def main():
    await init_db()
    await seed_events()  # тестовые данные; удалите строку, когда добавите свои
    async with Session() as db:
        await requeue_inflight_notifications(db)
    runner = await start_api(bot, API_BASE_URL, port=API_PORT)
    notification_task = asyncio.create_task(notification_worker())
    print(f"API слушает порт {API_PORT}")
    print("Бот запущен...")
    try:
        await dp.start_polling(bot)
    finally:
        notification_task.cancel()
        try:
            await notification_task
        except asyncio.CancelledError:
            pass
        await runner.cleanup()


async def notification_worker():
    while True:
        async with Session() as db:
            due_notifications = await claim_due_notifications(db)
        for notification_id, telegram_id, message in due_notifications:
            try:
                await bot.send_message(
                    telegram_id, message, parse_mode=None
                )
            except TelegramAPIError as error:
                logging.warning(
                    "Could not send notification %s to Telegram user %s: %s",
                    notification_id,
                    telegram_id,
                    error,
                )
                async with Session() as db:
                    await finish_notification(db, notification_id, str(error))
            else:
                async with Session() as db:
                    await finish_notification(db, notification_id)
            await asyncio.sleep(0.05)
        await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен.")
