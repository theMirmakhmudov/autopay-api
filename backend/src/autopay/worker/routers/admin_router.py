import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichBlockDetails,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichBlockUnion,
    InputRichMessage,
    Message,
    RichBlockTableCell,
    RichTextBold,
    RichTextItalic,
)

from autopay.core.database import SessionLocal
from autopay.services.merchant_service import MerchantService
from autopay.services.payment_service import PaymentService
from autopay.worker.i18n import DEFAULT_LANGUAGE, get_user_lang, t
from autopay.worker.routers.utils import (
    _safe_edit_rich,
    e,
    get_admin_keyboard,
    is_admin,
    rich_e,
)

logger = logging.getLogger(__name__)

router = Router()


def _back_markup(lang: str = DEFAULT_LANGUAGE, cancel: bool = False) -> InlineKeyboardMarkup:
    key = "btn_cancel" if cancel else "btn_back"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t(key, lang), callback_data="admin_back")]]
    )


class AdminFlow(StatesGroup):
    AWAITING_NEW_MERCHANT_ID = State()
    AWAITING_BROADCAST = State()


def get_services():
    db = SessionLocal()
    return MerchantService(db), PaymentService(db), db


@router.message(Command("stats"))
async def cmd_stats(message: Message):
    lang = get_user_lang(message.from_user.id if message.from_user else None)
    if not is_admin(message.from_user.id):  # type: ignore
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("admin_no_permission", lang, icon=e("stop", "⛔"))
            )
        )
        return
    await send_stats(message, lang=lang)


async def send_stats(target: (Message | CallbackQuery), lang: str | None = None):
    user_lang = lang or get_user_lang(target.from_user.id if target.from_user else None)
    merchant_service, payment_service, db = get_services()
    try:
        total_merchants = merchant_service.get_total_merchants_count()
        connected_merchants = merchant_service.get_connected_merchants_count()

        payment_stats = payment_service.get_stats()
        total_intents = payment_stats["total_intents"]
        paid_intents = payment_stats["paid_intents"]
        total_payments = payment_stats["total_payments"]
    finally:
        db.close()

    text = f"""{t("stats_title", user_lang, icon=e("shield", "🛡️"))}

| {t("col_metric", user_lang)} | {t("col_active_paid", user_lang)} | {t("col_total", user_lang)} |
|:---|---:|---:|
| {t("row_merchants", user_lang, icon=e("group", "👥"))} | {connected_merchants} | {total_merchants} |
| {t("row_intents", user_lang, icon=e("memo", "📝"))} | {paid_intents} | {total_intents} |
| {t("row_payments", user_lang, icon=e("money", "💰"))} | | {total_payments} |
"""
    markup = _back_markup(user_lang) if isinstance(target, CallbackQuery) else None
    if isinstance(target, CallbackQuery):
        await _safe_edit_rich(
            target.message,
            InputRichMessage(markdown=text),
            reply_markup=markup,
        )
    else:
        await target.answer_rich(rich_message=InputRichMessage(markdown=text), reply_markup=markup)


@router.message(Command("merchants"))
async def cmd_merchants(message: Message):
    if not is_admin(message.from_user.id):  # type: ignore
        return
    lang = get_user_lang(message.from_user.id if message.from_user else None)
    await send_merchants(message, lang=lang)


