import logging
import re
import time
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichMessage,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from telethon import TelegramClient
from telethon.errors import (
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

from autopay.core.config import settings
from autopay.core.database import SessionLocal
from autopay.core.encryption import decrypt_webhook_secret, encrypt_session
from autopay.core.security import validate_webhook_url_async
from autopay.services.merchant_service import MerchantService
from autopay.worker.i18n import (
    DEFAULT_LANGUAGE,
    LANGUAGE_PICKER_PROMPT,
    SUPPORTED_LANGUAGES,
    get_language_keyboard,
    get_user_lang,
    set_user_lang,
    t,
)
from autopay.worker.routers.utils import _safe_edit_rich, e, get_admin_keyboard, is_admin

logger = logging.getLogger(__name__)

router = Router()

# We will share this dictionary with the main module or keep it here
user_states: dict[int, dict] = {}
AUTH_STATE_TTL_SECONDS = 600
_CARD_MASK_PATTERN = re.compile(r"^\*?\d{4}$")


class AuthFlow(StatesGroup):
    AWAITING_PHONE = State()
    AWAITING_CODE = State()
    AWAITING_2FA = State()


def get_services():
    db = SessionLocal()
    return MerchantService(db), db


def _is_private_chat(message: Any) -> bool:
    chat = getattr(message, "chat", None)
    if chat is None:
        return True
    return getattr(chat, "type", "private") == "private"


def _extract_login_code(raw_text: str) -> str:
    return re.sub(r"\D", "", raw_text)


def _get_keypad_backup_markup(lang: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_keypad_backup", lang), callback_data="auth_open_keypad"
                )
            ]
        ]
    )


def _build_keypad_markup(lang: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in (("1", "2", "3"), ("4", "5", "6"), ("7", "8", "9")):
        builder.row(
            *[InlineKeyboardButton(text=d, callback_data=f"auth_kp_{d}") for d in row]
        )
    builder.row(
        InlineKeyboardButton(text="⌫", callback_data="auth_kp_back"),
        InlineKeyboardButton(text="0", callback_data="auth_kp_0"),
        InlineKeyboardButton(text="✅", callback_data="auth_kp_submit"),
    )
    builder.row(
        InlineKeyboardButton(text=t("btn_keypad_clear", lang), callback_data="auth_kp_clear"),
        InlineKeyboardButton(text=t("btn_keypad_cancel", lang), callback_data="auth_kp_cancel"),
    )
    return InlineKeyboardMarkup(inline_keyboard=builder.export())


def _format_keypad_prompt(
    entered: str, lang: str = DEFAULT_LANGUAGE, note: str | None = None
) -> str:
    slots = list(entered) + ["•"] * max(0, 5 - len(entered))
    code_display = " ".join(slots)
    lines = [t("keypad_title", lang)]
    if note:
        lines.append(note)
    lines.append(t("keypad_code_line", lang, code=code_display))
    lines.append(t("keypad_hint", lang))
    return "\n\n".join(lines)


async def _send_or_edit_rich(
    target: Any,
    rich_message: InputRichMessage,
    via_keypad: bool,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if via_keypad:
        await _safe_edit_rich(target, rich_message, reply_markup=reply_markup)
    else:
        await target.answer_rich(rich_message=rich_message, reply_markup=reply_markup)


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
    if not _is_private_chat(message) or not message.from_user:
        return
    await _cleanup_state(message.from_user.id, state)
    await message.answer_rich(
        rich_message=InputRichMessage(markdown=LANGUAGE_PICKER_PROMPT),
        reply_markup=get_language_keyboard(prefix="lang_start_"),
    )


@router.callback_query(F.data.startswith("lang_start_"))
async def cb_start_language(query: CallbackQuery, state: FSMContext):
    user_id = query.from_user.id
    lang = (query.data or "").removeprefix("lang_start_")
    if lang not in SUPPORTED_LANGUAGES:
        await query.answer()
        return
    set_user_lang(user_id, lang)
    await query.answer()

    if is_admin(user_id):
        await _safe_edit_rich(
            query.message,
            InputRichMessage(markdown=t("admin_panel_title", lang, icon=e("shield", "🛡️"))),
            reply_markup=get_admin_keyboard(lang),
        )
        return

    merchant_service, db = get_services()
    try:
        is_allowed = merchant_service.is_allowed_merchant(user_id)
    finally:
        db.close()

    if not is_allowed:
        await _safe_edit_rich(
            query.message,
            InputRichMessage(markdown=t("access_denied", lang, icon=e("cross", "❌"))),
        )
        return

    await state.set_state(AuthFlow.AWAITING_PHONE)
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=t("merchant_welcome_phone", lang)),
    )


