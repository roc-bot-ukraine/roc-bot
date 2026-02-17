import asyncio
import csv
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Dict, Any

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, FSInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

from dotenv import load_dotenv

load_dotenv()

ROC_STORIES_URL = "https://drive.google.com/drive/u/0/folders/12eNJVawXeyyPdJyTJpNQ4VeI9oI9Xy0K"


@dataclass
class Config:
    bot_token: str
    admin_ids: List[int]
    event_capacity: int
    event_city: str
    event_date: str
    event_time: str
    event_title: str
    event_address_text: str
    event_map_url: str
    remind_24h_at: str
    remind_3h_at: str
    after_event_at: str

    sheets_webapp_url: str
    sheets_api_key: str


def get_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN is missing in .env")

    admins_raw = os.getenv("ADMIN_IDS", "").strip()
    admin_ids = [int(x.strip()) for x in admins_raw.split(",") if x.strip().isdigit()]
    if not admin_ids:
        raise RuntimeError("ADMIN_IDS is missing or invalid in .env")

    webapp = os.getenv("SHEETS_WEBAPP_URL", "").strip()
    api_key = os.getenv("SHEETS_API_KEY", "").strip()

    print("ENV CHECK:", webapp[:60], api_key)

    if not webapp or not api_key:
        raise RuntimeError("SHEETS_WEBAPP_URL or SHEETS_API_KEY is missing in .env")

    return Config(
        bot_token=token,
        admin_ids=admin_ids,
        event_capacity=int(os.getenv("EVENT_CAPACITY", "100")),
        event_city=os.getenv("EVENT_CITY", "Київ"),
        event_date=os.getenv("EVENT_DATE", "05.03.2026"),
        event_time=os.getenv("EVENT_TIME", "19:00–21:00"),
        event_title=os.getenv("EVENT_TITLE", "Тільки між нами, жінками. Бекстейдж життя"),
        event_address_text=os.getenv(
            "EVENT_ADDRESS_TEXT",
            "Діалог Хаб, вул. Володимирська 43, Київ"
        ),
        event_map_url=os.getenv(
            "EVENT_MAP_URL",
            "https://maps.google.com/?q=Діалог+Хаб+Київ"
        ),
        remind_24h_at=os.getenv("REMIND_24H_AT", "2026-03-04T19:00:00"),
        remind_3h_at=os.getenv("REMIND_3H_AT", "2026-03-05T16:00:00"),
        after_event_at=os.getenv("AFTER_EVENT_AT", "2026-03-05T23:00:00"),
        sheets_webapp_url=webapp,
        sheets_api_key=api_key,
    )

CFG = get_config()


# ----------------------------
# Google Sheets via Apps Script WebApp (HTTP)
# ----------------------------
async def sheets_call(action: str, data: Dict[str, Any]) -> Dict[str, Any]:
    payload = {"api_key": CFG.sheets_api_key, "action": action, "data": data}

    print(">>> SHEETS CALL", action)
    print(">>> URL:", CFG.sheets_webapp_url)

    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        r = await client.post(CFG.sheets_webapp_url, json=payload)

        print(">>> STATUS:", r.status_code)
        print(">>> TEXT:", (r.text or "")[:400])

        r.raise_for_status()

        try:
            j = r.json()
        except Exception:
            raise RuntimeError("Sheets response is not JSON")

        if not j.get("ok", False):
            raise RuntimeError(f"Sheets returned ok=false: {j}")

        return j

    payload = {"api_key": CFG.sheets_api_key, "action": action, "data": data}
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        try:
            r = await client.post(CFG.sheets_webapp_url, json=payload)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            print("Sheets error:", e)
            return {"ok": False, "error": str(e)}



async def upsert_user(tg_user_id: int, username: Optional[str], first_name: Optional[str]):
    await sheets_call(
        "upsert_user",
        {"tg_user_id": tg_user_id, "username": username or "", "first_name": first_name or ""},
    )


async def set_subscribed(tg_user_id: int, subscribed: bool):
    await sheets_call("set_subscribed", {"tg_user_id": tg_user_id, "subscribed": subscribed})


async def is_registered(tg_user_id: int) -> bool:
    res = await sheets_call("is_registered", {"tg_user_id": tg_user_id})
    return bool(res.get("registered"))


