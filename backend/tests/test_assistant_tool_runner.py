"""The assistant's tool runner, step 1a (FD-2026-12-18-01; core/assistant).

Each tool is an existing GET route, sent as an in-process request through the whole app as the signed-in person. These
tests hold the runner to its conditions: the URL comes from the tool's template alone, only the forwarded headers reach
the tool request, errors say nothing about the server, calls are timed and capped, every middleware runs, the start-up
checks fail closed, and a young rider's row never comes back. The parity tests read through a tool and over HTTP as
the same person, in a barn that is open, read-only for nonpayment, or read-only after a free period that ended unpaid.
"""
from __future__ import annotations

import asyncio
import dataclasses
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Annotated

import pytest
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from typing_extensions import TypeAliasType

from core.assistant import minors, runner, tools
from core.assistant.runner import COULD_NOT_READ, NOT_ACCEPTED, ToolCallLimit, ToolInputError, call_tool
from core.auth import create_token

BARN = "barn_stead_1a"
OTHER_BARN = "barn_stead_1a_other"
DAY = "2026-12-20"
PEER = ("203.0.113.7", 41000)
FORWARDED_FOR = "198.51.100.4"
_IN_TOOL = {"on": False}
_SENTINEL = ContextVar("a_chat_request_sentinel", default="unset")


# --- set-up -------------------------------------------------------------------------------------------------------

def _person(uid, role, barn=BARN, **over):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": f"Person {uid}", "role": role, "barn_id": barn,
            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult", **over}


def _bearer(uid, role, barn=BARN):
    return f"Bearer {create_token(uid, role, barn)}"


def _outer(uid, role, barn=BARN, extra=(), bearer=None):
    """The chat request's ASGI scope, as the runner is given it. A test that checks the Authorization value passes its
    own ``bearer``: a token holds the second it was minted, so one minted later can differ."""
    return {"type": "http", "scheme": "http", "client": PEER, "server": ("testserver", 80),
            "headers": [(b"authorization", (bearer or _bearer(uid, role, barn)).encode()),
                        (b"x-forwarded-for", FORWARDED_FOR.encode()), *extra]}


def _reader(db, uid):
    """The person as their own request's get_current_user resolves them (their barn included)."""
    from core.tenancy import resolve_barn_id
    doc = db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0})
    return {**doc, "barn_id": resolve_barn_id(doc)}


def _run(client, app, reader, outer, tool, arguments, *, chat_request_id=None, **kw):
    """call_tool on the app's own event loop (the app's database client is bound to it), as the chat request would call
    it: with the chat's request id in its context when ``chat_request_id`` is given."""
    from core.db import db as app_db
    from core.logging_config import request_id_var

    async def go():
        if chat_request_id is not None:
            request_id_var.set(chat_request_id)
        _IN_TOOL["on"] = True
        try:
            return await call_tool(app, app_db, reader, outer, tool, arguments, **kw)
        finally:
            _IN_TOOL["on"] = False
    return client.portal.call(go)


@pytest.fixture
def tool_sends(monkeypatch):
    """Every send started (core.invite_holds._start) while a tool call runs. A GET tool that queued one would be a bug."""
    from core import invite_holds
    started, original = [], invite_holds._start

    def spy(coro):
        if _IN_TOOL["on"]:
            started.append(getattr(coro, "__name__", repr(coro)))
        original(coro)
    monkeypatch.setattr(invite_holds, "_start", spy)
    return started


def _rider(rid, name, barn=BARN, **over):
    return {"id": rid, "barn_id": barn, "full_name": name, "created_at": "2026-09-01T00:00:00+00:00", **over}


def _lesson(lid, rider_id, rider_name, start=f"{DAY}T10:00:00", **over):
    return {"id": lid, "barn_id": BARN, "rider_id": rider_id, "rider_name": rider_name, "start_time": start,
            "duration_min": 60, "trainer_id": "t_tess", "trainer_name": "Tess Trainer", "horse_name": "Hay", "location_name": "Arena",
            "status": "scheduled", "completed": False, "notes": "a trainer's private note",
            "created_at": "2026-12-01T00:00:00+00:00", **over}


@pytest.fixture
def barn(client, isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "Stead 1a", "status": "active", "timezone": "America/Denver"},
                          {"id": OTHER_BARN, "name": "Other", "status": "active", "timezone": "America/Denver"}])
    db.users.insert_many([_person("manager", "barn_manager"), _person("owner", "horse_owner"),
                          _person("farrier", "farrier"), _person("elsewhere", "barn_manager", OTHER_BARN),
                          _person("adult_account", "rider"),
                          _person("minor_account", "rider", minor_status="minor_13_to_17")])
    db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Hay", "status": "active", "owner_id": "owner",
                          "feed_plan": "Two flakes, morning and evening"})
    db.feed_templates.insert_one({"id": "ft1", "barn_id": BARN, "meal": "morning", "instructions": "Soak the beet pulp",
                                  "created_at": "2026-09-01T00:00:00+00:00"})
    db.riders.insert_many([
        _rider("r_adult", "Ada Adult", minor_status="adult", birthdate="1990-04-01"),
        _rider("r_adult_2", "Abe Adult", minor_status="adult", birthdate="1985-07-12"),
        _rider("r_minor", "Mia Minor", minor_status="minor_13_to_17", birthdate="2012-03-01"),
        _rider("r_unknown", "Uma Unknown"),
        _rider("r_other_barn", "Otto Other", OTHER_BARN, minor_status="adult", birthdate="1990-01-01"),
        # adult by its band (adult_rider_ids), not on every record (adult_on_every_record): a typed age of 15
        _rider("r_band_only", "Bo Band", minor_status="adult", age=15),
    ])
    db.student_profiles.insert_many([
        {"id": "sp_minor", "barn_id": BARN, "minor_status": "minor_13_to_17", "birthdate": "2012-05-05"},
        {"id": "sp_adult", "barn_id": BARN, "minor_status": "adult", "birthdate": "1992-05-05"},
        {"id": "sp_ended", "barn_id": BARN, "minor_status": "adult", "birthdate": "1992-05-05", "status": "archived"},
        {"id": "sp_other_barn", "barn_id": OTHER_BARN, "minor_status": "adult", "birthdate": "1992-05-05"},
        {"id": "sp_deleted", "barn_id": BARN, "minor_status": "adult", "birthdate": "1992-05-05",
         "deleted_at": "2026-12-01T00:00:00+00:00"},
        {"id": "sp_archived_at", "barn_id": BARN, "minor_status": "adult", "birthdate": "1992-05-05",
         "archived_at": "2026-12-01T00:00:00+00:00"},
        {"id": "sp_no_age", "barn_id": BARN},
    ])
    return db


def _http(client, path, uid, role, barn_id=BARN):
    return client.get(path, headers={"Authorization": _bearer(uid, role, barn_id)})


# --- condition 1: the URL comes only from the tool's template -----------------------------------------------------

HOSTILE = (*runner.HOSTILE_VALUES, "../lessons", "h1/../../auth/me", "h1%2F..%2F..", "h1?x=1", "h1#frag", "h1\n",
           "h1;x", "h١", "٢026-12-20", f"{DAY}/x", f"{DAY}&day=2026-12-21")


@pytest.mark.parametrize("tool,name", [(tools.HORSE_FEED, "horse_id"), (tools.LESSONS_ON_DAY, "day")],
                         ids=["horse_feed", "lessons_on_day"])
def test_hostile_values_reach_no_route(client, app, barn, monkeypatch, tool, name):
    """Condition 1: each hostile value is refused before anything is sent, so no route (the tool's or another) runs."""
    sent = []
    monkeypatch.setattr(runner, "_send", lambda *a: sent.append(a))
    for value in HOSTILE:
        with pytest.raises(ToolInputError):
            _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tool, {name: value})
    with pytest.raises(ToolInputError):
        _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tool,
             {name: "h1" if name == "horse_id" else DAY, "limit": "500"})
    with pytest.raises(ToolInputError):
        _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tool, {name: 7})
    assert sent == []


