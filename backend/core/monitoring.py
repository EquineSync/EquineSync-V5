"""Sentry monitoring bootstrap.

The SDK is intentionally dormant unless a DSN is configured. This lets the same
source run in local/dev/test without emitting telemetry, while production can
turn monitoring on through environment variables only.

What Sentry receives must not include the content of people's records (the
privacy page says so). For every route, listed below or not, no request body,
no frame variables and no query string leave. The SDK is told not to collect
them where it has an option for it, and ``_drop_record_content`` removes them
from every error and trace as well, so one missed or renamed option does not
undo the rule. The path and module lists below remain: they also cover
responses, whole requests and log records.
"""
from __future__ import annotations

import os
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

from core.logging_config import mask_token_paths, request_path_var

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
# Rider health (FF-48-R005) is consumer health data: its frames lose their variables wherever they run (export,
# account deletion), and so does every frame of a request to the routes below, because FastAPI's own frames hold the
# parsed body too.
# A message send's frames (FF-31-R002) hold the message itself (subject, body, recipients), its sender and any
# database error, whose text can name a host; its error logs carry the stack, so they drop their variables too, and,
# since they run in the request's scope, its request body (_NO_BODY_LOGGERS).
_NO_LOCALS_MODULES = ("core.inbox_gmail", "routes.inbox_gmail", "core.attio_leads", "routes.public_leads",
                      "httpx", "httpcore", "core.rider_health", "routes.rider_health",
                      "core.provider_messaging", "core.communication_commands")
# Requests whose body or working data can carry rider-health readings: no request body and no frame variables are
# sent for them, from any module. The account export carries the person's readings in its working data.
# A share link's token is a working bearer token (FF-31-R006): the route's frames hold it as a variable, so they
# send none, like the paths above.
_NO_DATA_PATHS = ("/api/rider-health", "/api/account/export", "/api/shared-horse-document")


_PRIVATE_OAUTH_PATHS = ("/api/calendar-import/", "/api/calendar-sync/google/", "/api/auth/google/")


def _private_oauth_request(event=None) -> bool:
    # A provider may put its credential in any part of a redirect, error, span or frame.
    # Drop this request's telemetry as a unit. The ordinary API status and count-only audit remain available.
    event = event or {}
    paths = (request_path_var.get(), (event.get("request") or {}).get("url"), event.get("transaction"))
    for raw in paths:
        if isinstance(raw, str):
            path = raw.split(" ", 1)[-1].split("?", 1)[0]
            if path.startswith(("http://", "https://")):
                path = path.split("/", 3)[3] if path.count("/") >= 3 else ""
                path = "/" + path
            if path.startswith(_PRIVATE_OAUTH_PATHS):
                return True
    return False


def _is_no_data_request(event: dict[str, Any]) -> bool:
    url = str((event.get("request") or {}).get("url") or "")
    path = urlsplit(url).path if url else ""
    names = (path, str(event.get("transaction") or ""))
    return any(name == p or name.startswith(p + "/") for name in names for p in _NO_DATA_PATHS)


def _credential_operation(event: dict[str, Any], frames: list) -> bool:
    # Framework frames can hold parsed inputs and serialized responses. Match the
    # concrete URL, the route template, or the active request when available.
    for raw in ((event.get("request") or {}).get("url"), event.get("transaction"), request_path_var.get()):
        if not isinstance(raw, str):
            continue
        path = urlsplit(raw.split(" ", 1)[-1]).path.rstrip("/")
        if path.startswith("/api/auth/") or (
                path.startswith("/api/student-profiles/") and path.endswith("/issue-login")):
            return True

    # BackgroundTasks may have no request. A mail send can run in a worker
    # thread with only provider and executor frames, both holding its payload.
    for frame in frames:
        module = frame.get("module") or ""
        function = (frame.get("function") or "").rsplit(".", 1)[-1]
        if module in ("routes.auth", "core.auth_tokens") or module.startswith("resend."):
            return True
        if (module, function) in {
            ("routes.student_guardians", "issue_student_login"),
            ("auth_security", "rotate_refresh_token"), ("auth_security", "issue_refresh_token"),
            ("auth_security", "_refresh_candidate"), ("auth_security", "consume_refresh_token"),
            ("auth_security", "revoke_refresh_token"), ("auth_security", "_hash_token"),
            ("mailer", "send"), ("mailer", "render"),
        }:
            return True
    return False