async def registrations_count() -> int:
    res = await sheets_call("count_registered", {})
    return int(res.get("count", 0))


async def register_user(tg_user_id: int, display_name: str, phone: str, email: str, segment: str):
    await sheets_call(
        "register",
        {
            "tg_user_id": tg_user_id,
            "display_name": display_name,
            "phone": phone,
            "email": email,
            "segment": segment,
        },
    )


async def cancel_registration(tg_user_id: int):
    await sheets_call("cancel", {"tg_user_id": tg_user_id})


async def get_targets(only_registered: bool) -> List[int]:
    res = await sheets_call("get_targets", {"only_registered": only_registered})
    ids = res.get("ids", []) or []
    return [int(x) for x in ids if str(x).isdigit()]


# ----------------------------
# Copy (UA, "Ви")
# ----------------------------
def txt_start() -> str:
    return (
        "Вітаю 🤍\n\n"
        "Це ROC Talks — простір щирих розмов.\n"
        "Розмов про життя, про зміни та про особисті переживання в процесі.\n"
        "Про справжні, складні почуття звичайних людей, які зазвичай залишаються поза сценою.\n\n"
        "Оберіть, що Вам зараз потрібно:"
    )


def txt_details() -> str:
    return (
        f"*ROC Talks — {CFG.event_date}, {CFG.event_city}*\n\n"
        f"“{CFG.event_title}”\n\n"
        f"🗓 {CFG.event_date}\n"
        f"🕖 {CFG.event_time}\n"
        f"📍 {CFG.event_address_text}\n\n"
        "Це зустріч про те, що за кадром:\n"
        "втому, напругу, тіло, стосунки, повернення ветеранів, життя без фільтрів.\n\n"
        "Це не лекція і не поради “як правильно”.\n"
        "Це простір, де можна просто бути."
    )


def txt_need_name() -> str:
    return (
        "Перед реєстрацією — маленьке питання 🤍\n\n"
        "Як до Вас звертатися? (ім’я)"
    )


def txt_need_phone() -> str:
    return (
        "Дякую 🤍\n"
        f"Зареєструю Вас на ROC Talks {CFG.event_date}.\n\n"
        "Подія безкоштовна, але кількість місць обмежена.\n\n"
        "Щоб ми могли надіслати важливу інформацію у день зустрічі — "
        "залиште, будь ласка, номер телефону (за потреби можна пропустити)."
    )


def txt_ask_phone() -> str:
    return "Напишіть номер телефону одним повідомленням (наприклад: +380…)."


def txt_need_email() -> str:
    return (
        "Дякую.\n"
        "Якщо бажаєте, можете також залишити email — ми надішлемо матеріали після події."
    )


def txt_ask_email() -> str:
    return "Напишіть email одним повідомленням (наприклад: name@email.com)."


def txt_segment() -> str:
    return "Щоб краще розуміти, хто приходить на ROC Talks — оберіть, будь ласка, що Вам ближче:"


def txt_confirm() -> str:
    return (
        "Готово ✅\n"
        "Ви зареєстровані на ROC Talks.\n\n"
        f"*“{CFG.event_title}”*\n"
        f"🗓 {CFG.event_date}\n"
        f"🕖 {CFG.event_time}\n"
        f"📍 {CFG.event_address_text}\n\n"
        "Далі Ви можете додати подію в календар або перевірити, як дістатися.\n\n"
        "Раді, що Ви з нами 🤍"
    )


def txt_full() -> str:
    return (
        "Ох 🤍\n"
        "На жаль, місця на цю зустріч вже закінчилися.\n\n"
        "Але Ви можете залишитися з нами — я надішлю анонс наступної події першою."
    )


def txt_cancelled() -> str:
    return (
        "Добре, я скасувала Вашу реєстрацію ✅\n"
        "Якщо захочете повернутися — просто натисніть “Зареєструватися”."
    )


def txt_subscribed() -> str:
    return (
        "Чудово 🤍\n"
        "Тоді я надсилатиму Вам анонси наступних ROC Talks.\n\n"
        "Без спаму. Тільки важливе."
    )


def txt_unsubscribed() -> str:
    return "Готово. Я більше не надсилатиму анонси.\n\nДякую, що були з нами 🤍"