def test_the_url_is_the_template_with_encoded_declared_values():
    """Condition 1: path values are encoded with quote(safe=""), query values come from declared names through urlencode."""
    assert runner.build_url(tools.HORSE_FEED, {"horse_id": "h_1-A"}) == ("/api/horses/h_1-A/feed", "")
    assert runner.build_url(tools.LESSONS_ON_DAY, {"day": DAY}) == ("/api/lessons", f"day={DAY}")
    with pytest.raises(ToolInputError):
        runner.build_url(tools.LESSONS_ON_DAY, {})   # every declared parameter is required
    # No declared pattern admits a character that needs encoding (check_tool), so show the encoding on a looser one.
    loose = tools.Tool(name="loose", description="", template="/api/x/{v}", path_params={"v": r"[a-z/ ?#%]{1,12}"},
                       query_params={"q": r"[a-z&= ]{1,12}"}, fields=("v",), person_fields={})
    assert runner.build_url(loose, {"v": "a/b c?d#e%", "q": "x&y=z"}) == ("/api/x/a%2Fb%20c%3Fd%23e%25", "q=x%26y%3Dz")


def test_a_path_another_route_answers_is_refused():
    """Condition 1: the built path is resolved against the app's routes; a path an earlier route would answer is refused."""
    hits = {"static": 0, "own": 0}
    app = FastAPI()

    @app.get("/api/item/special")
    async def special():
        hits["static"] += 1
        return {"item_id": "static"}

    @app.get("/api/item/{item_id}")
    async def own(item_id: str):
        hits["own"] += 1
        return {"item_id": item_id}

    tool = tools.Tool(name="item", description="", template="/api/item/{item_id}", path_params={"item_id": tools.ID},
                      fields=("item_id",), person_fields={})
    outer = _outer("manager", "barn_manager")
    with pytest.raises(ToolInputError):
        asyncio.run(call_tool(app, None, {}, outer, tool, {"item_id": "special"}))
    answer = asyncio.run(call_tool(app, None, {}, outer, tool, {"item_id": "abc"}))
    assert answer.ok and answer.data == {"item_id": "abc"} and hits == {"static": 0, "own": 1}


# --- condition 2: only the forwarded headers reach the tool request -----------------------------------------------

def _echo_app():
    app = FastAPI()

    @app.get("/api/echo/{item_id}")
    async def echo(item_id: str, request: Request):
        return {"item_id": item_id, "headers": [[k.decode(), v.decode()] for k, v in request.scope["headers"]]}
    return app


ECHO = tools.Tool(name="echo", description="", template="/api/echo/{item_id}", path_params={"item_id": tools.ID},
                  fields=("item_id", "headers"), person_fields={})


def test_exactly_four_headers_reach_the_tool_request():
    """Condition 2 (with ruling 1): Authorization, X-Forwarded-For and X-Active-Barn as the chat request carried them,
    the chat's request id, and a fixed Host; no other header of the chat request."""
    chat_headers = [(b"cookie", b"session=chat"), (b"origin", b"https://elsewhere.example"),
                    (b"x-client-origin", b"siri"), (b"user-agent", b"chat-browser"), (b"host", b"evil.example"),
                    (b"x-forwarded-host", b"evil.example"), (b"content-type", b"application/json"),
                    (b"x-request-id", b"chat-own-id"), (b"X-Active-Barn", b"barn_two"), (b"accept", b"*/*")]
    bearer = _bearer("manager", "barn_manager")
    outer = _outer("manager", "barn_manager", extra=chat_headers, bearer=bearer)
    answer = asyncio.run(call_tool(_echo_app(), None, {}, outer, ECHO, {"item_id": "a"}, request_id="chatreq-1a-0001"))
    assert answer.ok
    assert answer.data["headers"] == [["host", "assistant-tool.internal"],
                                      ["authorization", bearer],
                                      ["x-forwarded-for", FORWARDED_FOR], ["x-active-barn", "barn_two"],
                                      ["x-request-id", "chatreq-1a-0001"]]
    assert len(answer.data["headers"]) - 1 == len(runner.FORWARDED) + 1 == 4


def test_no_tool_argument_sets_a_header():
    """Ruling 1 (a): X-Active-Barn comes only from the chat request's own header, as received and only when present.
    An argument holding another barn's id fills the URL and nothing else."""
    def names(outer, arguments):
        answer = asyncio.run(call_tool(_echo_app(), None, {}, outer, ECHO, arguments))
        return dict(answer.data["headers"])
    named = _outer("manager", "barn_manager", extra=[(b"x-active-barn", BARN.encode())])
    assert names(named, {"item_id": OTHER_BARN})["x-active-barn"] == BARN
    assert "x-active-barn" not in names(_outer("manager", "barn_manager"), {"item_id": OTHER_BARN})
    with pytest.raises(ToolInputError):
        names(named, {"item_id": "a", "x_active_barn": OTHER_BARN})


# --- condition 3: errors say nothing about the server ------------------------------------------------------------

def _error_app(hits):
    app = FastAPI()

    @app.get("/api/target/{item_id}")
    async def target(item_id: str):
        hits.append(item_id)
        return {"item_id": item_id}

    @app.get("/api/e/redirect")
    async def redirect():
        return RedirectResponse("/api/target/x", status_code=307)

    @app.get("/api/e/boom")
    async def boom():
        raise RuntimeError("Traceback: secret connection string")

    @app.get("/api/e/gone")
    async def gone():
        raise HTTPException(404, "Horse not found")

    @app.get("/api/e/long")
    async def long():
        raise HTTPException(403, "x" * 600)   # over MAX_DETAIL_CHARS, under the test's 1000-byte body cap

    @app.get("/api/e/shaped")
    async def shaped():
        raise HTTPException(422, [{"loc": ["query", "day"], "msg": "internal shape"}])

    @app.get("/api/e/coded")
    async def coded():
        raise HTTPException(409, {"code": "lesson_taken", "message": "That slot is taken."})

    @app.get("/api/e/slow")
    async def slow():
        await asyncio.sleep(5)
        return {"item_id": "late"}

    @app.get("/api/e/big")
    async def big():
        return PlainTextResponse("x" * 5000)

    @app.get("/api/e/text")
    async def text():
        return PlainTextResponse("not json")

    @app.get("/api/e/list")
    async def a_list():
        return [{"item_id": "a"}]
    return app


def _error_tool(name):
    return tools.Tool(name=name, description="", template=f"/api/e/{name}", fields=("item_id",), person_fields={})


@pytest.mark.parametrize("name,status,message", [
    ("redirect", 307, COULD_NOT_READ), ("boom", 500, COULD_NOT_READ), ("gone", 404, "Horse not found"),
    ("long", 403, "x" * runner.MAX_DETAIL_CHARS), ("shaped", 422, NOT_ACCEPTED),
    ("coded", 409, "That slot is taken."), ("slow", 504, COULD_NOT_READ),
    ("big", 200, COULD_NOT_READ), ("text", 200, COULD_NOT_READ), ("list", 200, COULD_NOT_READ),
], ids=["redirect", "server_error", "not_found_detail", "long_detail", "non_text_detail", "coded_detail", "timeout",
        "too_large",
        "not_json", "wrong_shape"])
