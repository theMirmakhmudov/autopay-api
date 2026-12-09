from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.types import InputRichMessage
from cryptography.fernet import Fernet

from autopay.models.payment import BotUserPreference, Merchant, ProcessedPayment, utcnow
from autopay.schemas.payload import CreatePaymentRequest
from autopay.services.payment_service import PaymentService
from autopay.worker import i18n
from autopay.worker.client_manager import ClientManager
from autopay.worker.routers import admin_router, merchant_router


@pytest.fixture(autouse=True)
def _reset_i18n_cache():
    i18n.clear_lang_cache()
    yield
    i18n.clear_lang_cache()


@pytest.mark.asyncio
async def test_client_manager_handle_message_passes_tiyins(db_session, test_merchant, monkeypatch):
    test_merchant.webhook_url = "https://shop.uz/wh"
    test_merchant.webhook_secret = "wh_secret"
    db_session.commit()

    PaymentService(db_session).create_payment_intent(
        test_merchant.id, CreatePaymentRequest(base_amount=35000.0)
    )

    monkeypatch.setattr("autopay.worker.client_manager.SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)

    mock_fire = AsyncMock()
    monkeypatch.setattr("autopay.worker.client_manager.fire_webhook_with_retry", mock_fire)

    manager = ClientManager(api_id=1, api_hash="hash")
    event = SimpleNamespace(
        id=9001,
        raw_text="🎉 To'ldirish\n➕ 35.000,00 UZS\n💳 HUMO *4183",
        date=datetime.now(timezone.utc),
    )
    await manager._handle_message(event, test_merchant.id, "humocardbot")

    assert len(manager._webhook_tasks) <= 1
    if manager._webhook_tasks:
        await list(manager._webhook_tasks)[0]

    mock_fire.assert_awaited_once()
    call_args = mock_fire.await_args.args
    assert call_args[0] == "https://shop.uz/wh"
    assert call_args[3] == 3500000  # must be tiyins, NOT 35000.0


@pytest.mark.asyncio
async def test_client_manager_start_client_handles_bad_session_and_unauthorized(monkeypatch):
    import autopay.core.config

    monkeypatch.setattr(
        autopay.core.config.settings, "ENCRYPTION_KEY", Fernet.generate_key().decode()
    )

    manager = ClientManager(api_id=1, api_hash="hash")
    bad_merchant = Merchant(id="m_bad", name="Merchant_1", api_key_hash="h1", encrypted_session="invalid")
    await manager.start_client(bad_merchant)
    assert "m_bad" not in manager.clients

    from telethon.sessions import StringSession

    from autopay.core.encryption import encrypt_session

    valid_enc = encrypt_session(StringSession().save())
    revoked_merchant = Merchant(
        id="m_revoked", name="Merchant_2", api_key_hash="h2", encrypted_session=valid_enc
    )

    mock_tc = MagicMock()
    mock_tc.on.return_value = lambda fn: fn
    mock_tc.connect = AsyncMock()
    mock_tc.is_user_authorized = AsyncMock(return_value=False)
    mock_tc.disconnect = AsyncMock()

    with patch("autopay.worker.client_manager.TelegramClient", return_value=mock_tc):
        await manager.start_client(revoked_merchant)

    mock_tc.connect.assert_awaited_once()
    mock_tc.is_user_authorized.assert_awaited_once()
    mock_tc.disconnect.assert_awaited_once()
    assert "m_revoked" not in manager.clients


@pytest.mark.asyncio
async def test_admin_router_guards_and_rendering(db_session, test_merchant, monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.ADMIN_TELEGRAM_IDS", "111")

    non_admin_query = SimpleNamespace(
        from_user=SimpleNamespace(id=999),
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    await admin_router.cb_stats(non_admin_query)
    non_admin_query.answer.assert_awaited_once_with("Access denied", show_alert=True)
    non_admin_query.message.edit_text.assert_not_awaited()

    non_admin_query2 = SimpleNamespace(
        from_user=SimpleNamespace(id=999),
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    await admin_router.cb_merchants(non_admin_query2)
    non_admin_query2.answer.assert_awaited_once_with("Access denied", show_alert=True)
    non_admin_query2.message.edit_text.assert_not_awaited()

    # Integer ProcessedPayment.id rendering in cb_recent and cb_payments
    db_session.add(
        ProcessedPayment(
            merchant_id=test_merchant.id,
            message_id=77,
            chat_username="humocardbot",
            card_type="HUMO",
            amount_tiyins=5000000,
            source="HUMO_BOT",
            date_received=utcnow(),
            status="MATCHED",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        "autopay.worker.routers.admin_router.get_services",
        lambda: (MagicMock(), PaymentService(db_session), MagicMock()),
    )

    admin_query = SimpleNamespace(
        from_user=SimpleNamespace(id=111),
        data="admin_payments_0",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    await admin_router.cb_recent(admin_query)
    await admin_router.cb_payments(admin_query)
    assert admin_query.message.edit_text.await_count == 2


@pytest.mark.asyncio
async def test_admin_broadcast_uses_input_rich_message(monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.ADMIN_TELEGRAM_IDS", "111")
    mock_merchant_service = MagicMock()
    mock_merchant_service.get_all_merchants.return_value = [
        SimpleNamespace(name="Merchant_42", telegram_id=None),
        SimpleNamespace(name="TechStore UZ", telegram_id="777"),
    ]
    monkeypatch.setattr(
        "autopay.worker.routers.admin_router.get_services",
        lambda: (mock_merchant_service, MagicMock(), MagicMock()),
    )

    mock_bot = SimpleNamespace(send_rich_message=AsyncMock())
    monkeypatch.setattr("autopay.worker.aiogram_bot.bot", mock_bot)

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=111),
        text="Maintenance tonight",
        answer_rich=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock())

    await admin_router.process_broadcast(message, state)

    assert mock_bot.send_rich_message.await_count == 2
    sent_ids = [call.args[0] for call in mock_bot.send_rich_message.await_args_list]
    assert sent_ids == [42, 777]
    assert isinstance(mock_bot.send_rich_message.await_args_list[0].args[1], InputRichMessage)
    state.clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_merchant_router_fixes(db_session, monkeypatch):
    import autopay.core.config

    monkeypatch.setattr(
        autopay.core.config.settings, "ENCRYPTION_KEY", Fernet.generate_key().decode()
    )

    # cmd_setcard rejects > 4 digits
    bad_card_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=555),
        text="/setcard 86001234",
        answer_rich=AsyncMock(),
    )
    await merchant_router.cmd_setcard(bad_card_msg)
    assert "Invalid format" in bad_card_msg.answer_rich.await_args.kwargs["rich_message"].markdown

    # _finish_login calls start_client(merchant) with single Merchant argument
    from autopay.services.merchant_service import MerchantService

    svc = MerchantService(db_session)
    monkeypatch.setattr(
        "autopay.worker.routers.merchant_router.get_services",
        lambda: (svc, MagicMock()),
    )
    mock_manager = SimpleNamespace(start_client=AsyncMock())
    monkeypatch.setattr("autopay.worker.aiogram_bot._client_manager", mock_manager)

    temp_client = SimpleNamespace(
        session=SimpleNamespace(save=lambda: "plain_session_str"),
        disconnect=AsyncMock(),
    )
    login_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=555),
        answer_rich=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock())

    await merchant_router._finish_login(login_msg, temp_client, "+998901112233", state)
    mock_manager.start_client.assert_awaited_once()
    passed_arg = mock_manager.start_client.await_args.args[0]
    assert isinstance(passed_arg, Merchant)
    assert passed_arg.name == "Merchant_555"

    # process_2fa deletes password message
    fake_tc = SimpleNamespace(
        sign_in=AsyncMock(side_effect=RuntimeError("bad pass")),
        is_connected=lambda: True,
        disconnect=AsyncMock(),
    )
    merchant_router.user_states[555] = {"temp_client": fake_tc, "created_at": 0.0}
    pass_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=555),
        text="super_secret_2fa",
        delete=AsyncMock(),
        answer_rich=AsyncMock(),
    )
    state2 = SimpleNamespace(
        get_data=AsyncMock(return_value={"phone": "+998901112233"}),
        clear=AsyncMock(),
    )
    await merchant_router.process_2fa(pass_msg, state2)
    pass_msg.delete.assert_awaited_once()
    sent_text = pass_msg.answer_rich.await_args.kwargs["rich_message"].markdown
    assert "bad pass" not in sent_text

    # cmd_setwebhook blocks SSRF private URLs by default
    monkeypatch.setattr("autopay.core.config.settings.ALLOW_PRIVATE_WEBHOOKS", False)
    ssrf_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=555),
        text="/setwebhook http://127.0.0.1:8000/hook",
        answer_rich=AsyncMock(),
    )
    await merchant_router.cmd_setwebhook(ssrf_msg)
    assert "Invalid Webhook URL" in ssrf_msg.answer_rich.await_args.kwargs["rich_message"].markdown