def txt_remind_24h() -> str:
    return (
        "Вітаю 🤍\n"
        "Нагадую: вже завтра ROC Talks.\n\n"
        f"🗓 {CFG.event_date}\n"
        "🕖 19:00\n"
        f"📍 {CFG.event_address_text}\n"
        f"Карта: {CFG.event_map_url}"
    )


def txt_remind_3h() -> str:
    return (
        "Сьогодні ввечері 🤍\n"
        "ROC Talks починається о 19:00.\n\n"
        f"📍 {CFG.event_address_text}\n"
        f"Карта: {CFG.event_map_url}\n\n"
        "Якщо щось зміниться — просто напишіть сюди.\n\n"
        "До зустрічі."
    )


def txt_after_event() -> str:
    return (
        "Дякую, що були сьогодні 🤍\n"
        "Ось журнал *ROC Stories*, який можна забрати з собою:"
    )


def txt_materials() -> str:
    return "Ось Ваш журнал *ROC Stories* 🤍"


# ----------------------------
# Keyboards
# ----------------------------
def kb_main():
    kb = InlineKeyboardBuilder()
    kb.button(text="🎟 Зареєструватися на 5 березня", callback_data="reg_start")
    kb.button(text="ℹ️ Деталі події", callback_data="details")
    kb.button(text="📖 Отримати журнал ROC Stories", callback_data="materials")
    kb.button(text="🔔 Отримувати анонси ROC Talks", callback_data="sub_on")
    kb.adjust(1)
    return kb.as_markup()


def kb_details():
    kb = InlineKeyboardBuilder()
    kb.button(text="🎟 Зареєструватися", callback_data="reg_start")
    kb.button(text="↩️ Назад у меню", callback_data="menu")
    kb.adjust(1)
    return kb.as_markup()


def kb_phone():
    kb = InlineKeyboardBuilder()
    kb.button(text="📱 Ввести телефон", callback_data="phone_enter")
    kb.button(text="Пропустити", callback_data="phone_skip")
    kb.adjust(1)
    return kb.as_markup()


def kb_email():
    kb = InlineKeyboardBuilder()
    kb.button(text="✉️ Ввести email", callback_data="email_enter")
    kb.button(text="Пропустити", callback_data="email_skip")
    kb.adjust(1)
    return kb.as_markup()


def kb_segment():
    kb = InlineKeyboardBuilder()
    options = [
        ("Я підприємиця", "seg:entrepreneur"),
        ("Я менеджерка / керівниця", "seg:manager"),
        ("Я HR / people partner", "seg:hr"),
        ("Я психологиня / коуч", "seg:psy"),
        ("Я волонтерка", "seg:volunteer"),
        ("Інше", "seg:other"),
    ]
    for t, cb in options:
        kb.button(text=t, callback_data=cb)
    kb.adjust(1)
    return kb.as_markup()


def kb_confirm():
    kb = InlineKeyboardBuilder()
    kb.button(text="📅 Додати в календар", callback_data="add_calendar")
    kb.button(text="📍 Як дістатися", callback_data="how_to_get")
    kb.button(text="❌ Скасувати реєстрацію", callback_data="cancel_reg")
    kb.button(text="↩️ Меню", callback_data="menu")
    kb.adjust(1)
    return kb.as_markup()


def kb_full():
    kb = InlineKeyboardBuilder()
    kb.button(text="🔔 Отримувати анонси ROC Talks", callback_data="sub_on")
    kb.button(text="↩️ Меню", callback_data="menu")
    kb.adjust(1)
    return kb.as_markup()


def kb_after_event():
    kb = InlineKeyboardBuilder()
    kb.button(text="📖 Отримати журнал ROC Stories", callback_data="materials")
    kb.button(text="↩️ Меню", callback_data="menu")
    kb.adjust(1)
    return kb.as_markup()


def kb_unsub():
    kb = InlineKeyboardBuilder()
    kb.button(text="🔕 Відписатися від анонсів", callback_data="sub_off")
    kb.button(text="↩️ Меню", callback_data="menu")
    kb.adjust(1)
    return kb.as_markup()


# ----------------------------
# FSM
# ----------------------------
class RegFlow(StatesGroup):
    waiting_name = State()
    waiting_phone = State()
    waiting_email = State()


def is_admin(user_id: int) -> bool:
    return user_id in CFG.admin_ids


def parse_iso(dt_str: str) -> datetime:
    return datetime.fromisoformat(dt_str)


