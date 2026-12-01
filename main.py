import asyncio
import html
import logging
import os
import sqlite3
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
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Message,
)

# ==================== SOZLAMALAR ====================
TOKEN = os.getenv("BOT_TOKEN", "SIZNING_BOT_TOKENINGIZNI_SHU_YERGA_YOZING")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8371392099"))

DEFAULT_CARD_INFO = (
    "Karta raqami: 8600 0000 0000 0000\n"
    "Karta egasi: Ism Familiya\n"
    "To'lov summasi: 20 000 so'm"
)

DEFAULT_ABOUT_TEXT = (
    "📚 Ushbu bot Kitobxonlik tanlovi ishtirokchilarini ro'yxatga olish uchun yaratilgan.\n\n"
    "📌 Bot qanday ishlaydi?\n"
    "1. Ro'yxatdan o'tish uchun avval to'lov cheki yuboriladi.\n"
    "2. Admin to'lov chekini tasdiqlaganidan so'ng ism-familiya, telefon raqam, maktab va sinf kiritiladi.\n"
    "3. Ro'yxatdan o'tgach, ma'lumotlaringizni «✏️ Ma'lumotlarni tahrirlash» tugmasi orqali o'zgartirishingiz mumkin.\n"
    "4. Tanlovga oid barcha e'lonlar shu bot orqali yuboriladi."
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
            fullname TEXT,
            phone TEXT,
            school TEXT,
            grade TEXT,
            registered INTEGER DEFAULT 0,
            payment_status TEXT DEFAULT 'none'
        )
    """
    )
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN payment_status TEXT DEFAULT 'none'")
    except sqlite3.OperationalError:
        pass

    cursor.execute("UPDATE users SET payment_status = 'approved' WHERE registered = 1")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS channels (
            channel_username TEXT PRIMARY KEY,
            channel_title TEXT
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
    cursor.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
        ("card_info", DEFAULT_CARD_INFO),
    )
    cursor.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
        ("about_text", DEFAULT_ABOUT_TEXT),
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
    cursor.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (key, value),
    )
    conn.commit()
    conn.close()


def get_user(user_id: int):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(
        "SELECT fullname, phone, school, grade, registered, payment_status FROM users WHERE user_id = ?",
        (user_id,),
    )
    res = cursor.fetchone()
    conn.close()
    return res


def set_payment_status(user_id: int, status: str):
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO users (user_id, registered, payment_status)
        VALUES (?, 0, ?)
        ON CONFLICT(user_id) DO UPDATE SET payment_status = excluded.payment_status
    """,
        (user_id, status),
    )
    conn.commit()
    conn.close()


def get_user_fsm(user_id: int) -> FSMContext:
    return FSMContext(
        storage=dp.storage,
        key=StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id),
    )


# ==================== FSM (STATE) HOLATLAR ====================
class RegState(StatesGroup):
    waiting_for_receipt = State()
    waiting_for_approval = State()
    waiting_for_name = State()
    waiting_for_phone = State()
    waiting_for_school = State()
    waiting_for_grade = State()


class EditState(StatesGroup):
    new_value = State()


class BroadcastState(StatesGroup):
    waiting_for_text = State()


class ChannelState(StatesGroup):
    waiting_for_channel = State()


class DeleteUserState(StatesGroup):
    waiting_for_id = State()


class SettingsState(StatesGroup):
    waiting_for_card = State()
    waiting_for_about = State()


# ==================== YORDAMCHI FUNKSIYALAR VA TUGMALAR ====================
async def check_subscriptions(user_id: int) -> list:
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT channel_username FROM channels")
    channels = cursor.fetchall()
    conn.close()

    unsubscribed = []
    for (ch,) in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if member.status in [ChatMemberStatus.LEFT, ChatMemberStatus.KICKED]:
                unsubscribed.append(ch)
        except Exception:
            unsubscribed.append(ch)
    return unsubscribed


