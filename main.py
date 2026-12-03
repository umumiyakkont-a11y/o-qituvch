import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import sqlite3
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    WebAppInfo,
)

# ==================== SOZLAMALAR ====================
TOKEN = os.getenv("BOT_TOKEN", "SIZNING_BOT_TOKENINGIZNI_SHU_YERGA_YOZING").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8371392099"))

DETECTED_WEBAPP_URL = (os.getenv("WEBAPP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")

DEFAULT_ABOUT_TEXT = (
    "📚 Kitobxonlik tanlovi botiga xush kelibsiz!\n\n"
    "Ushbu bot orqali tanlovda qatnashish uchun ro'yxatdan o'tishingiz mumkin.\n"
    "Ro'yxatdan o'tish uchun avval to'lovni amalga oshiring va chekni (rasm yoki PDF) shu yerga yuboring. "
    "Admin chekingizni tasdiqlaganidan so'ng ro'yxatdan o'tish oynasi (Mini App) ochiladi."
)

DEFAULT_CARD_INFO = (
    "Karta raqami: 8600 0000 0000 0000\n"
    "Karta egasi: Ism Familiya\n"
    "To'lov summasi: 20 000 so'm"
)

logging.basicConfig(level=logging.INFO)
bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)


# ==================== BAZA BILAN ISHLASH ====================
def init_db():
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            answers_json TEXT DEFAULT '{}',
            registered INTEGER DEFAULT 0,
            payment_status TEXT DEFAULT 'none'
        )
    """
    )

    cursor.execute("PRAGMA table_info(users)")
    existing_cols = [row[1] for row in cursor.fetchall()]

    if "answers_json" not in existing_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN answers_json TEXT DEFAULT '{}'")
    if "payment_status" not in existing_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN payment_status TEXT DEFAULT 'none'")

    cursor.execute("UPDATE users SET payment_status = 'approved' WHERE registered = 1")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS channels (
            channel_username TEXT PRIMARY KEY
        )
    """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """
    )

    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("about_text", DEFAULT_ABOUT_TEXT))
    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("card_info", DEFAULT_CARD_INFO))

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS form_fields (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT NOT NULL,
            field_type TEXT DEFAULT 'text',
            sort_order INTEGER DEFAULT 0
        )
    """
    )
    cursor.execute("SELECT COUNT(*) FROM form_fields")
    if cursor.fetchone()[0] == 0:
        default_fields = [
            ("Ism va Familiya", "text", 1),
            ("Telefon raqam", "tel", 2),
            ("Maktab raqami", "number", 3),
            ("Sinf", "number", 4),
        ]
        cursor.executemany(
            "INSERT INTO form_fields (label, field_type, sort_order) VALUES (?, ?, ?)",
            default_fields,
        )

    conn.commit()
    conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else default


def set_setting(key: str, value: str):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


def get_webapp_base_url() -> str:
    global DETECTED_WEBAPP_URL
    if DETECTED_WEBAPP_URL and DETECTED_WEBAPP_URL.startswith("https://"):
        return DETECTED_WEBAPP_URL
    saved = get_setting("webapp_url", "")
    if saved and saved.startswith("https://"):
        DETECTED_WEBAPP_URL = saved.rstrip("/")
        return DETECTED_WEBAPP_URL
    return ""


def get_user(user_id: int):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(
        "SELECT answers_json, registered, payment_status FROM users WHERE user_id = ?",
        (user_id,),
    )
    row = cursor.fetchone()
    conn.close()
    return row


def set_payment_status(user_id: int, status: str):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO users (user_id, answers_json, registered, payment_status)
        VALUES (?, '{}', 0, ?)
        ON CONFLICT(user_id) DO UPDATE SET payment_status = excluded.payment_status
    """,
        (user_id, status),
    )
    conn.commit()
    conn.close()


def save_user_registration(user_id: int, answers: dict):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO users (user_id, answers_json, registered, payment_status)
        VALUES (?, ?, 1, 'approved')
        ON CONFLICT(user_id) DO UPDATE SET
            answers_json = excluded.answers_json,
            registered = 1
    """,
        (user_id, json.dumps(answers, ensure_ascii=False)),
    )
    conn.commit()
    conn.close()


def get_form_fields():
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT id, label, field_type FROM form_fields ORDER BY sort_order ASC, id ASC")
    rows = cursor.fetchall()
    conn.close()
    return rows


def add_form_field(label: str, field_type: str):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM form_fields")
    next_order = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO form_fields (label, field_type, sort_order) VALUES (?, ?, ?)",
        (label, field_type, next_order),
    )
    conn.commit()
    conn.close()


def delete_form_field(field_id: int):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("DELETE FROM form_fields WHERE id = ?", (field_id,))
    conn.commit()
    conn.close()


def get_user_fsm(user_id: int) -> FSMContext:
    return FSMContext(
        storage=dp.storage,
        key=StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id),
    )


# ==================== FSM HOLATLAR ====================
class RegState(StatesGroup):
    waiting_for_receipt = State()
    waiting_for_approval = State()


class AdminState(StatesGroup):
    waiting_for_broadcast = State()
    waiting_for_channel = State()
    waiting_for_delete_id = State()
    waiting_for_card = State()
    waiting_for_about = State()
    waiting_for_field_label = State()
    waiting_for_field_type = State()
    waiting_for_webapp_url = State()


