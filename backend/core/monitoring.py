"""Sentry monitoring bootstrap.

The SDK is intentionally dormant unless a DSN is configured. This lets the same
source run in local/dev/test without emitting telemetry, while production can
turn monitoring on through environment variables only.

What Sentry receives must not include the content of people's records (the
privacy page says so). ``_drop_record_content`` and ``_drop_path_words`` apply
that to every error and trace, whatever the route:

* no request body, cookies or query string, and no frame variables;
* no exception text, log arguments, ``extra`` fields or breadcrumb text. A name
  in a sentence cannot be recognised, so the text goes as a whole. A log
  message stays only as its unfilled template, and only when it was given
  arguments: without any, fixed text and a finished f-string look the same;
* spans, breadcrumbs, contexts and headers keep the fields named below and
  nothing else, so a field a later SDK adds stays out until it is named here.

What is left says what failed and where: the type, the stack, the route
template, the logger with its file and line, and the request id, which finds
the full text in the API's own logs. The SDK is also told not to collect
bodies and variables. The path and module lists below remain: they also cover
responses, whole requests and log records.
"""
from __future__ import annotations

import os
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

from core.logging_config import mask_token_paths, request_id_var, request_path_var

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
# Private input recovery (#1888, the fresh reviews of 21ec116f and 4cb684ee, finding 2 each): its frames hold decrypted
# drafts (a held care-plan save's owner copy, reviewed version and readers among them) and the recovery keyring. Its
# file routes (routes.recovery_custody_operations) hold a draft's decrypted file and manifest (the fresh review of
# d12c6616, finding 1). The modules that read a draft's attachments for an official record (an invoice's, a document's,
# a provider's) hold the draft's unwrapped key and the file's decrypted manifest (the fresh review of ee51e740, B1).
# The in-app AI assistant (FD-2026-12-18-01, step 1c): its frames hold the question, the open chat's earlier turns, the
# provider's answer and the client that holds its key; the provider's SDK (anthropic) and the HTTP library it runs on
# hold the same request and its headers. That library is httpx2 and httpcore2, which "httpx" and "httpcore" do not
# cover (a name matches itself or its own submodules only), and h11, which both HTTP/1.1 connections run on and whose
# frames hold the request as it is written out, its key header and body included. Sentry is set to collect no frame variables
# (include_local_variables=False, below) and _drop_record_content removes any an event still carries; these names are a
# layer under both, should either change.
_NO_LOCALS_MODULES = ("core.inbox_gmail", "routes.inbox_gmail", "core.attio_leads", "routes.public_leads",
                      "core.attio_barns",
                      "httpx", "httpcore", "core.rider_health", "routes.rider_health",
                      "core.provider_messaging", "core.communication_commands",
                      "core.input_recovery", "core.recovery_custody", "core.recovery_custody_operations",
                      "routes.input_recovery", "core.recovery_care_editors", "core.recovery_disposition",
                      "core.recovery_attachments", "routes.recovery_custody_operations",
                      "core.invoice_attachments", "core.document_editor_commands", "core.provider_editor_commands",
                      "httpx2", "httpcore2", "h11", "anthropic", "core.assistant", "routes.assistant_chat")
# Requests whose body or working data can carry rider-health readings: no request body and no frame variables are
# sent for them, from any module. The account export carries the person's readings in its working data.
# A share link's token is a working bearer token (FF-31-R006): the route's frames hold it as a variable, so they
# send none, like the paths above.
# A private-draft request's frames, FastAPI's included, hold its draft, its parsed body, an open's key or a draft's
# decrypted file (#1888).
# The website's lead form (FF-45-R004) carries a visitor's name, contact details and message, and loading the form
# retries held leads, so both of its routes are here.
# The AI assistant's chat (step 1c): its body is the person's question and the open chat's earlier turns; a reported
# answer's (step 1d, /api/assistant/chat/reports) is the conversation and the answer. Staff read those reports at
# /api/admin/assistant, whose frames hold them.
_NO_DATA_PATHS = ("/api/rider-health", "/api/account/export", "/api/shared-horse-document", "/api/recovery-drafts",
                  "/api/account/private-export", "/api/account/private-closure-export", "/api/recovery-files",
                  "/api/public/leads", "/api/public/lead-form", "/api/assistant/chat", "/api/admin/assistant")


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
_NO_ROUTE = "/[no route]"
_QUERY_KEYS = ("http.query", "url.query", "http.fragment", "url.fragment")
# What a span, a trace or a breadcrumb may say about itself. The database host and the query are not here.
_DATA_KEYS = frozenset((
    "db.system", "db.operation", "db.mongodb.collection",
    "http.method", "http.request.method", "http.response.status_code", "status_code", "url", *_QUERY_KEYS,
    "code.filepath", "code.function", "code.lineno", "code.namespace", "sentry.op", "sentry.origin", "logged_at"))
