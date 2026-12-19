import base64
import hashlib
import hmac
import secrets
import time
from typing import Optional

from cryptography.fernet import Fernet

from autopay.core.config import settings

ENCRYPTED_SECRET_PREFIX = "enc:"
_EPHEMERAL_WS_SIGNING_SECRET = secrets.token_hex(32)

# ── Session String & Secret Encryption ───────────────────────────────────────
# The ENCRYPTION_KEY in .env is a Fernet key. Session strings and webhook
# secrets are encrypted before being written to the DB, and decrypted only when
# needed in memory.


def _get_fernet() -> Fernet:
    key = settings.ENCRYPTION_KEY
    if not key:
        raise RuntimeError("ENCRYPTION_KEY is not set in .env")
    return Fernet(key.encode())


def encrypt_session(session_string: str) -> str:
    """Encrypts a plain Telethon StringSession before storing in the DB."""
    return _get_fernet().encrypt(session_string.encode()).decode()


def decrypt_session(encrypted: str) -> str:
    """Decrypts a stored session string back to plain text for Telethon."""
    return _get_fernet().decrypt(encrypted.encode()).decode()


def encrypt_webhook_secret(secret: str) -> str:
    """
    Encrypts a webhook secret at rest when ENCRYPTION_KEY is configured.
    Prefixes encrypted values with 'enc:' so legacy plaintext DB rows remain
    unambiguously readable during rolling upgrades.
    """
    if not secret or secret.startswith(ENCRYPTED_SECRET_PREFIX):
        return secret
    if not settings.ENCRYPTION_KEY:
        return secret
    token = _get_fernet().encrypt(secret.encode("utf-8")).decode("utf-8")
    return f"{ENCRYPTED_SECRET_PREFIX}{token}"


def decrypt_webhook_secret(stored: Optional[str]) -> Optional[str]:
    """
    Decrypts an encrypted webhook secret or transparently returns a legacy
    plaintext secret if it predates encryption-at-rest.
    """
    if not stored:
        return stored
    if stored.startswith(ENCRYPTED_SECRET_PREFIX):
        token = stored[len(ENCRYPTED_SECRET_PREFIX) :]
        return str(_get_fernet().decrypt(token.encode("utf-8")).decode("utf-8"))
    return str(stored)


# ── API Key Hashing ──────────────────────────────────────────────────────────
# We NEVER store raw API keys. Only their SHA-256 hash is kept in the DB.
# The merchant sees the key once (in the bot). After that only the hash exists.


def hash_api_key(raw_key: str) -> str:
    """Returns a SHA-256 hex digest of the raw API key."""
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_api_key() -> tuple[str, str]:
    """
    Generates a new API key.
    Returns (raw_key, hashed_key).
    raw_key → shown to the merchant once, never stored.
    hashed_key → stored in the DB.
    """
    raw = secrets.token_hex(32)  # 64-char hex string
    return raw, hash_api_key(raw)


def generate_webhook_secret() -> str:
    """Generates a secure secret for signing HMAC-SHA256 webhooks."""
    return secrets.token_hex(32)


# ── Scoped WebSocket Tokens ──────────────────────────────────────────────────
# Short-lived, read-only tokens bound to a single (merchant_id, payment_id).


def _get_ws_signing_key() -> bytes:
    material = (
        settings.ENCRYPTION_KEY
        or settings.MANAGEMENT_BOT_TOKEN
        or _EPHEMERAL_WS_SIGNING_SECRET
    )
    return hashlib.sha256(f"autopay-ws-token:{material}".encode("utf-8")).digest()


def create_ws_token(
    merchant_id: str, payment_id: str, ttl_seconds: Optional[int] = None
) -> str:
    """Create a short-lived HMAC-signed WebSocket token scoped to one payment."""
    ttl = ttl_seconds if ttl_seconds is not None else settings.WS_TOKEN_TTL_SECONDS
    expires_at = int(time.time()) + max(1, ttl)
    payload_raw = f"{merchant_id}|{payment_id}|{expires_at}".encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_raw).decode("ascii").rstrip("=")
    signature = hmac.new(
        _get_ws_signing_key(), payload_b64.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{payload_b64}.{signature}"


def verify_ws_token(token: str, payment_id: str) -> Optional[str]:
    """
    Verify a scoped WebSocket token against payment_id and expiration.
    Returns merchant_id on success, or None on any validation failure.
    """
    if not token or "." not in token:
        return None
    payload_b64, provided_sig = token.rsplit(".", 1)
    if not payload_b64 or not provided_sig:
        return None

    expected_sig = hmac.new(
        _get_ws_signing_key(), payload_b64.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_sig, provided_sig):
        return None

    padding = "=" * (-len(payload_b64) % 4)
    try:
        decoded = base64.urlsafe_b64decode((payload_b64 + padding).encode("ascii")).decode(
            "utf-8"
        )
        token_merchant_id, token_payment_id, exp_str = decoded.split("|", 2)
        exp_ts = int(exp_str)
    except Exception:
        return None

    if token_payment_id != payment_id:
        return None
    if exp_ts < int(time.time()):
        return None

    return token_merchant_id