@router.message(Command("language"))
async def cmd_language(message: Message):
    if not _is_private_chat(message):
        return
    await message.answer_rich(
        rich_message=InputRichMessage(markdown=LANGUAGE_PICKER_PROMPT),
        reply_markup=get_language_keyboard(prefix="lang_pick_"),
    )


@router.callback_query(F.data.startswith("lang_pick_"))
async def cb_pick_language(query: CallbackQuery):
    user_id = query.from_user.id
    lang = (query.data or "").removeprefix("lang_pick_")
    if lang not in SUPPORTED_LANGUAGES:
        await query.answer()
        return
    set_user_lang(user_id, lang)
    await query.answer()
    markup = get_admin_keyboard(lang) if is_admin(user_id) else None
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=t("language_updated", lang, icon=e("check", "✅"))),
        reply_markup=markup,
    )


@router.message(Command("credentials"))
async def cmd_credentials(message: Message):
    if not _is_private_chat(message) or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)
    merchant_service, db = get_services()
    try:
        merchant = merchant_service.get_merchant_by_telegram_id(user_id)

        if not merchant or merchant.is_banned:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("not_connected_start", lang, icon=e("warning", "⚠️"))
                )
            )
            return

        plain_webhook_secret = decrypt_webhook_secret(merchant.webhook_secret)
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t(
                    "credentials_body",
                    lang,
                    lock=e("lock", "🔐"),
                    id=e("id", "🆔"),
                    shield=e("shield", "🛡️"),
                    globe=e("globe", "🌐"),
                    warning=e("warning", "⚠️"),
                    merchant_id=merchant.id,
                    webhook_secret=plain_webhook_secret,
                    webhook_url=merchant.webhook_url or t("not_set", lang),
                )
            )
        )
    finally:
        db.close()


@router.message(Command("setcard"))
async def cmd_setcard(message: Message):
    if not _is_private_chat(message) or not message.text or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)
    parts = message.text.split(" ", 1)
    if len(parts) < 2:
        await message.answer_rich(
            rich_message=InputRichMessage(markdown=t("setcard_usage", lang))
        )
        return
    raw_mask = parts[1].strip()
    if not _CARD_MASK_PATTERN.fullmatch(raw_mask):
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("setcard_invalid", lang, icon=e("warning", "⚠️"))
            )
        )
        return
    normalized_mask = f"*{raw_mask.lstrip('*')}"

    merchant_service, db = get_services()
    try:
        success = merchant_service.set_receiving_card_mask(user_id, normalized_mask)
        if success:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("setcard_saved", lang, mask=normalized_mask)
                )
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("profile_not_found", lang, icon=e("sad", "😔"))
                )
            )
    finally:
        db.close()


@router.message(Command("unsetcard"))
async def cmd_unsetcard(message: Message):
    if not _is_private_chat(message) or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)
    merchant_service, db = get_services()
    try:
        success = merchant_service.unset_receiving_card_mask(user_id)
        if success:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("unsetcard_done", lang, icon=e("trash", "🗑️"))
                )
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("not_registered", lang, icon=e("sad", "😔"))
                )
            )
    finally:
        db.close()