_CONTEXTS = frozenset(("trace", "runtime", "response"))
_HEADERS = frozenset(("accept", "accept-encoding", "accept-language", "content-length", "content-type", "host",
                      "origin", "referer", "user-agent"))
_TRACE_FIELDS = frozenset(("trace_id", "span_id", "parent_span_id", "op", "status", "origin"))
# The sampling context leaves in the envelope's header, after the hooks. A caller's ``baggage`` header can write any
# part of it, so only the numbers and ids that sampling needs are kept, and only when they look like one.
_SAMPLING_FIELDS = frozenset(("trace_id", "public_key", "sample_rate", "sample_rand", "sampled"))
_SAMPLING_VALUE_RE = re.compile(r"[0-9a-fA-F.]{1,64}|[Tt]rue|[Ff]alse")
# Providers whose paths hold only their own names and ids. Any other outgoing call keeps its host alone: a stored
# file's key ends in the name its uploader gave it, and a calendar's id is often an email address.
_PATH_HOSTS = frozenset(("api.stripe.com", "api.resend.com", "api.attio.com", "gmail.googleapis.com"))
# Route parameters that are ids by name. Any other parameter (a slug, a key, a reference, a catch-all) is sent as the
# template writes it, so a new one stays out until it is named here.
_ID_PARAMS = frozenset(("id", "gid", "iid", "rid", "sid", "tid"))


def _without_query(url: str) -> str:
    return url.split("?", 1)[0].split("#", 1)[0]


def _outgoing_url(url: Any) -> str:
    try:
        parts = urlsplit(str(url))
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return _FILTERED
    path = parts.path if host in _PATH_HOSTS else ""
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{path}"


def _kept_data(data: Any) -> dict[str, Any]:
    """The named fields of a span's, a trace's or a breadcrumb's ``data``, with no query string."""
    kept = {key: value for key, value in data.items() if key in _DATA_KEYS} if isinstance(data, dict) else {}
    for key in _QUERY_KEYS:
        if kept.get(key):
            kept[key] = _FILTERED
    if "url" in kept:
        kept["url"] = _outgoing_url(kept["url"])
    if not isinstance(kept.get("db.mongodb.collection", ""), str):
        del kept["db.mongodb.collection"]      # a command that names no collection puts its own value here
    return kept


def _clean_span(span: dict[str, Any]) -> None:
    """A span's description is the query, or the whole URL called; it is written again from what may be kept."""
    op, text = str(span.get("op") or ""), span.pop("description", None)
    span.pop("tags", None)                     # the database integration copies its data here
    data = span["data"] = _kept_data(span.get("data"))
    if op.startswith("db"):
        text = " ".join(data[key] for key in ("db.operation", "db.mongodb.collection") if data.get(key))
    elif op.startswith("http"):
        text = " ".join(str(data[key]) for key in ("http.method", "url") if data.get(key))
    elif not op.startswith("middleware."):     # a middleware span is described by its class name
        text = None
    if text:
        span["description"] = text


def _clean_crumb(crumb: dict[str, Any]) -> None:
    crumb.pop("message", None)
    crumb["data"] = _kept_data(crumb.get("data"))


def _logged_at(record: Any) -> str:
    return f"{record.filename}:{record.lineno}"


def _clean_message(event: dict[str, Any], record: Any) -> None:
    """The template of a log call that was given arguments; otherwise where the call is. The arguments and the
    filled-in text never leave."""
    logentry = event.pop("logentry", None)
    event.pop("message", None)
    if isinstance(logentry, dict) and logentry.get("params") and isinstance(logentry.get("message"), str):
        event["logentry"] = {"message": logentry["message"]}
    elif record is not None:
        event["logentry"] = {"message": f"{record.name} at {_logged_at(record)}"}