def test_errors_pass_only_the_screens_words(monkeypatch, name, status, message):
    """Conditions 3 and 4: no redirect is followed; a 5xx, timeout or unreadable body says COULD_NOT_READ; a 4xx says
    only its detail, as the screen would show it."""
    monkeypatch.setattr(runner, "TOOL_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(runner, "MAX_BODY_BYTES", 1000)
    hits = []
    answer = asyncio.run(call_tool(_error_app(hits), None, {}, _outer("manager", "barn_manager"), _error_tool(name), {}))
    assert (answer.ok, answer.status, answer.message, answer.data) == (False, status, message, None)
    assert hits == []


def test_the_deadline_cancels_the_tool_request(monkeypatch):
    """Condition 4: at the deadline the in-process request itself is cancelled, before the call returns, not left
    running behind the answer (read inside the loop, before asyncio.run's own clean-up could cancel it)."""
    monkeypatch.setattr(runner, "TOOL_TIMEOUT_SECONDS", 0.2)
    states = []
    app = FastAPI()

    @app.get("/api/e/slow")
    async def slow():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            states.append("cancelled")
            raise
        states.append("finished")

    async def go():
        answer = await call_tool(app, None, {}, _outer("manager", "barn_manager"), _error_tool("slow"), {})
        return answer, list(states)
    answer, seen = asyncio.run(go())
    assert (answer.status, answer.message, seen) == (504, COULD_NOT_READ, ["cancelled"])


@pytest.mark.parametrize("trouble,status", [("slow", 504), ("boom", 500)])
def test_the_deadline_and_the_error_words_cover_the_shaping_too(monkeypatch, trouble, status):
    """Conditions 3 and 4 after the request: a slow young riders' filter runs into the call's one deadline, and an
    error there (a database read naming its hosts, say) becomes COULD_NOT_READ, never its own words."""
    monkeypatch.setattr(runner, "TOOL_TIMEOUT_SECONDS", 0.2)

    async def withhold(*a, **kw):
        if trouble == "slow":
            await asyncio.sleep(5)
        raise RuntimeError("No servers found yet: db-internal.example:27017")
    monkeypatch.setattr(minors, "withhold", withhold)
    answer = asyncio.run(call_tool(_echo_app(), None, {}, _outer("manager", "barn_manager"), ECHO, {"item_id": "a"}))
    assert (answer.ok, answer.status, answer.message, answer.data) == (False, status, COULD_NOT_READ, None)


# --- condition 4: a cap on tool calls per turn --------------------------------------------------------------------

def test_a_turn_makes_at_most_the_capped_number_of_calls():
    """Condition 4: MAX_TOOL_CALLS_PER_TURN calls, then ToolCallLimit; a tool off the list is refused."""
    turn = runner.Turn(_echo_app(), None, {}, _outer("manager", "barn_manager"), tools=(ECHO,))
    for _ in range(runner.MAX_TOOL_CALLS_PER_TURN):
        assert asyncio.run(turn.call("echo", {"item_id": "a"})).ok
    with pytest.raises(ToolCallLimit):
        asyncio.run(turn.call("echo", {"item_id": "a"}))
    refusing = runner.Turn(_echo_app(), None, {}, {}, tools=(ECHO,))
    for _ in range(runner.MAX_TOOL_CALLS_PER_TURN):   # a call to a tool not on the list counts too
        with pytest.raises(ToolInputError):
            asyncio.run(refusing.call("lessons_on_day", {}))
    with pytest.raises(ToolCallLimit):
        asyncio.run(refusing.call("echo", {"item_id": "a"}))


# --- condition 5: every middleware runs on a tool call ------------------------------------------------------------

def _stack_classes(app):
    """The classes of the stack the app builds, outermost first, read by walking it to its router."""
    from starlette.routing import Router
    layer, classes = app.build_middleware_stack(), []
    while not isinstance(layer, Router):
        classes.append(type(layer))
        layer = layer.app
    return classes


def test_every_middleware_runs_on_a_tool_call(client, app, barn, monkeypatch):
    """Condition 5: each of the app's middleware ran for the tool request (MIDDLEWARE records all as run), and so did
    every layer around them, the wrappers server.py patches in through build_middleware_stack included (WRAPPERS,
    INNER_LAYERS): the tool request entered each layer, in the recorded order. The security headers are on the tool's
    response, the client address is the chat request's, and the request id is kept."""
    from auth_security import SecurityHeadersMiddleware
    from core.client_ip import STATE_KEY, from_forwarded
    from core.logging_config import request_id_var
    entered, scopes, ids, answers = [], {}, {}, []
    for cls in set(_stack_classes(app)):
        original, name = cls.__call__, cls.__name__

        async def spy(self, scope, receive, send, _original=original, _name=name, _cls=cls):
            if scope.get("path") == "/api/horses/h1/feed":
                entered.append(f"{_cls.__module__}.{_cls.__qualname__}")
                scopes[_name] = scope
                ids.setdefault(_name, request_id_var.get())
            return await _original(self, scope, receive, send)
        monkeypatch.setattr(cls, "__call__", spy)
    original_send = runner._send

    async def keep(app_, scope):
        answers.append(await original_send(app_, scope))
        return answers[-1]
    monkeypatch.setattr(runner, "_send", keep)
    outer = _outer("manager", "barn_manager", extra=[(b"cookie", b"session=chat"), (b"origin", b"https://x.example")])
    result = _run(client, app, _reader(barn, "manager"), outer, tools.HORSE_FEED, {"horse_id": "h1"},
                  chat_request_id="chatreq-1a-0002")
    assert result.ok, result
    recorded = [*runner.WRAPPERS, *(f"{e.cls.__module__}.{e.cls.__qualname__}" for e in app.user_middleware),
                *runner.INNER_LAYERS]
    assert entered == recorded and entered[0] == "core.invite_holds.SendsAfterResponse"   # the outer wrapper first
    assert {e.cls.__name__ for e in app.user_middleware} == set(runner.MIDDLEWARE)
    assert all(v.startswith("run") for v in [*runner.MIDDLEWARE.values(), *runner.WRAPPERS.values(),
                                             *runner.INNER_LAYERS.values()])
    assert runner.MIDDLEWARE["SendsAfterResponse"] == "run, with the tool request's own list"
    headers = {k.decode().lower(): v.decode() for k, v in answers[0].headers}
    assert all(h.lower() in headers for h in SecurityHeadersMiddleware.HEADERS), headers
    # Ruling 3 (b): the chat's request id is not inherited (the context is empty before RequestContextMiddleware);
    # it arrives as the forwarded X-Request-ID, which that middleware sets for the tool request and echoes.
    assert ids["ClientIpMiddleware"] is None and ids["VoiceOriginGate"] == "chatreq-1a-0002"
    assert headers["x-request-id"] == "chatreq-1a-0002"
    assert scopes["ClientIpMiddleware"]["state"][STATE_KEY] == from_forwarded([FORWARDED_FOR], PEER[0])
    assert not {b"cookie", b"origin"} & {k for k, _ in scopes["ClientIpMiddleware"]["headers"]}


def test_a_tool_request_starts_with_nothing_of_the_chat_requests(tool_sends):
    """Condition 5 (SendsAfterResponse: run, with the tool request's own list) and ruling 3: the tool request starts
    from an empty context, so a send it queues is held for its own response and then sent, not left in the chat
    request's list; the facility guard's answer, the request state and a contextvar the chat set never cross. The
    send spy the parity tests use sees this send."""
    from core import invite_holds, tenancy
    sent, inside = [], {}
    app = FastAPI()
    app.add_middleware(invite_holds.SendsAfterResponse)

    async def deliver():
        sent.append("delivered")

    @app.get("/api/send/{item_id}")
    async def queue(item_id: str, request: Request):
        inside["gate"] = tenancy._GATE_REFUSAL.get()
        inside["sentinel"] = _SENTINEL.get()
        inside["state"] = dict(request.scope.get("state") or {})
        tenancy._GATE_REFUSAL.set("tool's own")
        invite_holds.after_response(deliver())
        return {"item_id": item_id}

    tool = tools.Tool(name="send", description="", template="/api/send/{item_id}", path_params={"item_id": tools.ID},
                      fields=("item_id",), person_fields={})

    async def go():
        chat_held = []
        held_token = invite_holds._HELD_FOR_RESPONSE.set(chat_held)
        gate_token = tenancy._GATE_REFUSAL.set("chat's own")
        _SENTINEL.set("the chat's privilege")
        _IN_TOOL["on"] = True
        try:
            outer = {**_outer("manager", "barn_manager"), "state": {"chat": "state"}}
            answer = await call_tool(app, None, {}, outer, tool, {"item_id": "a"})
            await invite_holds.drain()
            return answer, chat_held, tenancy._GATE_REFUSAL.get()
        finally:
            _IN_TOOL["on"] = False
            tenancy._GATE_REFUSAL.reset(gate_token)
            invite_holds._HELD_FOR_RESPONSE.reset(held_token)
    answer, chat_held, gate_after = asyncio.run(go())
    assert answer.ok and sent == ["delivered"] and chat_held == []
    assert inside == {"gate": tenancy._UNREAD, "sentinel": "unset", "state": {}} and gate_after == "chat's own"
    assert tool_sends == ["deliver"]


# --- condition 6: the start-up checks ----------------------------------------------------------------------------

def _guard():
    return None


def _user():
    return {"id": "u"}


def _other():
    return None


def _layers(router, classes):
    """A built stack from classes, outermost first, as Starlette nests one (each keeps the next as ``.app``)."""
    layer = router
    for cls in reversed(classes):
        wrapped = cls.__new__(cls)
        wrapped.app = layer
        layer = wrapped
    return layer


def _recorded(names):
    import importlib
    return [getattr(importlib.import_module(n.rsplit(".", 1)[0]), n.rsplit(".", 1)[1]) for n in names]


def _app_like(mini, middleware=None, stack=None):
    """The app's shape as check_startup reads it: a router, user_middleware, and the stack it builds (by default the
    recorded wrappers and framework layers around ``middleware``)."""
    from server import app as real
    entries = real.user_middleware if middleware is None else middleware
    classes = stack if stack is not None else [*_recorded(runner.WRAPPERS), *(e.cls for e in entries),
                                               *_recorded(runner.INNER_LAYERS)]
    return SimpleNamespace(router=mini.router, user_middleware=entries,
                           build_middleware_stack=lambda: _layers(mini.router, classes))


def _check(mini, tool, middleware=None, stack=None):
    runner.check_startup(_app_like(mini, middleware, stack), get_current_user=_user, require_active_facility=_guard,
                         tools=(tool,))


ITEM = tools.Tool(name="item", description="", template="/api/item/{item_id}", path_params={"item_id": tools.ID},
                  fields=("item_id",), person_fields={})


def _mini(endpoint, dependencies=(Depends(_guard),), path="/api/item/{item_id}", method="get"):
    app = FastAPI()
    getattr(app, method)(path, dependencies=list(dependencies))(endpoint)
    return app


async def _good(item_id: str, user=Depends(_user)):
    return {"item_id": item_id}


def test_the_app_passes_the_start_up_checks_with_the_switch_off_and_runs_them_with_it_on(app, monkeypatch):
    """Condition 6: with assistant_chat off server.py imports nothing from core/assistant; this test runs the same checks
    on the app anyway, so drift fails CI; with it on, start-up runs them and a broken tool fails it."""
    import sys
    import server
    from core import ai_features
    from core.auth import get_current_user
    runner.check_startup(app, get_current_user=get_current_user, require_active_facility=server.require_active_facility)
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "core.assistant.runner", None)   # any import of it now fails
        assert server._assistant_start_up(env={ai_features.ENV_VAR: "lane_registry"}) is False
    assert server._assistant_start_up(env={ai_features.ENV_VAR: "lane_registry, Assistant_Chat"}) is True
    monkeypatch.setattr(runner, "TOOLS", (*tools.TOOLS, dataclasses.replace(tools.HORSE_FEED, name="feed_write",
                                                                           method="POST")))
    with pytest.raises(RuntimeError, match="GET only"):
        server._assistant_start_up(env={ai_features.ENV_VAR: "assistant_chat"})