def make_ics_file(path: str) -> str:
    # DTSTART/DTEND без timezone — більшості календарів ок
    day, month, year = CFG.event_date.split(".")
    date_yyyymmdd = f"{year}{month}{day}"

    time_range = CFG.event_time.replace("—", "-").replace("–", "-")
    start_t, end_t = [x.strip() for x in time_range.split("-", 1)]
    start_hm = start_t.replace(":", "") + "00"
    end_hm = end_t.replace(":", "") + "00"

    dtstamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    uid = f"roc-talks-{date_yyyymmdd}-{start_hm}@roc"

    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//ROC Talks//UA//EN\n"
        "CALSCALE:GREGORIAN\n"
        "BEGIN:VEVENT\n"
        f"UID:{uid}\n"
        f"DTSTAMP:{dtstamp}\n"
        f"DTSTART:{date_yyyymmdd}T{start_hm}\n"
        f"DTEND:{date_yyyymmdd}T{end_hm}\n"
        f"SUMMARY:{CFG.event_title}\n"
        f"LOCATION:{CFG.event_address_text}\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )

    with open(path, "w", encoding="utf-8") as f:
        f.write(ics)
    return path


bot = Bot(token=CFG.bot_token, default=DefaultBotProperties(parse_mode="Markdown"))
dp = Dispatcher()


@dp.message(Command("start"))
async def cmd_start(message: Message):
    await upsert_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    await message.answer(txt_start(), reply_markup=kb_main())


@dp.callback_query(F.data == "menu")
async def cb_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text(txt_start(), reply_markup=kb_main())
    await call.answer()


@dp.callback_query(F.data == "details")
async def cb_details(call: CallbackQuery):
    await call.message.edit_text(txt_details(), reply_markup=kb_details())
    await call.answer()


@dp.callback_query(F.data == "sub_on")
async def cb_sub_on(call: CallbackQuery):
    await set_subscribed(call.from_user.id, True)
    await call.message.edit_text(txt_subscribed(), reply_markup=kb_unsub())
    await call.answer()


@dp.callback_query(F.data == "sub_off")
async def cb_sub_off(call: CallbackQuery):
    await set_subscribed(call.from_user.id, False)
    await call.message.edit_text(txt_unsubscribed(), reply_markup=kb_main())
    await call.answer()


@dp.callback_query(F.data == "materials")
async def cb_materials(call: CallbackQuery):
    await call.answer()
    await call.message.answer(txt_materials())
    await call.message.answer(ROC_STORIES_URL)


