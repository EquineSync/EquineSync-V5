"""What an error in the in-app AI assistant sends to Sentry (FD-2026-12-18-01, step 1c; core/monitoring.py).

Three layers keep a question out of Sentry. Sentry is set to collect no frame variables (``include_local_variables``
False); ``_drop_record_content`` removes any variables an event still carries, from every frame; and
``_scrub_sensitive_data`` drops them by module and by request path. Step 1c adds the assistant to that third layer: the
modules whose frames hold a question, the chat's earlier turns, the provider's answer or its client lose their variables
wherever they run (``core.assistant``, ``routes.assistant_chat``, the provider's SDK ``anthropic``, and ``httpx2`` and
``httpcore2``, the HTTP library it runs on, which the ``httpx`` and ``httpcore`` names do not cover, with ``h11``, which
writes its requests out); and a request to the chat route sends no body and no frame variables from any module. The
first two layers hide the third from a test of the whole hook, so most tests here call the third layer itself.

The end-to-end tests at the end raise a real error, inside each new module and on the chat route, and read what Sentry
would send. They run twice: as production sets Sentry up (monitoring.init_sentry), and with the names alone (frame
variables and request bodies collected, ``_drop_record_content`` off). In that second run, a frame outside the lists,
and a route at a path no rule covers, show that variables and the body were collected. The chat route is built after
Sentry starts, as server.py builds it, because only a route built then has its body read. Synthetic values only.
"""
from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
import sentry_sdk
from fastapi import APIRouter
from pydantic import BaseModel
from sentry_sdk.transport import Transport

from core import monitoring
from core.assistant import counters
from test_assistant_chat import ask, barn, model  # noqa: F401  (barn and model are fixtures)

QUESTION = "When was Synthetic Horse 7f3a last shod?"   # distinctive, so a leak is found by text
ADDED = ("httpx2", "httpcore2", "h11", "anthropic", "core.assistant", "routes.assistant_chat")
ELSEWHERE = "https://api.example/api/horses"


def _frames(*modules):
    return {"values": [{"stacktrace": {"frames": [{"module": m, "vars": {"question": QUESTION}} for m in modules]}}]}


def _kept(event):
    return [f["module"] for f in event["exception"]["values"][0]["stacktrace"]["frames"] if "vars" in f]


@pytest.mark.parametrize("module", [
    "httpx2", "httpx2._client", "httpcore2", "httpcore2._sync.connection", "h11", "h11._connection", "anthropic",
    "anthropic._base_client",
    "core.assistant", "core.assistant.chat", "core.assistant.provider", "routes.assistant_chat",
])
def test_the_assistants_and_its_providers_frames_lose_their_variables_on_any_request(module):
    event = {"request": {"url": ELSEWHERE}, "exception": _frames(module, "core.other")}
    monitoring._scrub_sensitive_data(event)
    assert _kept(event) == ["core.other"]


@pytest.mark.parametrize("near", ["httpx2x", "anthropicx", "core.assistantx", "routes.assistant_chats"])
def test_a_name_matches_itself_and_its_submodules_only(near):
    """Why httpx2 is named: "httpx" covers "httpx" and "httpx.*", never "httpx2"."""
    event = {"request": {"url": ELSEWHERE}, "exception": _frames(near)}
    monitoring._scrub_sensitive_data(event)
    assert _kept(event) == [near]
    assert set(ADDED) <= set(monitoring._NO_LOCALS_MODULES)


@pytest.mark.parametrize("url", ["https://api.example/api/assistant/chat", "https://api.example/api/assistant/chat/x",
                                 # step 1d: a reported answer's body, and the staff read of those reports
                                 "https://api.example/api/assistant/chat/reports",
                                 "https://api.example/api/admin/assistant/reports?limit=5"])
def test_a_chat_request_keeps_no_body_and_no_frame_variables_from_any_module(url):
    event = {"request": {"url": url, "data": {"message": QUESTION}},
             "exception": _frames("fastapi.routing", "starlette.middleware.errors", "core.other")}
    monitoring._scrub_sensitive_data(event)
    assert _kept(event) == [] and event["request"]["data"] == "[Filtered]"


def test_another_request_keeps_its_body_in_this_layer():
    """The path is matched as itself or a sub-path: a neighbouring path is not the chat's."""
    event = {"request": {"url": "https://api.example/api/assistant/chats", "data": {"x": 1}},
             "exception": _frames("core.other")}
    monitoring._scrub_sensitive_data(event)
    assert _kept(event) == ["core.other"] and event["request"]["data"] == {"x": 1}


# ---- end to end: a real error, and what Sentry would send ----------------------------------------------------------

class Capture(Transport):
    """Keeps every envelope item Sentry would have sent: its type, its payload and its text."""

    def __init__(self, options=None):
        super().__init__(options)
        self.items = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            self.items.append((item.headers.get("type"), item.payload.json, item.get_bytes().decode("utf-8", "replace")))


@contextmanager
def _reporting(monkeypatch, *, names_only):
    capture = Capture()
    real_init = sentry_sdk.init
    extra = {"include_local_variables": True, "max_request_body_size": "always"} if names_only else {}
    monkeypatch.setattr(sentry_sdk, "init", lambda *a, **kw: real_init(*a, **{**kw, **extra, "transport": capture}))
    if names_only:
        monkeypatch.setattr(monitoring, "_drop_record_content", lambda event, hint=None: None)
    monkeypatch.setenv("SENTRY_DSN", "https://public@o0.ingest.invalid/1")
    assert monitoring.init_sentry()
    try:
        yield capture
    finally:
        sentry_sdk.flush()
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(None)


