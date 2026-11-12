"""A number JSON can't carry never fails a response: it reads as null, and one warning names the route.

The stored-row tests use the real app and MongoDB. The rest build a small app, because only the path through render matters.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import json
import logging
import re
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from fastapi.testclient import TestClient

from core import response_numbers
from core.logging_config import request_method_var, request_path_var
from core.middleware import RequestContextMiddleware
from test_c103_minor_owner_writes import BARN, _headers, _seed

MANAGER = _headers("manager", "barn_manager")
INF, NAN = float("inf"), float("nan")


class Row(BaseModel):
    height: float


def small_app():
    app = FastAPI()

    @app.get("/default")
    def default():
        return {"height": INF, "nested": [{"cost": NAN}], "kept": 15.2, "name": "Horse"}

    @app.get("/direct")
    def direct():
        return JSONResponse({"height": INF}, status_code=201, headers={"Cache-Control": "no-store"})

    @app.get("/modelled", response_model=Row)
    def modelled():
        return Row(height=INF)

    @app.get("/refused")
    def refused():
        raise HTTPException(409, {"held": NAN})

    return app


@pytest.fixture
def small():
    return TestClient(small_app())


@pytest.mark.parametrize("value", [INF, -INF, NAN], ids=str)
@pytest.mark.parametrize("field", ["height_hands"])
def test_a_stored_number_doesn_t_fail_the_barn_s_horse_list(client, isolated_app_database, value, field):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "h_adult"}, {"$set": {field: value}})
    listed = client.get("/api/horses", headers=MANAGER)
    assert listed.status_code == 200
    assert {h["id"]: h for h in listed.json()}["h_adult"][field] is None
    assert client.get("/api/horses", headers=_headers("adult")).status_code == 200


def test_a_stored_number_doesn_t_fail_the_horse_s_own_pages(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "h_adult"}, {"$set": {"height_hands": INF}})
    page = client.get("/api/horses/h_adult", headers=MANAGER)
    assert page.status_code == 200 and page.json()["height_hands"] is None
    assert client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult")).status_code == 200


def test_a_stored_feed_amount_doesn_t_fail_the_list(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.feed_templates.insert_one({"id": "ft", "barn_id": BARN, "meal": "morning", "hay_lbs": INF, "grain_lbs": 2.5})
    listed = client.get("/api/feed-templates", headers=MANAGER)
    assert listed.status_code == 200
    assert {r["id"]: r for r in listed.json()}["ft"]["hay_lbs"] is None


def test_only_the_number_changes(small):
    assert small.get("/default").json() == {"height": None, "nested": [{"cost": None}], "kept": 15.2, "name": "Horse"}


def test_a_direct_response_keeps_its_status_and_headers(small):
    response = small.get("/direct")
    assert (response.status_code, response.json(), response.headers["cache-control"]) == (201, {"height": None}, "no-store")


def test_a_response_model_route_sends_null_too(small):
    assert small.get("/modelled").json() == {"height": None}


def test_a_refusal_holding_the_number_still_refuses(small):
    response = small.get("/refused")
    assert response.status_code == 409 and response.json() == {"detail": {"held": None}}


def test_a_refusal_that_echoes_its_input_doesn_t_fail_on_the_number():
    response = JSONResponse({"detail": [{"loc": ["body", "height"], "input": {"held": NAN}}]}, status_code=422)
    assert response.status_code == 422 and json.loads(response.body)["detail"][0]["input"] == {"held": None}


# When a record is made, not what it says: the response's 15.2 could appear in these by chance (11 Nov 2026, at
# created 1794399815.2930596 the search matched "15.293" and failed a PR's gate).
CLOCK_FIELDS = ("created", "msecs", "relativeCreated", "asctime")
PINNED = 1794399815.2930596   # that instant, so the record's clock always holds "15.2" and the test can't drift


def test_one_warning_and_no_value_in_it(small, caplog, monkeypatch):
    import time
    import types
    clock = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
    clock.time, clock.time_ns = (lambda: PINNED), (lambda: int(PINNED * 1e9))
    monkeypatch.setattr(logging, "time", clock)   # only the logging module's clock
    caplog.set_level(logging.WARNING, logger="equinesync.response_numbers")
    small.get("/default")
    records = [r for r in caplog.records if r.name == "equinesync.response_numbers"]
    assert len(records) == 1
    [record] = records
    assert record.created == PINNED   # the pin held
    value = re.compile(r"\binf\b|\bnan\b|15\.2")
    assert not value.search(record.getMessage().lower()) and not value.search(str(record.args).lower())
    said = {k: str(v) for k, v in record.__dict__.items()
            if k not in ("name", "pathname", "filename", "module", *CLOCK_FIELDS)}
    assert not value.search(json.dumps(said).lower()), said


def test_the_warning_carries_the_method_and_path_through_the_real_middleware(client, isolated_app_database, caplog):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "h_adult"}, {"$set": {"height_hands": INF}})
    caplog.set_level(logging.WARNING, logger="equinesync.response_numbers")
    client.get("/api/horses?secret=abc", headers=MANAGER)
    record = next(r for r in caplog.records if r.name == "equinesync.response_numbers")
    assert (record.method, record.path) == ("GET", "/api/horses")  # the path alone, never the query string


@pytest.mark.parametrize("fails", [False, True], ids=["answered", "raised"])
def test_nothing_is_left_behind_after_a_request(fails):
    seen = {}

    async def app(scope, receive, send):
        seen.update(method=request_method_var.get(), path=request_path_var.get())
        if fails:
            raise RuntimeError("the route failed")

    async def noop(*_args):
        return None

    async def go():
        try:
            await RequestContextMiddleware(app)({"type": "http", "method": "GET", "path": "/api/horses", "headers": []}, noop, noop)
        except RuntimeError:
            pass
        return request_method_var.get(), request_path_var.get()

    assert asyncio.run(go()) == (None, None)  # one task, so a value not reset would still be here
    assert seen == {"method": "GET", "path": "/api/horses"}


def test_every_real_route_reaches_render(client, isolated_app_database):
    from server import app
    annotated = [route.path for route in app.routes if getattr(route, "response_field", None) is not None]
    assert annotated == [], f"{annotated} go past core/response_numbers. Drop the return annotation or set response_model=None."


def test_a_stored_number_on_the_ledger_warns_too(client, isolated_app_database, caplog):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "h_adult"}, {"$set": {"height_hands": INF}})
    caplog.set_level(logging.WARNING, logger="equinesync.response_numbers")
    assert client.get("/api/horse-ledger/h_adult", headers=MANAGER).status_code == 200
    assert [r.path for r in caplog.records if r.name == "equinesync.response_numbers"] == ["/api/horse-ledger/h_adult"]


def test_a_failure_it_can_t_fix_doesn_t_claim_it_sent_null(caplog):
    caplog.set_level(logging.WARNING, logger="equinesync.response_numbers")
    with pytest.raises(ValueError):
        JSONResponse({INF: "a key JSON can't write"})
    assert [r for r in caplog.records if r.name == "equinesync.response_numbers"] == []


def test_a_reload_doesn_t_wrap_itself():
    for _ in range(2):  # the second reload is the one that would wrap a wrapper
        importlib.reload(response_numbers)
        response_numbers.install()
    assert json.loads(JSONResponse({"h": 1}).body) == {"h": 1} and json.loads(JSONResponse({"h": INF}).body) == {"h": None}


VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route"}


def past_render(source: str, name: str = "") -> list:
    """Route definitions that would send a response past render. A source scan, because a router behind a switch isn't
    registered here. A return annotation or a response_model takes Pydantic's path, a generator streams, and a response_class
    can bring its own render."""
    found = []
    tree = ast.parse(source)
    defined = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.setdefault(node.name, []).append(node)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "StreamingResponse":
            found.append(f"{name}:StreamingResponse")
        if isinstance(node, ast.Call) and any(k.arg == "default_response_class" for k in node.keywords):
            found.append(f"{name}:default_response_class")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_api_route":
            keywords = {k.arg: k.value for k in node.keywords}
            model = keywords.get("response_model")
            no_model = isinstance(model, ast.Constant) and model.value is None
            endpoint = node.args[1] if len(node.args) > 1 else keywords.get("endpoint")
            handlers = defined.get(endpoint.id, []) if isinstance(endpoint, ast.Name) else []
            streams = any(isinstance(n, (ast.Yield, ast.YieldFrom)) for h in handlers for n in ast.walk(h))
            annotated = any(h.returns is not None for h in handlers) and not no_model
            if "response_class" in keywords or streams or annotated or (model is not None and not no_model):
                found.append(f"{name}:add_api_route")
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr in VERBS):
                continue
            keywords = {k.arg: k.value for k in decorator.keywords}
            model = keywords.get("response_model")
            no_model = isinstance(model, ast.Constant) and model.value is None
            streams = any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(node))
            if "response_class" in keywords or streams or (model is not None and not no_model) or (node.returns is not None and not no_model):
                found.append(f"{name}:{node.name}")
    return found


def test_the_scan_sees_each_way_past_render():
    for route in ("def a() -> dict:\n    return {}", "def a():\n    yield 1"):
        assert past_render(f"@router.get('/a')\n{route}\n") == [":a"]
    assert past_render("@router.get('/a', response_model=Row)\ndef a():\n    return {}\n") == [":a"]
    assert past_render("@router.get('/a', response_class=Other)\ndef a():\n    return {}\n") == [":a"]
    assert past_render("@router.get('/a', response_model=None)\ndef a() -> dict:\n    return {}\n") == []
    assert past_render("@router.get('/a')\ndef a():\n    return {}\n") == []
    assert past_render("@router.api_route('/a')\ndef a() -> dict:\n    return {}\n") == [":a"]
    assert past_render("@router.head('/a')\ndef a() -> dict:\n    return {}\n") == [":a"]
    assert past_render("def a() -> dict:\n    return {}\nrouter.add_api_route('/a', a)\n") == [":add_api_route"]
    assert past_render("def a():\n    return {}\nrouter.add_api_route('/a', a)\n") == []
    assert past_render("def a() -> dict:\n    return {}\nrouter.add_api_route('/a', a, response_model=None)\n") == []
    assert past_render("return_it = StreamingResponse(iter([]))\n") == [":StreamingResponse"]
    assert past_render("return_it = responses.StreamingResponse(iter([]))\n") == [":StreamingResponse"]
    assert past_render("def a() -> dict:\n    return {}\nrouter.add_api_route('/a', endpoint=a)\n") == [":add_api_route"]
    assert past_render("def a():\n    yield 1\nrouter.add_api_route('/a', a)\n") == [":add_api_route"]
    assert past_render("def a():\n    return {}\ndef a() -> dict:\n    return {}\nrouter.add_api_route('/a', a)\n") == [":add_api_route"]
    assert past_render("router = APIRouter(default_response_class=Fast)\n") == [":default_response_class"]


def test_no_route_in_the_source_goes_past_render():
    backend = Path(__file__).resolve().parents[1]
    files = [f for folder in ("routes", "core") for f in (backend / folder).rglob("*.py")] + list(backend.glob("*.py"))
    assert backend / "routes" / "horse_ledger.py" in files and backend / "server.py" in files  # the scan reads the real source
    found = [hit for f in files for hit in past_render(f.read_text(), f.name)]
    assert found == [], (f"{found} would send a response past core/response_numbers, so one stored non-finite number fails it or goes "
                         "unlogged. Return a plain dict with no return annotation, and choose the fields in the route rather than with "
                         "response_model. If you keep the annotation, add response_model=None. Don't set response_class or "
                         "default_response_class, call StreamingResponse or return a generator; add_api_route is held to the "
                         "same rules, and a file goes back through Response(content, media_type=...).")


def test_an_ordinary_response_is_never_walked(small, monkeypatch):
    def walked(_value):
        raise AssertionError("an ordinary response was walked")

    monkeypatch.setattr(response_numbers, "_readable", walked)
    app = FastAPI()
    app.get("/plain")(lambda: {"height": 15.2, "items": [1, 2, 3]})
    assert TestClient(app).get("/plain").json() == {"height": 15.2, "items": [1, 2, 3]}


def test_a_circular_reference_still_fails_loudly():
    loop = {}
    loop["self"] = loop
    with pytest.raises(ValueError, match="Circular"):
        JSONResponse(loop)


def test_something_json_can_t_hold_still_fails_loudly():
    with pytest.raises(TypeError):
        JSONResponse({"when": object()})


def test_a_tuple_and_a_negative_infinity_read_as_null():
    assert response_numbers._readable({"a": (INF, -INF, 1.5), "b": [NAN], "c": "inf", "d": None, "e": 3}) == {"a": [None, None, 1.5], "b": [None], "c": "inf", "d": None, "e": 3}
