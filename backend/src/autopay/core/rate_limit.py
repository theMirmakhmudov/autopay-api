import hashlib
import ipaddress

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

_TRUSTED_PROXY_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_trusted_proxy_peer(peer_ip: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    if ip_obj.is_loopback:
        return True
    return any(ip_obj in net for net in _TRUSTED_PROXY_NETWORKS)


def get_rate_limit_key(request: Request) -> str:
    """
    Key rate limits per authenticated API key hash so tenants behind a shared
    Nginx/Cloudflare proxy cannot exhaust each other's rate-limit buckets.
    Falls back to real client IP (only trusting forwarded headers from a local/
    private proxy peer).
    """
    api_key = request.headers.get("x-api-key")
    if api_key:
        key_digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
        return f"key:{key_digest}"

    peer = get_remote_address(request)
    if _is_trusted_proxy_peer(peer):
        cf_ip = request.headers.get("cf-connecting-ip", "").strip()
        if cf_ip:
            return f"ip:{cf_ip}"
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return f"ip:{real_ip}"
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            first_hop = forwarded.split(",", 1)[0].strip()
            if first_hop:
                return f"ip:{first_hop}"

    return f"ip:{peer}"


# Initialize the global rate limiter
limiter = Limiter(key_func=get_rate_limit_key)