def sub_keyboard(channels):
    keyboard = []
    for ch in channels:
        keyboard.append(
            [InlineKeyboardButton(text=f"📢 {ch} ga obuna bo'lish", url=f"https://t.me/{ch.lstrip('@')}")]
        )
    keyboard.append([InlineKeyboardButton(text="✅ A'zo bo'ldim", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def edit_fields_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Ism va Familiya", callback_data="edit_fullname")],
            [InlineKeyboardButton(text="Telefon raqam", callback_data="edit_phone")],
            [InlineKeyboardButton(text="Maktab", callback_data="edit_school")],
            [InlineKeyboardButton(text="Sinf", callback_data="edit_grade")],
            [InlineKeyboardButton(text="🔙 Orqaga", callback_data="back_home")],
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


user_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="✏️ Ma'lumotlarni tahrirlash"), KeyboardButton(text="ℹ️ Ma'lumot")],
    ],
    resize_keyboard=True,
)

guest_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="ℹ️ Ma'lumot")],
    ],
    resize_keyboard=True,
)

admin_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📢 E'lon yuborish"), KeyboardButton(text="📋 Ishtirokchilar ro'yxati")],
        [KeyboardButton(text="❌ Ro'yxatdan o'chirish"), KeyboardButton(text="➕ Majburiy obuna kanali")],
        [KeyboardButton(text="💳 Karta ma'lumoti"), KeyboardButton(text="ℹ️ Ma'lumot matni")],
    ],
    resize_keyboard=True,
)

cancel_keyboard = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="❌ Bekor qilish")]],
    resize_keyboard=True,
)


def build_payment_prompt() -> str:
    card_info = html.escape(get_setting("card_info", DEFAULT_CARD_INFO))
    return (
        "📚 <b>Kitobxonlik tanlovi botiga xush kelibsiz!</b>\n\n"
        "ℹ️ Ushbu bot orqali siz kitobxonlik tanlovida ishtirok etish uchun ro'yxatdan o'tishingiz mumkin.\n\n"
        f"💳 <b>To'lov uchun karta ma'lumotlari:</b>\n{card_info}\n\n"
        "👇 <b>Ro'yxatdan o'tishni boshlash uchun to'lov chekini (skrinshot, rasm yoki PDF fayl) shu yerga yuboring:</b>"
    )


async def start_user_flow(user_id: int, message: Message, state: FSMContext):
    await state.clear()

    if user_id == ADMIN_ID:
        await message.answer("👑 Admin paneliga xush kelibsiz:", reply_markup=admin_keyboard)
        return

    unsub = await check_subscriptions(user_id)
    if unsub:
        await message.answer(
            "⚠️ Botdan foydalanish uchun quyidagi kanallarga obuna bo'lishingiz kerak:",
            reply_markup=sub_keyboard(unsub),
        )
        return

    user = get_user(user_id)
    if user and user[4] == 1:
        await message.answer(
            f"Assalomu alaykum, <b>{html.escape(user[0])}</b>! Siz allaqachon ro'yxatdan o'tgansiz.\n\n"
            f"👤 Ism: {html.escape(user[0])}\n"
            f"📞 Tel: {html.escape(user[1])}\n"
            f"🏫 Maktab: {html.escape(user[2])}\n"
            f"🎓 Sinf: {html.escape(user[3])}",
            reply_markup=user_keyboard,
            parse_mode="HTML",
        )
    elif user and user[5] == "approved":
        await state.set_state(RegState.waiting_for_name)
        await message.answer(
            "✅ To'lovingiz tasdiqlangan! Ro'yxatdan o'tishni davom ettirish uchun <b>Ism va Familiyangizni</b> kiriting:",
            reply_markup=guest_keyboard,
            parse_mode="HTML",
        )
    elif user and user[5] == "pending":
        await state.set_state(RegState.waiting_for_approval)
        await message.answer(
            "⏳ To'lov chekingiz adminga yuborilgan va ko'rib chiqilmoqda.\n"
            "Admin tasdiqlaganidan so'ng ro'yxatdan o'tishingiz mumkin.",
            reply_markup=guest_keyboard,
        )
    else:
        await state.set_state(RegState.waiting_for_receipt)
        await message.answer(
            build_payment_prompt(),
            reply_markup=guest_keyboard,
            parse_mode="HTML",
        )


# ==================== ASOSIY BUYRUQLAR VA DOIMIY TUGMALAR ====================
@router.message(F.text == "/start")
async def cmd_start(message: Message, state: FSMContext):
    await start_user_flow(message.from_user.id, message, state)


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
        user = get_user(message.from_user.id)
        kb = user_keyboard if (user and user[4] == 1) else guest_keyboard
        await message.answer("🚫 Jarayon bekor qilindi.", reply_markup=kb)