async def send_merchants(target: (Message | CallbackQuery), lang: str | None = None):
    user_lang = lang or get_user_lang(target.from_user.id if target.from_user else None)
    merchant_service, _, db = get_services()
    try:
        merchants = merchant_service.get_all_merchants()
    finally:
        db.close()

    blocks: list[InputRichBlockUnion] = [
        InputRichBlockSectionHeading(
            size=1, text=[rich_e("group", "👥"), t("merchants_title", user_lang)]
        )
    ]

    if not merchants:
        blocks.append(
            InputRichBlockParagraph(text=[RichTextItalic(text=t("merchants_none", user_lang))])
        )
    else:
        cells = [
            [
                RichBlockTableCell(
                    align="left", valign="middle", text=t("col_phone", user_lang), is_header=True
                ),
                RichBlockTableCell(
                    align="left", valign="middle", text=t("col_id", user_lang), is_header=True
                ),
                RichBlockTableCell(
                    align="left", valign="middle", text=t("col_status", user_lang), is_header=True
                ),
            ]
        ]
        for m in merchants:
            status = rich_e("green_circle", "🟢") if m.is_connected else rich_e("red_circle", "🔴")
            phone = m.phone_number if m.phone_number else t("unknown_phone", user_lang)
            cells.append(
                [
                    RichBlockTableCell(
                        align="left", valign="middle", text=[rich_e("person", "🧑‍💼"), f" {phone}"]
                    ),
                    RichBlockTableCell(align="left", valign="middle", text=str(m.id)),
                    RichBlockTableCell(align="left", valign="middle", text=[status]),
                ]
            )

        blocks.append(
            InputRichBlockDetails(
                is_open=False,
                summary=[RichTextBold(text=t("view_merchants_summary", user_lang))],
                blocks=[InputRichBlockTable(is_bordered=True, is_striped=True, cells=cells)],
            )
        )

    markup = _back_markup(user_lang) if isinstance(target, CallbackQuery) else None

    msg = InputRichMessage(blocks=blocks)
    if isinstance(target, CallbackQuery):
        await _safe_edit_rich(target.message, msg, reply_markup=markup)
    else:
        await target.answer_rich(rich_message=msg, reply_markup=markup)


@router.message(Command("ban"))
async def cmd_ban(message: Message):
    if not is_admin(message.from_user.id):  # type: ignore
        return
    lang = get_user_lang(message.from_user.id if message.from_user else None)
    if not message.text:
        return
    parts = message.text.split(" ", 1)
    if len(parts) < 2:
        await message.answer_rich(
            rich_message=InputRichMessage(markdown=t("ban_provide_id", lang))
        )
        return
    merchant_id = parts[1].strip()

    merchant_service, _, db = get_services()
    try:
        success = merchant_service.ban_merchant(merchant_id)
    finally:
        db.close()

    if not success:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("profile_not_found", lang, icon=e("sad", "😔"))
            )
        )
        return

    # We need to stop the client. We'll emit an event or access the global client manager.
    # We will import client_manager here to avoid circular dependencies.
    import autopay.worker.aiogram_bot as main_bot
    if main_bot._client_manager:
        await main_bot._client_manager.stop_client(merchant_id)

    await message.answer_rich(
        rich_message=InputRichMessage(
            markdown=t("ban_success", lang, icon=e("check", "✅"), merchant_id=merchant_id)
        )
    )

@router.callback_query(F.data == "admin_stats")
async def cb_stats(query: CallbackQuery):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    await send_stats(query, lang=lang)


@router.callback_query(F.data == "admin_merchants")
async def cb_merchants(query: CallbackQuery):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    await send_merchants(query, lang=lang)


@router.callback_query(F.data == "admin_revenue")
async def cb_revenue(query: CallbackQuery):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    _, payment_service, db = get_services()
    try:
        revenue_tiyins = payment_service.get_revenue_tiyins()
        total_revenue = revenue_tiyins / 100
    finally:
        db.close()

    text = f"""{t("revenue_title", lang, icon=e("money", "💰"))}

| {t("col_metric", lang)} | {t("col_value", lang)} |
|:---|---:|
| {t("revenue_total_volume", lang)} | **{total_revenue:,.0f}** UZS |

{t("revenue_footnote", lang)}"""
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=text),
        reply_markup=_back_markup(lang),
    )


