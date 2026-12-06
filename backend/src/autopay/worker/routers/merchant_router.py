import logging
import time

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InputRichMessage, Message
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from autopay.core.config import settings
from autopay.core.database import SessionLocal
from autopay.core.encryption import encrypt_session
from autopay.core.security import validate_webhook_url
from autopay.services.merchant_service import MerchantService
from autopay.worker.routers.utils import e, get_admin_keyboard, is_admin

logger = logging.getLogger(__name__)

router = Router()

# We will share this dictionary with the main module or keep it here
user_states: dict[int, dict] = {}
AUTH_STATE_TTL_SECONDS = 600


class AuthFlow(StatesGroup):
    AWAITING_PHONE = State()
    AWAITING_CODE = State()
    AWAITING_2FA = State()


def get_services():
    db = SessionLocal()
    return MerchantService(db), db


async def _prune_stale_user_states():
    now = time.monotonic()
    stale_ids = [
        uid
        for uid, data in list(user_states.items())
        if now - data.get("created_at", now) > AUTH_STATE_TTL_SECONDS
    ]
    for uid in stale_ids:
        data = user_states.pop(uid, {})
        tc = data.get("temp_client")
        if tc and tc.is_connected():
            await tc.disconnect()


async def _cleanup_state(user_id: int, state: FSMContext):
    await state.clear()
    state_data = user_states.pop(user_id, {})
    tc = state_data.get("temp_client")
    if tc and tc.is_connected():
        await tc.disconnect()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await _cleanup_state(message.from_user.id, state)  # type: ignore
    if is_admin(message.from_user.id):  # type: ignore
        await message.answer_rich(
            rich_message=InputRichMessage(markdown=f"**{e('shield', '🛡️')} Admin Control Panel**"),
            reply_markup=get_admin_keyboard(),
        )
    else:
        merchant_service, db = get_services()
        try:
            is_allowed = merchant_service.is_allowed_merchant(message.from_user.id) # type: ignore
        finally:
            db.close()

        if not is_allowed:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=f"""{e("cross", "❌")} **Access Denied.**

You are not an authorized merchant. Please contact the administrator."""
                )
            )
            return
        await state.set_state(AuthFlow.AWAITING_PHONE)
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown="""**👋 Welcome to Auto Payment Gateway!**

Send your Uzbek phone number to link your account:
Example: `+998901234567`"""
            )
        )


@router.message(Command("credentials"))
async def cmd_credentials(message: Message):
    merchant_service, db = get_services()
    try:
        merchant = merchant_service.get_merchant_by_telegram_id(message.from_user.id) # type: ignore

        if not merchant:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=f"""{e("warning", "⚠️")} **Tizimga ulanmagansiz!**
Iltimos, /start orqali ulaning."""
                )
            )
            return

        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"""**{e("lock", "🔐")} Your Credentials**

**{e("id", "🆔")} Merchant ID:** `{merchant.id}`
**{e("shield", "🛡️")} Webhook Secret:** `{merchant.webhook_secret}`
**{e("globe", "🌐")} Webhook URL:** `{merchant.webhook_url or "Not Set"}`

{e("warning", "⚠️")} *Note: API Key is mathematically hashed. Contact admin to reset.*"""
            )
        )
    finally:
        db.close()


@router.message(Command("setcard"))
async def cmd_setcard(message: Message):
    if not message.text:
        return
    parts = message.text.split(" ", 1)
    if len(parts) < 2:
        await message.answer_rich(rich_message=InputRichMessage(markdown="Usage: /setcard *4183"))
        return
    mask = parts[1].strip()
    mask_digits = mask.replace("*", "").strip()
    if not mask_digits.isdigit() or len(mask_digits) != 4:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"""{e("warning", "⚠️")} **Noto'g'ri format!**
Iltimos, kartaning oxirgi 4 raqamini kiriting."""
            )
        )
        return

    merchant_service, db = get_services()
    try:
        success = merchant_service.set_receiving_card_mask(message.from_user.id, mask) # type: ignore
        if success:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=f"""💳 **Muvaffaqiyatli saqlandi!**
Karta filtri: `{mask}` etib belgilandi."""
                )
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=f"{e('sad', '😔')} **Afsuski!** Sizning profilingiz topilmadi."
                )
            )
    finally:
        db.close()