@dp.callback_query(F.data == "reg_start")
async def cb_reg_start(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await upsert_user(call.from_user.id, call.from_user.username, call.from_user.first_name)

    if await is_registered(call.from_user.id):
        await call.message.answer("Ви вже зареєстровані ✅", reply_markup=kb_confirm())
        return

    cnt = await registrations_count()
    if cnt >= CFG.event_capacity:
        await call.message.answer(txt_full(), reply_markup=kb_full())
        return

    await state.clear()
    await state.set_state(RegFlow.waiting_name)
    await call.message.answer(txt_need_name())


@dp.message(RegFlow.waiting_name)
async def msg_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()
    if len(name) < 2:
        await message.answer("Будь ласка, напишіть ім’я (2+ символи).")
        return
    await state.update_data(display_name=name)
    await state.set_state(None)
    await message.answer(txt_need_phone(), reply_markup=kb_phone())


@dp.callback_query(F.data == "phone_enter")
async def cb_phone_enter(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(RegFlow.waiting_phone)
    await call.message.answer(txt_ask_phone())


@dp.callback_query(F.data == "phone_skip")
async def cb_phone_skip(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(phone="")
    await call.message.answer(txt_need_email(), reply_markup=kb_email())


@dp.message(RegFlow.waiting_phone)
async def msg_phone(message: Message, state: FSMContext):
    phone = (message.text or "").strip()
    if len(phone) < 6:
        await message.answer("Схоже, номер закороткий. Спробуйте ще раз або натисніть “Пропустити” в меню.")
        return
    await state.update_data(phone=phone)
    await state.set_state(None)
    await message.answer(txt_need_email(), reply_markup=kb_email())


@dp.callback_query(F.data == "email_enter")
async def cb_email_enter(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.set_state(RegFlow.waiting_email)
    await call.message.answer(txt_ask_email())


@dp.callback_query(F.data == "email_skip")
async def cb_email_skip(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(email="")
    await call.message.answer(txt_segment(), reply_markup=kb_segment())


@dp.message(RegFlow.waiting_email)
async def msg_email(message: Message, state: FSMContext):
    email = (message.text or "").strip()
    if "@" not in email or "." not in email:
        await message.answer("Схоже, це не схоже на email. Спробуйте ще раз або натисніть “Пропустити”.")
        return
    await state.update_data(email=email)
    await state.set_state(None)
    await message.answer(txt_segment(), reply_markup=kb_segment())


@dp.callback_query(F.data.startswith("seg:"))
async def cb_segment_pick(call: CallbackQuery, state: FSMContext):
    await call.answer()

    # анти-дублікат (подвійний клік): прибираємо клавіатуру
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    if await is_registered(call.from_user.id):
        await call.message.answer("Ви вже зареєстровані ✅", reply_markup=kb_confirm())
        await state.clear()
        return

    data = await state.get_data()
    display_name = (data.get("display_name") or "").strip() or (call.from_user.first_name or "")
    phone = data.get("phone", "")
    email = data.get("email", "")
    segment = call.data.split(":", 1)[1]

    cnt = await registrations_count()
    if cnt >= CFG.event_capacity:
        await call.message.answer(txt_full(), reply_markup=kb_full())
        await state.clear()
        return

    await register_user(call.from_user.id, display_name, phone, email, segment)
    await state.clear()
    await call.message.answer(txt_confirm(), reply_markup=kb_confirm())


@dp.callback_query(F.data == "cancel_reg")
async def cb_cancel_reg(call: CallbackQuery):
    await call.answer()
    await cancel_registration(call.from_user.id)
    await call.message.answer(txt_cancelled(), reply_markup=kb_main())


@dp.callback_query(F.data == "how_to_get")
async def cb_how_to_get(call: CallbackQuery):
    await call.answer()
    await call.message.answer(f"{CFG.event_address_text}\n{CFG.event_map_url}")


@dp.callback_query(F.data == "add_calendar")
async def cb_add_calendar(call: CallbackQuery):
    await call.answer()
    path = make_ics_file("roc_talks.ics")
    await call.message.answer_document(FSInputFile(path), caption="Файл для додавання події в календар 📅")


@dp.message(Command("stats"))
async def admin_stats(message: Message):
    if not is_admin(message.from_user.id):
        return
    cnt = await registrations_count()
    await message.answer(f"Зареєстровано: *{cnt}* / *{CFG.event_capacity}*")


@dp.message(Command("broadcast"))
async def admin_broadcast(message: Message):
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Формат:\n/broadcast all <текст>\n/broadcast reg <текст>")
        return

    mode = parts[1].lower()
    text = parts[2].strip()

    if mode not in ("all", "reg"):
        await message.answer("mode має бути all або reg")
        return

    ids = await get_targets(only_registered=(mode == "reg"))
    sent = 0
    for uid in ids:
        try:
            await bot.send_message(uid, text)
            sent += 1
        except Exception:
            pass

    await message.answer(f"Готово. Надіслано: {sent}/{len(ids)}")


async def send_to_registered(text: str):
    ids = await get_targets(only_registered=True)
    for uid in ids:
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass


async def send_after_event():
    ids = await get_targets(only_registered=True)
    for uid in ids:
        try:
            await bot.send_message(uid, txt_after_event(), reply_markup=kb_after_event())
            await bot.send_message(uid, ROC_STORIES_URL)
        except Exception:
            pass


def setup_scheduler():
    sched = AsyncIOScheduler()
    sched.add_job(lambda: asyncio.create_task(send_to_registered(txt_remind_24h())),
                  trigger=DateTrigger(run_date=parse_iso(CFG.remind_24h_at)))
    sched.add_job(lambda: asyncio.create_task(send_to_registered(txt_remind_3h())),
                  trigger=DateTrigger(run_date=parse_iso(CFG.remind_3h_at)))
    sched.add_job(lambda: asyncio.create_task(send_after_event()),
                  trigger=DateTrigger(run_date=parse_iso(CFG.after_event_at)))
    sched.start()
    return sched


async def main():
    setup_scheduler()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