def _event_frames(event):
    for section in ("exception", "threads"):
        for value in (event.get(section) or {}).get("values") or []:
            yield from ((value or {}).get("stacktrace") or {}).get("frames") or []


_NO_BODY_LOGGERS = ("core.provider_messaging", "core.communication_commands")


_FILTERED = "[Filtered]"
_QUERY_KEYS = ("http.query", "url.query", "http.fragment", "url.fragment")
_URL_KEYS = ("url", "http.url", "url.full", "to", "from")


def _without_query(url: str) -> str:
    return url.split("?", 1)[0].split("#", 1)[0]


def _drop_queries(data: Any) -> None:
    """The query string of a request, in or out, can be what someone searched for. ``data`` is a span's, a trace's or
    a breadcrumb's."""
    if not isinstance(data, dict):
        return
    for key in _QUERY_KEYS:
        if data.get(key):
            data[key] = _FILTERED
    for key in _URL_KEYS:
        if isinstance(data.get(key), str):
            data[key] = _without_query(data[key])


def _drop_record_content(event: dict[str, Any]) -> None:
    """No body, no cookies, no frame variables and no query string, whatever the route and whatever the SDK collected."""
    for frame in _event_frames(event):
        frame.pop("vars", None)
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "cookies", "query_string"):
            if request.get(key):
                request[key] = _FILTERED
        if isinstance(request.get("url"), str):
            request["url"] = _without_query(request["url"])
        headers = request.get("headers")
        for key in list(headers) if isinstance(headers, dict) else []:
            if str(key).lower() in ("referer", "referrer") and isinstance(headers[key], str):
                headers[key] = _without_query(headers[key])
    _drop_queries(((event.get("contexts") or {}).get("trace") or {}).get("data"))
    for span in event.get("spans") or []:
        _drop_queries(span.get("data"))
        if str(span.get("op") or "").startswith("http") and isinstance(span.get("description"), str):
            span["description"] = _without_query(span["description"])
    for crumb in (event.get("breadcrumbs") or {}).get("values") or []:
        _drop_queries(crumb.get("data"))


def _scrub_sensitive_data(event: dict[str, Any]) -> None:
    # An assist read's frames hold its reason (route locals, the ASGI scope's raw headers and
    # query string), so an error during one keeps no frame variables at all; nor does a request
    # that can carry rider-health readings.
    assist = _ASSIST_PATH in str((event.get("request") or {}).get("url") or "")
    frames = list(_event_frames(event))
    credential_operation = _credential_operation(event, frames)
    no_data = _is_no_data_request(event) or credential_operation
    every_frame = assist or no_data
    for frame in frames:
        module = str(frame.get("module") or "")
        if every_frame or any(module == name or module.startswith(name + ".") for name in _NO_LOCALS_MODULES):
            frame.pop("vars", None)

    request = event.get("request")
    if isinstance(request, dict) and "data" in request and (
            no_data or str(event.get("logger") or "") in _NO_BODY_LOGGERS):
        request["data"] = "[Filtered]"
    if credential_operation:
        response = (event.get("contexts") or {}).get("response")
        if isinstance(response, dict) and "data" in response:
            response["data"] = "[Filtered]"


_GOOGLE_HOSTS = ("googleapis.com", "accounts.google.com")


def _scrub_google_http(data: Any) -> None:
    """Gmail search filters travel in the query string; keep only the host and path."""
    if not isinstance(data, dict) or not any(host in str(data.get("url") or "") for host in _GOOGLE_HOSTS):
        return
    data["url"] = str(data["url"]).split("?", 1)[0]
    for key in ("http.query", "http.fragment"):
        if key in data:
            data[key] = "[Filtered]"


# A verification or reset link carries its proof as the ``token`` query parameter (routes/auth.py builds
# ``<origin>/verify-email?token=...`` and ``<origin>/reset-password?token=...``). Frame variables and bodies are
# dropped for these operations, but a mail provider or HTTP client can quote the message it was handed in the error
# it raises, and a breadcrumb can record a URL. So the parameter's value is taken out of an event's text: exception
# messages, a logged message and its arguments, and breadcrumbs. Only this marked form can be recognised: a proof
# quoted with nothing naming it is not.
_TOKEN_QUERY_RE = re.compile(r"(?i)((?:^|[?&])(?:amp;)?token=)[^&#\s\"'<>]+")