@router.message(Command("unsetcard"))
async def cmd_unsetcard(message: Message):
    merchant_service, db = get_services()
    try:
        success = merchant_service.unset_receiving_card_mask(message.from_user.id) # type: ignore
        if success:
            await message.answer_rich(
                rich_message=InputRichMessage(markdown=f"{e('trash', '🗑️')} **Karta filtri o'chirildi!**")
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=f"{e('sad', '😔')} **Siz tizimdan ro'yxatdan o'tmagansiz.**"
                )
            )
    finally:
        db.close()


@router.message(Command("setwebhook"))
async def cmd_setwebhook(message: Message):
    if not message.text:
        return
    parts = message.text.split(" ", 1)
    if len(parts) < 2:
        await message.answer_rich(
            rich_message=InputRichMessage(markdown="Usage: /setwebhook https://...")
        )
        return
    url = parts[1].strip()
    is_valid, reason = validate_webhook_url(url)
    if not is_valid:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('globe', '🌐')} **Noto'g'ri Webhook manzili!**\n{reason}"
            )
        )
        return

    merchant_service, db = get_services()
    try:
        success = merchant_service.set_webhook_url(message.from_user.id, url) # type: ignore
        if success:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=f"""{e("rocket", "🚀")} **Webhook saqlandi:**
`{url}`"""
                )
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(markdown=f"{e('sad', '😔')} **Tizimga ulanmagansiz.**")
            )
    finally:
        db.close()


@router.message(Command("disconnect"))
async def cmd_disconnect(message: Message):
    merchant_service, db = get_services()
    try:
        merchant_id = merchant_service.disconnect_merchant(message.from_user.id) # type: ignore

        if merchant_id:
            import autopay.worker.aiogram_bot as main_bot
            if main_bot._client_manager:
                await main_bot._client_manager.stop_client(merchant_id)

            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown="""🔌 **Sessiya to'xtatildi!**
Bot endi SMS xabarlaringizni o'qimaydi."""
                )
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=f"{e('warning', '⚠️')} **Siz tizimga ulanmagansiz!**"
                )
            )
    finally:
        db.close()


@router.message(AuthFlow.AWAITING_PHONE)
async def process_phone(message: Message, state: FSMContext):
    if not message.text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"""{e("phone", "📱")} **Telefon raqam noto'g'ri!**
Format: `+998901234567`"""
            )
        )
        return
    text = message.text.strip()
    if not text.startswith("+") or len(text) < 10:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"""{e("phone", "📱")} **Telefon raqam noto'g'ri!**
Format: `+998901234567`"""
            )
        )
        return
    await _prune_stale_user_states()
    await message.answer_rich(
        rich_message=InputRichMessage(
            markdown=f"{e('email_send', '📨')} **Tasdiqlash kodi yuborilmoqda...**"
        )
    )
    temp_client = TelegramClient(StringSession(), settings.TELEGRAM_API_ID, settings.TELEGRAM_API_HASH)
    await temp_client.connect()
    try:
        sent = await temp_client.send_code_request(text)
        user_states[message.from_user.id] = {  # type: ignore
            "temp_client": temp_client,
            "created_at": time.monotonic(),
        }
        await state.update_data(phone=text, phone_code_hash=sent.phone_code_hash)
        await state.set_state(AuthFlow.AWAITING_CODE)
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"""{e("email_recv", "📩")} Code sent! Reply with:
`CODE 12345`"""
            )
        )
    except Exception as ex:
        logger.error(f"send_code_request failed: {ex}")
        if temp_client.is_connected():
            await temp_client.disconnect()
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('cross', '❌')} Kod yuborishda xatolik yuz berdi. /start orqali qayta urinib ko'ring."
            )
        )
        await _cleanup_state(message.from_user.id, state)  # type: ignore


