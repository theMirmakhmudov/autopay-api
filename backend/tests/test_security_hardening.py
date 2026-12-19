import os
import socket
import stat
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy as sa
from alembic import command
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request
from starlette.websockets import WebSocketDisconnect

from autopay.app import app
from autopay.cli import _mask_secret, _write_private_file, get_alembic_config
from autopay.core.database import get_db
from autopay.core.encryption import (
    create_ws_token,
    decrypt_webhook_secret,
    encrypt_webhook_secret,
    verify_ws_token,
)
from autopay.core.rate_limit import get_rate_limit_key
from autopay.core.security import (
    SSRFBlockedError,
    SSRFProtectedNetworkBackend,
    get_current_merchant,
    validate_webhook_url,
)
from autopay.models.payment import ProcessedPayment, utcnow
from autopay.repositories.payment_repo import PaymentRepository
from autopay.schemas.payload import CreatePaymentRequest, TelegramWebhookPayload
from autopay.services.merchant_service import MerchantService
from autopay.services.parsers.base_parser import BaseParser
from autopay.services.parsers.cardxabar_parser import CardXabarParser
from autopay.services.parsers.click_parser import ClickParser
from autopay.services.parsers.dispatcher import ParserDispatcher
from autopay.services.parsers.generic_parser import GenericParser
from autopay.services.parsers.humo_parser import HumoParser
from autopay.services.parsers.payme_parser import PaymeParser
from autopay.services.parsers.uzcard_parser import UzcardParser
from autopay.services.payment_service import PaymentNotPendingError, PaymentService
from autopay.worker.routers import merchant_router


def test_ban_fully_revokes_whitelist_api_key_and_bot_access(db_session):
    svc = MerchantService(db_session)
    assert svc.add_allowed_merchant("999001") is True
    merchant, is_new, raw_key = svc.update_merchant_session(
        999001, "+998901112233", "enc_sess"
    )
    assert is_new is True
    assert svc.is_allowed_merchant(999001) is True

    # Before ban: API key works
    authed = get_current_merchant(api_key=raw_key, db=db_session)
    assert authed.id == merchant.id

    # Ban revokes whitelist, marks is_banned, clears session, rotates API key hash
    assert svc.ban_merchant(str(merchant.id)) is True
    db_session.refresh(merchant)
    assert merchant.is_banned is True
    assert merchant.is_connected is False
    assert merchant.encrypted_session is None
    assert svc.is_allowed_merchant(999001) is False
    assert svc.set_webhook_url(999001, "https://evil.example/hook") is False
    assert svc.set_receiving_card_mask(999001, "*1234") is False

    # Old API key is rejected
    with pytest.raises(HTTPException) as exc:
        get_current_merchant(api_key=raw_key, db=db_session)
    assert exc.value.status_code == 403

    # Re-login attempt is refused while banned
    with pytest.raises(PermissionError):
        svc.update_merchant_session(999001, "+998901112233", "enc_sess_2")

    # Explicit admin re-whitelist lifts ban cleanly
    assert svc.add_allowed_merchant("999001") is True
    db_session.refresh(merchant)
    assert merchant.is_banned is False
    assert svc.is_allowed_merchant(999001) is True


@pytest.mark.asyncio
async def test_unauthenticated_setwebhook_never_triggers_dns_lookup(db_session, monkeypatch):
    svc = MerchantService(db_session)
    monkeypatch.setattr(
        "autopay.worker.routers.merchant_router.get_services",
        lambda: (svc, MagicMock()),
    )
    mock_validate = AsyncMock(side_effect=AssertionError("DNS lookup must not run for unauth user"))
    monkeypatch.setattr(
        "autopay.worker.routers.merchant_router.validate_webhook_url_async", mock_validate
    )

    unauth_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=777888),
        text="/setwebhook https://internal.corp.example/hook",
        answer_rich=AsyncMock(),
    )
    await merchant_router.cmd_setwebhook(unauth_msg)
    mock_validate.assert_not_awaited()
    assert "not connected" in unauth_msg.answer_rich.await_args.kwargs["rich_message"].markdown.lower()


