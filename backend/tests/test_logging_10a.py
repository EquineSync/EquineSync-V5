"""Phase 10A — structured logging + request correlation.

Unit tests (no live server) for the request-id sanitizer, redaction filter, and
JSON formatter, plus pure-ASGI middleware tests (driven directly with
asyncio.run, mirroring test_dispatch_retry.py — no pytest-asyncio dependency)
that prove:
  * an additive X-Request-ID header (valid incoming echoed, bad incoming -> generated)
  * the request-completion log for an AUTHENTICATED request carries user_id/barn_id
    set downstream (proves contextvar propagation through pure ASGI)
  * an unauthenticated request does NOT inherit prior user/barn context (no leak)
"""
import asyncio
import json
import logging

from core import logging_config as lc
from core.middleware import RequestContextMiddleware


# ----------------------------------------------------------------- unit: sanitize

def test_sanitize_request_id_accepts_valid():
    assert lc.sanitize_request_id("abc-123_DEF.4") == "abc-123_DEF.4"


def test_sanitize_request_id_rejects_invalid_and_generates():
    for bad in ["has spaces", "a" * 65, "bad/slash", "", None, 123]:
        out = lc.sanitize_request_id(bad)
        assert lc._REQUEST_ID_RE.match(out)  # always a safe id
        assert out != bad


# ----------------------------------------------------------------- unit: redaction

def test_redaction_scrubs_msg_kv():
    rec = logging.LogRecord("n", logging.INFO, "p", 1, "user token=abc123secret done", None, None)
    lc.RedactionFilter().filter(rec)
    assert "abc123secret" not in rec.getMessage()
    assert "[REDACTED]" in rec.getMessage()


def test_redaction_scrubs_args_bearer_and_jwt():
    rec = logging.LogRecord("n", logging.INFO, "p", 1, "auth %s", ("Bearer eyJabcDEF1234567890",), None)
    lc.RedactionFilter().filter(rec)
    out = rec.getMessage()
    assert "eyJabcDEF1234567890" not in out
    assert "[REDACTED]" in out


# ----------------------------------------------------------------- unit: formatter

def test_json_formatter_includes_fields():
    rec = logging.LogRecord("n", logging.INFO, "p", 1, "hi", None, None)
    rec.request_id, rec.user_id, rec.barn_id = "r1", "u1", "b1"
    rec.method, rec.path, rec.status_code, rec.duration_ms = "GET", "/x", 200, 1.23
    out = json.loads(lc.JsonFormatter().format(rec))
    assert out["request_id"] == "r1" and out["user_id"] == "u1" and out["barn_id"] == "b1"
    assert out["method"] == "GET" and out["path"] == "/x" and out["status_code"] == 200


def test_resolve_log_format_override():
    assert lc.resolve_log_format({"LOG_FORMAT": "json"}) == "json"
    assert lc.resolve_log_format({"LOG_FORMAT": "plain"}) == "plain"
    assert lc.resolve_log_format({"APP_ENV": "development"}) == "plain"


# ----------------------------------------------------------------- middleware harness

class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.addFilter(lc.ContextFilter())  # so records carry the contextvars
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _drive(app_inner, incoming_id=None):
    """Run one HTTP request through the middleware; return (sent_messages, records)."""
    headers = [(b"x-request-id", incoming_id.encode())] if incoming_id else []
    scope = {"type": "http", "method": "GET", "path": "/x", "headers": headers}
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    cap = _Capture()
    mw_logger = logging.getLogger("equinesync.request")
    mw_logger.addHandler(cap)
    old_level = mw_logger.level
    mw_logger.setLevel(logging.INFO)
    try:
        asyncio.run(RequestContextMiddleware(app_inner)(scope, receive, send))
    finally:
        mw_logger.removeHandler(cap)
        mw_logger.setLevel(old_level)
    return sent, cap.records


async def _app_authed(scope, receive, send):
    # Simulate get_current_user setting correlation context downstream.
    lc.set_user_context(user_id="u-123", barn_id="barn-A")
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