def _mask_link_proofs(value: Any) -> Any:
    """``value`` with every ``token`` query value replaced, through lists and dicts; anything not text is kept."""
    if isinstance(value, str):
        return _TOKEN_QUERY_RE.sub(r"\1[Filtered]", value)
    if isinstance(value, list):
        return [_mask_link_proofs(item) for item in value]
    if isinstance(value, dict):
        return {key: _mask_link_proofs(item) for key, item in value.items()}
    return value


def _mask_event_text(event: dict[str, Any]) -> None:
    """A link's proof never leaves in an exception message or in the logged message that carries one."""
    for value in (event.get("exception") or {}).get("values") or []:
        if isinstance(value, dict) and isinstance(value.get("value"), str):
            value["value"] = _mask_link_proofs(value["value"])
    logentry = event.get("logentry")
    if isinstance(logentry, dict):
        for key in ("message", "formatted", "params"):
            if key in logentry:
                logentry[key] = _mask_link_proofs(logentry[key])
    if isinstance(event.get("message"), str):
        event["message"] = _mask_link_proofs(event["message"])


def _mask_crumb(crumb: dict[str, Any]) -> None:
    """A share-link token never leaves in a breadcrumb: its message, or any text in its data (FF-31-R006). Nor does
    a verification or reset link's proof (``_mask_link_proofs``)."""
    if isinstance(crumb.get("message"), str):
        crumb["message"] = _mask_link_proofs(mask_token_paths(crumb["message"]))
    data = crumb.get("data")
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str):
                data[key] = _mask_link_proofs(mask_token_paths(value))


def _before_breadcrumb(crumb: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    if _private_oauth_request():
        return None
    _scrub_google_http(crumb.get("data"))
    _drop_queries(crumb.get("data"))
    _mask_crumb(crumb)
    return crumb


def _scrub_request(event: dict[str, Any]) -> None:
    request = event.get("request") or {}
    # FF-31-R006: a share link's token never leaves in the request URL or the transaction name.
    if isinstance(request.get("url"), str):
        request["url"] = mask_token_paths(request["url"])
    if isinstance(event.get("transaction"), str):
        event["transaction"] = mask_token_paths(event["transaction"])
    headers = request.get("headers") or {}
    if isinstance(headers, dict):
        for key in list(headers):
            if any(marker in str(key).lower() for marker in _SENSITIVE_KEYS):
                headers[key] = "[Filtered]"
            elif isinstance(headers[key], str):
                # a later request's Referer can carry a share link (FF-31-R006)
                headers[key] = mask_token_paths(headers[key])
    if _ASSIST_PATH in str(request.get("url") or "") and request.get("query_string"):
        request["query_string"] = "[Filtered]"


def _before_send_transaction(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    if _private_oauth_request(event):
        return None
    _drop_record_content(event)
    for span in event.get("spans") or []:
        _scrub_google_http(span.get("data"))
    _scrub_request(event)
    _scrub_sensitive_data(event)
    return event


def _before_send(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    if _private_oauth_request(event):
        return None
    _drop_record_content(event)
    _scrub_sensitive_data(event)
    _mask_event_text(event)
    for crumb in (event.get("breadcrumbs") or {}).get("values") or []:
        _scrub_google_http(crumb.get("data"))
        _mask_crumb(crumb)
    _scrub_request(event)
    event["extra"] = _redact_mapping(event.get("extra") or {})
    event["contexts"] = _redact_mapping(event.get("contexts") or {})
    return event


def _before_send_log(log: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    """Sentry Logs (enable_logs): a share-link token never leaves in a log's body or attributes (FF-31-R006). Only
    ``sentry_sdk.logger`` calls reach Sentry Logs today: stdlib logging does not (LoggingIntegration's
    capture_sentry_logs is off), so this covers those calls and any future capture_sentry_logs=True."""
    if _private_oauth_request():
        return None
    if isinstance(log.get("body"), str):
        log["body"] = mask_token_paths(log["body"])
    attributes = log.get("attributes")
    if isinstance(attributes, dict):
        for key, value in attributes.items():
            if isinstance(value, str):
                attributes[key] = mask_token_paths(value)
    return log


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
        max_request_body_size="never",
        include_local_variables=False,
        attach_stacktrace=True,
        traces_sampler=_traces_sampler,
        before_send=_before_send,
        before_breadcrumb=_before_breadcrumb,
        before_send_transaction=_before_send_transaction,
        before_send_log=_before_send_log,
        enable_logs=True,
    )
    sentry_sdk.set_tag("service", "equinesync-api")
    return True
