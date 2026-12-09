from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.types import InputRichMessage
from cryptography.fernet import Fernet

from autopay.models.payment import Merchant, ProcessedPayment, utcnow
from autopay.schemas.payload import CreatePaymentRequest
from autopay.services.payment_service import PaymentService
from autopay.worker.client_manager import ClientManager
from autopay.worker.routers import admin_router, merchant_router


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
    assert "Noto'g'ri format" in bad_card_msg.answer_rich.await_args.kwargs["rich_message"].markdown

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
    assert "Noto'g'ri Webhook manzili" in ssrf_msg.answer_rich.await_args.kwargs["rich_message"].markdown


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