@router.callback_query(F.data == "admin_recent")
async def cb_recent(query: CallbackQuery):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    _, payment_service, db = get_services()
    try:
        recent = payment_service.get_recent_transactions(limit=5)
    finally:
        db.close()

    text = f"{t('recent_title', lang, icon=e('chart', '📈'))}\n\n"
    if not recent:
        text += t("recent_none", lang)
    else:
        text += (
            f"| {t('col_id', lang)} | {t('col_source', lang)} | {t('col_amount_uzs', lang)} | "
            f"{t('col_date', lang)} | {t('col_status', lang)} |\n"
        )
        text += "|:---|:---|---:|:---|:---|\n"
        for r in recent:
            amount = r.amount_tiyins / 100
            source_emoji = "💳" if r.source in ("PAYME", "CLICK") else e("bank", "🏦")
            text += f"""| `#{str(r.id)[:6]}` | {source_emoji} {r.source} | **{amount:,.0f}** | `{r.date_received.strftime("%Y-%m-%d %H:%M")}` | {e("check", "✅")} **{r.status}** |
"""
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=text),
        reply_markup=_back_markup(lang),
    )


@router.callback_query(F.data == "admin_errors")
async def cb_errors(query: CallbackQuery):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    _, payment_service, db = get_services()
    try:
        errors = payment_service.get_recent_unparsed_errors(limit=5)
    finally:
        db.close()

    text = f"{t('errors_title', lang, icon=e('warning', '⚠️'))}\n\n"
    if not errors:
        text += t("errors_all_normal", lang, icon=e("check", "✅"))
    else:
        text += f"| {t('col_error', lang)} | {t('col_date', lang)} | {t('col_text', lang)} |\n"
        text += "|:---|:---|:---|\n"
        for er in errors:
            reason = str(er.error_reason).replace("\n", " ").replace("|", "/")
            snippet = (
                str(er.raw_text)[:50].replace("\n", " ").replace("|", "/").replace("`", "'")
            )
            text += (
                f"| {reason} | {er.date_received.strftime('%Y-%m-%d %H:%M')} | `{snippet}...` |\n"
            )
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=text),
        reply_markup=_back_markup(lang),
    )


@router.callback_query(F.data == "admin_broadcast")
async def cb_broadcast(query: CallbackQuery, state: FSMContext):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    await state.set_state(AdminFlow.AWAITING_BROADCAST)
    await _safe_edit_rich(
        query.message,
        InputRichMessage(
            markdown=t("broadcast_mode", lang, icon=e("megaphone", "📢"))
        ),
        reply_markup=_back_markup(lang, cancel=True),
    )


@router.message(AdminFlow.AWAITING_BROADCAST, ~F.text.startswith("/"))
async def process_broadcast(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):  # type: ignore
        return
    lang = get_user_lang(message.from_user.id if message.from_user else None)
    if not message.text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("broadcast_send_text", lang, icon=e("memo", "📝"))
            )
        )
        return
    text = message.text.strip()
    if not text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("broadcast_empty", lang, icon=e("memo", "📝"))
            )
        )
        return
    await message.answer_rich(
        rich_message=InputRichMessage(
            markdown=t("broadcast_sending", lang, icon=e("rocket", "🚀"))
        )
    )

    merchant_service, _, db = get_services()
    try:
        merchants = merchant_service.get_all_merchants()
    finally:
        db.close()

    success = 0
    import autopay.worker.aiogram_bot as main_bot

    if main_bot.bot is not None:
        for m in merchants:
            raw_tg_id = m.telegram_id
            if not raw_tg_id and m.name.startswith("Merchant_"):
                raw_tg_id = m.name.split("_", 1)[1]
            if not raw_tg_id or not raw_tg_id.isdigit():
                continue
            m_id = int(raw_tg_id)
            m_lang = get_user_lang(m_id)
            broadcast_msg = InputRichMessage(
                markdown=(
                    f"{t('broadcast_announcement', m_lang, icon=e('megaphone', '📢'))}\n\n{text}"
                )
            )
            try:
                await main_bot.bot.send_rich_message(m_id, broadcast_msg)
                success += 1
            except Exception as ex:
                logger.warning(f"Failed to broadcast to merchant {m_id}: {ex}")
    await state.clear()
    await message.answer_rich(
        rich_message=InputRichMessage(
            markdown=t("broadcast_sent_count", lang, icon=e("check", "✅"), count=success)
        )
    )