def _drop_record_content(event: dict[str, Any], hint: Mapping[str, Any] | None = None) -> None:
    """Everything that can hold what a person wrote, whatever the route and whatever the SDK collected. The path is
    left to ``_drop_path_words``, because the rules below read it first."""
    for frame in _event_frames(event):
        frame.pop("vars", None)
    for raised in (event.get("exception") or {}).get("values") or []:
        raised.pop("value", None)
        for key in ("data", "description", "meta"):
            (raised.get("mechanism") or {}).pop(key, None)
    _clean_message(event, (hint or {}).get("log_record"))
    event.pop("extra", None)
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("data", "cookies", "query_string"):
            if request.get(key):
                request[key] = _FILTERED
        if isinstance(request.get("url"), str):
            request["url"] = _without_query(request["url"])
        headers = request.get("headers")
        for key in list(headers) if isinstance(headers, dict) else []:
            if str(key).lower() not in _HEADERS:
                headers[key] = _FILTERED
            elif str(key).lower() == "referer":
                headers[key] = _without_query(str(headers[key]))
    contexts = event["contexts"] = {
        key: value for key, value in (event.get("contexts") or {}).items() if key in _CONTEXTS}
    trace = contexts.get("trace")
    if isinstance(trace, dict):
        contexts["trace"] = {key: value for key, value in trace.items() if key in _TRACE_FIELDS}
        contexts["trace"]["data"] = _kept_data(trace.get("data"))
        contexts["trace"]["dynamic_sampling_context"] = {
            key: value for key, value in (trace.get("dynamic_sampling_context") or {}).items()
            if key in _SAMPLING_FIELDS and _SAMPLING_VALUE_RE.fullmatch(str(value))}
    for span in event.get("spans") or []:
        _clean_span(span)
    for crumb in (event.get("breadcrumbs") or {}).get("values") or []:
        _clean_crumb(crumb)


def _is_id_param(segment: str) -> bool:
    name = segment[1:-1]
    return segment.startswith("{") and (name in _ID_PARAMS or name.endswith("_id"))


def _drop_path_words(event: dict[str, Any]) -> None:
    """A request's path keeps its ids; any other parameter is sent as the route template writes it. A request that
    matched no route has no template, and its path is whatever was typed, so none of it is sent."""
    source = (event.get("transaction_info") or {}).get("source")
    if not source:
        return                                 # not a request: the SDK names every request's source
    name, request = event.get("transaction"), event.get("request")
    template = name if source == "route" and isinstance(name, str) and name.startswith("/") else None
    if source == "url":
        event["transaction"] = _NO_ROUTE
    if not isinstance(request, dict) or not isinstance(request.get("url"), str):
        return
    parts = urlsplit(request["url"])
    path = template or _NO_ROUTE
    typed, written = parts.path.split("/"), path.split("/")
    if template and len(typed) == len(written):
        path = "/".join(t if _is_id_param(w) else w for t, w in zip(typed, written))
    request["url"] = f"{parts.scheme}://{parts.netloc}{path}"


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
    _clean_crumb(crumb)
    record = (hint or {}).get("log_record")
    if record is not None:
        crumb["data"]["logged_at"] = _logged_at(record)
    _scrub_google_http(crumb.get("data"))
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
    _drop_record_content(event, hint)
    for span in event.get("spans") or []:
        _scrub_google_http(span.get("data"))
    _scrub_request(event)
    _scrub_sensitive_data(event)
    _drop_path_words(event)
    return event


def _before_send(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    if _private_oauth_request(event):
        return None
    _drop_record_content(event, hint)
    _scrub_sensitive_data(event)
    _mask_event_text(event)
    for crumb in (event.get("breadcrumbs") or {}).get("values") or []:
        _scrub_google_http(crumb.get("data"))
        _mask_crumb(crumb)
    _scrub_request(event)
    event["contexts"] = _redact_mapping(event.get("contexts") or {})
    _drop_path_words(event)
    request_id = request_id_var.get()
    if request_id:
        event["tags"] = {**(event.get("tags") or {}), "request_id": request_id}
    return event


def _before_send_log(log: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    """Sentry Logs (enable_logs): the unfilled template, with no arguments or attributes of ours, as for a logged error;
    and a share-link token never leaves in it (FF-31-R006). Only ``sentry_sdk.logger`` calls reach Sentry Logs, and
    the API makes none today: stdlib logging does not (LoggingIntegration's capture_sentry_logs is off), so this
    covers a future caller and any future capture_sentry_logs=True."""
    if _private_oauth_request():
        return None
    attributes = log.get("attributes")
    attributes = attributes if isinstance(attributes, dict) else {}
    template = attributes.get("sentry.message.template")
    log["body"] = mask_token_paths(template) if isinstance(template, str) else _FILTERED
    log["attributes"] = {key: value for key, value in attributes.items()
                         if key.startswith(("sentry.", "code.")) and not key.startswith("sentry.message.")}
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
