import ipaddress
import socket
from typing import Optional
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Security, WebSocket, status
from fastapi.security.api_key import APIKeyHeader
from sqlalchemy.orm import Session

from autopay.core.config import settings
from autopay.core.database import get_db
from autopay.core.encryption import hash_api_key
from autopay.models.payment import Merchant

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain"}


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_webhook_url(url: str) -> tuple[bool, str]:
    """Validate an outbound webhook URL against SSRF and insecure-scheme rules."""
    if not url or not url.strip():
        return False, "Webhook URL cannot be empty"

    parsed = urlparse(url.strip())
    hostname = parsed.hostname
    if not hostname:
        return False, "Invalid webhook URL host"

    if parsed.username is not None or parsed.password is not None:
        return False, "Webhook URL must not contain embedded credentials"

    if settings.ALLOW_PRIVATE_WEBHOOKS:
        if parsed.scheme not in {"http", "https"}:
            return False, "Webhook URL must use http:// or https://"
        return True, ""

    if parsed.scheme != "https":
        return False, "Webhook URL must use https://"

    lower_host = hostname.lower().rstrip(".")
    if (
        lower_host in _BLOCKED_HOSTNAMES
        or lower_host.endswith(".local")
        or lower_host.endswith(".internal")
    ):
        return False, "Private or internal webhook hosts are not allowed"

    try:
        ip_literal = ipaddress.ip_address(lower_host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            return False, "Private or internal IP addresses are not allowed"
        return True, ""

    if "." not in lower_host:
        return False, "Single-label internal hostnames are not allowed"

    try:
        addr_infos = socket.getaddrinfo(
            hostname, parsed.port or 443, type=socket.SOCK_STREAM
        )
    except OSError:
        return False, "Webhook host could not be resolved"

    if not addr_infos:
        return False, "Webhook host could not be resolved"

    for info in addr_infos:
        ip_str = str(info[4][0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, "Webhook host resolved to an invalid IP"
        if _is_disallowed_ip(resolved_ip):
            return False, "Webhook host resolves to a private or internal IP"

    return True, ""


def get_current_merchant(
    api_key: str = Security(api_key_header), db: Session = Depends(get_db)
) -> Merchant:
    """
    Validates the API key and returns the authenticated Merchant.
    The raw key is hashed before DB lookup — the plain key never touches the DB.
    """
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Missing X-API-Key header"
        )

    # Hash the incoming key and look up the hash in the DB
    key_hash = hash_api_key(api_key)
    merchant = db.query(Merchant).filter(Merchant.api_key_hash == key_hash).first()

    if not merchant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid API Key")
    return merchant


def get_current_merchant_ws(
    websocket: WebSocket, db: Session = Depends(get_db)
) -> Optional[Merchant]:
    """Authenticate a WebSocket client via X-API-Key header or api_key query param."""
    api_key = websocket.headers.get("x-api-key") or websocket.query_params.get("api_key")
    if not api_key:
        return None
    key_hash = hash_api_key(api_key)
    return db.query(Merchant).filter(Merchant.api_key_hash == key_hash).first()
