import os
from typing import Any

import sentry_sdk
from sentry_sdk.consts import DEFAULT_OPTIONS

_SENSITIVE_HEADERS = {
    "authorization",
    "cookie",
    "x-api-key",
    "x-internal-secret",
    "x-webhook-signature",
}


def scrub_sentry_event(event: Any, hint: Any) -> Any:
    """Strip stack frame local variables and sensitive request fields before sending to Sentry."""
    if not isinstance(event, dict):
        return event

    for section in ("exception", "threads"):
        values = (event.get(section) or {}).get("values") or []
        for entry in values:
            frames = (entry.get("stacktrace") or {}).get("frames") or []
            for frame in frames:
                if isinstance(frame, dict):
                    frame.pop("vars", None)

    req = event.get("request")
    if isinstance(req, dict):
        headers = req.get("headers")
        if isinstance(headers, dict):
            for key in list(headers.keys()):
                if str(key).lower() in _SENSITIVE_HEADERS:
                    headers[key] = "[Filtered]"
        req.pop("cookies", None)
        req.pop("data", None)
        req.pop("query_string", None)

    return event


def init_sentry() -> bool:
    """Initialize Sentry safely across sentry-sdk 2.x and 3.x without capturing local secrets."""
    sentry_dsn = os.getenv("SENTRY_DSN")
    if not sentry_dsn:
        return False

    options: dict[str, Any] = {
        "dsn": sentry_dsn,
        "traces_sample_rate": 1.0,
        "before_send": scrub_sentry_event,
    }
    if "data_collection" in DEFAULT_OPTIONS:
        # sentry-sdk 3.x granular privacy controls
        options["data_collection"] = {"stack_frame_variables": False}
    else:
        # sentry-sdk 2.x legacy controls
        if "send_default_pii" in DEFAULT_OPTIONS:
            options["send_default_pii"] = False
        if "include_local_variables" in DEFAULT_OPTIONS:
            options["include_local_variables"] = False

    sentry_sdk.init(**options)
    return True
