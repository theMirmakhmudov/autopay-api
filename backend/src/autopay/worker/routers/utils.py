from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichMessage,
    RichTextCustomEmoji,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from autopay.core.config import settings
from autopay.worker.i18n import DEFAULT_LANGUAGE, t

EMOJIS = {
    "stop": "5395695537687123235",
    "sad": "5366116089329646883",
    "warning": "5420323339723881652",
    "halt": "5283283384418707920",
    "cross": "5800887979366944343",
    "check": "5427009714745517609",
    "party": "5461151367559121950",
    "rocket": "5363945077850799577",
    "money": "5350452584119279096",
    "bank": "5264895611517300926",
    "stats": "5431577498364158238",
    "chart": "5431736674147114227",
    "lock": "5472308992514464048",
    "key": "5330115548900501467",
    "shield": "5251203410396458957",
    "id": "5422683699130933153",
    "phone": "5465169893580086142",
    "numbers": "5377624166436445368",
    "green_circle": "5981066684977384749",
    "red_circle": "5981335554225081686",
    "trash": "5775903905498010383",
    "globe": "5999317873623831250",
    "email_send": "5406631276042002796",
    "email_recv": "5253742260054409879",
    "memo": "5373251851074415873",
    "megaphone": "5424818078833715060",
    "group": "5372926953978341366",
    "person": "5373012449597335010",
    "calendar": "5431897022456145283",
    "plus": "5226945370684140473",
}

def e(name: str, fallback: str) -> str:
    eid = EMOJIS.get(name)
    if not eid:
        return fallback
    return f"![{fallback}](tg://emoji?id={eid})"

def rich_e(name: str, fallback: str):
    eid = EMOJIS.get(name)
    if eid:
        return RichTextCustomEmoji(custom_emoji_id=eid, alternative_text=fallback)
    return fallback

def is_admin(user_id: int) -> bool:
    if not settings.ADMIN_TELEGRAM_IDS:
        return False
    admin_ids = [
        int(x.strip()) for x in settings.ADMIN_TELEGRAM_IDS.split(",") if x.strip().isdigit()
    ]
    return user_id in admin_ids

def get_admin_keyboard(lang: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text=t("btn_stats", lang),
            callback_data="admin_stats",
            icon_custom_emoji_id=EMOJIS["stats"],
        ),
        InlineKeyboardButton(
            text=t("btn_merchants", lang),
            callback_data="admin_merchants",
            icon_custom_emoji_id=EMOJIS["group"],
        ),
    )
    builder.row(
        InlineKeyboardButton(
            text=t("btn_revenue", lang),
            callback_data="admin_revenue",
            icon_custom_emoji_id=EMOJIS["money"],
        ),
        InlineKeyboardButton(
            text=t("btn_recent", lang),
            callback_data="admin_recent",
            icon_custom_emoji_id=EMOJIS["chart"],
        ),
    )
    builder.row(
        InlineKeyboardButton(
            text=t("btn_errors", lang),
            callback_data="admin_errors",
            icon_custom_emoji_id=EMOJIS["warning"],
        ),
        InlineKeyboardButton(
            text=t("btn_broadcast", lang),
            callback_data="admin_broadcast",
            icon_custom_emoji_id=EMOJIS["megaphone"],
        ),
    )
    builder.row(
        InlineKeyboardButton(
            text=t("btn_view_all_payments", lang),
            callback_data="admin_payments_0",
            icon_custom_emoji_id=EMOJIS["stats"],
        )
    )
    builder.row(
        InlineKeyboardButton(
            text=t("btn_add_merchant", lang),
            callback_data="admin_add_merchant",
            icon_custom_emoji_id=EMOJIS["plus"],
        ),
        InlineKeyboardButton(
            text=t("btn_close", lang),
            callback_data="admin_close",
            icon_custom_emoji_id=EMOJIS["cross"],
        ),
    )
    return InlineKeyboardMarkup(inline_keyboard=builder.export())


async def _safe_edit_rich(
    message: Any,
    rich_message: InputRichMessage,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if message is None:
        return
    try:
        await message.edit_text(rich_message=rich_message, reply_markup=reply_markup)
    except TelegramBadRequest as ex:
        if "message is not modified" not in str(ex).lower():
            raise