@pytest.mark.asyncio
async def test_admin_panel_buttons_all_validate_rich_messages(db_session, monkeypatch):
    from aiogram.types import CallbackQuery

    from autopay.services.merchant_service import MerchantService

    monkeypatch.setattr("autopay.core.config.settings.ADMIN_TELEGRAM_IDS", "111")
    monkeypatch.setattr(
        "autopay.worker.routers.admin_router.get_services",
        lambda: (MerchantService(db_session), PaymentService(db_session), MagicMock()),
    )

    def make_query():
        q = MagicMock(spec=CallbackQuery)
        q.from_user = SimpleNamespace(id=111)
        q.data = "admin_back"
        q.answer = AsyncMock()
        q.message = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())
        return q

    # 1. Merchants button when empty
    q_merchants_empty = make_query()
    await admin_router.cb_merchants(q_merchants_empty)
    q_merchants_empty.message.edit_text.assert_awaited_once()
    assert isinstance(
        q_merchants_empty.message.edit_text.await_args.kwargs["rich_message"], InputRichMessage
    )

    # 2. Merchants button with a real merchant row
    db_session.add(
        Merchant(
            id="m_1",
            name="Merchant_123",
            telegram_id="123",
            api_key_hash="hash_1",
            phone_number="+998901234567",
            is_connected=True,
        )
    )
    db_session.commit()

    q_merchants_pop = make_query()
    await admin_router.cb_merchants(q_merchants_pop)
    q_merchants_pop.message.edit_text.assert_awaited_once()
    assert isinstance(
        q_merchants_pop.message.edit_text.await_args.kwargs["rich_message"], InputRichMessage
    )

    # 3. Remaining admin panel buttons (Stats, Revenue, Errors, Broadcast, Add Merchant, Back)
    q_stats = make_query()
    await admin_router.cb_stats(q_stats)
    q_stats.message.edit_text.assert_awaited_once()

    q_rev = make_query()
    await admin_router.cb_revenue(q_rev)
    q_rev.message.edit_text.assert_awaited_once()

    from autopay.models.payment import UnparsedMessage

    db_session.add(
        UnparsedMessage(
            merchant_id="m_1",
            message_id=99,
            chat_username="humocardbot",
            raw_text="Line1\n| pipe | `backtick`",
            error_reason="Card mismatch\n| reason",
            date_received=utcnow(),
            is_resolved=False,
        )
    )
    db_session.commit()

    q_err = make_query()
    await admin_router.cb_errors(q_err)
    q_err.message.edit_text.assert_awaited_once()
    err_md = q_err.message.edit_text.await_args.kwargs["rich_message"].markdown
    assert "~View Errors~" not in err_md
    assert "Line1 / pipe / 'backtick'" in err_md

    state = SimpleNamespace(set_state=AsyncMock(), clear=AsyncMock())
    q_bc = make_query()
    await admin_router.cb_broadcast(q_bc, state)
    q_bc.message.edit_text.assert_awaited_once()

    q_add = make_query()
    await admin_router.cb_add_merchant(q_add, state)
    q_add.message.edit_text.assert_awaited_once()

    q_back = make_query()
    await admin_router.cb_admin_back(q_back, state)
    q_back.message.edit_text.assert_awaited_once()

    q_close = make_query()
    await admin_router.cb_admin_close(q_close, state)
    q_close.message.delete.assert_awaited_once()