def test_ssrf_blocks_cgnat_non_standard_ports_and_bad_port_values(monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.ALLOW_PRIVATE_WEBHOOKS", False)

    for bad_url in [
        "https://100.64.0.1/hook",
        "https://100.100.100.200/latest/meta-data/",
        "https://[::ffff:100.64.0.1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://93.184.216.34:8080/hook",
        "https://93.184.216.34:22/hook",
        "https://shop.uz:99999/hook",
        "https://shop.uz:abc/hook",
    ]:
        ok, _ = validate_webhook_url(bad_url)
        assert ok is False, f"Expected SSRF rejection for {bad_url}"

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    assert validate_webhook_url("https://store.multico.uz/api/webhooks/autopay") == (True, "")
    assert validate_webhook_url("https://store.multico.uz:8443/api/webhooks/autopay") == (True, "")


@pytest.mark.asyncio
async def test_ssrf_network_backend_blocks_dns_rebinding_and_pins_ip(monkeypatch):
    monkeypatch.setattr("autopay.core.config.settings.ALLOW_PRIVATE_WEBHOOKS", False)
    backend = SSRFProtectedNetworkBackend()

    # Rebinding to loopback or CGNAT metadata is blocked right before TCP connect
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(SSRFBlockedError):
        await backend.connect_tcp("rebind.example", 443)

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.100.100.200", 443))
        ],
    )
    with pytest.raises(SSRFBlockedError):
        await backend.connect_tcp("rebind.example", 443)

    # Disallowed port blocked at TCP layer
    with pytest.raises(SSRFBlockedError):
        await backend.connect_tcp("store.multico.uz", 8080)

    # Valid public resolution connects directly to the validated IP (not the hostname)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    recorded_hosts: list[str] = []

    async def fake_super_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        recorded_hosts.append(host)
        return MagicMock()

    monkeypatch.setattr("httpcore.AnyIOBackend.connect_tcp", fake_super_connect)
    await backend.connect_tcp("store.multico.uz", 443)
    assert recorded_hosts == ["93.184.216.34"]


def test_parsers_redos_resistant_and_reject_zero_amounts():
    evil_spaces = "To'ldirish Payme ➕" + (" " * 25000) + "X"
    evil_chunks = "To'ldirish Payme ➕" + ("1 " * 5000) + "X"
    zero_payload = "To'ldirish Payme ➕ . UZS"

    for parser in (
        HumoParser(),
        ClickParser(),
        PaymeParser(),
        UzcardParser(),
        CardXabarParser(),
        GenericParser(),
    ):
        for payload in (evil_spaces, evil_chunks, zero_payload):
            t0 = time.perf_counter()
            res = parser.parse(payload)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            assert elapsed_ms < 250, f"{type(parser).__name__} took {elapsed_ms:.1f}ms"
            if not (isinstance(parser, GenericParser) and payload is evil_chunks):
                assert res is None

    # US comma+dot formatting fixed alongside European dot+comma formatting
    assert BaseParser.extract_amount("1,234.56") == 123456
    assert BaseParser.extract_amount("1.234,56") == 123456
    assert BaseParser.extract_amount("1,000,000.50") == 100000050

    # Dispatcher does not double-run HumoParser for humocardbot
    call_count = 0
    orig_parse = HumoParser.parse

    def counting_parse(self, text):
        nonlocal call_count
        call_count += 1
        return orig_parse(self, text)

    HumoParser.parse = counting_parse  # type: ignore[method-assign]
    try:
        assert ParserDispatcher().dispatch("humocardbot", "non matching text") is None
        assert call_count == 1
    finally:
        HumoParser.parse = orig_parse  # type: ignore[method-assign]


def test_websocket_closes_db_session_immediately_and_enforces_token_scope(
    client, db_session, test_merchant, monkeypatch
):
    orig_override = app.dependency_overrides[get_db]
    active_sessions = 0

    def tracked_get_db():
        nonlocal active_sessions
        active_sessions += 1
        gen = orig_override()
        try:
            yield next(gen)
        finally:
            try:
                next(gen)
            except StopIteration:
                pass
            active_sessions -= 1
    app.dependency_overrides[get_db] = tracked_get_db
    try:
        r1 = client.post("/api/v1/payments/", json={"base_amount": 35000}).json()["data"]
        r2 = client.post("/api/v1/payments/", json={"base_amount": 45000}).json()["data"]

        # Token scoped to r1 cannot open WebSocket for r2
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(
                f"/api/v1/payments/ws/{r2['payment_id']}?ws_token={r1['ws_token']}"
            ):
                pass
        assert exc.value.code == 1008

        # Expired token is rejected
        expired_tok = create_ws_token(test_merchant.id, r1["payment_id"], ttl_seconds=1)
        future_ts = time.time() + 10
        monkeypatch.setattr("autopay.core.encryption.time.time", lambda: future_ts)
        assert verify_ws_token(expired_tok, r1["payment_id"]) is None
        monkeypatch.undo()

        # While WebSocket is open and waiting, zero DB sessions are held open!
        with client.websocket_connect(
            f"/api/v1/payments/ws/{r1['payment_id']}?ws_token={r1['ws_token']}"
        ) as ws:
            assert active_sessions == 0
            ws.close()
    finally:
        app.dependency_overrides[get_db] = orig_override