@router.message(F.text == "ℹ️ Ma'lumot")
async def bot_about_handler(message: Message):
    user_id = message.from_user.id
    if user_id != ADMIN_ID:
        unsub = await check_subscriptions(user_id)
        if unsub:
            await message.answer(
                "⚠️ Botdan foydalanish uchun quyidagi kanallarga obuna bo'lishingiz kerak:",
                reply_markup=sub_keyboard(unsub),
            )
            return

    about_text = html.escape(get_setting("about_text", DEFAULT_ABOUT_TEXT))
    await message.answer(
        f"ℹ️ <b>Bot haqida ma'lumot:</b>\n\n{about_text}",
        parse_mode="HTML",
    )


@router.message(F.text == "✏️ Ma'lumotlarni tahrirlash")
async def edit_menu_button(message: Message, state: FSMContext):
    user_id = message.from_user.id
    if user_id != ADMIN_ID:
        unsub = await check_subscriptions(user_id)
        if unsub:
            await message.answer(
                "⚠️ Botdan foydalanish uchun quyidagi kanallarga obuna bo'lishingiz kerak:",
                reply_markup=sub_keyboard(unsub),
            )
            return

    user = get_user(user_id)
    if not user or user[4] != 1:
        await message.answer("Siz hali ro'yxatdan o'tmagansiz. Ro'yxatdan o'tish uchun /start ni bosing.")
        return

    await state.clear()
    await message.answer("Nimani tahrirlamoqchisiz?", reply_markup=edit_fields_keyboard())


@router.callback_query(F.data == "check_sub")
async def verify_subscription(callback: CallbackQuery, state: FSMContext):
    user_id = callback.from_user.id
    unsub = await check_subscriptions(user_id)
    if unsub:
        await callback.answer("Hali hamma kanallarga obuna bo'lmadingiz!", show_alert=True)
    else:
        await callback.message.delete()
        await start_user_flow(user_id, callback.message, state)


# ==================== ADMIN: TO'LOV CHEKINI TASDIQLASH YOKI RAD ETISH ====================
@router.callback_query(F.data.startswith("pay_ok_"))
async def approve_payment_callback(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return

    target_id = int(callback.data.split("_")[2])
    set_payment_status(target_id, "approved")

    target_fsm = get_user_fsm(target_id)
    await target_fsm.set_state(RegState.waiting_for_name)

    old_caption = callback.message.caption or callback.message.text or ""
    new_caption = f"{old_caption}\n\n✅ <b>HOLAT: TASDIQLANDI</b>"
    try:
        if callback.message.caption is not None:
            await callback.message.edit_caption(caption=new_caption, parse_mode="HTML", reply_markup=None)
        else:
            await callback.message.edit_text(text=new_caption, parse_mode="HTML", reply_markup=None)
    except Exception:
        pass

    try:
        await bot.send_message(
            chat_id=target_id,
            text=(
                "✅ <b>To'lov chekingiz admin tomonidan tasdiqlandi!</b>\n\n"
                "Endi ro'yxatdan o'tish uchun <b>Ism va Familiyangizni</b> kiriting:"
            ),
            reply_markup=guest_keyboard,
            parse_mode="HTML",
        )
    except Exception:
        pass

    await callback.answer("✅ Chek tasdiqlandi!")


@router.callback_query(F.data.startswith("pay_no_"))
async def reject_payment_callback(callback: CallbackQuery):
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
                "Shu sababli hozircha ro'yxatdan o'ta olmaysiz. Iltimos, to'lovni to'g'ri amalga oshirib, "
                "haqiqiy to'lov chekini (rasm yoki PDF) qaytadan yuboring:\n\n"
                f"💳 <b>Karta ma'lumotlari:</b>\n{card_info}"
            ),
            reply_markup=guest_keyboard,
            parse_mode="HTML",
        )
    except Exception:
        pass

    await callback.answer("❌ Chek rad etildi!")


