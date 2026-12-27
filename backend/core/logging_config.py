"""Phase 10A — centralized structured logging + request correlation.

Provides:
  * per-request correlation `contextvars` (`request_id`, `user_id`, `barn_id`)
  * a `ContextFilter` that injects those onto every `LogRecord`
  * a `RedactionFilter` that scrubs secrets/tokens from `record.msg` /
    `record.args` **before** formatting (backstop only — the primary defense is
    never passing sensitive data to loggers)
  * JSON (production default) and human-readable plain (dev default) formatters
  * `configure_logging()` to wire the root logger

This module is observability-only. It never persists anything, never writes the
`audit_log` collection, and emits no audit events — audit logging
(`core/audit.py`) remains the sole compliance trail.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone

from core.config import is_production

# ---------------------------------------------------------------- context vars
request_id_var: contextvars.ContextVar = contextvars.ContextVar("request_id", default=None)
# FF-43-R004 (the lead, 19 Dec 2026): the id that ties one request's audit rows together (context.correlation_id with
# IDENTITY_FEATURES=audit_context). RequestContextMiddleware makes a fresh one on every request and never takes it from
# a header: X-Request-ID is chosen by the caller, which is fine for logs, but in an audit row it would let a caller
# link its own rows to someone else's request.
audit_correlation_var: contextvars.ContextVar = contextvars.ContextVar("audit_correlation_id", default=None)
# The audit correlation id of a request that passed a platform gate's role check (mark_platform_gated, which
# core.permissions.require_platform_role and each hand-written platform gate call just after that check, before the
# session step). A row such a request writes that names no barn, a refusal at the session step included, is filed with
# the platform (core.audit.build_entry). It holds the
# request's own correlation id, never a flag, so it needs no clearing: RequestContextMiddleware makes a fresh id for
# every request, a mark left by an earlier request on the same task never matches the next one's, and outside a request
# there is no id to mark. Work the request starts keeps it: a background task runs in the request's context, and a task
# made with create_task in a copy of it.
platform_gated_var: contextvars.ContextVar = contextvars.ContextVar("platform_gated", default=None)
user_id_var: contextvars.ContextVar = contextvars.ContextVar("user_id", default=None)
barn_id_var: contextvars.ContextVar = contextvars.ContextVar("barn_id", default=None)
# F-28-2: the caller's role, so a log read can answer "which role called this route".
user_role_var: contextvars.ContextVar = contextvars.ContextVar("user_role", default=None)
# The route a log line belongs to, for one written below the request log. The path only, never the query string.
request_method_var: contextvars.ContextVar = contextvars.ContextVar("request_method", default=None)
request_path_var: contextvars.ContextVar = contextvars.ContextVar("request_path", default=None)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Routes whose path carries a working bearer token (FF-31-R006): a share link is usable by anyone holding it until it
# expires, so its token is never written to a log line or sent to Sentry. Every place that records a request path or
# URL masks it through mask_token_paths; a new token-in-path route is added here and is covered everywhere.
TOKEN_PATH_PREFIXES = ("/api/shared-horse-document/",)
TOKEN_MASK = "[token]"
# Any case and repeated slashes too: the route matches neither, but the request log and Sentry still record the path.
_TOKEN_PATH_RE = re.compile(
    "(" + "|".join("/+".join(re.escape(part) for part in p.split("/")) for p in TOKEN_PATH_PREFIXES) + r")[^\s\"'?#&]+",
    re.IGNORECASE)


def mask_token_paths(text):
    """Replace the token in any token-carrying path inside ``text`` (a path, a URL or a formatted line)."""
    if not isinstance(text, str) or not text:
        return text
    return _TOKEN_PATH_RE.sub(lambda m: m.group(1) + TOKEN_MASK, text)


def sanitize_request_id(raw) -> str:
    """Accept a caller-supplied id only if safely bounded; else generate one."""
    if isinstance(raw, str) and _REQUEST_ID_RE.match(raw):
        return raw
    return uuid.uuid4().hex


def set_user_context(user_id=None, barn_id=None, role=None) -> None:
    """Best-effort, exception-safe correlation setter (used by get_current_user).

    Stores ONLY the opaque user id + barn id — never email/token/headers/the
    full user document. Failures are swallowed so this can never affect auth.
    """
    try:
        if user_id is not None:
            user_id_var.set(user_id)
        if barn_id is not None:
            barn_id_var.set(barn_id)
        if role is not None:
            user_role_var.set(str(role)[:40])
    except Exception:
        pass


def mark_platform_gated() -> None:
    """Mark the current request as one that passed a platform gate's role check (platform_gated_var). Every platform
    gate calls this just after its role check passes and before privileged_session.enforce, so a refusal at the session
    step is filed with the platform too; a role refusal never reaches it. Never raises."""
    try:
        correlation = audit_correlation_var.get()
        if correlation is not None:
            platform_gated_var.set(correlation)
    except Exception:
        pass


def platform_gated() -> bool:
    """True in a request that passed a platform gate's role check, and in work that request started."""
    correlation = audit_correlation_var.get()
    return correlation is not None and platform_gated_var.get() == correlation