@router.message(Command("setwebhook"))
async def cmd_setwebhook(message: Message):
    if not _is_private_chat(message) or not message.text or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)

    # Authorize merchant BEFORE performing any DNS/URL validation so unauthenticated
    # or banned users cannot probe internal DNS or block the worker loop.
    merchant_service, db = get_services()
    try:
        merchant = merchant_service.get_merchant_by_telegram_id(user_id)
        if not merchant or merchant.is_banned:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("not_connected_short", lang, icon=e("sad", "😔"))
                )
            )
            return
    finally:
        db.close()

    parts = message.text.split(" ", 1)
    if len(parts) < 2:
        await message.answer_rich(
            rich_message=InputRichMessage(markdown=t("setwebhook_usage", lang))
        )
        return
    url = parts[1].strip()
    is_valid, reason = await validate_webhook_url_async(url)
    if not is_valid:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t(
                    "setwebhook_invalid", lang, icon=e("globe", "🌐"), reason=reason
                )
            )
        )
        return

    merchant_service, db = get_services()
    try:
        success = merchant_service.set_webhook_url(user_id, url)
        if success:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("setwebhook_saved", lang, icon=e("rocket", "🚀"), url=url)
                )
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("not_connected_short", lang, icon=e("sad", "😔"))
                )
            )
    finally:
        db.close()


@router.message(Command("disconnect"))
async def cmd_disconnect(message: Message):
    if not _is_private_chat(message) or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)
    merchant_service, db = get_services()
    try:
        merchant_id = merchant_service.disconnect_merchant(user_id)

        if merchant_id:
            import autopay.worker.aiogram_bot as main_bot

            if main_bot._client_manager:
                await main_bot._client_manager.stop_client(merchant_id)

            await message.answer_rich(
                rich_message=InputRichMessage(markdown=t("disconnect_done", lang))
            )
        else:
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("not_connected_short", lang, icon=e("warning", "⚠️"))
                )
            )
    finally:
        db.close()


@router.message(AuthFlow.AWAITING_PHONE)
async def process_phone(message: Message, state: FSMContext):
    if not _is_private_chat(message) or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)

    merchant_service, db = get_services()
    try:
        is_allowed = is_admin(user_id) or merchant_service.is_allowed_merchant(user_id)
    finally:
        db.close()

    if not is_allowed:
        await _cleanup_state(user_id, state)
        await message.answer_rich(
            rich_message=InputRichMessage(markdown=t("access_denied", lang, icon=e("cross", "❌")))
        )
        return

    if not message.text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("phone_invalid", lang, icon=e("phone", "📱"))
            )
        )
        return
    text = message.text.strip()
    if not text.startswith("+") or len(text) < 10:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("phone_invalid", lang, icon=e("phone", "📱"))
            )
        )
        return
    await _prune_stale_user_states()

    # Clean up any prior pending Telethon client for this user before creating a new one
    prev_state = user_states.pop(user_id, None)
    if prev_state:
        prev_client = prev_state.get("temp_client")
        if prev_client and prev_client.is_connected():
            await prev_client.disconnect()

    await message.answer_rich(
        rich_message=InputRichMessage(
            markdown=t("sending_code", lang, icon=e("email_send", "📨"))
        )
    )
    temp_client = TelegramClient(
        StringSession(), settings.TELEGRAM_API_ID, settings.TELEGRAM_API_HASH
    )
    await temp_client.connect()
    try:
        sent = await temp_client.send_code_request(text)
        user_states[user_id] = {
            "temp_client": temp_client,
            "created_at": time.monotonic(),
        }
        await state.update_data(phone=text, phone_code_hash=sent.phone_code_hash, keypad_code="")
        await state.set_state(AuthFlow.AWAITING_CODE)
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("code_sent_prompt", lang, icon=e("email_recv", "📩"))
            ),
            reply_markup=_get_keypad_backup_markup(lang),
        )
    except Exception as ex:
        logger.error(f"send_code_request failed: {ex}")
        if temp_client.is_connected():
            await temp_client.disconnect()
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("code_send_error", lang, icon=e("cross", "❌"))
            )
        )
        await _cleanup_state(user_id, state)