# ==================== YORDAMCHI FUNKSIYALAR VA TUGMALAR ====================
def normalize_channel(raw: str) -> str:
    val = raw.strip()
    if "t.me/" in val:
        part = val.split("t.me/")[-1].split("/")[0].split("?")[0]
        if part and not part.startswith("+"):
            return f"@{part.lstrip('@')}"
    if not val.startswith("@") and not val.lstrip("-").isdigit():
        return f"@{val}"
    return val


async def check_subscriptions(user_id: int) -> list:
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT channel_username FROM channels")
    channels = cursor.fetchall()
    conn.close()

    unsubscribed = []
    for (ch,) in channels:
        clean_ch = normalize_channel(ch)
        try:
            member = await bot.get_chat_member(chat_id=clean_ch, user_id=user_id)
            if member.status in [ChatMemberStatus.LEFT, ChatMemberStatus.KICKED]:
                unsubscribed.append(clean_ch)
        except Exception:
            unsubscribed.append(clean_ch)
    return unsubscribed


def sub_keyboard(channels):
    keyboard = []
    for ch in channels:
        clean_ch = normalize_channel(ch)
        username = clean_ch.lstrip("@")
        if username and not username.startswith("-") and not username.startswith("+") and " " not in username:
            keyboard.append(
                [InlineKeyboardButton(text=f"📢 {clean_ch} ga obuna bo'lish", url=f"https://t.me/{username}")]
            )
    keyboard.append([InlineKeyboardButton(text="✅ A'zo bo'ldim", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def mini_app_keyboard(is_registered: bool = False):
    base_url = get_webapp_base_url()
    if not base_url:
        return None
    btn_text = "✏️ Ma'lumotlarni tahrirlash (Mini App)" if is_registered else "📝 Ro'yxatdan o'tish (Mini App)"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=btn_text, web_app=WebAppInfo(url=f"{base_url}/app"))]
        ]
    )


def payment_review_keyboard(target_user_id: int):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"pay_ok_{target_user_id}"),
                InlineKeyboardButton(text="❌ Rad etish", callback_data=f"pay_no_{target_user_id}"),
            ]
        ]
    )


admin_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📢 E'lon yuborish"), KeyboardButton(text="📋 Ishtirokchilar ro'yxati")],
        [KeyboardButton(text="❌ Ro'yxatdan o'chirish"), KeyboardButton(text="➕ Majburiy obuna kanali")],
        [KeyboardButton(text="📋 Anketa savollari"), KeyboardButton(text="💳 Karta ma'lumoti")],
        [KeyboardButton(text="ℹ️ Bot ma'lumoti"), KeyboardButton(text="🌐 Mini App havolasi")],
    ],
    resize_keyboard=True,
)

cancel_keyboard = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="❌ Bekor qilish")]],
    resize_keyboard=True,
)


def build_start_info_message() -> str:
    raw_about = get_setting("about_text", DEFAULT_ABOUT_TEXT)
    clean_about = raw_about.replace("<b>", "").replace("</b>", "")
    about_text = html.escape(clean_about)
    card_info = html.escape(get_setting("card_info", DEFAULT_CARD_INFO))
    return (
        f"{about_text}\n\n"
        f"💳 <b>To'lov ma'lumotlari:</b>\n{card_info}\n\n"
        "👇 <b>To'lov chekini (rasm yoki PDF fayl) shu yerga yuboring:</b>"
    )