def test_atomic_payment_matching_and_db_uniqueness(db_session, test_merchant):
    service = PaymentService(db_session)
    repo = PaymentRepository(db_session)

    # Create and immediately expire a stale intent; creating a new intent sweeps it cleanly
    stale = repo.create_intent(
        merchant_id=test_merchant.id,
        base_amount_tiyins=5000000,
        expected_amount_tiyins=5000000,
        expires_at=utcnow() - timedelta(seconds=10),
    )
    fresh = service.create_payment_intent(test_merchant.id, CreatePaymentRequest(base_amount=50000))
    db_session.refresh(stale)
    assert stale.status == "EXPIRED"
    assert fresh.expected_amount == 50000.0

    # Match payment atomically
    payload = TelegramWebhookPayload(
        message_id=4242,
        chat_username="humocardbot",
        raw_text="🎉 To'ldirish\n➕ 50.000,00 UZS\n💳 HUMO *4183",
        date_received=utcnow(),
    )
    res1 = service.process_telegram_webhook(payload, test_merchant.id)
    assert res1["status"] == "PROCESSED_AND_MATCHED"

    # Cannot cancel or expire an already-PAID intent
    with pytest.raises(PaymentNotPendingError):
        service.cancel_payment_intent(test_merchant.id, fresh.payment_id)

    paid_intent = repo.get_intent(fresh.payment_id, test_merchant.id)
    assert paid_intent is not None and paid_intent.status == "PAID"

    # DB enforces unique (merchant_id, chat_username, message_id) even bypassing payment_exists
    dup = ProcessedPayment(
        merchant_id=test_merchant.id,
        message_id=4242,
        chat_username="humocardbot",
        card_type="HUMO",
        amount_tiyins=5000000,
        currency="UZS",
        source="HUMO_BOT",
    )
    db_session.add(dup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_rate_limit_key_isolates_tenants_behind_nginx():
    def make_req(headers: dict[str, str], client_ip: str = "172.18.0.5") -> Request:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/payments/",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "client": (client_ip, 54321),
        }
        return Request(scope)

    # Two merchants behind the exact same Nginx container IP get distinct buckets
    k1 = get_rate_limit_key(make_req({"X-API-Key": "merchant_key_alpha"}))
    k2 = get_rate_limit_key(make_req({"X-API-Key": "merchant_key_beta"}))
    assert k1 != k2
    assert k1.startswith("key:") and k2.startswith("key:")

    # Unauthenticated request behind trusted private proxy uses CF-Connecting-IP
    ip_key = get_rate_limit_key(make_req({"CF-Connecting-IP": "198.51.100.10"}, "172.18.0.5"))
    assert ip_key == "ip:198.51.100.10"

    # Untrusted public peer cannot spoof X-Forwarded-For / CF-Connecting-IP
    spoof_key = get_rate_limit_key(
        make_req({"CF-Connecting-IP": "1.2.3.4", "X-Forwarded-For": "5.6.7.8"}, "93.184.216.34")
    )
    assert spoof_key == "ip:93.184.216.34"


def test_webhook_secret_encryption_and_legacy_plaintext_compat(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr("autopay.core.config.settings.ENCRYPTION_KEY", key)

    encrypted = encrypt_webhook_secret("plain_wh_secret_123")
    assert encrypted.startswith("enc:")
    assert "plain_wh_secret_123" not in encrypted
    assert decrypt_webhook_secret(encrypted) == "plain_wh_secret_123"
    # Idempotent if called twice
    assert encrypt_webhook_secret(encrypted) == encrypted

    # Legacy plaintext secret in DB still decrypts transparently
    assert decrypt_webhook_secret("legacy_plaintext_secret") == "legacy_plaintext_secret"


@pytest.mark.asyncio
async def test_bot_card_mask_strict_and_private_chat_only(db_session, monkeypatch):
    svc = MerchantService(db_session)
    svc.add_allowed_merchant("6001")
    svc.update_merchant_session(6001, "+998901234567", "enc")
    monkeypatch.setattr(
        "autopay.worker.routers.merchant_router.get_services",
        lambda: (svc, MagicMock()),
    )

    # Arbitrary asterisks rejected
    bad_mask_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=6001),
        chat=SimpleNamespace(type="private"),
        text="/setcard ***1***2***3***4***",
        answer_rich=AsyncMock(),
    )
    await merchant_router.cmd_setcard(bad_mask_msg)
    assert "Invalid format" in bad_mask_msg.answer_rich.await_args.kwargs["rich_message"].markdown

    # Group chat /credentials is silently ignored
    group_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=6001),
        chat=SimpleNamespace(type="supergroup"),
        answer_rich=AsyncMock(),
    )
    await merchant_router.cmd_credentials(group_msg)
    group_msg.answer_rich.assert_not_awaited()