def test_server_makes_the_start_up_call_last():
    """Condition 6: server.py calls _assistant_start_up() at import, as its last statement, so with the switch on the
    checks run on the app as fully built (the switch test above calls the function itself)."""
    import ast
    from pathlib import Path
    tree = ast.parse((Path(__file__).resolve().parents[1] / "server.py").read_text(encoding="utf-8"))
    last = tree.body[-1]
    assert isinstance(last, ast.Expr) and isinstance(last.value, ast.Call), ast.dump(last)
    call = last.value
    assert isinstance(call.func, ast.Name) and call.func.id == "_assistant_start_up" and not call.args and not call.keywords


def test_the_middleware_record_must_match_the_app():
    """Condition 5 and 6: a middleware the record does not name, one it names that is gone, or one twice, fails."""
    named = [SimpleNamespace(cls=type(n, (), {})) for n in runner.MIDDLEWARE]
    mini = _mini(_good)
    _check(mini, ITEM, named)
    for broken in (named + [SimpleNamespace(cls=type("NewMiddleware", (), {}))], named[1:], named + named[:1]):
        with pytest.raises(RuntimeError, match="middleware record"):
            _check(mini, ITEM, broken)


class _NewWrapper:
    pass


class _Opaque:
    """A layer that keeps the next one under another name, so the stack cannot be read past it."""

    def __init__(self, inner):
        self.inner = inner


@pytest.mark.parametrize("change,match", [
    (lambda outer, users, inner: [_NewWrapper, *outer, *users, *inner], "does not match the record"),
    (lambda outer, users, inner: [*outer[1:], *users, *inner], "does not match the record"),
    (lambda outer, users, inner: [*outer, *users, _NewWrapper, *inner], "does not match the record"),
    (lambda outer, users, inner: [*outer, *reversed(users), *inner], "does not match the record"),
], ids=["new_outer_wrapper", "wrapper_gone", "new_inner_layer", "middleware_reordered"])
def test_the_built_stack_must_match_the_record(change, match):
    """Finding 10: a wrapper patched in through build_middleware_stack runs on a tool call, so it must be recorded:
    a new one, a missing one, a new inner layer or a reordered stack fails start-up until the record says so."""
    from server import app as real
    users = [e.cls for e in real.user_middleware]
    stack = change(_recorded(runner.WRAPPERS), users, _recorded(runner.INNER_LAYERS))
    _check(_mini(_good), ITEM)   # the recorded stack passes
    with pytest.raises(RuntimeError, match=match):
        _check(_mini(_good), ITEM, stack=stack)


def test_a_stack_that_ends_at_another_router_fails_start_up():
    """Third pass: a stack whose recorded layers hand the request to a router other than the app's own would be
    answered by routes answering_route never read, so start-up fails closed though every class name matches."""
    from server import app as real
    mini, other = _mini(_good), _mini(_good)
    app_like = _app_like(mini)
    classes = [*_recorded(runner.WRAPPERS), *(e.cls for e in real.user_middleware), *_recorded(runner.INNER_LAYERS)]
    app_like.build_middleware_stack = lambda: _layers(other.router, classes)
    with pytest.raises(RuntimeError, match="router other than the app's own"):
        runner.check_startup(app_like, get_current_user=_user, require_active_facility=_guard, tools=(ITEM,))


def test_a_stack_that_cannot_be_read_to_its_router_fails_start_up():
    """Finding 10: a layer that does not keep the next one as .app hides what is below it, so start-up fails closed."""
    mini = _mini(_good)
    app_like = _app_like(mini)
    built = app_like.build_middleware_stack
    app_like.build_middleware_stack = lambda: _Opaque(built())
    with pytest.raises(RuntimeError, match="could not be read past"):
        runner.check_startup(app_like, get_current_user=_user, require_active_facility=_guard, tools=(ITEM,))


class _Body(BaseModel):
    note: str


async def _extra_dependency(item_id: str, user=Depends(_user), other=Depends(_other)):
    return {}


async def _renamed_binding(item_id: str, person=Depends(_user)):
    return {}


async def _other_binding(item_id: str, user=Depends(_other)):
    return {}


async def _annotated_other(item_id: str, user: Annotated[dict, Depends(_other)]):
    return {}


async def _with_body(item_id: str, body: _Body, user=Depends(_user)):
    return {}


async def _annotated_last_wins(item_id: str, user: Annotated[dict, Depends(_user), Depends(_other)]):
    return {}   # FastAPI runs the last Depends in the metadata