@router.callback_query(F.data.startswith("admin_payments_"))
async def cb_payments(query: CallbackQuery):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    raw_page = (query.data or "").split("_")[-1]
    if not raw_page.isdigit():
        await query.answer(t("invalid_page_alert", lang), show_alert=True)
        return
    await query.answer()
    page = int(raw_page)
    per_page = 5
    offset = page * per_page

    _, payment_service, db = get_services()
    try:
        payments, total_count = payment_service.get_payments_paginated(offset, per_page)
    finally:
        db.close()

    text = f"{t('payments_title', lang, icon=e('stats', '📊'), page=page + 1)}\n\n"
    if total_count == 0:
        text += t("payments_none", lang)
    else:
        text += (
            f"| {t('col_id', lang)} | {t('col_source', lang)} | {t('col_merchant', lang)} | "
            f"{t('col_amount', lang)} | {t('col_date', lang)} | {t('col_status', lang)} |\n"
        )
        text += "|:---|:---|:---|---:|:---|:---|\n"
        for p, m in payments:
            amt = p.amount_tiyins / 100
            source_emoji = "💳" if p.source in ("PAYME", "CLICK") else e("bank", "🏦")
            text += f"""| `#{str(p.id)[:6]}` | {source_emoji} {p.source} | `{m.phone_number or t("unknown_phone", lang)}` | **{amt:,.0f}** | `{p.date_received.strftime("%Y-%m-%d %H:%M:%S")}` | {e("check", "✅")} **{p.status}** |
"""
        text += f"\n{t('payments_total_records', lang, count=total_count)}"
    rows: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(
            InlineKeyboardButton(
                text=t("btn_prev", lang), callback_data=f"admin_payments_{page - 1}"
            )
        )
    if offset + per_page < total_count:
        nav.append(
            InlineKeyboardButton(
                text=t("btn_next", lang), callback_data=f"admin_payments_{page + 1}"
            )
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text=t("btn_back", lang), callback_data="admin_back")])
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=text),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data == "admin_add_merchant")
async def cb_add_merchant(query: CallbackQuery, state: FSMContext):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    await state.set_state(AdminFlow.AWAITING_NEW_MERCHANT_ID)
    await _safe_edit_rich(
        query.message,
        InputRichMessage(
            markdown=t("add_merchant_title", lang, icon=e("plus", "➕"))
        ),
        reply_markup=_back_markup(lang, cancel=True),
    )


@router.message(AdminFlow.AWAITING_NEW_MERCHANT_ID, ~F.text.startswith("/"))
async def process_new_merchant(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):  # type: ignore
        return
    lang = get_user_lang(message.from_user.id if message.from_user else None)
    if not message.text:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("invalid_telegram_id", lang, icon=e("numbers", "🔢"))
            )
        )
        return
    text = message.text.strip()
    if not text.isdigit():
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("invalid_telegram_id", lang, icon=e("numbers", "🔢"))
            )
        )
        return

    merchant_service, _, db = get_services()
    try:
        added = merchant_service.add_allowed_merchant(text)
    finally:
        db.close()

    if not added:
        await message.answer_rich(
            rich_message=InputRichMessage(
                markdown=t("merchant_already_added", lang, icon=e("check", "✅"))
            )
        )
        await state.clear()
        return

    await state.clear()
    await message.answer_rich(
        rich_message=InputRichMessage(
            markdown=t(
                "merchant_added_can_connect",
                lang,
                icon=e("party", "🎉"),
                telegram_id=text,
            )
        )
    )


@router.callback_query(F.data == "admin_back")
async def cb_admin_back(query: CallbackQuery, state: FSMContext):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    await state.clear()
    await _safe_edit_rich(
        query.message,
        InputRichMessage(markdown=t("admin_panel_title", lang, icon=e("shield", "🛡️"))),
        reply_markup=get_admin_keyboard(lang),
    )


@router.callback_query(F.data == "admin_close")
async def cb_admin_close(query: CallbackQuery, state: FSMContext):
    lang = get_user_lang(query.from_user.id)
    if not is_admin(query.from_user.id):
        await query.answer(t("access_denied_short", lang), show_alert=True)
        return
    await query.answer()
    await state.clear()
    if query.message is not None:
        await query.message.delete()  # type: ignore
