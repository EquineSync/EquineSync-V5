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

import httpx
from fastapi import FastAPI, Request
from starlette.middleware.cors import CORSMiddleware

from core import request_body_limit as rbl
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
    assert calls == ["lifespan"]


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
    assert rbl._DEFAULT_LIMIT > MAX_TEXT_BYTES
    assert rbl._DEFAULT_LIMIT > ((MAX_BYTES + 18) // 3) * 4


# ---------- wiring ----------

def test_installed_as_the_innermost_middleware_wrapped_by_cors():
    import server
    classes = [m.cls for m in server.app.user_middleware]
    assert classes[-1] is RequestBodyLimitMiddleware, "innermost user middleware"
    assert CORSMiddleware in classes
    # Lower index == added later == outer. CORS must wrap the body limit so a
    # 413 carries CORS headers for the browser.
    assert classes.index(CORSMiddleware) < classes.index(RequestBodyLimitMiddleware)