_OtherUser = TypeAliasType("_OtherUser", Annotated[dict, Depends(_other)])


async def _aliased_other(item_id: str, user: _OtherUser):
    return {}


async def _with_background(item_id: str, tasks: BackgroundTasks, user=Depends(_user)):
    return {}


async def _with_header(item_id: str, x_client_origin: Annotated[str | None, Header()] = None, user=Depends(_user)):
    return {}


def _router_level(dependency):
    app, router = FastAPI(), APIRouter(dependencies=[Depends(dependency)])
    router.get("/api/item/{item_id}", dependencies=[Depends(_guard)])(_good)
    app.include_router(router)
    return app


class _CustomRoute(APIRoute):
    pass


def _custom_route_class():
    app, router = FastAPI(), APIRouter(route_class=_CustomRoute)
    router.get("/api/item/{item_id}", dependencies=[Depends(_guard)])(_good)
    app.include_router(router)
    return app


@pytest.mark.parametrize("mini,match", [
    (lambda: _mini(_good, dependencies=(Depends(_guard), Depends(_other))), "facility guard"),
    (lambda: _mini(_good, dependencies=()), "facility guard"),
    (lambda: _mini(_extra_dependency), "not the signed-in user binding"),
    (lambda: _mini(_renamed_binding), "not the signed-in user binding"),
    (lambda: _mini(_other_binding), "not the signed-in user binding"),
    (lambda: _mini(_annotated_other), "not the signed-in user binding"),
    (lambda: _mini(_with_body), "takes no body"),
    (lambda: _mini(_annotated_last_wins), "not the signed-in user binding"),
    (lambda: _mini(_aliased_other), "not the signed-in user binding"),
    (lambda: _mini(_with_background), "background task"),
    (lambda: _mini(_with_header), "header or cookie"),
    (lambda: _router_level(_other), "facility guard"),
    (_custom_route_class, "route class _CustomRoute"),
    (lambda: _mini(_good, path="/api/item/{other_id}"), "expected one GET"),
    (lambda: _mini(_good, method="post"), "expected one GET"),
], ids=["extra_route_dependency", "no_facility_guard", "extra_signature_dependency", "binding_renamed",
        "binding_replaced", "annotated_binding_replaced", "body_parameter", "annotated_last_depends_runs",
        "type_alias_binding", "background_task", "header_parameter", "router_level_dependency", "route_class",
        "template_not_mounted", "route_not_get"])
def test_a_route_the_rules_do_not_allow_fails_start_up(mini, match):
    """Condition 6, read from the dependency graph FastAPI runs: the route has the facility guard and nothing else (the
    router's dependencies included), the endpoint's only dependency is the user however it is written, no body,
    background task, header or cookie parameter, and a plain route class."""
    with pytest.raises(RuntimeError, match=match):
        _check(mini(), ITEM)


@pytest.mark.parametrize("change,match", [
    ({"method": "POST"}, "GET only. A non-GET tool needs FD-2026-12-18-01's write parity cases"),
    ({"person_fields": None}, "no person fields"),
    ({"person_fields": {"guardian_id": "guardian"}}, "has kind"),
    ({"person_fields": {"account_id": "user"}}, "has kind"),
    ({"person_fields": {}, "person_names": {"rider_name": "rider_id"}}, "not a person field"),
    ({"fields": ("item_id", "rider_name"), "person_fields": {"rider_id": "rider"}}, "names someone or something"),
    ({"fields": ("item_id", "rider_name"), "person_fields": {}}, "names someone or something"),
    ({"fields": ("item_id", "rider_name"), "person_fields": {"rider_id": "rider"}, "other_names": {"rider_name": "x"}},
     "declare the pair"),
    ({"fields": ("item_id", "horse_name"), "person_fields": {"rider_id": "rider"}, "other_names": {"horse_name": "a horse"},
      "person_names": {"horse_name": "rider_id"}}, "names someone or something"),
    ({"person_fields": {"rider_id": "rider"}}, "declare where its rows are stored"),
    ({"stored": ("items", "item_id"), "linked_names": {"trainer_name": "trainer_id"}}, "linked name trainer_name"),
    ({"fields": ("item_id", "trainer_name"), "other_names": {"trainer_name": "a trainer"},
      "linked_names": {"trainer_name": "trainer_id"}}, "linked name trainer_name"),
    ({"path_params": {"item_id": r"[^?#]+"}}, "admits"),
    ({"path_params": {"item_id": r".{1,64}"}}, "admits"),
    ({"path_params": {}}, "do not match"),
    ({"fields": ()}, "no fields"),
], ids=["not_get", "no_person_fields", "unknown_person_kind", "account_kind_not_in_step_1", "name_without_its_id",
        "undeclared_name", "name_with_no_person_field", "rider_name_called_no_person", "name_declared_twice",
        "people_with_no_stored_record", "linked_name_not_declared", "linked_name_with_no_stored_record",
        "pattern_admits_slash", "pattern_admits_anything", "patterns_not_the_templates", "no_fields"])
def test_a_tool_declaration_the_rules_do_not_allow_fails_start_up(change, match):
    """Conditions 1 and 6: GET only, a pattern for every path value that admits no hostile value, declared fields."""
    with pytest.raises(RuntimeError, match=match):
        _check(_mini(_good), dataclasses.replace(ITEM, **change))


def test_every_listed_tool_is_get_until_the_write_parity_cases_exist():
    """Ruling 2: step 1 tools are read-only. The write half of FD-2026-12-18-01's parity cases is required before any
    non-GET tool joins the list; the runner sends nothing but GET."""
    for tool in tools.TOOLS:
        assert tool.method == "GET", f"{tool.name}: {runner.WRITE_PARITY}"
        runner.check_tool(tool)


def test_a_tool_listed_twice_fails_start_up():
    with pytest.raises(RuntimeError, match="listed twice"):
        runner.check_startup(_app_like(_mini(_good)), get_current_user=_user, require_active_facility=_guard,
                             tools=(ITEM, ITEM))


# --- condition 6: declared fields, at most 50 rows, the young riders' filter --------------------------------------

def test_a_single_read_returns_only_its_declared_fields(client, app, barn):
    """Condition 6: the feed record as the screen gets it, cut to the tool's fields."""
    over_http = _http(client, "/api/horses/h1/feed", "manager", "barn_manager")
    result = _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tools.HORSE_FEED,
                  {"horse_id": "h1"})
    assert over_http.status_code == 200 and result.ok and result.withheld == 0
    assert result.data == {k: over_http.json()[k] for k in tools.HORSE_FEED.fields}
    assert result.data["meals"][0]["instructions"] == "Soak the beet pulp"


def test_a_young_riders_row_never_comes_back(client, app, barn):
    """Condition 6 (the minors filter): a lesson is kept only when its rider, any substitute and any student profile
    it is tied to are known adults in the reader's barn: a minor, an unknown age, a rider the barn does not hold and
    a lesson tied to a minor's profile though its rider is an adult are withheld; notes are not a field."""
    barn.lessons.insert_many([
        _lesson("l_adult", "r_adult", "Ada Adult"),
        _lesson("l_minor", "r_minor", "Mia Minor", start=f"{DAY}T11:00:00"),
        _lesson("l_unknown", "r_unknown", "Uma Unknown", start=f"{DAY}T12:00:00"),
        _lesson("l_sub_minor", "r_adult", "Ada Adult", start=f"{DAY}T13:00:00", substitute_rider_id="r_minor",
                substitute_rider_name="Mia Minor"),
        _lesson("l_sub_adult", "r_adult", "Ada Adult", start=f"{DAY}T14:00:00", substitute_rider_id="r_adult_2",
                substitute_rider_name="Abe Adult"),
        _lesson("l_other_barn", "r_other_barn", "Otto Other", start=f"{DAY}T15:00:00"),
        _lesson("l_tied_minor", "r_adult", "Ada Adult", start=f"{DAY}T16:00:00", student_profile_id="sp_minor"),
        _lesson("l_tied_adult", "r_adult", "Ada Adult", start=f"{DAY}T17:00:00", student_profile_id="sp_adult"),
    ])
    over_http = _http(client, f"/api/lessons?day={DAY}", "manager", "barn_manager")
    assert over_http.status_code == 200 and len(over_http.json()) == 8, over_http.text
    assert {r.get("student_profile_id") for r in over_http.json()} >= {"sp_minor"}   # the staff row carries the tie
    result = _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tools.LESSONS_ON_DAY,
                  {"day": DAY})
    assert result.ok and result.withheld == 5 and not result.truncated
    assert sorted(r["id"] for r in result.data) == ["l_adult", "l_sub_adult", "l_tied_adult"]
    assert all(set(r) <= set(tools.LESSONS_ON_DAY.fields) for r in result.data)
    assert "Mia Minor" not in repr(result) and "a trainer's private note" not in repr(result)


