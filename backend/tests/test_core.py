import pytest
from fastapi import HTTPException

from autopay.core.database import get_db
from autopay.core.encryption import (
    _get_fernet,
    decrypt_session,
    encrypt_session,
    generate_webhook_secret,
)
from autopay.core.security import get_current_merchant


def test_get_db():
    db_gen = get_db()
    db = next(db_gen)
    assert db is not None
    # close the generator
    try:
        next(db_gen)
    except StopIteration:
        pass


def test_encryption_functions(monkeypatch):
    from cryptography.fernet import Fernet

    import autopay.core.config

    monkeypatch.setattr(
        autopay.core.config.settings, "ENCRYPTION_KEY", Fernet.generate_key().decode()
    )

    original = "test_session_string"
    encrypted = encrypt_session(original)
    assert encrypted != original
    decrypted = decrypt_session(encrypted)
    assert decrypted == original

    secret = generate_webhook_secret()
    assert isinstance(secret, str)
    assert len(secret) == 64


def test_encryption_no_key(monkeypatch):
    import autopay.core.config

    monkeypatch.setattr(autopay.core.config.settings, "ENCRYPTION_KEY", "")
    with pytest.raises(RuntimeError, match="ENCRYPTION_KEY is not set"):
        _get_fernet()


def test_security_invalid_api_key(db_session):
    with pytest.raises(HTTPException) as exc:
        get_current_merchant(api_key="invalid_key", db=db_session)
    assert exc.value.status_code == 403
    assert exc.value.detail == "Invalid API Key"


def test_validate_webhook_url_ssrf(monkeypatch):
    import socket

    from autopay.core.security import validate_webhook_url

    monkeypatch.setattr("autopay.core.config.settings.ALLOW_PRIVATE_WEBHOOKS", False)

    for bad_url in [
        "http://shop.uz/hook",
        "https://localhost/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/hook",
        "https://192.168.1.10/hook",
        "https://api:8000/hook",
        "https://user:pass@shop.uz/hook",
    ]:
        ok, _ = validate_webhook_url(bad_url)
        assert ok is False, f"Expected rejection for {bad_url}"

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    ok, reason = validate_webhook_url("https://shop.uz/webhook")
    assert ok is True
    assert reason == ""

    monkeypatch.setattr("autopay.core.config.settings.ALLOW_PRIVATE_WEBHOOKS", True)
    ok_dev, _ = validate_webhook_url("http://localhost:8000/webhook")
    assert ok_dev is True


@pytest.mark.asyncio
async def test_ws_hub_shared_connection_and_publish(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from autopay.core.ws_hub import PaymentNotificationHub, _asyncpg_dsn

    assert _asyncpg_dsn("sqlite:///./test.db") is None
    assert _asyncpg_dsn("postgresql+psycopg2://u:p@db:5432/app") == "postgresql://u:p@db:5432/app"

    hub = PaymentNotificationHub()
    mock_conn = MagicMock()
    mock_conn.is_closed.return_value = False
    mock_conn.add_listener = AsyncMock()
    mock_conn.remove_listener = AsyncMock()
    mock_conn.close = AsyncMock()

    monkeypatch.setattr(
        "autopay.core.config.settings.DATABASE_URL",
        "postgresql://postgres:pass@db:5432/autopay",
    )
    mock_connect = AsyncMock(return_value=mock_conn)
    monkeypatch.setattr("autopay.core.ws_hub.asyncpg.connect", mock_connect)

    q1 = await hub.subscribe("intent_1")
    q2 = await hub.subscribe("intent_2")
    mock_connect.assert_awaited_once()  # single shared connection for multiple subscribers

    hub._on_notify(mock_conn, 1, "payment_updates", "intent_1:PAID")
    assert q1.get_nowait() == "PAID"
    assert q2.empty()

    hub.unsubscribe("intent_1", q1)
    hub.unsubscribe("intent_2", q2)
    await hub.close()
    mock_conn.close.assert_awaited_once()