class _FakeFSMContext:
    def __init__(self, state: str | None = None, data: dict | None = None):
        self._state = state
        self._data = dict(data or {})

    async def get_state(self):
        return self._state

    async def set_state(self, state):
        self._state = getattr(state, "state", state)

    async def get_data(self):
        return dict(self._data)

    async def update_data(self, **kwargs):
        self._data.update(kwargs)

    async def clear(self):
        self._state = None
        self._data.clear()


@pytest.mark.asyncio
async def test_merchant_process_code_accepts_split_formats_and_validates(db_session, monkeypatch):
    import autopay.core.config
    from autopay.services.merchant_service import MerchantService

    monkeypatch.setattr(
        autopay.core.config.settings, "ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    svc = MerchantService(db_session)
    monkeypatch.setattr(
        "autopay.worker.routers.merchant_router.get_services",
        lambda: (svc, MagicMock()),
    )
    monkeypatch.setattr("autopay.worker.aiogram_bot._client_manager", None)

    for raw_input in ("123-45", "123+45", "1-2-3-4-5", "CODE 123-45"):
        fake_tc = SimpleNamespace(
            sign_in=AsyncMock(),
            session=SimpleNamespace(save=lambda: "plain_sess"),
            is_connected=lambda: True,
            disconnect=AsyncMock(),
        )
        merchant_router.user_states[701] = {"temp_client": fake_tc, "created_at": 0.0}
        state = _FakeFSMContext(
            state=merchant_router.AuthFlow.AWAITING_CODE.state,
            data={"phone": "+998901112233", "phone_code_hash": "hash_1", "keypad_code": ""},
        )
        msg = SimpleNamespace(
            from_user=SimpleNamespace(id=701),
            text=raw_input,
            answer_rich=AsyncMock(),
        )
        await merchant_router.process_code(msg, state)
        fake_tc.sign_in.assert_awaited_once_with(
            phone="+998901112233", code="12345", phone_code_hash="hash_1"
        )
        assert await state.get_state() is None
        assert 701 not in merchant_router.user_states

    # Invalid inputs keep state alive and attach backup keypad button
    fake_tc_stay = SimpleNamespace(
        sign_in=AsyncMock(),
        is_connected=lambda: True,
        disconnect=AsyncMock(),
    )
    for bad_input in ("abc", "12-3"):
        merchant_router.user_states[702] = {"temp_client": fake_tc_stay, "created_at": 0.0}
        state_bad = _FakeFSMContext(
            state=merchant_router.AuthFlow.AWAITING_CODE.state,
            data={"phone": "+998901112233", "phone_code_hash": "hash_2", "keypad_code": ""},
        )
        bad_msg = SimpleNamespace(
            from_user=SimpleNamespace(id=702),
            text=bad_input,
            answer_rich=AsyncMock(),
        )
        await merchant_router.process_code(bad_msg, state_bad)
        fake_tc_stay.sign_in.assert_not_awaited()
        assert await state_bad.get_state() == merchant_router.AuthFlow.AWAITING_CODE.state
        assert 702 in merchant_router.user_states
        markup = bad_msg.answer_rich.await_args.kwargs["reply_markup"]
        assert markup.inline_keyboard[0][0].callback_data == "auth_open_keypad"
    merchant_router.user_states.pop(702, None)


@pytest.mark.asyncio
async def test_merchant_code_invalid_vs_expired_error_handling(monkeypatch):
    from telethon.errors import PhoneCodeExpiredError, PhoneCodeInvalidError

    # 1. PhoneCodeInvalidError keeps temp_client and state alive for retry
    tc_invalid = SimpleNamespace(
        sign_in=AsyncMock(side_effect=PhoneCodeInvalidError(request=None)),
        is_connected=lambda: True,
        disconnect=AsyncMock(),
    )
    merchant_router.user_states[703] = {"temp_client": tc_invalid, "created_at": 0.0}
    state_invalid = _FakeFSMContext(
        state=merchant_router.AuthFlow.AWAITING_CODE.state,
        data={"phone": "+998901112233", "phone_code_hash": "hash_3", "keypad_code": "99999"},
    )
    msg_invalid = SimpleNamespace(
        from_user=SimpleNamespace(id=703),
        text="999-99",
        answer_rich=AsyncMock(),
    )
    await merchant_router.process_code(msg_invalid, state_invalid)
    assert 703 in merchant_router.user_states
    assert await state_invalid.get_state() == merchant_router.AuthFlow.AWAITING_CODE.state
    assert (await state_invalid.get_data())["keypad_code"] == ""
    markup = msg_invalid.answer_rich.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data == "auth_open_keypad"
    merchant_router.user_states.pop(703, None)

    # 2. PhoneCodeExpiredError cleans up state and advises /start + keypad
    tc_expired = SimpleNamespace(
        sign_in=AsyncMock(side_effect=PhoneCodeExpiredError(request=None)),
        is_connected=lambda: True,
        disconnect=AsyncMock(),
    )
    merchant_router.user_states[704] = {"temp_client": tc_expired, "created_at": 0.0}
    state_expired = _FakeFSMContext(
        state=merchant_router.AuthFlow.AWAITING_CODE.state,
        data={"phone": "+998901112233", "phone_code_hash": "hash_4", "keypad_code": ""},
    )
    msg_expired = SimpleNamespace(
        from_user=SimpleNamespace(id=704),
        text="123-45",
        answer_rich=AsyncMock(),
    )
    await merchant_router.process_code(msg_expired, state_expired)
    tc_expired.disconnect.assert_awaited_once()
    assert 704 not in merchant_router.user_states
    assert await state_expired.get_state() is None
    expired_md = msg_expired.answer_rich.await_args.kwargs["rich_message"].markdown
    assert "/start" in expired_md
    assert "Keypad" in expired_md


@pytest.mark.asyncio
async def test_merchant_backup_keypad_flow_and_cancel(db_session, monkeypatch):
    import autopay.core.config
    from autopay.services.merchant_service import MerchantService

    monkeypatch.setattr(
        autopay.core.config.settings, "ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    svc = MerchantService(db_session)
    monkeypatch.setattr(
        "autopay.worker.routers.merchant_router.get_services",
        lambda: (svc, MagicMock()),
    )
    monkeypatch.setattr("autopay.worker.aiogram_bot._client_manager", None)

    merchant_tg_id = 705
    bot_tg_id = 999999  # query.message.from_user.id belongs to the bot

    fake_tc = SimpleNamespace(
        sign_in=AsyncMock(),
        session=SimpleNamespace(save=lambda: "keypad_sess"),
        is_connected=lambda: True,
        disconnect=AsyncMock(),
    )
    merchant_router.user_states[merchant_tg_id] = {"temp_client": fake_tc, "created_at": 0.0}
    state = _FakeFSMContext(
        state=merchant_router.AuthFlow.AWAITING_CODE.state,
        data={"phone": "+998909998877", "phone_code_hash": "hash_kp", "keypad_code": ""},
    )

    shared_message = SimpleNamespace(
        from_user=SimpleNamespace(id=bot_tg_id),
        edit_text=AsyncMock(),
        answer_rich=AsyncMock(),
    )

    def make_cb(data: str):
        return SimpleNamespace(
            from_user=SimpleNamespace(id=merchant_tg_id),
            data=data,
            answer=AsyncMock(),
            message=shared_message,
        )

    await merchant_router.cb_open_keypad(make_cb("auth_open_keypad"), state)
    open_markup = shared_message.edit_text.await_args.kwargs["reply_markup"]
    assert open_markup.inline_keyboard[0][0].callback_data == "auth_kp_1"

    # Tap 1, 2, 9, Backspace, 3, 4, 5 -> auto-submits "12345" on 5th digit
    for cb_data in ("auth_kp_1", "auth_kp_2", "auth_kp_9", "auth_kp_back", "auth_kp_3", "auth_kp_4", "auth_kp_5"):
        await merchant_router.cb_keypad_action(make_cb(cb_data), state)

    fake_tc.sign_in.assert_awaited_once_with(
        phone="+998909998877", code="12345", phone_code_hash="hash_kp"
    )
    assert merchant_tg_id not in merchant_router.user_states
    assert await state.get_state() is None
    saved = svc.get_merchant_by_telegram_id(merchant_tg_id)
    assert saved is not None
    assert saved.telegram_id == str(merchant_tg_id)
    assert svc.get_merchant_by_telegram_id(bot_tg_id) is None

    # Test cancel button cleans up state and temp_client
    tc_cancel = SimpleNamespace(is_connected=lambda: True, disconnect=AsyncMock())
    merchant_router.user_states[706] = {"temp_client": tc_cancel, "created_at": 0.0}
    state_cancel = _FakeFSMContext(
        state=merchant_router.AuthFlow.AWAITING_CODE.state,
        data={"phone": "+998901110000", "phone_code_hash": "hash_c", "keypad_code": "12"},
    )
    cancel_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=bot_tg_id),
        edit_text=AsyncMock(),
        answer_rich=AsyncMock(),
    )
    cancel_cb = SimpleNamespace(
        from_user=SimpleNamespace(id=706),
        data="auth_kp_cancel",
        answer=AsyncMock(),
        message=cancel_msg,
    )
    await merchant_router.cb_keypad_action(cancel_cb, state_cancel)
    tc_cancel.disconnect.assert_awaited_once()
    assert 706 not in merchant_router.user_states
    assert await state_cancel.get_state() is None