def test_cli_private_env_permissions_and_masking(tmp_path):
    env_file = tmp_path / ".env"
    _write_private_file(str(env_file), "SECRET=value\n")
    mode = stat.S_IMODE(os.stat(env_file).st_mode)
    assert mode == 0o600
    assert _mask_secret("super_secret_token_9876") == "****9876"
    assert _mask_secret("short") == "****"


def test_alembic_security_migration_dedups_and_encrypts(tmp_path, monkeypatch):
    db_file = tmp_path / "migration_test.db"
    db_url = f"sqlite:///{db_file}"
    fernet_key = Fernet.generate_key().decode()
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("ENCRYPTION_KEY", fernet_key)

    cfg = get_alembic_config()
    # 1. Upgrade to revision just before our new migration
    command.upgrade(cfg, "c3d4e5f6a7b8")

    engine = sa.create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                INSERT INTO merchants (id, name, telegram_id, api_key_hash, is_connected, webhook_secret)
                VALUES ('m1', 'Merchant_1', '1', 'hash1', 1, 'legacy_plain_secret')
                """
            )
        )
        # Seed duplicate processed_payments rows
        conn.execute(
            sa.text(
                """
                INSERT INTO processed_payments (id, merchant_id, message_id, chat_username, card_type, amount_tiyins, status)
                VALUES
                    (1, 'm1', 500, 'humocardbot', 'HUMO', 3500000, 'MATCHED'),
                    (2, 'm1', 500, 'humocardbot', 'HUMO', 3500000, 'MATCHED')
                """
            )
        )
        # Seed intent pointing to duplicate payment id=2 + an overdue PENDING intent
        conn.execute(
            sa.text(
                """
                INSERT INTO payment_intents (id, merchant_id, base_amount_tiyins, expected_amount_tiyins, status, expires_at, matched_payment_id)
                VALUES
                    ('i1', 'm1', 3500000, 3500000, 'PAID', '2026-01-01 00:00:00', 2),
                    ('i2', 'm1', 1000000, 1000000, 'PENDING', '2020-01-01 00:00:00', NULL)
                """
            )
        )

    # 2. Upgrade to head (runs deduplication, encryption, constraints)
    command.upgrade(cfg, "head")

    with engine.connect() as conn:
        payments_count = conn.execute(sa.text("SELECT COUNT(*) FROM processed_payments")).scalar()
        assert payments_count == 1
        matched_pid = conn.execute(
            sa.text("SELECT matched_payment_id FROM payment_intents WHERE id = 'i1'")
        ).scalar()
        assert matched_pid == 1
        i2_status = conn.execute(
            sa.text("SELECT status FROM payment_intents WHERE id = 'i2'")
        ).scalar()
        assert i2_status == "EXPIRED"
        m_row = conn.execute(
            sa.text("SELECT is_banned, webhook_secret FROM merchants WHERE id = 'm1'")
        ).fetchone()
        assert m_row is not None
        assert bool(m_row[0]) is False
        assert str(m_row[1]).startswith("enc:")
        assert (
            Fernet(fernet_key.encode()).decrypt(str(m_row[1])[4:].encode()).decode()
            == "legacy_plain_secret"
        )

    # 3. Verify clean downgrade and re-upgrade
    command.downgrade(cfg, "c3d4e5f6a7b8")
    command.upgrade(cfg, "head")
    engine.dispose()


def test_sentry_event_scrubber_strips_locals_and_secrets():
    from autopay.core.sentry import scrub_sentry_event

    event = {
        "exception": {
            "values": [
                {
                    "stacktrace": {
                        "frames": [
                            {"filename": "merchant_router.py", "vars": {"password": "secret"}}
                        ]
                    }
                }
            ]
        },
        "request": {
            "headers": {"X-API-Key": "raw_key", "Host": "pay.multico.uz"},
            "cookies": {"sid": "123"},
            "data": {"secret": "val"},
            "query_string": "ws_token=abc",
        },
    }
    cleaned = scrub_sentry_event(event, {})
    assert "vars" not in cleaned["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert cleaned["request"]["headers"]["X-API-Key"] == "[Filtered]"
    assert cleaned["request"]["headers"]["Host"] == "pay.multico.uz"
    assert "cookies" not in cleaned["request"]
    assert "data" not in cleaned["request"]
    assert "query_string" not in cleaned["request"]
