"""A share link's token never reaches a log line or Sentry (FF-31-R006, lead 10 Nov 2026).

GET /api/shared-horse-document/{token} carries a working bearer token in its path for 15 minutes. The request log,
the uvicorn access line, every log line written during the request (they read the masked request path), and Sentry
(error events, transactions, breadcrumbs and logs) carry the path with the token replaced by "[token]". One helper,
core.logging_config.mask_token_paths, does it everywhere. Synthetic tokens only.
"""
from __future__ import annotations

import asyncio
import io
import logging
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from core import logging_config as lc  # noqa: E402
from core.middleware import RequestContextMiddleware  # noqa: E402

TOKEN = "Zq9LeakTok3n_abcdefghijklmnopqrstuvwxyz0123"   # the shape of secrets.token_urlsafe(32), distinctive
SHARE_PATH = f"/api/shared-horse-document/{TOKEN}"
MASKED = "/api/shared-horse-document/[token]"
ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'  # uvicorn's access line


def test_the_helper_masks_paths_urls_and_lines_and_nothing_else():
    assert lc.mask_token_paths(SHARE_PATH) == MASKED
    assert lc.mask_token_paths(f"https://api.example.test{SHARE_PATH}?a=1") == f"https://api.example.test{MASKED}?a=1"
    assert lc.mask_token_paths(f'GET {SHARE_PATH} HTTP/1.1') == f"GET {MASKED} HTTP/1.1"
    # the route matches neither another case nor a doubled slash, but the request log and Sentry still record them
    assert lc.mask_token_paths(f"/API/Shared-Horse-Document/{TOKEN}") == "/API/Shared-Horse-Document/[token]"
    assert lc.mask_token_paths(f"/api//shared-horse-document/{TOKEN}") == "/api//shared-horse-document/[token]"
    for untouched in ("/api/horses/h1/documents/d1/share", "/api/shared-horse-document/", "/api/shared-horse-documents/x",
                      "", None):
        assert lc.mask_token_paths(untouched) == untouched


@pytest.fixture
def access_logger():
    logger = logging.getLogger(lc.ACCESS_LOGGER)
    saved = (list(logger.filters), list(logger.handlers), logger.propagate, logger.level)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.filters.clear()
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    lc.install_access_log_filter()
    yield logger, stream
    logger.filters[:], logger.handlers[:], logger.propagate = saved[0], saved[1], saved[2]
    logger.setLevel(saved[3])


@pytest.mark.parametrize("path", [SHARE_PATH, SHARE_PATH + "?download=1"], ids=["path", "path_and_query"])
def test_the_access_line_masks_the_token(access_logger, path):
    logger, stream = access_logger
    logger.info(ACCESS_FORMAT, "10.0.0.1:5000", "GET", path, "1.1", 200)
    line = stream.getvalue().strip()
    assert line == f'10.0.0.1:5000 - "GET {MASKED} HTTP/1.1" 200'
    assert TOKEN not in line


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def test_the_request_log_and_every_line_during_the_request_mask_the_token():
    seen = {}

    async def app(scope, receive, send):
        seen["path_var"] = lc.request_path_var.get()   # what refusal_detail and response_numbers log
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    cap = _Capture()
    mw_logger = logging.getLogger("equinesync.request")
    old_level = mw_logger.level
    mw_logger.addHandler(cap)
    mw_logger.setLevel(logging.INFO)
    try:
        scope = {"type": "http", "method": "GET", "path": SHARE_PATH, "headers": []}
        asyncio.run(RequestContextMiddleware(app)(scope, receive, send))
    finally:
        mw_logger.removeHandler(cap)
        mw_logger.setLevel(old_level)
    completed = next(r for r in cap.records if r.getMessage() == "request completed")
    assert completed.path == MASKED
    assert seen["path_var"] == MASKED
    assert all(TOKEN not in str(vars(r)) for r in cap.records)


def test_sentry_receives_no_token_from_a_failed_share_read(monkeypatch):
    """The production Sentry configuration, a request through the request middleware that logs and then fails: no
    error event, transaction, breadcrumb or log item carries the token."""
    import sentry_sdk
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sentry_sdk.transport import Transport

    from core import monitoring

    class Capture(Transport):
        def __init__(self, options=None):
            super().__init__(options)
            self.items = []

        def capture_envelope(self, envelope):
            for item in envelope.items:
                self.items.append((item.headers.get("type"), item.get_bytes().decode("utf-8", "replace")))

    capture = Capture()
    real_init = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda *a, **kw: real_init(*a, **kw, transport=capture))
    monkeypatch.setenv("SENTRY_DSN", "https://public@o0.ingest.invalid/1")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    try:
        assert monitoring.init_sentry()
        app = FastAPI()

        @app.get("/api/shared-horse-document/{token}")
        async def shared(token: str):
            logging.getLogger("equinesync.test").warning("reading %s", f"/api/shared-horse-document/{token}")
            sentry_sdk.logger.warning("reading {path}", path=f"/api/shared-horse-document/{token}")   # Sentry Logs
            raise RuntimeError("storage unavailable")

        app.add_middleware(RequestContextMiddleware)
        with TestClient(app, raise_server_exceptions=False) as client:
            assert client.get(SHARE_PATH, headers={"Referer": f"https://api.example.test{SHARE_PATH}"}).status_code == 500
        sentry_sdk.flush()
    finally:
        sentry_sdk.get_client().close()
    kinds = {kind for kind, _ in capture.items}
    assert {"event", "transaction", "log"} <= kinds, kinds        # each kind was sent, and checked below
    sent = "\n".join(text for _, text in capture.items)
    assert MASKED in sent
    assert TOKEN not in sent


def test_sentry_logs_and_transaction_names_are_masked_too():
    """Each hook on its own: a Sentry Logs item, a transaction named by its real path (FastAPI names it by the route
    template), and a Referer header carry no token."""
    from core import monitoring

    log = monitoring._before_send_log(
        {"body": f"reading {SHARE_PATH}", "attributes": {"sentry.message.parameter.0": SHARE_PATH, "path": SHARE_PATH,
                                                         "status_code": 200}}, {})
    assert TOKEN not in str(log) and log["body"] == "[Filtered]" and log["attributes"] == {}    # no template, no text
    tx = monitoring._before_send_transaction(
        {"transaction": SHARE_PATH, "request": {"url": f"https://api.example.test{SHARE_PATH}"}}, {})
    assert tx["transaction"] == MASKED and TOKEN not in str(tx)
    referred = monitoring._before_send_transaction(
        {"request": {"url": "https://api.example.test/api/horses", "headers": {"Referer": f"https://app.test{SHARE_PATH}"}}}, {})
    assert referred["request"]["headers"]["Referer"] == f"https://app.test{MASKED}"


def test_each_breadcrumb_site_masks_on_its_own():
    """before_breadcrumb masks a crumb as it is recorded, and before_send masks the crumbs an event carries; neither
    relies on the other."""
    from core import monitoring

    crumb = monitoring._before_breadcrumb(
        {"message": f"GET {SHARE_PATH}", "data": {"url": f"https://api.example.test{SHARE_PATH}", "status_code": 200}}, {})
    assert TOKEN not in str(crumb) and crumb["data"]["status_code"] == 200
    event = monitoring._before_send(
        {"breadcrumbs": {"values": [{"message": f"reading {SHARE_PATH}", "data": {"path": SHARE_PATH}}]}}, {})
    assert TOKEN not in str(event) and event["breadcrumbs"]["values"] == [{"data": {}}]
