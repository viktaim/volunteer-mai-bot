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
    BotCommand,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonDefault,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardRemove,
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

PUBLIC_COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="app", description="Открыть кабинет"),
    BotCommand(command="events", description="Предстоящие мероприятия"),
    BotCommand(command="my", description="Мои записи"),
    BotCommand(command="reminder", description="Настроить напоминание"),
    BotCommand(command="help", description="Помощь"),
]

ADMIN_COMMANDS = [
    BotCommand(command="addevent", description="Создать мероприятие"),
    BotCommand(command="score", description="Изменить рейтинг волонтёра"),
]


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


webapp_kb: InlineKeyboardMarkup | None = None
if WEBAPP_URL:
    webapp_kb = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="🌐 Открыть приложение",
                web_app=WebAppInfo(url=WEBAPP_URL),
            )
        ]]
    )

EVENTS_PER_PAGE = 4
MY_EVENTS_PER_PAGE = 5


def home_keyboard(include_webapp: bool = True) -> InlineKeyboardMarkup:
    rows = []
    if WEBAPP_URL and include_webapp:
        rows.append([
            InlineKeyboardButton(
                text="🌐 Открыть приложение",
                web_app=WebAppInfo(url=WEBAPP_URL),
            )
        ])
    rows.extend([
        [
            InlineKeyboardButton(text="📅 Мероприятия", callback_data="nav:events"),
            InlineKeyboardButton(text="📋 Мои записи", callback_data="nav:my"),
        ],
        [InlineKeyboardButton(text="❔ Помощь", callback_data="nav:help")],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


home_kb = home_keyboard()


def help_text() -> str:
    return (
        "❔ <b>Разделы бота</b>\n\n"
        "/app — открыть кабинет\n"
        "/events — предстоящие мероприятия\n"
        "/my — мои записи\n"
        "/reminder ID ДНИ ЧАСЫ МИНУТЫ — настроить напоминание\n"
        "/reminder ID off — отключить напоминание\n\n"
        "Профиль, рейтинг и настройки доступны в приложении."
    )


def page_navigation(page: int, page_count: int, prefix: str) -> list[InlineKeyboardButton]:
    buttons = []
    if page > 0:
        buttons.append(
            InlineKeyboardButton(text="← Назад", callback_data=f"{prefix}:{page - 1}")
        )
    if page + 1 < page_count:
        buttons.append(
            InlineKeyboardButton(text="Далее →", callback_data=f"{prefix}:{page + 1}")
        )
    return buttons


async def build_events_page(
    telegram_id: int,
    username: str | None,
    first_name: str,
    page: int,
) -> tuple[str, InlineKeyboardMarkup]:
    async with Session() as db:
        user, _ = await get_or_create_user(db, telegram_id, username, first_name)
        events = await list_events(db)
        registered_ids = {
            event.id for event in await my_events(db, user.id)
        }

    page_count = max(1, (len(events) + EVENTS_PER_PAGE - 1) // EVENTS_PER_PAGE)
    page = min(max(page, 0), page_count - 1)
    start = page * EVENTS_PER_PAGE
    page_events = events[start:start + EVENTS_PER_PAGE]
    if not page_events:
        text = "📅 <b>Предстоящие мероприятия</b>\n\nПока нет предстоящих мероприятий."
        return text, InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🏠 Меню", callback_data="nav:home")]
        ])

    lines = ["📅 <b>Предстоящие мероприятия</b>"]
    buttons = []
    for event, taken in page_events:
        capacity = f"{taken}/{event.capacity}" if event.capacity is not None else str(taken)
        lines.extend([
            "",
            f"📌 <b>{escape(event.title)}</b>",
            f"🗓 {event.starts_at:%d.%m.%Y %H:%M} · 👥 {capacity}",
            f"📍 {escape(event.location or 'Не указано')}",
        ])
        if event.id in registered_ids:
            lines.append("✅ Вы записаны")
        description = (event.description or "").strip()
        if description:
            excerpt = description[:160].rstrip()
            if len(description) > 160:
                excerpt += "…"
            lines.append(escape(excerpt))
        buttons.append([
            InlineKeyboardButton(
                text=f"Подробнее · {event.title[:24]}",
                callback_data=f"event:{event.id}:{page}",
            )
        ])

    navigation = page_navigation(page, page_count, "events")
    if navigation:
        buttons.append(navigation)
    buttons.append([
        InlineKeyboardButton(text="🏠 Меню", callback_data="nav:home"),
        InlineKeyboardButton(text="📋 Мои записи", callback_data="nav:my:0"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def build_my_events_page(
    telegram_id: int,
    username: str | None,
    first_name: str,
    page: int,
) -> tuple[str, InlineKeyboardMarkup]:
    async with Session() as db:
        user, _ = await get_or_create_user(db, telegram_id, username, first_name)
        events = await my_events(db, user.id)

    page_count = max(1, (len(events) + MY_EVENTS_PER_PAGE - 1) // MY_EVENTS_PER_PAGE)
    page = min(max(page, 0), page_count - 1)
    start = page * MY_EVENTS_PER_PAGE
    page_events = events[start:start + MY_EVENTS_PER_PAGE]
    buttons = []
    if not page_events:
        text = "📋 <b>Мои записи</b>\n\nУ вас нет будущих записей."
        buttons.append([
            InlineKeyboardButton(text="📅 Мероприятия", callback_data="nav:events")
        ])
    else:
        lines = ["📋 <b>Мои записи</b>"]
        for event in page_events:
            lines.extend([
                "",
                f"📌 <b>{escape(event.title)}</b>",
                f"🗓 {event.starts_at:%d.%m.%Y %H:%M}",
            ])
            buttons.append([
                InlineKeyboardButton(
                    text=f"❌ Отменить · {event.title[:22]}",
                    callback_data=f"cancel:{event.id}:{page}:my",
                )
            ])
        text = "\n".join(lines)

    navigation = page_navigation(page, page_count, "my")
    if navigation:
        buttons.append(navigation)
    buttons.append([
        InlineKeyboardButton(text="🏠 Меню", callback_data="nav:home"),
        InlineKeyboardButton(text="📅 Мероприятия", callback_data="nav:events"),
    ])
    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


async def build_event_details(
    telegram_id: int,
    username: str | None,
    first_name: str,
    event_id: int,
    page: int,
) -> tuple[str, InlineKeyboardMarkup]:
    async with Session() as db:
        user, _ = await get_or_create_user(db, telegram_id, username, first_name)
        events = await list_events(db)
        event_data = next(
            ((event, taken) for event, taken in events if event.id == event_id),
            None,
        )
        registered_ids = {
            event.id for event in await my_events(db, user.id)
        }

    if event_data is None:
        return (
            "Мероприятие не найдено или запись уже закрыта.",
            InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="← К мероприятиям",
                    callback_data=f"events:{page}",
                )
            ]]),
        )

    event, taken = event_data
    capacity = f"{taken}/{event.capacity}" if event.capacity is not None else str(taken)
    registered = event.id in registered_ids
    text = (
        f"📌 <b>{escape(event.title)}</b>\n"
        f"🗓 {event.starts_at:%d.%m.%Y %H:%M}\n"
        f"📍 {escape(event.location or 'Не указано')}\n"
        f"👥 Записано: {capacity}\n\n"
        f"{escape(event.description or '')}"
    )
    if registered:
        text += (
            "\n\n✅ Вы записаны."
            f"\n🔔 Напоминание: <code>/reminder {event.id} ДНИ ЧАСЫ МИНУТЫ</code>"
        )
        action = InlineKeyboardButton(
            text="❌ Отменить запись",
            callback_data=f"cancel:{event.id}:{page}:detail",
        )
    else:
        action = InlineKeyboardButton(
            text="✅ Записаться",
            callback_data=f"join:{event.id}:{page}",
        )
    return text, InlineKeyboardMarkup(inline_keyboard=[
        [action],
        [InlineKeyboardButton(
            text="← К мероприятиям",
            callback_data=f"events:{page}",
        )],
        [InlineKeyboardButton(text="🏠 Меню", callback_data="nav:home")],
    ])

# ---------- Регистрация по Telegram ID ----------

@dp.message(CommandStart())
async def cmd_start(message: Message):
    tg = message.from_user
    async with Session() as db:
        user, created = await get_or_create_user(db, tg.id, tg.username, tg.first_name)
    if tg.id in ADMIN_IDS and message.chat.type == "private":
        await bot.set_my_commands(
            PUBLIC_COMMANDS + ADMIN_COMMANDS,
            scope=BotCommandScopeChat(chat_id=tg.id),
        )

    name = escape(user.first_name)
    if created:
        text = f"Привет, {name}! Вы зарегистрированы как волонтёр 🎉"
    else:
        text = f"С возвращением, {name}! 👋"
    if message.chat.type == "private":
        await message.answer(
            f"{text}\n\nОткройте нужный раздел в меню ниже.",
            reply_markup=ReplyKeyboardRemove(),
        )
        await message.answer(
            "Главное меню:",
            reply_markup=home_kb,
        )
    else:
        await message.answer(text)


# ---------- Список мероприятий ----------

@dp.message(Command("events"))
@dp.message(F.text == "📅 Мероприятия")
async def show_events(message: Message):
    text, keyboard = await build_events_page(
        message.from_user.id,
        message.from_user.username,
        message.from_user.first_name,
        0,
    )
    await message.answer(text, reply_markup=keyboard)


@dp.callback_query(F.data == "nav:events")
async def cb_show_events(call: CallbackQuery):
    if not isinstance(call.message, Message):
        await call.answer("Это меню устарело. Напишите /start.", show_alert=True)
        return
    text, keyboard = await build_events_page(
        call.from_user.id,
        call.from_user.username,
        call.from_user.first_name,
        0,
    )
    await call.message.edit_text(text, reply_markup=keyboard)
    await call.answer()


@dp.callback_query(F.data.startswith("events:"))
async def cb_events_page(call: CallbackQuery):
    try:
        page = int(call.data.split(":")[1])
    except (IndexError, ValueError):
        await call.answer("Кнопка устарела.", show_alert=True)
        return
    if not isinstance(call.message, Message):
        await call.answer("Это меню устарело. Напишите /events.", show_alert=True)
        return
    text, keyboard = await build_events_page(
        call.from_user.id,
        call.from_user.username,
        call.from_user.first_name,
        page,
    )
    await call.message.edit_text(text, reply_markup=keyboard)
    await call.answer()


@dp.callback_query(F.data.startswith("event:"))
async def cb_event_details(call: CallbackQuery):
    try:
        _, event_id, page = call.data.split(":")
        event_id = int(event_id)
        page = int(page)
    except (AttributeError, ValueError):
        await call.answer("Кнопка устарела.", show_alert=True)
        return
    if not isinstance(call.message, Message):
        await call.answer("Это меню устарело. Напишите /events.", show_alert=True)
        return
    text, keyboard = await build_event_details(
        call.from_user.id,
        call.from_user.username,
        call.from_user.first_name,
        event_id,
        page,
    )
    await call.message.edit_text(text, reply_markup=keyboard)
    await call.answer()


@dp.callback_query(F.data == "nav:home")
async def cb_home(call: CallbackQuery):
    if not isinstance(call.message, Message):
        await call.answer("Это меню устарело. Напишите /start.", show_alert=True)
        return
    await call.message.edit_text(
        "Главное меню — выберите нужный раздел:",
        reply_markup=home_keyboard(call.message.chat.type == "private"),
    )
    await call.answer()


@dp.callback_query(F.data == "nav:help")
async def cb_help(call: CallbackQuery):
    if not isinstance(call.message, Message):
        await call.answer("Это меню устарело. Напишите /start.", show_alert=True)
        return
    await call.message.edit_text(
        help_text(),
        reply_markup=home_keyboard(call.message.chat.type == "private"),
    )
    await call.answer()


# ---------- Запись на мероприятие ----------

@dp.callback_query(F.data.startswith("join:"))
async def cb_join(call: CallbackQuery):
    try:
        parts = call.data.split(":")
        event_id = int(parts[1])
        page = int(parts[2]) if len(parts) > 2 else 0
    except (AttributeError, IndexError, ValueError):
        await call.answer("Кнопка устарела.", show_alert=True)
        return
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
    if result in (JoinResult.OK, JoinResult.ALREADY) and isinstance(call.message, Message):
        text, keyboard = await build_event_details(
            tg.id,
            tg.username,
            tg.first_name,
            event_id,
            page,
        )
        await call.message.edit_text(text, reply_markup=keyboard)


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
    text, keyboard = await build_my_events_page(
        tg.id,
        tg.username,
        tg.first_name,
        0,
    )
    await message.answer(text, reply_markup=keyboard)


@dp.callback_query(F.data == "nav:my")
@dp.callback_query(F.data == "nav:my:0")
async def cb_show_my_events(call: CallbackQuery):
    if not isinstance(call.message, Message):
        await call.answer("Это меню устарело. Напишите /start.", show_alert=True)
        return
    text, keyboard = await build_my_events_page(
        call.from_user.id,
        call.from_user.username,
        call.from_user.first_name,
        0,
    )
    await call.message.edit_text(text, reply_markup=keyboard)
    await call.answer()


@dp.callback_query(F.data.startswith("my:"))
async def cb_my_events_page(call: CallbackQuery):
    try:
        page = int(call.data.split(":")[1])
    except (IndexError, ValueError):
        await call.answer("Кнопка устарела.", show_alert=True)
        return
    if not isinstance(call.message, Message):
        await call.answer("Это меню устарело. Напишите /my.", show_alert=True)
        return
    text, keyboard = await build_my_events_page(
        call.from_user.id,
        call.from_user.username,
        call.from_user.first_name,
        page,
    )
    await call.message.edit_text(text, reply_markup=keyboard)
    await call.answer()


@dp.callback_query(F.data.startswith("cancel:"))
async def cb_cancel(call: CallbackQuery):
    try:
        parts = call.data.split(":")
        event_id = int(parts[1])
        page = int(parts[2]) if len(parts) > 2 else 0
        source = parts[3] if len(parts) > 3 else "my"
    except (AttributeError, IndexError, ValueError):
        await call.answer("Кнопка устарела.", show_alert=True)
        return
    tg = call.from_user

    async with Session() as db:
        user, _ = await get_or_create_user(db, tg.id, tg.username, tg.first_name)
        ok = await cancel_registration(db, user.id, event_id)

    if ok:
        await call.answer("Запись отменена")
        if isinstance(call.message, Message):
            if source == "detail":
                text, keyboard = await build_event_details(
                    tg.id,
                    tg.username,
                    tg.first_name,
                    event_id,
                    page,
                )
            else:
                text, keyboard = await build_my_events_page(
                    tg.id,
                    tg.username,
                    tg.first_name,
                    page,
                )
            await call.message.edit_text(text, reply_markup=keyboard)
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


# ---------- Кабинет и помощь ----------

@dp.message(Command("app"))
@dp.message(Command("settings"))
@dp.message(F.text == "⚙️ Настройки")
async def open_app(message: Message):
    if message.chat.type != "private":
        await message.answer("Откройте личный чат с ботом, чтобы запустить приложение.")
        return
    if webapp_kb is None:
        await message.answer("Приложение пока не настроено.")
        return
    await message.answer("Откройте кабинет:", reply_markup=webapp_kb)


@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        help_text(),
        reply_markup=home_keyboard(message.chat.type == "private"),
    )


async def configure_bot_interface() -> None:
    await bot.set_my_commands(
        PUBLIC_COMMANDS,
        scope=BotCommandScopeAllPrivateChats(),
    )
    menu_button = (
        MenuButtonWebApp(
            text="Кабинет",
            web_app=WebAppInfo(url=WEBAPP_URL),
        )
        if WEBAPP_URL
        else MenuButtonDefault()
    )
    await bot.set_chat_menu_button(menu_button=menu_button)


async def main():
    await init_db()
    await seed_events()  # тестовые данные; удалите строку, когда добавите свои
    async with Session() as db:
        await requeue_inflight_notifications(db)
    await configure_bot_interface()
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