# ==================== ADMIN: KARTA VA MA'LUMOT MATNINI TAHRIRLASH ====================
@router.message(F.text == "💳 Karta ma'lumoti")
async def adm_edit_card(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    current_card = html.escape(get_setting("card_info", DEFAULT_CARD_INFO))
    await state.set_state(SettingsState.waiting_for_card)
    await message.answer(
        f"💳 <b>Hozirgi karta ma'lumoti:</b>\n\n{current_card}\n\n"
        f"✏️ Yangi karta raqami, karta egasi va to'lov summasini yozib yuboring:",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )


@router.message(SettingsState.waiting_for_card)
async def save_card_info(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    if not message.text:
        await message.answer("❌ Iltimos, karta ma'lumotini matn ko'rinishida yuboring:")
        return

    set_setting("card_info", message.text.strip())
    await state.clear()
    await message.answer(
        "✅ Karta va to'lov ma'lumotlari muvaffaqiyatli yangilandi!",
        reply_markup=admin_keyboard,
    )


@router.message(F.text == "ℹ️ Ma'lumot matni")
async def adm_edit_about(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    current_about = html.escape(get_setting("about_text", DEFAULT_ABOUT_TEXT))
    await state.set_state(SettingsState.waiting_for_about)
    await message.answer(
        f"ℹ️ <b>Hozirgi «Ma'lumot» matni:</b>\n\n{current_about}\n\n"
        f"✏️ Foydalanuvchilarga ko'rinadigan yangi ma'lumot matnini yuboring:",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )


@router.message(SettingsState.waiting_for_about)
async def save_about_info(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    if not message.text:
        await message.answer("❌ Iltimos, ma'lumotni matn ko'rinishida yuboring:")
        return

    set_setting("about_text", message.text.strip())
    await state.clear()
    await message.answer(
        "✅ «Ma'lumot» menyusi matni muvaffaqiyatli yangilandi!",
        reply_markup=admin_keyboard,
    )


# ==================== ADMIN: E'LON, RO'YXAT, O'CHIRISH, OBUNA ====================
@router.message(F.text == "📢 E'lon yuborish")
async def adm_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.set_state(BroadcastState.waiting_for_text)
    await message.answer(
        "Barcha foydalanuvchilarga yuborilishi kerak bo'lgan e'lonni (matn yoki rasm) yuboring:",
        reply_markup=cancel_keyboard,
    )


@router.message(BroadcastState.waiting_for_text)
async def send_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM users WHERE registered = 1")
    users = cursor.fetchall()
    conn.close()

    count = 0
    for (uid,) in users:
        try:
            await bot.copy_message(
                chat_id=uid,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
            count += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await message.answer(
        f"✅ E'lon {count} ta foydalanuvchiga muvaffaqiyatli yuborildi!",
        reply_markup=admin_keyboard,
    )


@router.message(F.text == "📋 Ishtirokchilar ro'yxati")
async def adm_list(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute("SELECT user_id, fullname, phone, school, grade FROM users WHERE registered = 1")
    users = cursor.fetchall()
    conn.close()

    if not users:
        await message.answer("Hozircha ro'yxatdan o'tganlar yo'q.", reply_markup=admin_keyboard)
        return

    text = "📋 <b>Ishtirokchilar ro'yxati:</b>\n\n"
    for i, u in enumerate(users, 1):
        text += (
            f"{i}. 🆔 ID: <code>{u[0]}</code>\n"
            f"   👤 <b>{html.escape(str(u[1]))}</b>\n"
            f"   📞 Tel: {html.escape(str(u[2]))}\n"
            f"   🏫 Maktab: {html.escape(str(u[3]))}, Sinf: {html.escape(str(u[4]))}\n\n"
        )
        if len(text) > 3500:
            await message.answer(text, parse_mode="HTML")
            text = ""
    if text:
        await message.answer(text, parse_mode="HTML", reply_markup=admin_keyboard)


@router.message(F.text == "❌ Ro'yxatdan o'chirish")
async def adm_delete(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.set_state(DeleteUserState.waiting_for_id)
    await message.answer(
        "O'chirmoqchi bo'lgan foydalanuvchining <b>Telegram ID</b> raqamini kiriting:",
        reply_markup=cancel_keyboard,
        parse_mode="HTML",
    )


@router.message(DeleteUserState.waiting_for_id)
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
                "⚠️ Siz admin tomonidan tanlov ro'yxatidan o'chirildingiz. Qaytadan ro'yxatdan o'tish uchun /start ni bosing.",
                reply_markup=guest_keyboard,
            )
        except Exception:
            pass

        await message.answer(
            f"✅ ID {target_id} egasi ro'yxatdan muvaffaqiyatli o'chirildi.",
            reply_markup=admin_keyboard,
        )
    except (ValueError, AttributeError):
        await message.answer("❌ Noto'g'ri ID kiritildi. Faqat raqam kiriting.", reply_markup=admin_keyboard)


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


@router.callback_query(F.data == "add_ch")
async def add_channel_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await state.set_state(ChannelState.waiting_for_channel)
    await callback.message.answer(
        "Kanal username'ini yuboring (masalan: @kanal_nomi):",
        reply_markup=cancel_keyboard,
    )
    await callback.answer()


@router.callback_query(F.data == "del_ch")
async def delete_channel_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await state.set_state(ChannelState.waiting_for_channel)
    await callback.message.answer(
        "O'chirmoqchi bo'lgan kanal username'ini yuboring (masalan: @kanal_nomi):",
        reply_markup=cancel_keyboard,
    )
    await callback.answer()


@router.message(ChannelState.waiting_for_channel)
async def save_or_remove_channel(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    if not message.text:
        await message.answer("❌ Kanal username'ini matn ko'rinishida yuboring:")
        return

    ch = message.text.strip()
    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()

    cursor.execute("SELECT channel_username FROM channels WHERE channel_username = ?", (ch,))
    exists = cursor.fetchone()

    if exists:
        cursor.execute("DELETE FROM channels WHERE channel_username = ?", (ch,))
        conn.commit()
        msg = f"🗑 {ch} majburiy obunadan olib tashlandi."
    else:
        cursor.execute("INSERT OR IGNORE INTO channels (channel_username) VALUES (?)", (ch,))
        conn.commit()
        msg = f"✅ {ch} majburiy obunaga qo'shildi!"

    conn.close()
    await state.clear()
    await message.answer(msg, reply_markup=admin_keyboard)


# ==================== TO'LOV CHEKI VA RO'YXATDAN O'TISH ====================
@router.message(RegState.waiting_for_receipt, F.photo | F.document)
async def process_receipt(message: Message, state: FSMContext):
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
        "Admin chekingizni tasdiqlashini kuting. Tasdiqlangandan so'ng ro'yxatdan o'tishingiz mumkin.",
        reply_markup=guest_keyboard,
        parse_mode="HTML",
    )


@router.message(RegState.waiting_for_receipt)
async def invalid_receipt(message: Message):
    await message.answer(
        "❌ Iltimos, to'lov chekini <b>rasm (skrinshot)</b> yoki <b>fayl (PDF)</b> ko'rinishida yuboring!",
        parse_mode="HTML",
    )


@router.message(RegState.waiting_for_approval)
async def waiting_for_approval_msg(message: Message):
    await message.answer(
        "⏳ To'lov chekingiz hali admin tomonidan tekshirilmoqda. Tasdiqlanishini kuting..."
    )


@router.message(RegState.waiting_for_name)
async def process_name(message: Message, state: FSMContext):
    user = get_user(message.from_user.id)
    if not user or user[5] != "approved":
        await state.set_state(RegState.waiting_for_receipt)
        await message.answer(
            "⚠️ Avval to'lov chekini yuborib, admin tasdiqlashidan o'tishingiz kerak!\n\n"
            + build_payment_prompt(),
            parse_mode="HTML",
        )
        return

    if not message.text:
        await message.answer("❌ Iltimos, ism va familiyangizni matn ko'rinishida kiriting:")
        return
    await state.update_data(fullname=message.text.strip())
    await state.set_state(RegState.waiting_for_phone)
    await message.answer("Telefon raqamingizni kiriting (Faqat raqamlar, masalan: 998901234567):")


@router.message(RegState.waiting_for_phone)
async def process_phone(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().replace("+", "").isdigit():
        await message.answer("❌ Xato! Telefon raqam faqat raqamlardan iborat bo'lishi kerak. Qaytadan kiriting:")
        return

    await state.update_data(phone=message.text.strip())
    await state.set_state(RegState.waiting_for_school)
    await message.answer("Qaysi maktabda o'qiysiz? (Faqat maktab raqamini kiriting, masalan: 14):")


@router.message(RegState.waiting_for_school)
async def process_school(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
        await message.answer("❌ Xato! Maktab raqamini faqat sonlarda kiriting (masalan: 14):")
        return

    await state.update_data(school=message.text.strip())
    await state.set_state(RegState.waiting_for_grade)
    await message.answer("Nechanchi sinfda o'qiysiz? (Faqat sinf raqamini kiriting, masalan: 8):")


@router.message(RegState.waiting_for_grade)
async def process_grade(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
        await message.answer("❌ Xato! Sinf raqamini faqat sonlarda kiriting (masalan: 8):")
        return

    grade = message.text.strip()
    data = await state.get_data()
    user_id = message.from_user.id

    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT OR REPLACE INTO users (user_id, fullname, phone, school, grade, registered, payment_status)
        VALUES (?, ?, ?, ?, ?, 1, 'approved')
    """,
        (user_id, data["fullname"], data["phone"], data["school"], grade),
    )
    conn.commit()
    conn.close()

    await state.clear()
    await message.answer(
        "✅ Tabriklaymiz! Siz tanlovga muvaffaqiyatli ro'yxatdan o'tdingiz.",
        reply_markup=user_keyboard,
    )


# ==================== FOYDALANUVCHI MA'LUMOTLARINI TAHRIRLASH ====================
@router.callback_query(F.data == "edit_info")
async def edit_menu(callback: CallbackQuery):
    await callback.message.edit_text("Nimani tahrirlamoqchisiz?", reply_markup=edit_fields_keyboard())


@router.callback_query(F.data == "back_home")
async def back_home_handler(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    if not user:
        await callback.answer("Ma'lumot topilmadi!", show_alert=True)
        return
    await callback.message.edit_text(
        f"👤 Ism: {user[0]}\n📞 Tel: {user[1]}\n🏫 Maktab: {user[2]}\n🎓 Sinf: {user[3]}"
    )


@router.callback_query(F.data.startswith("edit_"))
async def edit_field_start(callback: CallbackQuery, state: FSMContext):
    field = callback.data.split("_")[1]
    await state.update_data(field_to_edit=field)
    await state.set_state(EditState.new_value)

    labels = {
        "fullname": "ism va familiyangizni",
        "phone": "telefon raqamingizni (faqat raqam)",
        "school": "maktab raqamingizni (faqat son)",
        "grade": "sinf raqamingizni (faqat son)",
    }
    await callback.message.answer(
        f"Yangi {labels.get(field, field)} kiriting:",
        reply_markup=cancel_keyboard,
    )
    await callback.answer()


@router.message(EditState.new_value)
async def save_new_value(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("❌ Iltimos, matn kiriting:")
        return

    data = await state.get_data()
    field = data["field_to_edit"]
    user_id = message.from_user.id
    val = message.text.strip()

    if field == "phone" and not val.replace("+", "").isdigit():
        await message.answer("❌ Xato! Telefon raqam faqat raqamlardan iborat bo'lishi kerak. Qaytadan kiriting:")
        return
    elif field in ["school", "grade"] and not val.isdigit():
        await message.answer("❌ Xato! Bu maydon faqat sonlardan iborat bo'lishi kerak. Qaytadan kiriting:")
        return

    mapping = {
        "fullname": "fullname",
        "phone": "phone",
        "school": "school",
        "grade": "grade",
    }
    db_field = mapping.get(field)

    conn = sqlite3.connect("kitobxon.db")
    cursor = conn.cursor()
    cursor.execute(f"UPDATE users SET {db_field} = ? WHERE user_id = ?", (val, user_id))
    conn.commit()
    conn.close()

    await state.clear()
    await message.answer("✅ Ma'lumotlaringiz muvaffaqiyatli yangilandi!", reply_markup=user_keyboard)


# ==================== RENDER WEB SERVER (LIVE HOLAT) ====================
async def health_check(request):
    return web.Response(text="Ro'yxat Bot is Live and Running on Render!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()

    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Web server {port}-portda ishga tushdi (Render Live holatda)...")


async def main():
    init_db()
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