async def handle_user_start(user_id: int, message: Message, state: FSMContext):
    await state.clear()

    if user_id == ADMIN_ID:
        await message.answer("👑 Admin paneliga xush kelibsiz:", reply_markup=admin_keyboard)
        return

    try:
        unsub = await check_subscriptions(user_id)
        if unsub:
            ch_names = ", ".join(unsub)
            await message.answer(
                f"⚠️ Botdan foydalanish uchun quyidagi kanallarga obuna bo'lishingiz kerak:\n{ch_names}",
                reply_markup=sub_keyboard(unsub),
            )
            return

        user = get_user(user_id)
        if user and user[2] == "approved":
            is_reg = user[1] == 1
            kb = mini_app_keyboard(is_registered=is_reg)
            if is_reg:
                try:
                    answers = json.loads(user[0] or "{}")
                except Exception:
                    answers = {}
                details = "\n".join([f"• <b>{html.escape(k)}:</b> {html.escape(str(v))}" for k, v in answers.items()])
                await message.answer(
                    f"✅ <b>Siz ro'yxatdan o'tgansiz!</b>\n\n{details}\n\n"
                    "Ma'lumotlaringizni o'zgartirish uchun quyidagi tugma orqali Mini App'ni oching:",
                    reply_markup=kb,
                    parse_mode="HTML",
                )
            else:
                if kb:
                    await message.answer(
                        "✅ <b>To'lovingiz tasdiqlangan!</b>\n\n"
                        "Ro'yxatdan o'tishni yakunlash uchun quyidagi tugma orqali Mini App'ni oching:",
                        reply_markup=kb,
                        parse_mode="HTML",
                    )
                else:
                    await message.answer(
                        "✅ <b>To'lovingiz tasdiqlangan!</b>\n\n"
                        "⏳ Hozircha admin Mini App havolasini ulamoqda. Birozdan so'ng qayta /start bosing.",
                        parse_mode="HTML",
                    )
        elif user and user[2] == "pending":
            await state.set_state(RegState.waiting_for_approval)
            await message.answer(
                "⏳ <b>To'lov chekingiz adminga yuborilgan.</b>\n"
                "Admin tasdiqlashini kuting — tasdiqlanishi bilan ro'yxatdan o'tish oynasi yuboriladi.",
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
        else:
            await state.set_state(RegState.waiting_for_receipt)
            await message.answer(
                build_start_info_message(),
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
    except Exception as e:
        logging.exception(f"Foydalanuvchi ({user_id}) /start xatosi: {e}")
        await message.answer(f"⚠️ Xatolik yuz berdi: {e}")


# ==================== /START, /ADMIN VA OBUNA TEKSHIRUVI ====================
@router.message(F.text.startswith("/start"))
async def cmd_start(message: Message, state: FSMContext):
    await handle_user_start(message.from_user.id, message, state)


@router.message(F.text == "/admin")
async def cmd_admin(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    await message.answer("👑 Admin paneliga xush kelibsiz:", reply_markup=admin_keyboard)


@router.message(F.text == "❌ Bekor qilish")
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    if message.from_user.id == ADMIN_ID:
        await message.answer("🚫 Jarayon bekor qilindi.", reply_markup=admin_keyboard)
    else:
        await message.answer("🚫 Jarayon bekor qilindi. /start ni bosing.", reply_markup=ReplyKeyboardRemove())


@router.callback_query(F.data == "check_sub")
async def verify_subscription(callback: CallbackQuery, state: FSMContext):
    user_id = callback.from_user.id
    unsub = await check_subscriptions(user_id)
    if unsub:
        await callback.answer("Hali hamma kanallarga obuna bo'lmadingiz!", show_alert=True)
    else:
        await callback.message.delete()
        await handle_user_start(user_id, callback.message, state)


# ==================== CHEK YUBORISH VA ADMIN TASDIQLASHI ====================
@router.message(RegState.waiting_for_receipt, F.photo | F.document)
async def receive_receipt(message: Message, state: FSMContext):
    user = message.from_user
    username = f"@{user.username}" if user.username else "Mavjud emas"
    safe_name = html.escape(user.full_name)

    set_payment_status(user.id, "pending")
    await state.set_state(RegState.waiting_for_approval)

    admin_caption = (
        f"💳 <b>Yangi to'lov cheki keldi!</b>\n\n"
        f"👤 <b>Telegram nomi:</b> {safe_name}\n"
        f"🔗 <b>Username:</b> {username}\n"
        f"🆔 <b>ID:</b> <code>{user.id}</code>\n\n"
        f"👇 Chekni tasdiqlaysizmi yoki rad etasizmi?"
    )

    try:
        if message.photo:
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=message.photo[-1].file_id,
                caption=admin_caption,
                reply_markup=payment_review_keyboard(user.id),
                parse_mode="HTML",
            )
        elif message.document:
            await bot.send_document(
                chat_id=ADMIN_ID,
                document=message.document.file_id,
                caption=admin_caption,
                reply_markup=payment_review_keyboard(user.id),
                parse_mode="HTML",
            )
    except Exception as e:
        logging.error(f"Chekni adminga yuborishda xatolik: {e}")

    await message.answer(
        "⏳ <b>To'lov chekingiz adminga yuborildi!</b>\n\n"
        "Admin chekingizni tasdiqlashini kuting. Tasdiqlangandan so'ng ro'yxatdan o'tish uchun Mini App ochiladi.",
        parse_mode="HTML",
    )


@router.message(RegState.waiting_for_receipt)
async def invalid_receipt(message: Message):
    await message.answer(
        "❌ Iltimos, to'lov chekini <b>rasm (skrinshot)</b> yoki <b>fayl (PDF)</b> ko'rinishida yuboring!",
        parse_mode="HTML",
    )


@router.message(RegState.waiting_for_approval)
async def waiting_approval_message(message: Message):
    await message.answer("⏳ To'lov chekingiz hali admin tomonidan ko'rib chiqilmoqda. Iltimos, kuting...")


@router.callback_query(F.data.startswith("pay_ok_"))
async def admin_approve_payment(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return

    target_id = int(callback.data.split("_")[2])
    set_payment_status(target_id, "approved")

    target_fsm = get_user_fsm(target_id)
    await target_fsm.clear()

    old_caption = callback.message.caption or callback.message.text or ""
    new_caption = f"{old_caption}\n\n✅ <b>HOLAT: TASDIQLANDI</b>"
    try:
        if callback.message.caption is not None:
            await callback.message.edit_caption(caption=new_caption, parse_mode="HTML", reply_markup=None)
        else:
            await callback.message.edit_text(text=new_caption, parse_mode="HTML", reply_markup=None)
    except Exception:
        pass

    kb = mini_app_keyboard(is_registered=False)
    if not kb:
        await bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                "⚠️ <b>Diqqat! Mini App havolasi (https://) hali ulanmagan!</b>\n\n"
                "Admin paneldagi <b>«🌐 Mini App havolasi»</b> tugmasini bosib <code>https://...</code> manzilni kiriting."
            ),
            parse_mode="HTML",
        )
        try:
            await bot.send_message(
                chat_id=target_id,
                text="✅ <b>To'lov chekingiz tasdiqlandi!</b>\n\n⏳ Hozircha Mini App ulanmoqda, birozdan so'ng /start ni bosing.",
                parse_mode="HTML",
            )
        except Exception:
            pass
    else:
        try:
            await bot.send_message(
                chat_id=target_id,
                text=(
                    "✅ <b>To'lov chekingiz admin tomonidan tasdiqlandi!</b>\n\n"
                    "Endi quyidagi tugmani bosib Mini App orqali ro'yxatdan o'ting:"
                ),
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception as e:
            logging.error(f"Foydalanuvchiga Mini App yuborishda xatolik: {e}")

    await callback.answer("✅ Tasdiqlandi!")


@router.callback_query(F.data.startswith("pay_no_"))
async def admin_reject_payment(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return

    target_id = int(callback.data.split("_")[2])
    set_payment_status(target_id, "none")

    target_fsm = get_user_fsm(target_id)
    await target_fsm.set_state(RegState.waiting_for_receipt)

    old_caption = callback.message.caption or callback.message.text or ""
    new_caption = f"{old_caption}\n\n❌ <b>HOLAT: RAD ETILDI</b>"
    try:
        if callback.message.caption is not None:
            await callback.message.edit_caption(caption=new_caption, parse_mode="HTML", reply_markup=None)
        else:
            await callback.message.edit_text(text=new_caption, parse_mode="HTML", reply_markup=None)
    except Exception:
        pass

    card_info = html.escape(get_setting("card_info", DEFAULT_CARD_INFO))
    try:
        await bot.send_message(
            chat_id=target_id,
            text=(
                "❌ <b>To'lov chekingiz admin tomonidan rad etildi!</b>\n\n"
                "Shu sababli ro'yxatdan o'ta olmaysiz. Iltimos, to'lovni to'g'ri amalga oshirib, "
                "haqiqiy chekni (rasm yoki PDF) qaytadan yuboring:\n\n"
                f"💳 <b>Karta ma'lumotlari:</b>\n{card_info}"
            ),
            parse_mode="HTML",
        )
    except Exception:
        pass

    await callback.answer("❌ Chek rad etildi!")


# ==================== ADMIN: MINI APP URL SOZLASH ====================
@router.message(F.text == "🌐 Mini App havolasi")
async def admin_webapp_url_start(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    current = get_webapp_base_url() or "Ulanmagan"
    await state.set_state(AdminState.waiting_for_webapp_url)
    await message.answer(
        f"🌐 <b>Hozirgi Mini App havolasi:</b> <code>{html.escape(current)}</code>\n\n"
        "✏️ Yangi <b>https://</b> bilan boshlanadigan havolani yuboring\n"
        "<i>(Masalan: https://o-qituvch.onrender.com)</i>:",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )


@router.message(AdminState.waiting_for_webapp_url)
async def save_webapp_url(message: Message, state: FSMContext):
    global DETECTED_WEBAPP_URL
    if message.from_user.id != ADMIN_ID or not message.text:
        return
    url = message.text.strip().rstrip("/")
    if url.endswith("/app"):
        url = url[:-4]
    if not url.startswith("https://"):
        await message.answer("❌ Havola albatta <b>https://</b> bilan boshlanishi shart! Qaytadan kiriting:", parse_mode="HTML")
        return

    DETECTED_WEBAPP_URL = url
    set_setting("webapp_url", url)
    await state.clear()
    await message.answer(
        f"✅ Mini App havolasi saqlandi:\n<code>{html.escape(url)}/app</code>",
        reply_markup=admin_keyboard,
        parse_mode="HTML",
    )


# ==================== ADMIN: ANKETA SAVOLLARINI BOSHQARISH ====================
TYPE_NAMES = {
    "text": "Matn",
    "number": "Faqat raqam",
    "tel": "Telefon raqam",
}


def form_fields_admin_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Yangi savol qo'shish", callback_data="fld_add")],
            [InlineKeyboardButton(text="🗑 Savolni o'chirish", callback_data="fld_del_menu")],
        ]
    )


@router.message(F.text == "📋 Anketa savollari")
async def admin_form_fields(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    fields = get_form_fields()
    if fields:
        lines = [f"{i}. <b>{html.escape(f[1])}</b> — <i>({TYPE_NAMES.get(f[2], f[2])})</i>" for i, f in enumerate(fields, 1)]
        text = "📋 <b>Mini App anketa savollari (foydalanuvchidan so'raladi):</b>\n\n" + "\n".join(lines)
    else:
        text = "📋 <b>Hozircha anketa savollari kiritilmagan.</b>"

    await message.answer(text, reply_markup=form_fields_admin_kb(), parse_mode="HTML")


@router.callback_query(F.data == "fld_add")
async def add_field_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await state.set_state(AdminState.waiting_for_field_label)
    await callback.message.answer(
        "✏️ Foydalanuvchidan nimani so'rash kerak?\n"
        "<i>(Masalan: Ism va Familiya, Telefon raqam, Maktab raqami, Sinf, Manzil...)</i>",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminState.waiting_for_field_label)
async def add_field_label(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    if not message.text:
        await message.answer("❌ Iltimos, savol nomini matn ko'rinishida yozing:")
        return

    await state.update_data(new_field_label=message.text.strip())
    await state.set_state(AdminState.waiting_for_field_type)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📝 Matn (Harf va son)", callback_data="ftype_text")],
            [InlineKeyboardButton(text="🔢 Faqat raqam", callback_data="ftype_number")],
            [InlineKeyboardButton(text="📞 Telefon raqam", callback_data="ftype_tel")],
        ]
    )
    await message.answer("Ushbu savolga foydalanuvchi qanday javob kiritishi kerak?", reply_markup=kb)


@router.callback_query(AdminState.waiting_for_field_type, F.data.startswith("ftype_"))
async def add_field_type(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    ftype = callback.data.split("_")[1]
    data = await state.get_data()
    label = data["new_field_label"]

    add_form_field(label, ftype)
    await state.clear()
    await callback.message.delete()
    await callback.message.answer(
        f"✅ <b>«{html.escape(label)}»</b> ({TYPE_NAMES.get(ftype, ftype)}) anketa savollariga qo'shildi!",
        reply_markup=admin_keyboard,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "fld_del_menu")
async def delete_field_menu(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    fields = get_form_fields()
    if not fields:
        await callback.answer("O'chirish uchun savollar yo'q!", show_alert=True)
        return

    buttons = [
        [InlineKeyboardButton(text=f"🗑 {i}. {f[1]}", callback_data=f"fld_rm_{f[0]}")]
        for i, f in enumerate(fields, 1)
    ]
    await callback.message.edit_text(
        "Qaysi savolni o'chirmoqchisiz?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("fld_rm_"))
async def remove_field_confirm(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    field_id = int(callback.data.split("_")[2])
    delete_form_field(field_id)

    fields = get_form_fields()
    if fields:
        lines = [f"{i}. <b>{html.escape(f[1])}</b> — <i>({TYPE_NAMES.get(f[2], f[2])})</i>" for i, f in enumerate(fields, 1)]
        text = "📋 <b>Mini App anketa savollari:</b>\n\n" + "\n".join(lines)
    else:
        text = "📋 <b>Hozircha anketa savollari kiritilmagan.</b>"

    await callback.message.edit_text(text, reply_markup=form_fields_admin_kb(), parse_mode="HTML")
    await callback.answer("🗑 Savol o'chirildi!")


# ==================== ADMIN: KARTA, BOT MA'LUMOTI, E'LON, RO'YXAT, O'CHIRISH, OBUNA ====================
@router.message(F.text == "💳 Karta ma'lumoti")
async def adm_edit_card(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    current_card = html.escape(get_setting("card_info", DEFAULT_CARD_INFO))
    await state.set_state(AdminState.waiting_for_card)
    await message.answer(
        f"💳 <b>Hozirgi karta ma'lumoti:</b>\n\n{current_card}\n\n"
        "✏️ Yangi karta raqami, karta egasi va to'lov summasini yuboring:",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )


@router.message(AdminState.waiting_for_card)
async def save_card(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID or not message.text:
        return
    set_setting("card_info", message.text.strip())
    await state.clear()
    await message.answer("✅ Karta ma'lumotlari yangilandi!", reply_markup=admin_keyboard)


@router.message(F.text == "ℹ️ Bot ma'lumoti")
async def adm_edit_about(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    current_about = html.escape(get_setting("about_text", DEFAULT_ABOUT_TEXT))
    await state.set_state(AdminState.waiting_for_about)
    await message.answer(
        f"ℹ️ <b>Hozirgi bot ma'lumoti (/start matni):</b>\n\n{current_about}\n\n"
        "✏️ Yangi bot ma'lumotini yozib yuboring:",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )


@router.message(AdminState.waiting_for_about)
async def save_about(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID or not message.text:
        return
    set_setting("about_text", message.text.strip())
    await state.clear()
    await message.answer("✅ Bot ma'lumoti yangilandi!", reply_markup=admin_keyboard)


@router.message(F.text == "📢 E'lon yuborish")
async def adm_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.set_state(AdminState.waiting_for_broadcast)
    await message.answer(
        "Barcha foydalanuvchilarga yuboriladigan e'lonni (matn yoki rasm) yuboring:",
        reply_markup=cancel_keyboard,
    )


@router.message(AdminState.waiting_for_broadcast)
async def send_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM users")
    users = cursor.fetchall()
    conn.close()

    count = 0
    for (uid,) in users:
        try:
            await bot.copy_message(chat_id=uid, from_chat_id=message.chat.id, message_id=message.message_id)
            count += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await message.answer(f"✅ E'lon {count} ta foydalanuvchiga yuborildi!", reply_markup=admin_keyboard)


@router.message(F.text == "📋 Ishtirokchilar ro'yxati")
async def adm_list(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    try:
        conn = sqlite3.connect("kitobxon.db")
        cursor = conn.cursor()
        cursor.execute("SELECT user_id, answers_json FROM users WHERE registered = 1")
        users = cursor.fetchall()
        conn.close()

        if not users:
            await message.answer("Hozircha ro'yxatdan o'tganlar yo'q.", reply_markup=admin_keyboard)
            return

        text = "📋 <b>Ro'yxatdan o'tgan ishtirokchilar:</b>\n\n"
        for i, (uid, ans_raw) in enumerate(users, 1):
            try:
                answers = json.loads(ans_raw or "{}")
            except Exception:
                answers = {}
            ans_lines = "\n".join([f"   • <b>{html.escape(k)}:</b> {html.escape(str(v))}" for k, v in answers.items()])
            if not ans_lines:
                ans_lines = "   • <i>Ma'lumot kiritilmagan</i>"
            block = f"{i}. 🆔 ID: <code>{uid}</code>\n{ans_lines}\n\n"
            if len(text) + len(block) > 3800:
                await message.answer(text, parse_mode="HTML")
                text = ""
            text += block

        if text:
            await message.answer(text, parse_mode="HTML", reply_markup=admin_keyboard)
    except Exception as e:
        logging.exception(f"Ro'yxatni chiqarishda xatolik: {e}")
        await message.answer(f"⚠️ Ro'yxatni chiqarishda xatolik: {e}", reply_markup=admin_keyboard)


@router.message(F.text == "❌ Ro'yxatdan o'chirish")
async def adm_delete(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.set_state(AdminState.waiting_for_delete_id)
    await message.answer(
        "O'chirmoqchi bo'lgan foydalanuvchining <b>Telegram ID</b> raqamini kiriting:",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )


@router.message(AdminState.waiting_for_delete_id)
async def process_delete_user(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    try:
        target_id = int(message.text.strip())
        conn = sqlite3.connect("kitobxon.db")
        cursor = conn.cursor()
        cursor.execute("DELETE FROM users WHERE user_id = ?", (target_id,))
        conn.commit()
        conn.close()

        target_fsm = get_user_fsm(target_id)
        await target_fsm.clear()

        try:
            await bot.send_message(
                target_id,
                "⚠️ Siz admin tomonidan ro'yxatdan o'chirildingiz. Qaytadan ro'yxatdan o'tish uchun /start ni bosing.",
            )
        except Exception:
            pass

        await message.answer(f"✅ ID {target_id} ro'yxatdan o'chirildi.", reply_markup=admin_keyboard)
    except (ValueError, AttributeError):
        await message.answer("❌ Noto'g'ri ID kiritildi.", reply_markup=admin_keyboard)


@router.message(F.text == "➕ Majburiy obuna kanali")
async def adm_channel(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT channel_username FROM channels")
    channels = cursor.fetchall()
    conn.close()

    ch_list = "\n".join([c[0] for c in channels]) if channels else "Hozircha kanallar yo'q."
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Kanal qo'shish", callback_data="add_ch")],
            [InlineKeyboardButton(text="🗑 Kanalni o'chirish", callback_data="del_ch")],
        ]
    )
    await message.answer(f"📢 Hozirgi majburiy kanallar:\n{ch_list}\n\nAmalni tanlang:", reply_markup=kb)


@router.callback_query(F.data.in_({"add_ch", "del_ch"}))
async def channel_action_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await state.set_state(AdminState.waiting_for_channel)
    await callback.message.answer("Kanal username'ini yuboring (masalan: @kanal_nomi):", reply_markup=cancel_keyboard)
    await callback.answer()


@router.message(AdminState.waiting_for_channel)
async def save_or_remove_channel(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID or not message.text:
        return
    ch = normalize_channel(message.text)
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT channel_username FROM channels WHERE channel_username = ?", (ch,))
    exists = cursor.fetchone()
    if exists:
        cursor.execute("DELETE FROM channels WHERE channel_username = ?", (ch,))
        msg = f"🗑 {ch} majburiy obunadan olib tashlandi."
    else:
        cursor.execute("INSERT OR IGNORE INTO channels (channel_username) VALUES (?)", (ch,))
        msg = f"✅ {ch} majburiy obunaga qo'shildi!"
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(msg, reply_markup=admin_keyboard)


# ==================== MINI APP (TELEGRAM WEB APP) SERVER VA API ====================
MINI_APP_HTML = r"""<!DOCTYPE html>
<html lang="uz">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>Ro'yxatdan o'tish</title>
<style>
  :root {
    --bg: var(--tg-theme-bg-color, #ffffff);
    --sec-bg: var(--tg-theme-secondary-bg-color, #f4f4f5);
    --text: var(--tg-theme-text-color, #18181b);
    --hint: var(--tg-theme-hint-color, #71717a);
    --btn: var(--tg-theme-button-color, #2563eb);
    --btn-text: var(--tg-theme-button-text-color, #ffffff);
  }
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; padding: 16px; background: var(--bg); color: var(--text); }
  .card { background: var(--sec-bg); border-radius: 16px; padding: 18px; margin-bottom: 14px; }
  h2 { margin: 0 0 6px; font-size: 20px; }
  p.sub { margin: 0 0 16px; font-size: 14px; color: var(--hint); }
  .field { margin-bottom: 14px; }
  label { display: block; font-size: 14px; font-weight: 600; margin-bottom: 6px; }
  input {
    width: 100%; padding: 12px 14px; border-radius: 12px;
    border: 1.5px solid rgba(128,128,128,0.25); background: var(--bg); color: var(--text);
    font-size: 15px; outline: none;
  }
  input:focus { border-color: var(--btn); }
  button.submit-btn {
    width: 100%; padding: 14px; border: none; border-radius: 12px;
    background: var(--btn); color: var(--btn-text); font-size: 16px; font-weight: 600; cursor: pointer;
  }
  button.submit-btn:disabled { opacity: 0.6; }
  .center { text-align: center; padding: 40px 16px; }
  .err { color: #ef4444; font-size: 13px; margin-top: 8px; }
</style>
</head>
<body>
<div id="loading" class="center">⏳ Yuklanmoqda...</div>

<div id="error-box" class="card center" style="display:none;">
  <h2>⚠️ Yuklashda xatolik</h2>
  <p id="load-err-text" class="sub">Server bilan aloqa o'rnatilmadi.</p>
  <button class="submit-btn" onclick="retryInit()">🔄 Qayta urinish</button>
</div>

<div id="locked" class="card center" style="display:none;">
  <h2>🔒 Kirish cheklangan</h2>
  <p id="locked-text" class="sub">Ro'yxatdan o'tish uchun avval botga to'lov chekini yuboring va admin tasdiqlashini kuting.</p>
</div>

<div id="form-box" style="display:none;">
  <div class="card">
    <h2>📚 Tanlovga ro'yxatdan o'tish</h2>
    <p class="sub">Quyidagi ma'lumotlarni to'ldiring va tasdiqlang:</p>
    <div id="fields-container"></div>
    <div id="error-msg" class="err"></div>
    <button id="submit-btn" class="submit-btn" onclick="submitForm()">✅ Saqlash va ro'yxatdan o'tish</button>
  </div>
</div>

<div id="success-box" class="card center" style="display:none;">
  <h2>✅ Muvaffaqiyatli saqlandi!</h2>
  <p class="sub">Ma'lumotlaringiz ro'yxatga qo'shildi. Oyna yopilmoqda...</p>
</div>

<script>
  let formFields = [];

  window.onerror = function(msg) {
    document.getElementById("loading").style.display = "none";
    document.getElementById("load-err-text").textContent = "Skript xatosi: " + msg;
    document.getElementById("error-box").style.display = "block";
  };

  function loadTelegramScript() {
    try {
      const s = document.createElement("script");
      s.src = "https://telegram.org/js/telegram-web-app.js";
      s.async = true;
      s.onload = function() {
        try {
          if (window.Telegram && window.Telegram.WebApp) {
            window.Telegram.WebApp.ready();
            window.Telegram.WebApp.expand();
          }
        } catch (e) {}
      };
      document.head.appendChild(s);
    } catch (e) {}
  }

  function getTg() {
    return (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
  }

  function getInitData() {
    const tg = getTg();
    if (tg && tg.initData) return tg.initData;
    try {
      const hashParams = new URLSearchParams(window.location.hash.substring(1));
      if (hashParams.get("tgWebAppData")) return hashParams.get("tgWebAppData");
    } catch (e) {}
    try {
      const searchParams = new URLSearchParams(window.location.search);
      if (searchParams.get("tgWebAppData")) return searchParams.get("tgWebAppData");
    } catch (e) {}
    try {
      const stored = JSON.parse(sessionStorage.getItem("__telegram__initParams") || "{}");
      if (stored.tgWebAppData) return stored.tgWebAppData;
    } catch (e) {}
    return "";
  }

  function closeWebApp() {
    const tg = getTg();
    if (tg && tg.close) {
      tg.close();
    } else {
      window.close();
    }
  }

  async function fetchWithTimeout(url, options, timeoutMs) {
    const controller = new AbortController();
    const id = setTimeout(function() { controller.abort(); }, timeoutMs || 15000);
    try {
      const res = await fetch(url, Object.assign({}, options, { signal: controller.signal }));
      clearTimeout(id);
      return res;
    } catch (err) {
      clearTimeout(id);
      throw err;
    }
  }

  function retryInit() {
    document.getElementById("error-box").style.display = "none";
    document.getElementById("loading").style.display = "block";
    document.getElementById("loading").textContent = "⏳ Qayta ulanmoqda...";
    initApp(1);
  }

  async function initApp(attempt) {
    attempt = attempt || 1;
    const tg = getTg();
    if (tg) {
      try { tg.ready(); tg.expand(); } catch (e) {}
    }

    const initData = getInitData();
    if (!initData) {
      document.getElementById("loading").style.display = "none";
      document.getElementById("locked-text").textContent = "Bu sahifani faqat Telegram bot ichidagi tugma orqali oching.";
      document.getElementById("locked").style.display = "block";
      return;
    }

    try {
      const res = await fetchWithTimeout("/api/init", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initData: initData })
      }, 15000);

      const data = await res.json();
      document.getElementById("loading").style.display = "none";

      if (!data.ok) {
        document.getElementById("load-err-text").textContent = data.error || "Telegram tasdiqlanmadi. Render'da BOT_TOKEN ni tekshiring.";
        document.getElementById("error-box").style.display = "block";
        return;
      }

      if (!data.approved) {
        document.getElementById("locked").style.display = "block";
        return;
      }

      formFields = data.fields || [];
      const saved = data.answers || {};
      const container = document.getElementById("fields-container");
      container.innerHTML = "";

      formFields.forEach(function(f) {
        const div = document.createElement("div");
        div.className = "field";
        const lbl = document.createElement("label");
        lbl.textContent = f.label;
        const inp = document.createElement("input");
        inp.id = "fld_" + f.id;
        inp.value = saved[f.label] || "";
        if (f.type === "number") {
          inp.type = "text";
          inp.inputMode = "numeric";
          inp.placeholder = "Faqat raqam kiriting";
          inp.oninput = function() { inp.value = inp.value.replace(/[^0-9]/g, ""); };
        } else if (f.type === "tel") {
          inp.type = "tel";
          inp.placeholder = "+998901234567";
          inp.oninput = function() { inp.value = inp.value.replace(/[^0-9+]/g, ""); };
        } else {
          inp.type = "text";
          inp.placeholder = f.label + " kiriting";
        }
        div.appendChild(lbl);
        div.appendChild(inp);
        container.appendChild(div);
      });

      document.getElementById("form-box").style.display = "block";
    } catch (e) {
      if (attempt < 2) {
        document.getElementById("loading").textContent = "⏳ Server uyg'onmoqda, kuting...";
        setTimeout(function() { initApp(attempt + 1); }, 1500);
        return;
      }
      document.getElementById("loading").style.display = "none";
      document.getElementById("load-err-text").textContent = "Serverga ulanish cho'zilib ketdi. Internetni tekshirib qayta urining.";
      document.getElementById("error-box").style.display = "block";
    }
  }

  async function submitForm() {
    const errBox = document.getElementById("error-msg");
    errBox.textContent = "";
    const answers = {};

    for (let i = 0; i < formFields.length; i++) {
      const f = formFields[i];
      const val = document.getElementById("fld_" + f.id).value.trim();
      if (!val) {
        errBox.textContent = 'Iltimos, "' + f.label + '" maydonini to\'ldiring!';
        return;
      }
      answers[f.label] = val;
    }

    const btn = document.getElementById("submit-btn");
    btn.disabled = true;
    btn.textContent = "⏳ Saqlanmoqda...";

    try {
      const res = await fetchWithTimeout("/api/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initData: getInitData(), answers: answers })
      }, 15000);
      const data = await res.json();
      if (data.ok) {
        document.getElementById("form-box").style.display = "none";
        document.getElementById("success-box").style.display = "block";
        setTimeout(function() { closeWebApp(); }, 1400);
      } else {
        errBox.textContent = data.error || "Xatolik yuz berdi.";
        btn.disabled = false;
        btn.textContent = "✅ Saqlash va ro'yxatdan o'tish";
      }
    } catch (e) {
      errBox.textContent = "Serverga ulanishda xatolik. Qayta bosing.";
      btn.disabled = false;
      btn.textContent = "✅ Saqlash va ro'yxatdan o'tish";
    }
  }

  loadTelegramScript();
  initApp(1);
</script>
</body>
</html>
"""


def verify_telegram_webapp_user(init_data: str):
    if not init_data:
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", TOKEN.encode("utf-8"), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(calculated_hash, received_hash):
        return None

    try:
        return json.loads(parsed.get("user", "{}"))
    except Exception:
        return None


def capture_host_url(request: web.Request):
    global DETECTED_WEBAPP_URL
    if not DETECTED_WEBAPP_URL:
        host = request.headers.get("X-Forwarded-Host") or request.host
        if host and "localhost" not in host and "127.0.0.1" not in host:
            DETECTED_WEBAPP_URL = f"https://{host}".rstrip("/")
            set_setting("webapp_url", DETECTED_WEBAPP_URL)


async def health_check(request: web.Request):
    capture_host_url(request)
    return web.Response(text="Ro'yxat Bot & Mini App is Live!")


async def serve_mini_app(request: web.Request):
    capture_host_url(request)
    return web.Response(text=MINI_APP_HTML, content_type="text/html")


async def api_init(request: web.Request):
    capture_host_url(request)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Noto'g'ri so'rov"})

    tg_user = verify_telegram_webapp_user(body.get("initData", ""))
    if not tg_user or "id" not in tg_user:
        return web.json_response({"ok": False, "error": "Telegram ma'lumoti tasdiqlanmadi (BOT_TOKEN ni tekshiring)"})

    user_id = int(tg_user["id"])
    user = get_user(user_id)
    if not user or user[2] != "approved":
        return web.json_response({"ok": True, "approved": False})

    fields = [{"id": f[0], "label": f[1], "type": f[2]} for f in get_form_fields()]
    try:
        answers = json.loads(user[0] or "{}")
    except Exception:
        answers = {}

    return web.json_response({"ok": True, "approved": True, "fields": fields, "answers": answers})


async def api_submit(request: web.Request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Noto'g'ri so'rov"})

    tg_user = verify_telegram_webapp_user(body.get("initData", ""))
    if not tg_user or "id" not in tg_user:
        return web.json_response({"ok": False, "error": "Telegram tasdiqlanmadi"})

    user_id = int(tg_user["id"])
    user = get_user(user_id)
    if not user or user[2] != "approved":
        return web.json_response({"ok": False, "error": "To'lov chekingiz tasdiqlanmagan!"})

    raw_answers = body.get("answers", {})
    fields = get_form_fields()
    clean_answers = {}

    for _, label, ftype in fields:
        val = str(raw_answers.get(label, "")).strip()
        if not val:
            return web.json_response({"ok": False, "error": f'"{label}" maydoni bo\'sh bo\'lmasligi kerak!'})
        if ftype == "number" and not val.isdigit():
            return web.json_response({"ok": False, "error": f'"{label}" maydoniga faqat raqam kiriting!'})
        if ftype == "tel" and not val.replace("+", "").isdigit():
            return web.json_response({"ok": False, "error": f'"{label}" maydoniga faqat telefon raqam kiriting!'})
        clean_answers[label] = val

    save_user_registration(user_id, clean_answers)

    details = "\n".join([f"• <b>{html.escape(k)}:</b> {html.escape(v)}" for k, v in clean_answers.items()])
    kb = mini_app_keyboard(is_registered=True)
    try:
        await bot.send_message(
            chat_id=user_id,
            text=(
                "✅ <b>Tabriklaymiz! Siz muvaffaqiyatli ro'yxatdan o'tdingiz!</b>\n\n"
                f"{details}\n\n"
                "Ma'lumotlaringizni o'zgartirish kerak bo'lsa, quyidagi tugmani bosing:"
            ),
            reply_markup=kb,
            parse_mode="HTML",
        )
    except Exception as e:
        logging.error(f"Tasdiq xabarini yuborishda xatolik: {e}")

    return web.json_response({"ok": True})


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/app", serve_mini_app)
    app.router.add_post("/api/init", api_init)
    app.router.add_post("/api/submit", api_submit)

    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Web server & Mini App {port}-portda ishga tushdi...")


async def main():
    init_db()
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