async def _attempt_sign_in(
    reply_target: Any,
    user_id: int,
    code: str,
    state: FSMContext,
    via_keypad: bool = False,
) -> None:
    lang = get_user_lang(user_id)
    data = await state.get_data()
    phone = data.get("phone")
    phone_code_hash = data.get("phone_code_hash")
    udata = user_states.get(user_id, {})
    temp_client: TelegramClient | None = udata.get("temp_client")
    if not temp_client or not phone or not phone_code_hash:
        await _send_or_edit_rich(
            reply_target,
            InputRichMessage(
                markdown=t("session_not_found", lang, icon=e("cross", "❌"))
            ),
            via_keypad,
        )
        await state.clear()
        user_states.pop(user_id, None)
        return
    try:
        await temp_client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        await _finish_login(reply_target, temp_client, phone, state, user_id=user_id)
    except SessionPasswordNeededError:
        await state.set_state(AuthFlow.AWAITING_2FA)
        await _send_or_edit_rich(
            reply_target,
            InputRichMessage(markdown=t("ask_2fa", lang, icon=e("lock", "🔐"))),
            via_keypad,
        )
    except PhoneCodeInvalidError:
        await state.update_data(keypad_code="")
        if via_keypad:
            await _safe_edit_rich(
                reply_target,
                InputRichMessage(
                    markdown=_format_keypad_prompt(
                        "",
                        lang=lang,
                        note=t("code_invalid_keypad", lang, icon=e("warning", "⚠️")),
                    )
                ),
                reply_markup=_build_keypad_markup(lang),
            )
        else:
            await reply_target.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("code_invalid_retry", lang, icon=e("warning", "⚠️"))
                ),
                reply_markup=_get_keypad_backup_markup(lang),
            )
    except PhoneCodeExpiredError:
        await _cleanup_state(user_id, state)
        await _send_or_edit_rich(
            reply_target,
            InputRichMessage(
                markdown=t("code_expired_blocked", lang, icon=e("cross", "❌"))
            ),
            via_keypad,
        )
    except Exception as ex:
        logger.error(f"sign_in failed: {ex}")
        await _cleanup_state(user_id, state)
        await _send_or_edit_rich(
            reply_target,
            InputRichMessage(
                markdown=t("sign_in_failed", lang, icon=e("cross", "❌"))
            ),
            via_keypad,
        )


@router.message(AuthFlow.AWAITING_CODE)
async def process_code(message: Message, state: FSMContext):
    if not _is_private_chat(message) or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)
    code = _extract_login_code(message.text or "")
    if not (5 <= len(code) <= 6):
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("code_format_hint", lang, icon=e("warning", "⚠️"))
            ),
            reply_markup=_get_keypad_backup_markup(lang),
        )
        return
    await _attempt_sign_in(
        message,
        user_id,
        code,
        state,
        via_keypad=False,
    )


@router.callback_query(F.data == "auth_open_keypad")
async def cb_open_keypad(query: CallbackQuery, state: FSMContext):
    user_id = query.from_user.id
    lang = get_user_lang(user_id)
    current_state = await state.get_state()
    if current_state != AuthFlow.AWAITING_CODE.state or user_id not in user_states:
        await query.answer(t("session_expired_alert", lang), show_alert=True)
        await _cleanup_state(user_id, state)
        await _safe_edit_rich(
            query.message,
            InputRichMessage(
                markdown=t("session_expired_msg", lang, icon=e("cross", "❌"))
            ),
        )
        return
    await query.answer()
    entered = str((await state.get_data()).get("keypad_code", ""))
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=_format_keypad_prompt(entered, lang=lang)),
        reply_markup=_build_keypad_markup(lang),
    )