def _as_owner(client, app, barn, day=DAY):
    """The day's lessons as the horse owner's screen gets them, and as the tool answers for the same person."""
    over_http = _http(client, f"/api/lessons?day={day}", "owner", "horse_owner")
    assert over_http.status_code == 200, over_http.text
    return over_http.json(), _run(client, app, _reader(barn, "owner"), _outer("owner", "horse_owner"),
                                  tools.LESSONS_ON_DAY, {"day": day})


def test_a_familys_lesson_is_judged_by_everyone_its_record_names(client, app, barn):
    """Condition 6 for a horse owner: a family's lesson leaves out its substitute and its profile tie, so the filter
    reads them from the stored lesson. The owner's own rider is an adult in every row here; a lesson whose substitute
    or tied profile is a minor or of unknown age is withheld, and one naming only adults is kept."""
    barn.riders.update_one({"id": "r_adult"}, {"$set": {"account_user_id": "owner"}})
    barn.lessons.insert_many([
        _lesson("l_plain", "r_adult", "Ada Adult"),
        _lesson("l_sub_minor", "r_adult", "Ada Adult", start=f"{DAY}T11:00:00", substitute_rider_id="r_minor",
                substitute_rider_name="Mia Minor"),
        _lesson("l_sub_unknown", "r_adult", "Ada Adult", start=f"{DAY}T12:00:00", substitute_rider_id="r_unknown"),
        _lesson("l_sub_unnamed", "r_adult", "Ada Adult", start=f"{DAY}T13:00:00", substitute_rider_name="Mia Minor"),
        _lesson("l_tied_minor", "r_adult", "Ada Adult", start=f"{DAY}T14:00:00", student_profile_id="sp_minor"),
        _lesson("l_sub_adult", "r_adult", "Ada Adult", start=f"{DAY}T15:00:00", substitute_rider_id="r_adult_2",
                substitute_rider_name="Abe Adult"),
        _lesson("l_tied_adult", "r_adult", "Ada Adult", start=f"{DAY}T16:00:00", student_profile_id="sp_adult"),
    ])
    screen, result = _as_owner(client, app, barn)
    assert len(screen) == 7 and {r["rider_id"] for r in screen} == {"r_adult"}
    left_out = {"substitute_rider_id", "substitute_rider_name", "student_profile_id"}
    assert not any(left_out & set(r) for r in screen)   # the family's own screen is not given them, before or now
    assert result.ok and [r["id"] for r in result.data] == ["l_plain", "l_sub_adult", "l_tied_adult"]
    assert result.withheld == 4 and "Minor" not in repr(result)


def test_a_family_gets_the_day_it_asks_for_however_many_lessons_came_before(client, app, barn):
    """A horse owner with more earlier lessons than MAX_ROWS still gets the day asked for, and only that day."""
    barn.riders.update_one({"id": "r_adult"}, {"$set": {"account_user_id": "owner"}})
    barn.lessons.insert_many([_lesson(f"l_old_{i:02}", "r_adult", "Ada Adult", start=f"2026-10-{1 + i % 28:02}T{8 + i // 28:02}:00:00")
                              for i in range(runner.MAX_ROWS + 5)])
    barn.lessons.insert_many([_lesson("l_today", "r_adult", "Ada Adult"),
                              _lesson("l_tomorrow", "r_adult", "Ada Adult", start="2026-12-21T10:00:00")])
    screen, result = _as_owner(client, app, barn)
    assert [r["id"] for r in screen] == ["l_today"]
    assert result.ok and [r["id"] for r in result.data] == ["l_today"] and not result.truncated and result.withheld == 0
    assert [r["id"] for r in _as_owner(client, app, barn, "2026-12-21")[1].data] == ["l_tomorrow"]


def test_a_row_is_withheld_without_its_stored_record_in_the_readers_barn(client, barn):
    """The filter with a stored record: a row is judged by the answer and by every record stored under its id in the
    reader's barn. A record that is gone, one only another barn holds, a row with no readable id, and a second record
    naming a minor each withhold the row; the answer's own person fields still count."""
    from core.db import db as app_db
    barn.lessons.insert_many([
        _lesson("l_kept", "r_adult", "Ada Adult"),
        {**_lesson("l_elsewhere", "r_adult", "Ada Adult"), "barn_id": OTHER_BARN},
        _lesson("l_twice", "r_adult", "Ada Adult"),
        _lesson("l_twice", "r_adult", "Ada Adult", substitute_rider_id="r_minor"),
        _lesson("l_answer_minor", "r_adult", "Ada Adult"),
    ])
    rows = [{"id": "l_kept", "rider_id": "r_adult"}, {"id": "l_gone", "rider_id": "r_adult"},
            {"id": "l_elsewhere", "rider_id": "r_adult"}, {"id": "l_twice", "rider_id": "r_adult"},
            {"id": "l_answer_minor", "rider_id": "r_minor"}, {"id": None, "rider_id": "r_adult"},
            {"id": ["l_kept"], "rider_id": "r_adult"}, {"rider_id": "r_adult"}]
    tool = tools.LESSONS_ON_DAY

    async def go():
        return await minors.withhold(app_db, _reader(barn, "manager"), rows, tool.person_fields, tool.person_names,
                                     tool.stored)
    kept, withheld = client.portal.call(go)
    assert kept == [rows[0]] and withheld == 7


def test_a_list_read_returns_at_most_fifty_rows(client, app, barn):
    """Condition 6: at most MAX_ROWS rows, and the answer says it was cut."""
    barn.lessons.insert_many([_lesson(f"l_{i:02}", "r_adult", "Ada Adult", start=f"{DAY}T{8 + i // 6:02}:{i % 6 * 10:02}:00")
                              for i in range(60)])
    assert len(_http(client, f"/api/lessons?day={DAY}", "manager", "barn_manager").json()) == 60
    result = _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tools.LESSONS_ON_DAY,
                  {"day": DAY})
    assert result.ok and len(result.data) == runner.MAX_ROWS == 50 and result.truncated and result.withheld == 0


def test_a_single_record_naming_a_young_rider_is_withheld(client, barn):
    """Condition 6 on a single read. The feed record names no one (person fields {}), so the filter's single-record
    case is shown on a rider-kind field: a minor's record comes back as nothing, an adult's cut to its fields."""
    from core.db import db as app_db
    one = tools.Tool(name="one", description="", template="/api/one", fields=("id", "rider_id"),
                     person_fields={"rider_id": "rider"})
    reader = _reader(barn, "manager")

    async def shaped(rider_id):
        return await runner.shape(app_db, reader, one, 200, {"id": "x", "rider_id": rider_id, "notes": "n"})
    minor, adult = client.portal.call(shaped, "r_minor"), client.portal.call(shaped, "r_adult")
    assert (minor.ok, minor.data, minor.withheld) == (True, None, 1)
    assert (adult.ok, adult.data, adult.withheld) == (True, {"id": "x", "rider_id": "r_adult"}, 0)


