"""An over-sized request body is refused with 413 before it is read in full.

The onboarding CSV import carries the whole file as a JSON string with no
``max_length`` and ``_parse_csv`` reads every row, so without an outer cap a
single request is a memory-exhaustion vector (core/request_body_limit.py). The
cap refuses before the handler reads: a declared ``Content-Length`` over the
limit never touches the body, and a chunked body with no length is tallied as
it streams and aborted the moment it crosses the limit.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from starlette.middleware.cors import CORSMiddleware

from core import quick_add_commands, request_body_limit as rbl
from core.quick_add_commands import COLLECTION
from core.request_body_limit import RequestBodyLimitMiddleware


def _app(default=100, overrides=None):
    app = FastAPI()
    seen = {"read": 0, "calls": 0}

    @app.post("/echo")
    async def echo(request: Request):
        seen["calls"] += 1
        body = await request.body()
        seen["read"] = len(body)
        return {"len": len(body)}

    @app.post("/api/onboarding/csv-preview")
    async def csv_preview(request: Request):
        seen["calls"] += 1
        body = await request.body()
        seen["read"] = len(body)
        return {"len": len(body)}

    wrapped = RequestBodyLimitMiddleware(app, default=default, overrides=overrides or {})
    return wrapped, seen


async def _post(appw, path, content, headers=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=appw), base_url="http://t") as c:
        return await c.post(path, content=content, headers=headers)


async def _chunks(*parts):
    for part in parts:
        yield part


# ---------- declared Content-Length (fast path) ----------

def test_a_body_under_the_limit_is_read_normally():
    appw, seen = _app(default=100)
    r = asyncio.run(_post(appw, "/echo", b"x" * 50))
    assert r.status_code == 200 and r.json() == {"len": 50}
    assert seen["read"] == 50


def test_a_declared_length_over_the_limit_is_refused_without_reading():
    appw, seen = _app(default=100)
    r = asyncio.run(_post(appw, "/echo", b"x" * 500))
    assert r.status_code == 413
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"detail": "Request body too large."}
    assert seen["calls"] == 0, "the handler never ran; the body was never read"


def test_a_body_exactly_at_the_limit_is_allowed():
    appw, seen = _app(default=100)
    r = asyncio.run(_post(appw, "/echo", b"x" * 100))
    assert r.status_code == 200 and seen["read"] == 100


# ---------- streamed body with no Content-Length (defense in depth) ----------

def test_a_chunked_body_over_the_limit_is_aborted_mid_stream():
    appw, seen = _app(default=100)
    body = _chunks(b"x" * 60, b"y" * 60)  # 120 > 100, sent chunked (no Content-Length)
    r = asyncio.run(_post(appw, "/echo", body))
    assert r.status_code == 413
    assert r.json() == {"detail": "Request body too large."}
    assert seen["read"] == 0, "the handler never finished reading the over-sized body"


def test_a_chunked_body_under_the_limit_is_read_normally():
    appw, seen = _app(default=100)
    r = asyncio.run(_post(appw, "/echo", _chunks(b"a" * 30, b"b" * 30)))
    assert r.status_code == 200 and seen["read"] == 60


# ---------- per-path override ----------

def test_the_csv_import_path_gets_the_higher_ceiling():
    overrides = {"/api/onboarding/csv-preview": 1000}
    appw, seen = _app(default=100, overrides=overrides)
    # Over the default (100) but under the CSV override (1000): allowed here,
    # and the same body would be refused on an ordinary route.
    r = asyncio.run(_post(appw, "/api/onboarding/csv-preview", b"r" * 500))
    assert r.status_code == 200 and seen["read"] == 500
    other = asyncio.run(_post(_app(default=100, overrides=overrides)[0], "/echo", b"r" * 500))
    assert other.status_code == 413


def test_the_csv_import_path_still_has_a_ceiling():
    overrides = {"/api/onboarding/csv-preview": 1000}
    appw, seen = _app(default=100, overrides=overrides)
    r = asyncio.run(_post(appw, "/api/onboarding/csv-preview", b"r" * 1500))
    assert r.status_code == 413 and seen["calls"] == 0


# ---------- scope guard ----------

def test_a_non_http_scope_passes_straight_through():
    calls = []

    async def dummy(scope, receive, send):
        calls.append(scope["type"])

    mw = RequestBodyLimitMiddleware(dummy, default=10, overrides={})
    asyncio.run(mw({"type": "lifespan"}, None, None))
    # A socket's upgrade has no body, so even a stray length is no reason to answer it with an http response.
    asyncio.run(mw({"type": "websocket", "path": "/ws", "headers": [(b"content-length", b"500")]}, None, None))
    assert calls == ["lifespan", "websocket"]


# ---------- env-overridable limits ----------

def test_limits_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("MAX_REQUEST_BODY_BYTES", "2048")
    assert rbl.default_limit() == 2048
    monkeypatch.setenv("MAX_REQUEST_BODY_BYTES", "0")       # non-positive ignored
    assert rbl.default_limit() == rbl._DEFAULT_LIMIT
    monkeypatch.setenv("MAX_REQUEST_BODY_BYTES", "not-int")  # invalid ignored
    assert rbl.default_limit() == rbl._DEFAULT_LIMIT
    monkeypatch.setenv("MAX_CSV_IMPORT_BODY_BYTES", "9999")
    assert rbl.path_overrides()["/api/onboarding/csv-preview"] == 9999
    assert rbl.path_overrides()["/api/onboarding/csv-commit"] == 9999


def test_the_default_clears_the_largest_bounded_body():
    # The DocuSign agreement text (MAX_TEXT_BYTES = 400_000) is the largest
    # bounded body; the input-recovery ciphertext (MAX_BYTES = 256 KiB) is next.
    from core.docusign_envelopes import MAX_TEXT_BYTES
    from core.input_recovery import MAX_BYTES
    from core.recovery_attachments import CHUNK_BYTES
    assert rbl._DEFAULT_LIMIT > MAX_TEXT_BYTES
    assert rbl._DEFAULT_LIMIT > ((MAX_BYTES + 18) // 3) * 4
    assert rbl._DEFAULT_LIMIT > ((CHUNK_BYTES + 18) // 3) * 4, "a private attachment comes through the API a chunk at a time"


def test_a_handler_s_own_except_can_t_swallow_the_abort():
    app = FastAPI()

    @app.post("/hides")
    async def hides(request: Request):
        try:
            await request.body()
        except Exception:
            return {"swallowed": True}
        return {"read": True}

    wrapped = RequestBodyLimitMiddleware(app, default=100, overrides={})
    assert asyncio.run(_post(wrapped, "/hides", _chunks(b"x" * 60, b"y" * 60))).status_code == 413


# ---------- edges of the ASGI contract ----------

def _run(app, *, headers=(), messages=()):
    sent = []
    waiting = list(messages)

    async def receive():
        return waiting.pop(0)

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": "/x", "headers": list(headers)}
    asyncio.run(RequestBodyLimitMiddleware(app, default=100, overrides={})(scope, receive, send))
    return sent


def test_a_late_over_limit_read_never_sends_a_second_response_start():
    async def answers_first(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await receive()

    sent = _run(answers_first, messages=[{"type": "http.request", "body": b"x" * 500, "more_body": False}])
    assert [m["status"] for m in sent if m["type"] == "http.response.start"] == [200]


async def _reads(scope, receive, send):
    while (await receive()).get("more_body"):
        pass
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b""})


@pytest.mark.parametrize("value", [b"not-a-number", b"", b"1" * 5000, b"-1"], ids=["word", "empty", "too-long-to-read", "negative"])
def test_a_length_that_can_t_be_read_falls_back_to_the_tally(value):
    over = _run(_reads, headers=[(b"content-length", value)], messages=[{"type": "http.request", "body": b"x" * 500, "more_body": False}])
    assert over[0]["status"] == 413
    under = _run(_reads, headers=[(b"content-length", value)], messages=[{"type": "http.request", "body": b"x" * 50, "more_body": False}])
    assert under[0]["status"] == 200


@pytest.mark.parametrize("lengths", [(b"50", b"500"), (b"500", b"50")], ids=["small-first", "large-first"])
def test_a_second_length_header_doesn_t_let_a_big_body_through(lengths):
    headers = [(b"content-length", length) for length in lengths]
    sent = _run(_reads, headers=headers, messages=[{"type": "http.request", "body": b"x" * 500, "more_body": False}])
    assert sent[0]["status"] == 413


def test_a_tally_413_after_several_chunks_carries_the_quick_add_marker():
    parts = [{"type": "http.request", "body": b"x" * 60, "more_body": True}, {"type": "http.request", "body": b"y" * 60, "more_body": False}]
    sent = _run(_reads, headers=[(b"x-editor-request-id", b"quick-add-1")], messages=parts)
    assert sent[0]["status"] == 413 and b'"code":"quick_add_rejected"' in sent[1]["body"]


def test_the_quick_add_guard_reads_the_body_before_it_claims(monkeypatch):
    # This is what makes the marker true: an abort at the read leaves no receipt to reconcile.
    claims = []

    class Receipts:
        async def find_one(self, *args, **kwargs):
            return None

        async def insert_one(self, row):
            claims.append(row)

    class FakeRequest:
        headers = {"X-Editor-Request-ID": "quick-add-1"}
        scope = {}
        app = SimpleNamespace(state=SimpleNamespace(quick_add_db={COLLECTION: Receipts()}))

        async def json(self):
            raise rbl._BodyTooLarge()

    async def never(**kwargs):
        raise AssertionError("the endpoint ran")

    async def allowed(*args, **kwargs):
        return None

    monkeypatch.setattr(quick_add_commands.input_recovery, "authorize", allowed)
    monkeypatch.setattr(quick_add_commands, "adapter_for", lambda path, module_key: "quick_add_test")
    guard = quick_add_commands._endpoint_guard(never, "/horses")
    token = quick_add_commands.CURRENT_REQUEST.set(FakeRequest())
    try:
        with pytest.raises(rbl._BodyTooLarge):
            asyncio.run(guard(user={"id": "u1", "barn_id": "b1"}))
    finally:
        quick_add_commands.CURRENT_REQUEST.reset(token)
    assert claims == []


# ---------- the real app ----------

OVER_DEFAULT = b"x" * (rbl._DEFAULT_LIMIT + 1)


def test_every_override_names_a_real_route():
    import server
    posts = {route.path for route in server.app.routes if isinstance(route, APIRoute) and "POST" in route.methods}
    assert set(rbl.path_overrides()) <= posts, "a renamed route would fall to the default without a word"
    assert {"/api/onboarding/csv-preview", "/api/onboarding/csv-commit",
            "/api/calendar-import/preview", "/api/calendar-import/commit"} == set(rbl.path_overrides())   # a calendar file


@pytest.mark.parametrize("path", ["/api/onboarding/csv-preview", "/api/onboarding/csv-commit"])
def test_a_real_csv_route_takes_a_body_over_the_default(client, path):
    response = client.post(path, content=OVER_DEFAULT, headers={"Content-Type": "application/json"})
    assert response.status_code != 413, response.text


def test_a_real_csv_route_still_has_a_ceiling(client):
    body = b"x" * (8 * 1024 * 1024 + 1)
    assert client.post("/api/onboarding/csv-preview", content=body, headers={"Content-Type": "application/json"}).status_code == 413


def test_a_real_413_carries_cors_and_a_request_id(client):
    response = client.post("/api/auth/login", content=OVER_DEFAULT, headers={"Content-Type": "application/json", "Origin": "https://app.example.test"})
    assert response.status_code == 413
    assert response.headers["access-control-allow-origin"] in ("*", "https://app.example.test")
    assert response.headers["x-request-id"]
    assert int(response.headers["content-length"]) == len(response.content)


def _no_declared_length():
    # TestClient joins these into one message; test_a_tally_413_after_several_chunks_carries_the_quick_add_marker sends several.
    yield b'{"name": "'
    yield b"x" * rbl._DEFAULT_LIMIT
    yield b'"}'


@pytest.mark.parametrize("body", [OVER_DEFAULT, None], ids=["declared", "no-declared-length"])
def test_a_quick_add_413_lets_the_form_go_and_leaves_no_receipt(client, isolated_app_database, body):
    headers = {"Content-Type": "application/json", "X-Editor-Request-ID": "quick-add-big-body-1"}
    response = client.post("/api/horses", content=body if body is not None else _no_declared_length(), headers=headers)
    assert response.status_code == 413 and response.json() == {"detail": "Request body too large.", "code": quick_add_commands.REJECTED}
    assert int(response.headers["content-length"]) == len(response.content)
    assert isolated_app_database[COLLECTION].count_documents({}) == 0


def test_an_ordinary_413_doesn_t_say_quick_add(client):
    response = client.post("/api/auth/login", content=OVER_DEFAULT, headers={"Content-Type": "application/json"})
    assert response.json() == {"detail": "Request body too large."}


# ---------- wiring ----------

def test_installed_as_the_innermost_middleware_wrapped_by_cors():
    import server
    classes = [m.cls for m in server.app.user_middleware]
    assert classes[-1] is RequestBodyLimitMiddleware, "innermost user middleware"
    assert CORSMiddleware in classes
    # Lower index == added later == outer. CORS must wrap the body limit so a
    # 413 carries CORS headers for the browser.
    assert classes.index(CORSMiddleware) < classes.index(RequestBodyLimitMiddleware)