def test_i18n_translations_complete_and_consistent():
    import string

    formatter = string.Formatter()
    assert set(i18n.SUPPORTED_LANGUAGES) == {"en", "ru", "uz"}
    for key, variants in i18n.TRANSLATIONS.items():
        assert set(variants.keys()) == {"en", "ru", "uz"}, f"Missing language in {key}"
        expected_fields = {
            fname for _, fname, _, _ in formatter.parse(variants["en"]) if fname is not None
        }
        for lang in i18n.SUPPORTED_LANGUAGES:
            val = variants[lang]
            assert isinstance(val, str) and val.strip(), f"Empty translation {key}.{lang}"
            actual_fields = {
                fname for _, fname, _, _ in formatter.parse(val) if fname is not None
            }
            assert actual_fields == expected_fields, (
                f"Placeholder mismatch for {key}.{lang}: {actual_fields} != {expected_fields}"
            )


@pytest.mark.asyncio
async def test_start_asks_language_first_and_routes_by_role(db_session, monkeypatch):
    from autopay.services.merchant_service import MerchantService

    monkeypatch.setattr("autopay.worker.i18n.SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)

    svc = MerchantService(db_session)
    monkeypatch.setattr(
        "autopay.worker.routers.merchant_router.get_services",
        lambda: (svc, MagicMock()),
    )
    monkeypatch.setattr("autopay.core.config.settings.ADMIN_TELEGRAM_IDS", "801")

    # 1. /start prompts for EN / RU / UZ before setting AuthFlow.AWAITING_PHONE
    start_state = _FakeFSMContext()
    start_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=802),
        answer_rich=AsyncMock(),
    )
    await merchant_router.cmd_start(start_msg, start_state)
    assert await start_state.get_state() is None
    start_kb = start_msg.answer_rich.await_args.kwargs["reply_markup"].inline_keyboard[0]
    assert [btn.callback_data for btn in start_kb] == [
        "lang_start_en",
        "lang_start_ru",
        "lang_start_uz",
    ]

    # 2. Admin picks Russian -> persists "ru" and opens Russian Admin Control Panel
    admin_state = _FakeFSMContext()
    admin_msg = SimpleNamespace(edit_text=AsyncMock())
    admin_cb = SimpleNamespace(
        from_user=SimpleNamespace(id=801),
        data="lang_start_ru",
        answer=AsyncMock(),
        message=admin_msg,
    )
    await merchant_router.cb_start_language(admin_cb, admin_state)
    pref_admin = (
        db_session.query(BotUserPreference)
        .filter(BotUserPreference.telegram_id == "801")
        .first()
    )
    assert pref_admin is not None and pref_admin.language == "ru"
    admin_rich = admin_msg.edit_text.await_args.kwargs["rich_message"].markdown
    assert "Панель администратора" in admin_rich
    admin_kb = admin_msg.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
    assert admin_kb[0][0].text == "Статистика"
    assert admin_kb[0][1].text == "Мерчанты"

    # 3. Allowed merchant picks Uzbek -> persists "uz", enters AWAITING_PHONE, Uzbek prompt
    svc.add_allowed_merchant("802")
    allowed_state = _FakeFSMContext()
    allowed_msg = SimpleNamespace(edit_text=AsyncMock())
    allowed_cb = SimpleNamespace(
        from_user=SimpleNamespace(id=802),
        data="lang_start_uz",
        answer=AsyncMock(),
        message=allowed_msg,
    )
    await merchant_router.cb_start_language(allowed_cb, allowed_state)
    assert await allowed_state.get_state() == merchant_router.AuthFlow.AWAITING_PHONE.state
    pref_merchant = (
        db_session.query(BotUserPreference)
        .filter(BotUserPreference.telegram_id == "802")
        .first()
    )
    assert pref_merchant is not None and pref_merchant.language == "uz"
    allowed_rich = allowed_msg.edit_text.await_args.kwargs["rich_message"].markdown
    assert "telefon raqamingizni yuboring" in allowed_rich

    # 4. Unauthorized user picks English -> persists "en", English Access Denied, no AWAITING_PHONE
    denied_state = _FakeFSMContext()
    denied_msg = SimpleNamespace(edit_text=AsyncMock())
    denied_cb = SimpleNamespace(
        from_user=SimpleNamespace(id=803),
        data="lang_start_en",
        answer=AsyncMock(),
        message=denied_msg,
    )
    await merchant_router.cb_start_language(denied_cb, denied_state)
    assert await denied_state.get_state() is None
    pref_denied = (
        db_session.query(BotUserPreference)
        .filter(BotUserPreference.telegram_id == "803")
        .first()
    )
    assert pref_denied is not None and pref_denied.language == "en"
    denied_rich = denied_msg.edit_text.await_args.kwargs["rich_message"].markdown
    assert "Access Denied" in denied_rich