@pytest.mark.parametrize("kind,rows,kept", [
    ("rider", [{"id": "a", "who": "r_adult"}, {"id": "b", "who": "r_minor"}, {"id": "c", "who": "nobody"},
               {"id": "d", "who": None}, {"id": "e", "who": {"id": "r_adult"}}, {"id": "f", "who": ["r_adult"]},
               {"id": "g", "who": ["r_adult", "r_minor"]}, {"id": "h", "who": "r_band_only"},
               {"id": "i", "who": "r_other_barn"}, {"id": "j", "who": None, "who_name": "Mia Minor"},
               {"id": "k", "who": "", "who_name": "Mia Minor"}, {"id": "l", "who": "", "who_name": "  "},
               {"id": "m", "who": "r_adult", "who_name": "Ada Adult"}], ["a", "d", "f", "l", "m"]),
    ("student", [{"id": "a", "who": "sp_adult"}, {"id": "b", "who": "sp_minor"}, {"id": "c", "who": "sp_ended"},
                 {"id": "e", "who": "sp_other_barn"}, {"id": "f", "who": "sp_none"},
                 {"id": "g", "who": None}, {"id": "h", "who": 7}, {"id": "i", "who": "sp_deleted"},
                 {"id": "j", "who": "sp_archived_at"}, {"id": "k", "who": "sp_no_age"}], ["a", "g"]),
], ids=["rider", "student"])
def test_the_filter_fails_closed(client, barn, kind, rows, kept):
    """Condition 6: kept only when every person named is known to be an adult in the reader's barn. A rider adult by
    its band but not on every record, an id the barn does not hold, a profile that is ended, deleted, archived or of no
    recorded age, a value of
    unknown shape and a name with no id beside it are all withheld; a field naming no one names no one."""
    from core.db import db as app_db

    async def go():
        return await minors.withhold(app_db, _reader(barn, "manager"), rows, {"who": kind}, {"who_name": "who"})
    got, withheld = client.portal.call(go)
    assert [r["id"] for r in got] == kept and withheld == len(rows) - len(kept)


# --- linked names: a name only with its id ------------------------------------------------------------------------

def _without_trainer_id(lesson):
    return {k: v for k, v in lesson.items() if k != "trainer_id"}


def test_a_trainers_name_is_given_only_with_the_lessons_trainer_id(client, app, barn):
    """``linked_names``: staff and a family get a lesson's trainer_name through the tool only when every record stored
    under the lesson's id holds a trainer_id. The lesson itself is given either way."""
    barn.riders.update_one({"id": "r_adult"}, {"$set": {"account_user_id": "owner"}})
    barn.lessons.insert_many([
        _lesson("l_linked", "r_adult", "Ada Adult"),
        _without_trainer_id(_lesson("l_no_id", "r_adult", "Ada Adult", start=f"{DAY}T11:00:00")),
        _lesson("l_null", "r_adult", "Ada Adult", start=f"{DAY}T12:00:00", trainer_id=None),
        _lesson("l_blank", "r_adult", "Ada Adult", start=f"{DAY}T13:00:00", trainer_id=" "),
        _lesson("l_other_shape", "r_adult", "Ada Adult", start=f"{DAY}T14:00:00", trainer_id=["t_tess"]),
        _lesson("l_twice", "r_adult", "Ada Adult", start=f"{DAY}T15:00:00"),
        _without_trainer_id(_lesson("l_twice", "r_adult", "Ada Adult", start=f"{DAY}T15:00:00")),
    ])
    screen, family = _as_owner(client, app, barn)
    staff = _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tools.LESSONS_ON_DAY, {"day": DAY})
    assert [r["trainer_name"] for r in screen] == ["Tess Trainer"] * 7
    for result in (family, staff):
        assert result.ok and result.withheld == 0 and len(result.data) == 7
        assert {r["id"]: r["trainer_name"] for r in result.data if "trainer_name" in r} == {"l_linked": "Tess Trainer"}
        assert all(r["horse_name"] == "Hay" for r in result.data)


def test_a_linked_name_needs_a_stored_record_in_the_readers_barn(client, barn):
    """``linked_names``: no name for a row whose record is gone, is only another barn's, or cannot be looked up."""
    from core.db import db as app_db
    barn.lessons.insert_many([_lesson("l_here", "r_adult", "Ada Adult"),
                              {**_lesson("l_elsewhere", "r_adult", "Ada Adult"), "barn_id": OTHER_BARN}])
    rows = [{"id": i, "trainer_name": "Tess Trainer"} for i in ("l_here", "l_gone", "l_elsewhere", None, ["l_here"])]

    async def go():
        return await runner._with_linked_names(app_db, _reader(barn, "manager"), tools.LESSONS_ON_DAY, rows)
    assert client.portal.call(go) == [rows[0]] + [{"id": r["id"]} for r in rows[1:]]


def test_a_single_record_has_its_linked_name_only_with_the_id(client, barn):
    from core.db import db as app_db
    lessons = [_lesson("l_linked", "r_adult", "Ada Adult"), _without_trainer_id(_lesson("l_no_id", "r_adult", "Ada Adult"))]
    barn.lessons.insert_many([dict(lesson) for lesson in lessons])
    tool = dataclasses.replace(tools.LESSONS_ON_DAY, rows=None)

    async def go(lesson):
        return (await runner.shape(app_db, _reader(barn, "manager"), tool, 200, lesson)).data
    linked, no_id = [client.portal.call(go, lesson) for lesson in lessons]
    assert linked["trainer_name"] == "Tess Trainer" and no_id["id"] == "l_no_id" and "trainer_name" not in no_id


# --- parity: through a tool and over HTTP, as the same person ----------------------------------------------------

def _same(client, app, barn_db, uid, role, tool, arguments, path, barn_id=BARN):
    """The tool's answer and the HTTP answer for the same person agree: status, and the record or the refusal's words."""
    over_http = _http(client, path, uid, role, barn_id)
    result = _run(client, app, _reader(barn_db, uid), _outer(uid, role, barn_id), tool, arguments)
    assert result.status == over_http.status_code, (result, over_http.text)
    if over_http.status_code == 200:
        body = over_http.json()
        expected = ({k: body[k] for k in tool.fields if k in body} if tool.rows is None
                    else [{k: r[k] for k in tool.fields if k in r} for r in body])
        assert result.ok and result.data == expected
    else:
        assert not result.ok and result.message == over_http.json()["detail"]
    return result


def test_parity_an_allowed_and_a_refused_person(client, app, barn, tool_sends):
    """Parity: the barn's manager reads; a farrier is refused by the route; another barn's manager finds no horse."""
    barn.lessons.insert_one(_lesson("l_adult", "r_adult", "Ada Adult"))
    assert _same(client, app, barn, "manager", "barn_manager", tools.HORSE_FEED, {"horse_id": "h1"}, "/api/horses/h1/feed").ok
    assert _same(client, app, barn, "manager", "barn_manager", tools.LESSONS_ON_DAY, {"day": DAY}, f"/api/lessons?day={DAY}").ok
    refused = _same(client, app, barn, "farrier", "farrier", tools.HORSE_FEED, {"horse_id": "h1"}, "/api/horses/h1/feed")
    assert (refused.status, refused.message) == (403, "The feed schedule is the barn's")
    elsewhere = _same(client, app, barn, "elsewhere", "barn_manager", tools.HORSE_FEED, {"horse_id": "h1"},
                      "/api/horses/h1/feed", OTHER_BARN)
    assert elsewhere.status == 404 and tool_sends == []


def _refused_as_read_only(response):
    return response.status_code == 403 and "read-only" in str(response.json().get("detail")).lower()