async def _app_anon(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def _header(sent, name):
    start = next(m for m in sent if m["type"] == "http.response.start")
    for k, v in start["headers"]:
        if k.lower() == name.encode():
            return v.decode()
    return None


def _completion(records):
    return next(r for r in records if r.getMessage() == "request completed")


def test_x_request_id_generated_when_absent():
    sent, _ = _drive(_app_anon)
    rid = _header(sent, "x-request-id")
    assert rid and lc._REQUEST_ID_RE.match(rid)


def test_x_request_id_echoed_when_valid():
    sent, _ = _drive(_app_anon, incoming_id="client-req-42")
    assert _header(sent, "x-request-id") == "client-req-42"


def test_x_request_id_regenerated_when_bad():
    sent, _ = _drive(_app_anon, incoming_id="bad id")  # space -> invalid
    rid = _header(sent, "x-request-id")
    assert rid != "bad id" and lc._REQUEST_ID_RE.match(rid)


def test_authenticated_completion_log_has_user_and_barn():
    _, records = _drive(_app_authed)
    rec = _completion(records)
    assert rec.user_id == "u-123"
    assert rec.barn_id == "barn-A"
    assert rec.request_id and rec.status_code == 200 and rec.method == "GET"


def test_unauthenticated_request_does_not_inherit_prior_context():
    # Authenticated request first (sets user/barn), then an anonymous one.
    _drive(_app_authed)
    _, records = _drive(_app_anon)
    rec = _completion(records)
    assert rec.user_id is None and rec.barn_id is None


# ----------------------------------------------------------------- F-28-2: attribution survives the real middleware stack

def test_completion_log_carries_the_user_through_the_security_headers_middleware():
    """F-28-2 (2 Oct 2026): on production every access line had a null user,
    because SecurityHeadersMiddleware was a BaseHTTPMiddleware and ran the app
    in a separate task. Driven here in server.py's order, the completion line
    carries the account, the barn and the role."""
    from auth_security import SecurityHeadersMiddleware

    async def app_authed_with_role(scope, receive, send):
        lc.set_user_context(user_id="u-123", barn_id="barn-A", role="parent")
        await send({"type": "http.response.start", "status": 200, "headers": [(b"x-frame-options", b"SAMEORIGIN")]})
        await send({"type": "http.response.body", "body": b"ok"})

    sent, records = _drive(SecurityHeadersMiddleware(app_authed_with_role))
    rec = _completion(records)
    assert (rec.user_id, rec.barn_id, rec.user_role) == ("u-123", "barn-A", "parent")
    # the headers are still applied, and one the route set is kept
    assert _header(sent, "x-content-type-options") == "nosniff"
    assert _header(sent, "content-security-policy").startswith("default-src 'self'")
    assert _header(sent, "x-frame-options") == "SAMEORIGIN"


def test_the_real_app_stack_attributes_an_authenticated_request():
    """The same three middlewares server.py installs, around a FastAPI route
    whose dependency records the user the way get_current_user does."""
    from fastapi import Depends, FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.testclient import TestClient
    from auth_security import SecurityHeadersMiddleware

    async def current_user():
        lc.set_user_context(user_id="u-777", barn_id="barn-Z", role="barn_manager")
        return {"id": "u-777"}

    app = FastAPI()

    @app.get("/api/riders")
    async def riders(user=Depends(current_user)):
        return []

    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestContextMiddleware)

    cap = _Capture()
    mw_logger = logging.getLogger("equinesync.request")
    mw_logger.addHandler(cap)
    old_level = mw_logger.level
    mw_logger.setLevel(logging.INFO)
    try:
        r = TestClient(app).get("/api/riders")
    finally:
        mw_logger.removeHandler(cap)
        mw_logger.setLevel(old_level)
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff"
    rec = _completion(cap.records)
    assert (rec.user_id, rec.barn_id, rec.user_role, rec.path) == ("u-777", "barn-Z", "barn_manager", "/api/riders")


def test_no_middleware_in_server_py_runs_the_app_in_a_separate_task():
    """A BaseHTTPMiddleware anywhere inside RequestContextMiddleware loses the
    request's user for the access log. Guard the stack as server.py builds it."""
    import re as _re
    from pathlib import Path as _Path
    from starlette.middleware.base import BaseHTTPMiddleware
    import auth_security
    import core.middleware as core_middleware

    source = (_Path(__file__).resolve().parents[1] / "server.py").read_text()
    names = _re.findall(r"app\.add_middleware\(\s*([A-Za-z_]+)", source)
    assert "RequestContextMiddleware" in names and "SecurityHeadersMiddleware" in names
    for name in names:
        cls = getattr(auth_security, name, None) or getattr(core_middleware, name, None)
        if cls is not None:
            assert not issubclass(cls, BaseHTTPMiddleware), name


def test_json_log_line_carries_the_role():
    rec = logging.LogRecord("equinesync.request", logging.INFO, "f", 1, "request completed", None, None)
    rec.request_id, rec.user_id, rec.barn_id, rec.user_role = "r1", "u1", "b1", "trainer"
    out = json.loads(lc.JsonFormatter().format(rec))
    assert out["user_role"] == "trainer"

