import asyncio
import hmac
import ipaddress
import socket
from typing import Iterable, Optional
from urllib.parse import urlparse

import httpcore
import httpx
from fastapi import Depends, HTTPException, Security, WebSocket, status
from fastapi.security.api_key import APIKeyHeader
from sqlalchemy.orm import Session

from autopay.core.config import settings
from autopay.core.database import get_db
from autopay.core.encryption import hash_api_key, verify_ws_token
from autopay.models.payment import Merchant

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
internal_webhook_secret_header = APIKeyHeader(name="X-Internal-Secret", auto_error=False)

_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain"}
_ALLOWED_WEBHOOK_PORTS = {443, 8443}
_DNS_LOOKUP_TIMEOUT_SECONDS = 3.0


class SSRFBlockedError(httpcore.ConnectError):
    """Raised when an outbound connection resolves to a disallowed host, port, or IP."""


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _resolve_and_validate_host(hostname: str, port: int) -> tuple[bool, str, list[str]]:
    """Resolve hostname once and validate that every resolved IP is globally routable."""
    lower_host = hostname.lower().rstrip(".")
    if (
        lower_host in _BLOCKED_HOSTNAMES
        or lower_host.endswith(".local")
        or lower_host.endswith(".internal")
    ):
        return False, "Private or internal webhook hosts are not allowed", []

    try:
        ip_literal = ipaddress.ip_address(lower_host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            return False, "Private or internal IP addresses are not allowed", []
        return True, "", [str(ip_literal)]

    if "." not in lower_host:
        return False, "Single-label internal hostnames are not allowed", []

    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        return False, "Webhook host could not be resolved", []

    if not addr_infos:
        return False, "Webhook host could not be resolved", []

    validated_ips: list[str] = []
    seen: set[str] = set()
    for info in addr_infos:
        ip_str = str(info[4][0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, "Webhook host resolved to an invalid IP", []
        if _is_disallowed_ip(resolved_ip):
            return False, "Webhook host resolves to a private or internal IP", []
        if ip_str not in seen:
            seen.add(ip_str)
            validated_ips.append(ip_str)

    return True, "", validated_ips


def validate_webhook_url(url: str) -> tuple[bool, str]:
    """Validate an outbound webhook URL against SSRF, port, and scheme rules."""
    if not url or not url.strip():
        return False, "Webhook URL cannot be empty"

    parsed = urlparse(url.strip())
    hostname = parsed.hostname
    if not hostname:
        return False, "Invalid webhook URL host"

    if parsed.username is not None or parsed.password is not None:
        return False, "Webhook URL must not contain embedded credentials"

    try:
        explicit_port = parsed.port
    except ValueError:
        return False, "Invalid webhook URL port"

    if settings.ALLOW_PRIVATE_WEBHOOKS:
        if parsed.scheme not in {"http", "https"}:
            return False, "Webhook URL must use http:// or https://"
        return True, ""

    if parsed.scheme != "https":
        return False, "Webhook URL must use https://"

    port = explicit_port or 443
    if port not in _ALLOWED_WEBHOOK_PORTS:
        return False, "Webhook URL must use HTTPS port 443 or 8443"

    is_valid, reason, _ = _resolve_and_validate_host(hostname, port)
    return is_valid, reason


async def validate_webhook_url_async(
    url: str, timeout: float = _DNS_LOOKUP_TIMEOUT_SECONDS
) -> tuple[bool, str]:
    """Validate a webhook URL off the asyncio event loop with a strict timeout."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(validate_webhook_url, url), timeout=timeout)
    except asyncio.TimeoutError:
        return False, "Webhook host DNS lookup timed out"


class SSRFProtectedNetworkBackend(httpcore.AnyIOBackend):
    """
    Pins outbound TCP connections to DNS results validated immediately before
    connecting, preventing DNS rebinding while preserving TLS SNI/hostname
    verification for the original URL hostname.
    """

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Optional[Iterable[object]] = None,
    ) -> httpcore.AsyncNetworkStream:
        if settings.ALLOW_PRIVATE_WEBHOOKS:
            return await super().connect_tcp(
                host=host,
                port=port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,  # type: ignore[arg-type]
            )

        if port not in _ALLOWED_WEBHOOK_PORTS:
            raise SSRFBlockedError(f"Blocked outbound connection to disallowed port {port}")

        try:
            is_valid, reason, validated_ips = await asyncio.wait_for(
                asyncio.to_thread(_resolve_and_validate_host, host, port),
                timeout=_DNS_LOOKUP_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise SSRFBlockedError("DNS resolution timed out") from exc

        if not is_valid or not validated_ips:
            raise SSRFBlockedError(reason or "Blocked outbound host")

        last_exc: Optional[Exception] = None
        for ip_addr in validated_ips:
            try:
                return await super().connect_tcp(
                    host=ip_addr,
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,  # type: ignore[arg-type]
                )
            except Exception as exc:
                last_exc = exc

        if last_exc is not None:
            raise last_exc
        raise SSRFBlockedError("Could not connect to any validated webhook IP")


class SSRFProtectedTransport(httpx.AsyncHTTPTransport):
    """httpx AsyncHTTPTransport backed by SSRFProtectedNetworkBackend."""

    def __init__(self) -> None:
        super().__init__(verify=True, trust_env=False)
        ssl_context = getattr(self._pool, "_ssl_context", None)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            network_backend=SSRFProtectedNetworkBackend(),
        )


def create_ssrf_safe_transport() -> httpx.AsyncHTTPTransport:
    """Create an httpx transport that enforces IP validation and DNS pinning."""
    return SSRFProtectedTransport()


def get_current_merchant(
    api_key: str = Security(api_key_header), db: Session = Depends(get_db)
) -> Merchant:
    """
    Validates the API key and returns the authenticated non-banned Merchant.
    The raw key is hashed before DB lookup — the plain key never touches the DB.
    """
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Missing X-API-Key header"
        )

    key_hash = hash_api_key(api_key)
    merchant = db.query(Merchant).filter(Merchant.api_key_hash == key_hash).first()

    if not merchant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid API Key")
    if merchant.is_banned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Merchant account is banned"
        )
    return merchant


def authenticate_ws_merchant(
    websocket: WebSocket, payment_id: str, db: Session
) -> Optional[Merchant]:
    """
    Authenticate a WebSocket client via:
      1. X-API-Key header (server-to-server clients), or
      2. Short-lived, single-payment ws_token query parameter.
    Master API keys in URL query strings (?api_key=...) are intentionally rejected.
    """
    api_key = websocket.headers.get("x-api-key")
    if api_key:
        key_hash = hash_api_key(api_key)
        merchant = db.query(Merchant).filter(Merchant.api_key_hash == key_hash).first()
        if merchant and not merchant.is_banned:
            return merchant
        return None

    ws_token = websocket.query_params.get("ws_token")
    if ws_token:
        merchant_id = verify_ws_token(ws_token, payment_id)
        if not merchant_id:
            return None
        merchant = db.query(Merchant).filter(Merchant.id == merchant_id).first()
        if merchant and not merchant.is_banned:
            return merchant

    return None


def get_current_merchant_ws(
    websocket: WebSocket, db: Session = Depends(get_db)
) -> Optional[Merchant]:
    """Backward-compatible wrapper for header/token WebSocket auth."""
    payment_id = websocket.path_params.get("payment_id", "")
    return authenticate_ws_merchant(websocket, payment_id, db)


def verify_internal_webhook_secret(
    provided_secret: Optional[str] = Security(internal_webhook_secret_header),
) -> None:
    """
    Protect HTTP POST /api/v1/webhooks/telegram with a server-only secret.
    Disabled by default when INTERNAL_WEBHOOK_SECRET is unset.
    """
    expected = settings.INTERNAL_WEBHOOK_SECRET
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Telegram HTTP webhook endpoint is disabled",
        )
    if not provided_secret or not hmac.compare_digest(provided_secret, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid internal webhook secret",
        )