def test_parity_a_barn_read_only_for_nonpayment(client, app, barn, monkeypatch, tool_sends):
    """Parity (dunning read-only): reads pass through a tool as over HTTP, for management and for the horse owner the
    read-only rule exempts, and a farrier is refused alike; the same barn refuses a write over HTTP, and a tool cannot
    send one (GET only)."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    barn.barns.update_one({"id": BARN}, {"$set": {"dunning_read_only": True}})
    barn.lessons.insert_one(_lesson("l_adult", "r_adult", "Ada Adult"))
    written = client.post("/api/horses", json={"name": "Oats"},
                          headers={"Authorization": _bearer("manager", "barn_manager")})
    assert _refused_as_read_only(written), written.text
    assert _same(client, app, barn, "manager", "barn_manager", tools.HORSE_FEED, {"horse_id": "h1"}, "/api/horses/h1/feed").ok
    assert _same(client, app, barn, "manager", "barn_manager", tools.LESSONS_ON_DAY, {"day": DAY}, f"/api/lessons?day={DAY}").ok
    assert _same(client, app, barn, "owner", "horse_owner", tools.HORSE_FEED, {"horse_id": "h1"}, "/api/horses/h1/feed").ok
    refused = _same(client, app, barn, "farrier", "farrier", tools.HORSE_FEED, {"horse_id": "h1"}, "/api/horses/h1/feed")
    assert refused.status == 403
    assert all(t.method == "GET" for t in tools.TOOLS), runner.WRITE_PARITY
    assert tool_sends == []


def test_parity_a_barn_whose_free_period_ended_unpaid(client, app, isolated_app_database, monkeypatch, tool_sends):
    """Parity (a free period that ended unpaid): the guard is given the tool's own method and template, so the read
    passes through a tool as over HTTP with the same rows, a farrier is refused alike, and a write over HTTP gets the
    free period's read-only refusal."""
    from core import tenancy
    from test_free_period_gate_paths import END, SECOND, _barn_that_never_paid, _give, _pin, _written_read_only
    clock = _pin(monkeypatch)
    db = isolated_app_database
    owner, headers, barn_id = _barn_that_never_paid(client, db, monkeypatch)
    _give(client, plan_tier_code="starter_barn", barn_id=barn_id)
    clock.at = END + SECOND
    assert _written_read_only(client.post("/api/horses", json={"name": "Hay"}, headers=headers))
    db.riders.insert_one(_rider("r_fp", "Fay Adult", barn_id, minor_status="adult", birthdate="1990-02-02"))
    db.lessons.insert_one({**_lesson("l_fp", "r_fp", "Fay Adult"), "barn_id": barn_id})
    db.horses.insert_one({"id": "h_fp", "barn_id": barn_id, "name": "Fig", "status": "active"})
    db.users.insert_one(_person("fp_farrier", "farrier", barn_id))
    judged = []
    original = tenancy._free_period_read_only_passes

    def spy(request):
        judged.append(tenancy._route_key(request))
        return original(request)
    monkeypatch.setattr(tenancy, "_free_period_read_only_passes", spy)
    over_http = client.get(f"/api/lessons?day={DAY}", headers=headers)
    reader = {**db.users.find_one({"id": owner["id"]}, {"_id": 0, "password_hash": 0}), "barn_id": barn_id}
    outer = {"type": "http", "scheme": "http", "client": PEER, "server": ("testserver", 80),
             "headers": [(b"authorization", headers["Authorization"].encode())]}
    result = _run(client, app, reader, outer, tools.LESSONS_ON_DAY, {"day": DAY})
    assert over_http.status_code == 200 and [r["id"] for r in over_http.json()] == ["l_fp"], over_http.text
    assert result.ok and result.data == [{k: r[k] for k in tools.LESSONS_ON_DAY.fields if k in r} for r in over_http.json()]
    assert judged == [("GET", "/api/lessons"), ("GET", "/api/lessons")]
    refused = _same(client, app, db, "fp_farrier", "farrier", tools.HORSE_FEED, {"horse_id": "h_fp"},
                    "/api/horses/h_fp/feed", barn_id)
    assert refused.status == 403 and tool_sends == []


# --- ruling 1: the barn the chat request named ------------------------------------------------------------------

def test_a_member_of_two_barns_reads_the_barn_they_named_with_its_role(client, app, barn, tool_sends):
    """Ruling 1 (b): with X-Active-Barn naming barn B, a tool answers for B with B's role (management there, a horse
    owner at home), and the young riders' filter reads B's riders: B's minor is withheld, B's adult kept, though the
    home barn holds neither rider."""
    from core.active_barn import apply_active_barn
    from core.db import db as app_db
    barn.users.insert_one(_person("multi", "horse_owner"))
    barn.account_memberships.insert_one({"id": "m_multi_b", "user_id": "multi", "barn_id": OTHER_BARN,
                                         "role": "barn_manager", "role_status": "active",
                                         "membership_status": "active", "account_type": "facility"})
    barn.riders.insert_many([_rider("r_b_adult", "Bea Adult", OTHER_BARN, minor_status="adult", birthdate="1991-02-02"),
                             _rider("r_b_minor", "Ben Minor", OTHER_BARN, minor_status="minor_13_to_17",
                                    birthdate="2013-06-06")])
    barn.lessons.insert_many([{**_lesson("l_b_adult", "r_b_adult", "Bea Adult"), "barn_id": OTHER_BARN},
                              {**_lesson("l_b_minor", "r_b_minor", "Ben Minor", start=f"{DAY}T11:00:00"),
                               "barn_id": OTHER_BARN}])
    over_http = client.get(f"/api/lessons?day={DAY}",
                           headers={"Authorization": _bearer("multi", "horse_owner"), "X-Active-Barn": OTHER_BARN})
    assert over_http.status_code == 200 and {r["id"] for r in over_http.json()} == {"l_b_adult", "l_b_minor"}

    async def resolved():
        user = _reader(barn, "multi")
        await apply_active_barn(app_db, user, OTHER_BARN)
        return user
    reader = client.portal.call(resolved)
    assert (reader["barn_id"], reader["role"]) == (OTHER_BARN, "barn_manager")
    named_b = _outer("multi", "horse_owner", extra=[(b"x-active-barn", OTHER_BARN.encode())])
    result = _run(client, app, reader, named_b, tools.LESSONS_ON_DAY, {"day": DAY})
    adult_row = next(r for r in over_http.json() if r["id"] == "l_b_adult")
    assert result.ok and result.withheld == 1
    assert result.data == [{k: adult_row[k] for k in tools.LESSONS_ON_DAY.fields if k in adult_row}]
    home = _run(client, app, _reader(barn, "multi"), _outer("multi", "horse_owner"), tools.LESSONS_ON_DAY, {"day": DAY})
    assert home.ok and home.data == [] == _http(client, f"/api/lessons?day={DAY}", "multi", "horse_owner").json()
    assert tool_sends == []


def test_a_barn_the_person_is_not_in_is_refused_and_the_tool_route_never_runs(client, app, barn, monkeypatch):
    """Ruling 1 (c): a header naming a barn the person is not a member of is refused by the person's sign-in binding
    (core.active_barn) with 403. Over HTTP that is the refusal the chat request's own binding gives (the chat route
    is step 1b); through a tool it is the same 403 and words, and the tool's handler never runs."""
    from core import feed_schedule
    from core.active_barn import NOT_A_MEMBER
    ran = []
    original = feed_schedule.horse_feed_view

    async def spy(*a, **kw):
        ran.append(kw.get("horse", {}).get("id"))
        return await original(*a, **kw)
    monkeypatch.setattr(feed_schedule, "horse_feed_view", spy)
    over_http = client.get("/api/horses/h1/feed",
                           headers={"Authorization": _bearer("manager", "barn_manager"), "X-Active-Barn": "barn_not_theirs"})
    assert (over_http.status_code, over_http.json()["detail"]) == (403, NOT_A_MEMBER)
    outer = _outer("manager", "barn_manager", extra=[(b"x-active-barn", b"barn_not_theirs")])
    result = _run(client, app, _reader(barn, "manager"), outer, tools.HORSE_FEED, {"horse_id": "h1"})
    assert (result.ok, result.status, result.message) == (False, 403, NOT_A_MEMBER) and ran == []
    assert _run(client, app, _reader(barn, "manager"), _outer("manager", "barn_manager"), tools.HORSE_FEED,
                {"horse_id": "h1"}).ok and ran == ["h1"]

