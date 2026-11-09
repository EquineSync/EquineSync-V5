"""Sentry monitoring bootstrap.

The SDK is intentionally dormant unless a DSN is configured. This lets the same
source run in local/dev/test without emitting telemetry, while production can
turn monitoring on through environment variables only.
"""
from __future__ import annotations

import os
from typing import Any, Mapping

_SENSITIVE_KEYS = (
    "authorization",
    "cookie",
    "password",
    "token",
    "secret",
    "api_key",
    "apikey",
    "refresh",
    "stripe",
    "docusign",
    "storage_access_key",
    "storage_secret",
    # Assist reads: the stated reason often names a person (X-Assist-Reason / X-Assist-Case-Ref).
    "x-assist",
)
# Assist reads (FD-31): the query string can carry a person's email or name (search) or the
# reason and reference from an older client, so it never leaves in an event.
_ASSIST_PATH = "/admin/portal/assist"


def sentry_configured(env: Mapping[str, str] | None = None) -> bool:
    e = os.environ if env is None else env
    return bool((e.get("SENTRY_DSN") or "").strip())


def _redact_mapping(value: Any) -> Any:
    if isinstance(value, dict):
        clean = {}
        for key, inner in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in _SENSITIVE_KEYS):
                clean[key] = "[Filtered]"
            else:
                clean[key] = _redact_mapping(inner)
        return clean
    if isinstance(value, list):
        return [_redact_mapping(item) for item in value]
    return value


# Frames whose local variables can hold OAuth tokens or client secrets (FF-05-R009
# inbox import and the HTTP client it calls): their variables are dropped from
# every event, whatever their names.
_NO_LOCALS_MODULES = ("core.inbox_gmail", "routes.inbox_gmail", "core.attio_leads", "routes.public_leads",
                      "httpx", "httpcore")


def _drop_sensitive_frame_vars(event: dict[str, Any]) -> None:
    # An assist read's frames hold its reason (route locals, the ASGI scope's raw headers and
    # query string), so an error during one keeps no frame variables at all.
    assist = _ASSIST_PATH in str((event.get("request") or {}).get("url") or "")
    for section in ("exception", "threads"):
        for value in (event.get(section) or {}).get("values") or []:
            for frame in ((value or {}).get("stacktrace") or {}).get("frames") or []:
                module = str(frame.get("module") or "")
                if assist or any(module == name or module.startswith(name + ".") for name in _NO_LOCALS_MODULES):
                    frame.pop("vars", None)


_GOOGLE_HOSTS = ("googleapis.com", "accounts.google.com")


def _scrub_google_http(data: Any) -> None:
    """Gmail search filters travel in the query string; keep only the host and path."""
    if not isinstance(data, dict) or not any(host in str(data.get("url") or "") for host in _GOOGLE_HOSTS):
        return
    data["url"] = str(data["url"]).split("?", 1)[0]
    for key in ("http.query", "http.fragment"):
        if key in data:
            data[key] = "[Filtered]"


def _before_breadcrumb(crumb: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    _scrub_google_http(crumb.get("data"))
    return crumb


def _scrub_request(event: dict[str, Any]) -> None:
    request = event.get("request") or {}
    headers = request.get("headers") or {}
    if isinstance(headers, dict):
        for key in list(headers):
            if any(marker in str(key).lower() for marker in _SENSITIVE_KEYS):
                headers[key] = "[Filtered]"
    if _ASSIST_PATH in str(request.get("url") or "") and request.get("query_string"):
        request["query_string"] = "[Filtered]"


def _before_send_transaction(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    for span in event.get("spans") or []:
        _scrub_google_http(span.get("data"))
    _scrub_request(event)
    return event


def _before_send(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    _drop_sensitive_frame_vars(event)
    for crumb in (event.get("breadcrumbs") or {}).get("values") or []:
        _scrub_google_http(crumb.get("data"))
    _scrub_request(event)
    event["extra"] = _redact_mapping(event.get("extra") or {})
    event["contexts"] = _redact_mapping(event.get("contexts") or {})
    return event


def _traces_sampler(sampling_context: dict[str, Any]) -> float:
    tx = sampling_context.get("transaction_context") or {}
    name = str(tx.get("name") or "")
    if any(path in name for path in ("/api/health", "/api/health/live", "/api/health/ready")):
        return 0.0
    # Keep pilot traffic visible without turning every request into telemetry.
    return float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0.2"))


def init_sentry() -> bool:
    dsn = (os.environ.get("SENTRY_DSN") or "").strip()
    if not dsn:
        return False

    import sentry_sdk

    sentry_sdk.init(
        dsn=dsn,
        environment=os.environ.get("SENTRY_ENVIRONMENT", os.environ.get("APP_ENV", "production")),
        release=os.environ.get("SENTRY_RELEASE") or os.environ.get("RENDER_GIT_COMMIT"),
        send_default_pii=False,
        attach_stacktrace=True,
        traces_sampler=_traces_sampler,
        before_send=_before_send,
        before_breadcrumb=_before_breadcrumb,
        before_send_transaction=_before_send_transaction,
        enable_logs=True,
    )
    sentry_sdk.set_tag("service", "equinesync-api")
    return True