def _the_error(capture):
    errors = [payload for kind, payload, _ in capture.items if kind == "event"
              and (payload.get("exception") or {}).get("values", [{}])[-1].get("type") == "RuntimeError"]
    assert errors, "the error must reach Sentry, or this test proves nothing"
    return errors[-1]


def _all_frames(event):
    return [f for v in event["exception"]["values"] for f in (v.get("stacktrace") or {}).get("frames") or []]


def _sent(capture):
    return "\n".join(text for _, _, text in capture.items)


def _failure_inside(module):
    """A call that fails in a frame of ``module`` holding the question as a local, from a caller in core.other that
    holds only a marker. Built here and returned, so no frame of this file holds the question when it fails."""
    inner = {"__name__": module}
    exec(f"QUESTION = {QUESTION!r}\ndef fail():\n    question = QUESTION\n    raise RuntimeError('synthetic failure')\n",
         inner)
    outer = {"__name__": "core.other", "fail": inner["fail"]}
    exec("def call():\n    marker = 'variables were collected'\n    fail()\n", outer)
    return outer["call"]


LAYERS = pytest.mark.parametrize("names_only", [False, True], ids=["as-production-sets-it", "the-names-alone"])


@LAYERS
@pytest.mark.parametrize("module", ["httpx2._client", "httpcore2._async.connection", "h11._connection",
                                    "anthropic._base_client",
                                    "core.assistant.chat", "routes.assistant_chat"])
def test_an_error_raised_inside_each_new_module_reaches_sentry_without_its_variables(monkeypatch, module, names_only):
    call = _failure_inside(module)
    with _reporting(monkeypatch, names_only=names_only) as capture:
        try:
            call()
        except RuntimeError:
            sentry_sdk.capture_exception()
    frames = _all_frames(_the_error(capture))
    inner = [f for f in frames if f.get("module") == module]
    assert inner and not [f for f in inner if "vars" in f], inner
    caller = [f for f in frames if f.get("module") == "core.other"]
    if names_only:
        assert caller and caller[0]["vars"].get("marker"), "variables were collected, so their absence above counts"
    else:
        assert not [f for f in frames if "vars" in f]
    assert QUESTION not in _sent(capture)


class Asked(BaseModel):
    question: str
    earlier: list = []


async def neighbour(body: Asked):
    question = body.question
    raise RuntimeError(f"synthetic failure, {len(question)} characters")


@contextmanager
def _routes_built_after_sentry_starts(app):
    """The chat route as server.py builds it, after monitoring.init_sentry(): Sentry's FastAPI integration wraps only a
    route built after it starts, and only that wrapper reads the request body, so the session's app (built before any
    test starts Sentry) would never show one. The new routes go first in the session's own app, so the request runs
    through its middleware and on the event loop its database client belongs to, and are taken out after. Beside the
    chat route, one at a path no rule covers takes the same body and fails the same way, to show what these settings
    collect where no rule applies."""
    import server
    from routes import assistant_chat

    api = APIRouter(prefix="/api")
    api.include_router(assistant_chat.build_router(db=server.db, get_current_user=server.get_current_user),
                       dependencies=[assistant_chat.SWITCH, *server.PRODUCT_FACILITY_DEPS])
    api.add_api_route("/neighbour/chat", neighbour, methods=["POST"])
    added = list(api.routes)
    app.router.routes[0:0] = added
    try:
        yield
    finally:
        for route in added:
            app.router.routes.remove(route)


@LAYERS
def test_an_error_on_the_chat_route_reaches_sentry_without_variables_or_the_question(app, client, barn, model,
                                                                                     monkeypatch, names_only):
    async def broken(*args, **kwargs):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(counters, "reserve", broken)   # after the body is read and the question is in the route's frame
    with _reporting(monkeypatch, names_only=names_only) as capture, _routes_built_after_sentry_starts(app):
        with pytest.raises(RuntimeError, match="synthetic failure"):   # the session's client raises the app's errors
            ask(client, QUESTION)
    event = _the_error(capture)
    frames = _all_frames(event)
    assert any(f.get("module") == "routes.assistant_chat" for f in frames), "the stack reaches the chat route"
    assert any(f.get("module", "").startswith(("fastapi.", "starlette.")) for f in frames), "framework frames too"
    assert not [f.get("module") for f in frames if "vars" in f]
    assert event["request"]["url"].endswith("/api/assistant/chat")
    if names_only:
        assert event["request"].get("data") == "[Filtered]", "the body was collected, and the path rule replaced it"
    else:
        assert event["request"].get("data") in (None, "", "[Filtered]")   # "": the SDK sent no body
    assert QUESTION not in _sent(capture)


@LAYERS
def test_the_same_settings_collect_the_body_and_variables_where_no_rule_applies(app, client, barn, model,
                                                                                monkeypatch, names_only):
    """The control for the test above: the same app and settings, at a path neither list covers."""
    with _reporting(monkeypatch, names_only=names_only) as capture, _routes_built_after_sentry_starts(app):
        with pytest.raises(RuntimeError, match="synthetic failure"):
            client.post("/api/neighbour/chat", json={"question": QUESTION})
    event = _the_error(capture)
    if names_only:
        assert QUESTION in json.dumps(event["request"].get("data")), event["request"]
        assert [f for f in _all_frames(event) if (f.get("vars") or {}).get("question")], "the route's own frame"
    else:
        assert not [f for f in _all_frames(event) if "vars" in f]
        assert event["request"].get("data") in (None, "", "[Filtered]")   # "": the SDK sent no body
        assert QUESTION not in _sent(capture)