@router.message(AuthFlow.AWAITING_CODE)
async def process_code(message: Message, state: FSMContext):
    if not message.text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"""{e("warning", "⚠️")} **Format:**
`CODE 12345`"""
            )
        )
        return
    text = message.text.strip().upper()
    if not text.startswith("CODE "):
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"""{e("warning", "⚠️")} **Format:**
`CODE 12345`"""
            )
        )
        return
    code = text.split(" ", 1)[1].strip()
    data = await state.get_data()
    phone = data["phone"]
    phone_code_hash = data["phone_code_hash"]
    udata = user_states.get(message.from_user.id, {})  # type: ignore
    temp_client: TelegramClient = udata.get("temp_client")
    if not temp_client:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('cross', '❌')} Xatolik: Sessiya topilmadi. /start"
            )
        )
        await state.clear()
        return
    try:
        await temp_client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        await _finish_login(message, temp_client, phone, state)
    except SessionPasswordNeededError:
        await state.set_state(AuthFlow.AWAITING_2FA)
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('lock', '🔐')} Ikki bosqichli parol o'rnatilgan. Parolni yuboring:"
            )
        )
    except Exception as ex:
        logger.error(f"sign_in failed: {ex}")
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('cross', '❌')} **Ulanishda xatolik yuz berdi.** /start orqali qayta urinib ko'ring."
            )
        )
        await _cleanup_state(message.from_user.id, state)  # type: ignore


@router.message(AuthFlow.AWAITING_2FA)
async def process_2fa(message: Message, state: FSMContext):
    if not message.text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('lock', '🔐')} Iltimos, parolni matn ko'rinishida yuboring."
            )
        )
        return
    password = message.text.strip()
    try:
        await message.delete()
    except Exception as ex:
        logger.debug(f"Could not delete 2FA password message: {ex}")
    data = await state.get_data()
    phone = data["phone"]
    udata = user_states.get(message.from_user.id, {})  # type: ignore
    temp_client: TelegramClient = udata.get("temp_client")
    if not temp_client:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('cross', '❌')} Xatolik: Sessiya topilmadi. /start"
            )
        )
        await state.clear()
        return
    try:
        await temp_client.sign_in(password=password)
        await _finish_login(message, temp_client, phone, state)
    except Exception as ex:
        logger.error(f"sign_in 2fa failed: {ex}")
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=f"{e('cross', '❌')} **2FA paroli noto'g'ri yoki xatolik yuz berdi.** /start orqali qayta urinib ko'ring."
            )
        )
        await _cleanup_state(message.from_user.id, state)  # type: ignore


async def _finish_login(
    message: Message, temp_client: TelegramClient, phone: str, state: FSMContext
):
    session_string = temp_client.session.save()
    encrypted_session = encrypt_session(session_string)

    merchant_service, db = get_services()
    try:
        merchant, is_new, raw_api_key = merchant_service.update_merchant_session(
            message.from_user.id, # type: ignore
            phone,
            encrypted_session
        )
        merchant_id = merchant.id
        raw_key_to_show = raw_api_key if is_new else "********"
        db.refresh(merchant)
        db.expunge(merchant)
    finally:
        db.close()

    await temp_client.disconnect()
    await state.clear()
    user_states.pop(message.from_user.id, None)  # type: ignore

    import autopay.worker.aiogram_bot as main_bot
    if main_bot._client_manager:
        await main_bot._client_manager.start_client(merchant)

    msg = f"{e('party', '🎉')} **Ajoyib! Hisobingiz ulandi.**\n\n"
    msg += f"{e('id', '🆔')} **Merchant ID:** `{merchant_id}`\n"
    if is_new:
        msg += f"{e('key', '🔑')} **API Kalit:** `{raw_key_to_show}`\n\n"
        msg += f"{e('warning', '⚠️')} *API Kalitni hoziroq saqlab oling. Boshqa ko'rsatilmaydi!*\n"
    await message.answer_rich(rich_message=InputRichMessage(markdown=msg))