@pytest.mark.asyncio
async def test_language_command_and_persistence_across_cache_clears_and_cmd_setcard(
    db_session, monkeypatch
):
    monkeypatch.setattr("autopay.worker.i18n.SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    monkeypatch.setattr("autopay.core.config.settings.ADMIN_TELEGRAM_IDS", "")

    uid = 810
    lang_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=uid),
        answer_rich=AsyncMock(),
    )
    await merchant_router.cmd_language(lang_msg)
    pick_kb = lang_msg.answer_rich.await_args.kwargs["reply_markup"].inline_keyboard[0]
    assert [btn.callback_data for btn in pick_kb] == [
        "lang_pick_en",
        "lang_pick_ru",
        "lang_pick_uz",
    ]

    pick_msg = SimpleNamespace(edit_text=AsyncMock())
    pick_cb = SimpleNamespace(
        from_user=SimpleNamespace(id=uid),
        data="lang_pick_ru",
        answer=AsyncMock(),
        message=pick_msg,
    )
    await merchant_router.cb_pick_language(pick_cb)
    assert "Язык изменён" in pick_msg.edit_text.await_args.kwargs["rich_message"].markdown

    # Clear in-memory cache to prove persistence in DB
    i18n.clear_lang_cache()
    assert i18n.get_user_lang(uid) == "ru"

    # cmd_setcard renders in EN, RU, and UZ based on preference
    for code, expected_fragment in (
        ("en", "Invalid format"),
        ("ru", "Неверный формат"),
        ("uz", "Noto'g'ri format"),
    ):
        i18n.set_user_lang(uid, code)
        msg = SimpleNamespace(
            from_user=SimpleNamespace(id=uid),
            text="/setcard 12",
            answer_rich=AsyncMock(),
        )
        await merchant_router.cmd_setcard(msg)
        md = msg.answer_rich.await_args.kwargs["rich_message"].markdown
        assert expected_fragment in md