# ---------------------------------------------------------------- redaction
_SENSITIVE = "password|token|secret|authorization|credential|apikey|jwt|hash"
_KV_RE = re.compile(
    r"(?i)\b([A-Za-z0-9_-]*(?:" + _SENSITIVE + r")[A-Za-z0-9_-]*)\s*[=:]\s*\"?([^\s,;\"]+)\"?"
)
_BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9._\-]{10,}")
_REDACTED = "[REDACTED]"


def _redact_text(s: str) -> str:
    s = _KV_RE.sub(lambda m: f"{m.group(1)}={_REDACTED}", s)
    s = _BEARER_RE.sub("Bearer " + _REDACTED, s)
    s = _JWT_RE.sub(_REDACTED, s)
    return s


def _redact_value(v):
    return _redact_text(v) if isinstance(v, str) else v


class RedactionFilter(logging.Filter):
    """Scrub sensitive fragments from `record.msg` / `record.args` pre-format."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            if isinstance(record.msg, str):
                record.msg = _redact_text(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {k: _redact_value(v) for k, v in record.args.items()}
                else:
                    record.args = tuple(_redact_value(a) for a in record.args)
        except Exception:
            pass
        return True


class ContextFilter(logging.Filter):
    """Inject per-request correlation ids onto every record."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        record.request_id = request_id_var.get()
        record.user_id = user_id_var.get()
        record.barn_id = barn_id_var.get()
        record.user_role = user_role_var.get()
        return True


# ---------------------------------------------------------------- formatters
_EXTRA_FIELDS = ("method", "path", "status_code", "duration_ms")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None),
            "user_id": getattr(record, "user_id", None),
            "barn_id": getattr(record, "barn_id", None),
            "user_role": getattr(record, "user_role", None),
        }
        for f in _EXTRA_FIELDS:
            val = getattr(record, f, None)
            if val is not None:
                base[f] = val
        if record.exc_info:
            base["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            base["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(base, default=str)


class PlainFormatter(logging.Formatter):
    """Human-readable dev format that still surfaces correlation fields."""

    def __init__(self):
        super().__init__("%(asctime)s %(levelname)s %(name)s %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        extras = []
        rid = getattr(record, "request_id", None)
        if rid:
            extras.append(f"rid={rid}")
        uid = getattr(record, "user_id", None)
        if uid:
            extras.append(f"user={uid}")
        bid = getattr(record, "barn_id", None)
        if bid:
            extras.append(f"barn={bid}")
        for f in _EXTRA_FIELDS:
            v = getattr(record, f, None)
            if v is not None:
                extras.append(f"{f}={v}")
        return f"{msg} | {' '.join(extras)}" if extras else msg


def resolve_log_format(env=None) -> str:
    e = os.environ if env is None else env
    fmt = (e.get("LOG_FORMAT") or "").strip().lower()
    if fmt in ("json", "plain"):
        return fmt
    return "json" if is_production(e) else "plain"


# ---------------------------------------------------------------- access log
# uvicorn logs each request as '%s - "%s %s HTTP/%s" %d' on "uvicorn.access", the third
# argument being the path *with its query string*. A query can carry what must not sit in a
# log (an assist search for an email or name, a reason from an older client), so the line
# keeps method, path and status and drops everything after "?".
ACCESS_LOGGER = "uvicorn.access"


class AccessLogQueryFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            # the query string is dropped, and a share-link token in the path is masked (FF-31-R006)
            record.args = args[:2] + (mask_token_paths(args[2].split("?", 1)[0]),) + args[3:]
        return True


def install_access_log_filter() -> None:
    """Put the filter on the uvicorn.access logger itself (once). uvicorn configures that
    logger before it imports the app, and this runs at import, so the filter stays."""
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, AccessLogQueryFilter) for f in logger.filters):
        logger.addFilter(AccessLogQueryFilter())


def configure_logging() -> None:
    """Wire the root logger with context + redaction filters and a formatter."""
    level = (os.environ.get("LOG_LEVEL", "INFO") or "INFO").upper()
    formatter = JsonFormatter() if resolve_log_format() == "json" else PlainFormatter()

    handler = logging.StreamHandler()
    handler.addFilter(ContextFilter())
    handler.addFilter(RedactionFilter())
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    install_access_log_filter()