@router.callback_query(F.data.startswith("auth_kp_"))
async def cb_keypad_action(query: CallbackQuery, state: FSMContext):
    user_id = query.from_user.id
    lang = get_user_lang(user_id)
    current_state = await state.get_state()
    if current_state != AuthFlow.AWAITING_CODE.state or user_id not in user_states:
        await query.answer(t("session_expired_alert", lang), show_alert=True)
        await _cleanup_state(user_id, state)
        return

    action = (query.data or "").removeprefix("auth_kp_")
    entered = str((await state.get_data()).get("keypad_code", ""))

    if action == "cancel":
        await query.answer()
        await _cleanup_state(user_id, state)
        await _safe_edit_rich(
            query.message,
            InputRichMessage(
                markdown=t("keypad_cancelled", lang, icon=e("cross", "❌"))
            ),
        )
        return

    if action == "clear":
        await query.answer()
        await state.update_data(keypad_code="")
        await _safe_edit_rich(
            query.message,
            InputRichMessage(markdown=_format_keypad_prompt("", lang=lang)),
            reply_markup=_build_keypad_markup(lang),
        )
        return

    if action == "back":
        await query.answer()
        entered = entered[:-1]
        await state.update_data(keypad_code=entered)
        await _safe_edit_rich(
            query.message,
            InputRichMessage(markdown=_format_keypad_prompt(entered, lang=lang)),
            reply_markup=_build_keypad_markup(lang),
        )
        return

    if action == "submit":
        if len(entered) < 5:
            await query.answer(t("keypad_enter_5_alert", lang), show_alert=True)
            return
        await query.answer()
        await _safe_edit_rich(
            query.message,
            InputRichMessage(markdown=t("keypad_verifying", lang)),
        )
        await _attempt_sign_in(query.message, user_id, entered, state, via_keypad=True)
        return

    if action.isdigit() and len(action) == 1:
        await query.answer()
        if len(entered) < 6:
            entered += action
            await state.update_data(keypad_code=entered)
        if len(entered) == 5:
            await _safe_edit_rich(
                query.message,
                InputRichMessage(markdown=t("keypad_verifying", lang)),
            )
            await _attempt_sign_in(query.message, user_id, entered, state, via_keypad=True)
            return
        await _safe_edit_rich(
            query.message,
            InputRichMessage(markdown=_format_keypad_prompt(entered, lang=lang)),
            reply_markup=_build_keypad_markup(lang),
        )
        return

    await query.answer()


@router.message(AuthFlow.AWAITING_2FA)
async def process_2fa(message: Message, state: FSMContext):
    if not _is_private_chat(message) or not message.from_user:
        return
    user_id = message.from_user.id
    lang = get_user_lang(user_id)
    if not message.text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("ask_2fa_text_only", lang, icon=e("lock", "🔐"))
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
    udata = user_states.get(user_id, {})
    temp_client: TelegramClient | None = udata.get("temp_client")
    if not temp_client:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("session_not_found", lang, icon=e("cross", "❌"))
            )
        )
        await state.clear()
        return
    try:
        await temp_client.sign_in(password=password)
        await _finish_login(message, temp_client, phone, state, user_id=user_id)
    except Exception as ex:
        logger.error(f"sign_in 2fa failed: {ex}")
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("sign_in_2fa_failed", lang, icon=e("cross", "❌"))
            )
        )
        await _cleanup_state(user_id, state)


async def _finish_login(
    message: Any,
    temp_client: TelegramClient,
    phone: str,
    state: FSMContext,
    user_id: int | None = None,
):
    uid = user_id if user_id is not None else message.from_user.id
    lang = get_user_lang(uid)
    session_string = temp_client.session.save()
    encrypted_session = encrypt_session(session_string)

    merchant_service, db = get_services()
    try:
        try:
            merchant, is_new, raw_api_key = merchant_service.update_merchant_session(
                uid,
                phone,
                encrypted_session,
            )
        except PermissionError:
            await temp_client.disconnect()
            await state.clear()
            user_states.pop(uid, None)
            await message.answer_rich(
                rich_message=InputRichMessage(
                    markdown=t("access_denied", lang, icon=e("cross", "❌"))
                )
            )
            return
        merchant_id = str(merchant.id)
        raw_key_to_show = raw_api_key if is_new else "********"
        db.refresh(merchant)
        db.expunge(merchant)
    finally:
        db.close()

    await temp_client.disconnect()
    await state.clear()
    user_states.pop(uid, None)

    import autopay.worker.aiogram_bot as main_bot

    if main_bot._client_manager:
        if hasattr(main_bot._client_manager, "stop_client"):
            await main_bot._client_manager.stop_client(merchant_id)
        await main_bot._client_manager.start_client(merchant)

    msg = f"{t('login_success_header', lang, icon=e('party', '🎉'))}\n\n"
    msg += f"{t('login_merchant_id', lang, icon=e('id', '🆔'), merchant_id=merchant_id)}\n"
    if is_new:
        msg += f"{t('login_api_key', lang, icon=e('key', '🔑'), api_key=raw_key_to_show)}\n\n"
        msg += f"{t('login_api_key_warning', lang, icon=e('warning', '⚠️'))}\n"
    await message.answer_rich(rich_message=InputRichMessage(markdown=msg))
