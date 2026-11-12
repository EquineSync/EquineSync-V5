"""A request can't carry a number JSON has no way to write, and a webhook's body is left exactly as sent.

Through the real app and MongoDB, on the routes that used to store such a value. The rest build a small app.
"""
from __future__ import annotations

import ast
import hashlib
import hmac
import json
import os
import struct
import time
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request, params
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

import server
from core import request_numbers
from routes.store_subscriptions_webhook import WEBHOOK_PATH
from test_c103_minor_owner_writes import BARN, _headers, _seed

MANAGER = _headers("manager", "barn_manager")
JSON_HEADERS = {"Content-Type": "application/json"}


def raw(client, method, path, body, headers=MANAGER):
    return client.request(method, path, content=body, headers={**headers, **JSON_HEADERS})


class Row(BaseModel):
    height: float = 0
    note: str = ""


def small_app():
    app = FastAPI()

    @app.post("/typed")
    def typed(row: Row):
        return row.model_dump()

    @app.post("/direct")
    async def direct(request: Request):
        return {"read": await request.json(), "again": await request.json()}

    @app.post("/untyped")
    def untyped(body: dict):
        return body

    return app


@pytest.fixture
def small():
    return TestClient(small_app())


@pytest.fixture
def world(client, isolated_app_database):
    _seed(isolated_app_database, client)
    return isolated_app_database


@pytest.mark.parametrize("value", ["Infinity", "-Infinity", "NaN", "1e999", "-1e999"])
def test_an_owner_can_t_store_one_on_their_own_horse(client, world, value):
    before = world.horses.find_one({"id": "h_adult"}).get("height_hands")
    response = raw(client, "PATCH", "/api/horses/h_adult", '{"height_hands": %s}' % value, _headers("adult"))
    assert response.status_code == 422
    assert response.json()["detail"] == [{"type": "finite_number", "loc": ["body", "height_hands"], "msg": request_numbers.MESSAGE}]
    assert world.horses.find_one({"id": "h_adult"}).get("height_hands") == before


def test_a_feed_template_refuses_it_and_stores_nothing(client, world):
    response = raw(client, "POST", "/api/feed-templates", '{"meal": "morning", "hay_lbs": Infinity}')
    assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body", "hay_lbs"]
    assert world.feed_templates.count_documents({"barn_id": BARN}) == 0


def test_inventory_names_each_field_at_fault(client, world):
    response = raw(client, "POST", "/api/inventory", '{"name": "Probe", "category": "feed", "reorder_at": Infinity, "cost_per_unit": NaN}')
    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [["body", "reorder_at"], ["body", "cost_per_unit"]]


def test_an_ordinary_number_still_saves(client, world):
    response = raw(client, "PATCH", "/api/horses/h_adult", '{"height_hands": 15.2}', _headers("adult"))
    assert response.status_code == 200, response.text
    assert world.horses.find_one({"id": "h_adult"})["height_hands"] == 15.2


@pytest.mark.parametrize("route", ["/typed", "/direct", "/untyped"])
def test_every_way_a_route_reads_a_body_refuses_it(small, route):
    response = small.post(route, content='{"height": NaN}', headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body", "height"]


@pytest.mark.parametrize("body, loc", [('{"a": {"b": [1, {"c": NaN}]}}', ["body", "a", "b", 1, "c"]), ('[1.5, Infinity]', ["body", 1]), ("NaN", ["body"])], ids=["nested", "list", "bare"])
def test_the_refusal_says_where_it_is(small, body, loc):
    response = small.post("/direct", content=body, headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["loc"] == loc


@pytest.mark.parametrize("body", ['{"height": 15.2}', '{"height": 1e308}', '{"height": -0.5, "note": "inf"}', '{"note": "NaN and Infinity"}', '{"height": 3}'], ids=str)
def test_an_ordinary_body_reads_as_it_did(small, body):
    response = small.post("/direct", content=body, headers=JSON_HEADERS)
    assert response.status_code == 200 and response.json() == {"read": json.loads(body), "again": json.loads(body)}


def test_an_ordinary_body_isn_t_walked(small, monkeypatch):
    def walked(*_args):
        raise AssertionError("an ordinary body was walked")

    monkeypatch.setattr(request_numbers, "_places", walked)
    assert small.post("/direct", content='{"a": [1.5, 2.5]}', headers=JSON_HEADERS).status_code == 200


def test_broken_json_answers_as_it_did(small):
    response = small.post("/typed", content='{"height": ', headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["type"] == "json_invalid"


WEBHOOKS = ["/api/webhook/stripe", "/api/webhook/stripe-subscriptions", "/api/webhook/stripe-barn-invoices", "/api/webhook/stripe-trainer-packages",
            "/api/webhook/stripe-provider-payments", "/api/webhook/resend-invoice-delivery", "/api/document-signatures/docusign/webhook", "/api" + WEBHOOK_PATH]


@pytest.mark.parametrize("path", WEBHOOKS)
def test_no_webhook_is_refused_for_such_a_body(client, world, path):
    response = raw(client, "POST", path, '{"amount": NaN}', {"Stripe-Signature": "t=1,v1=bad"})
    assert "finite_number" not in response.text and response.status_code not in (404, 405)


SIGNED = {"/api/webhook/stripe": "STRIPE_WEBHOOK_SECRET", "/api/webhook/stripe-subscriptions": "STRIPE_WEBHOOK_SECRET",
          "/api/webhook/stripe-barn-invoices": "STRIPE_BARN_INVOICE_WEBHOOK_SECRET",
          "/api/webhook/stripe-trainer-packages": "STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET",
          "/api/webhook/stripe-provider-payments": "STRIPE_PROVIDER_WEBHOOK_SECRET"}


@pytest.mark.parametrize("path", SIGNED)
def test_a_signed_event_passes_its_signature_check_with_such_a_body(client, world, monkeypatch, path):
    monkeypatch.setenv(SIGNED[path], "whsec_probe")
    body = '{"id": "evt_probe",  "object": "event", "type": "probe.ignored", "amount": NaN, "data": {"object": {}}}'
    stamp = int(time.time())
    signature = hmac.new(b"whsec_probe", f"{stamp}.{body}".encode(), hashlib.sha256).hexdigest()
    assert raw(client, "POST", path, body, {"Stripe-Signature": f"t={stamp},v1={signature}"}).status_code == 200
    assert raw(client, "POST", path, body, {"Stripe-Signature": f"t={stamp},v1=wrong"}).status_code == 400  # the check really ran


def reads_parsed_body(node, defined, seen=()) -> bool:
    calls = [n.func for n in ast.walk(node) if isinstance(n, ast.Call)]
    if any(isinstance(call, ast.Attribute) and call.attr == "json" for call in calls):
        return True
    local = [call.id for call in calls if isinstance(call, ast.Name) and call.id in defined and call.id not in seen]
    return any(reads_parsed_body(defined[name], defined, (*seen, name)) for name in local)


def webhook_handlers(source: str):
    tree = ast.parse(source)
    defined = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        calls = [d for d in node.decorator_list if isinstance(d, ast.Call)]
        paths = [str(a.value) for d in calls for a in d.args if isinstance(a, ast.Constant)]
        names = [getattr(a, "id", "") for d in calls for a in d.args]
        if any(("webhook" in p or "sms/inbound" in p or "sms/status" in p) and "admin" not in p for p in paths) or "WEBHOOK_PATH" in names:
            yield node.name, reads_parsed_body(node, defined)


def test_the_scan_follows_a_helper():
    helper = "async def read(request):\n    return await request.json()\n@router.post('/webhook/a')\nasync def a(request):\n    return await read(request)\n"
    assert list(webhook_handlers(helper)) == [("a", True)]
    assert list(webhook_handlers(helper.replace(".json()", ".body()"))) == [("a", False)]
    twice = "@router.post('/webhook/a')\nasync def a(request):\n    return await request.json()\n@router.post('/webhook/b')\nasync def a(request):\n    return await request.body()\n"
    assert list(webhook_handlers(twice)) == [("a", True), ("a", False)]


def test_no_webhook_declares_a_json_body():
    routes = [r for r in server.app.routes if isinstance(r, APIRoute) and ("webhook" in r.path or r.path.endswith(("/sms/inbound", "/sms/status"))) and "admin" not in r.path]
    assert len(routes) >= 10  # the check reads the real routes
    declared = [r.path for r in routes if r.body_field is not None and not isinstance(r.body_field.field_info, params.Form)]
    assert declared == [], "A webhook must read the raw body or a form: FastAPI parses a declared body, and a provider's body isn't ours to refuse."


def test_no_webhook_handler_reads_the_parsed_body():
    backend = Path(__file__).resolve().parents[1]
    files = [*(backend / "routes").rglob("*.py"), backend / "notifications.py"]
    handlers = [(file.name, *hit) for file in files for hit in webhook_handlers(file.read_text())]
    assert len(handlers) >= 10  # the scan found the real handlers
    assert [h for h in handlers if h[2]] == [], "A webhook must read the raw body or a form: a provider's body isn't ours to refuse."


@pytest.mark.parametrize("text", ["0.30000000000000004", "-0.0", "1e-400", "5e-324", "1.7976931348623157e308", "123456789.12345678", "0.1", "19.99"])
def test_a_number_reads_exactly_as_the_default_parser_reads_it(text):
    assert struct.pack("<d", request_numbers.parse(text.encode())) == struct.pack("<d", json.loads(text))


def test_a_small_body_can_t_buy_a_large_refusal(small):
    response = small.post("/direct", content="[" + ",".join(["NaN"] * 5000) + "]", headers=JSON_HEADERS)
    assert response.status_code == 422 and len(response.json()["detail"]) == request_numbers.NAMED


def test_a_long_key_is_cut_short(small):
    body = '{"%s": NaN}' % ("k" * 100000)
    response = small.post("/direct", content=body, headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body", "k" * request_numbers.LONGEST_KEY]


@pytest.mark.parametrize("key", ["k" * 64, "\\u0000" * 64, "\\\"" * 64, "\u2603" * 64], ids=["plain", "control", "quote", "wide"])
def test_a_refusal_stays_small_at_every_bound_at_once(small, key):
    depth = request_numbers.DEEPEST - 1
    body = '{"%s":' % key * depth + "{" + ",".join('"%s%d": NaN' % (key, n) for n in range(50)) + "}" + "}" * depth
    response = small.post("/direct", content=body.encode(), headers=JSON_HEADERS)
    detail = response.json()["detail"]
    assert response.status_code == 422 and len(detail) == request_numbers.NAMED and len(detail[0]["loc"]) == request_numbers.DEEPEST + 1
    assert all(isinstance(part, str) for part in detail[0]["loc"])  # every place a key, the longest a refusal can be
    assert len(response.content) < 5000


def test_a_key_that_can_t_be_sent_back_still_gets_a_refusal(small):
    response = small.post("/direct", content='{"\\ud800": NaN}', headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body", "?"]


def test_a_deep_body_is_refused_without_walking_all_of_it():
    with pytest.raises(HTTPException) as caught:
        request_numbers.parse(("[" * 500 + "NaN" + "]" * 500).encode())
    assert caught.value.status_code == 422 and caught.value.detail[0]["loc"] == ["body"]


@pytest.mark.parametrize("leaf", ["NaN", "1.5"])
def test_a_body_past_the_parser_s_limit_reads_as_broken_json(small, leaf):
    body = "[" * 100000 + leaf + "]" * 100000
    with pytest.raises(ValueError):  # what every direct reader catches
        request_numbers.parse(body.encode())
    response = small.post("/typed", content=body, headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["type"] == "json_invalid"


@pytest.mark.parametrize("body", ['"\\ud800"', '"\\uDC00"', '"a\\ud800b"', '{"\\ud800": 1}', '{"a": ["\\ud800"]}', '[[{"a": [1, "\\udfff"]}]]'],
                         ids=["value", "upper", "inside", "key", "nested", "deep"])
def test_a_lone_surrogate_reads_as_broken_json(small, body):
    with pytest.raises(ValueError):  # what every direct reader catches
        request_numbers.parse(body.encode())
    response = small.post("/typed", content=body, headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["type"] == "json_invalid"


def test_a_lone_surrogate_past_python_s_reach_is_still_found(monkeypatch):
    monkeypatch.setattr(request_numbers, "DEEPEST_STORED", 10 ** 6)
    nested = "\ud800"
    for _ in range(20000):
        nested = [nested]
    assert request_numbers._cant_be_stored(nested)


@pytest.mark.parametrize("wrap", [("[", "]"), ('{"a":', "}")], ids=["list", "dict"])
def test_a_body_too_deep_to_store_reads_as_broken_json(wrap):
    deep = request_numbers.DEEPEST_STORED + 1
    with pytest.raises(ValueError):
        request_numbers.parse((wrap[0] * deep + "1" + wrap[1] * deep).encode())
    within = request_numbers.DEEPEST_STORED
    assert request_numbers.parse((wrap[0] * within + "1" + wrap[1] * within).encode()) is not None


def test_a_body_exactly_at_the_limit_is_walked_and_reads():
    within = request_numbers.DEEPEST_STORED - 1
    body = '{"b": [1], "a": ' + "[" * within + "1" + "]" * within + "}"  # enough brackets to be walked
    assert request_numbers.parse(body.encode())["b"] == [1]


def test_a_surrogate_in_a_key_below_the_top_is_found():
    assert request_numbers._cant_be_stored([[{"a": [{"\ud800": 1}]}]])


def test_many_rows_aren_t_mistaken_for_depth():
    body = json.dumps([{"a": [i]} for i in range(500)]).encode()
    assert len(request_numbers.parse(body)) == 500


@pytest.mark.parametrize("body", ['{"$ref": "x", "$id": 1}', '{"profile": {"notes": {"$ref": "x", "$id": 1}}}', '{"\\u0024ref": "x", "$id": 1}', '[{"$ref": 1}]'],
                         ids=["bare", "nested", "escaped", "list"])
def test_a_ref_key_reads_as_broken_json(body):
    with pytest.raises(ValueError):
        request_numbers.parse(body.encode())


def test_text_that_only_mentions_a_ref_reads_as_it_did():
    assert request_numbers.parse(b'{"note": "$ref", "$id": 1}') == {"note": "$ref", "$id": 1}


@pytest.mark.parametrize("body", ['{"a\\u0000b": 1}', '{"x": [{"\\u0000": 1}]}'], ids=["key", "nested"])
def test_a_nul_in_a_key_reads_as_broken_json(body):
    with pytest.raises(ValueError):
        request_numbers.parse(body.encode())


def test_a_nul_in_a_value_reads_as_it_did():
    assert request_numbers.parse(b'{"a": "x\\u0000y"}') == {"a": "x\x00y"}


@pytest.mark.parametrize("body", [b'"\xed\xa0\x80"', b'"\xed\xa0\xbd\xed\xb8\x80"', '"\\ud800"'.encode("utf-16-be"), '"\\ud800"'.encode("utf-32-le"),
                                  b'\x00"\xd8\x00\x00"', b'{"a": "\xed\xa0\x80"}'], ids=["raw", "two-halves", "utf-16-escape", "utf-32-escape", "utf-16-raw", "raw-nested"])
def test_a_surrogate_in_any_encoding_is_refused(small, body):
    with pytest.raises(ValueError):
        request_numbers.parse(body)
    assert small.post("/typed", content=body, headers=JSON_HEADERS).status_code in (400, 422)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"])
def test_every_encoding_json_allows_still_reads(encoding):
    assert request_numbers.parse('{"a": "caf\u00e9 \U0001f600", "b": 1.5}'.encode(encoding)) == {"a": "caf\u00e9 \U0001f600", "b": 1.5}


@pytest.mark.parametrize("body, read", [('"\\ud83d\\ude00"', "\U0001f600"), ('"\\ud7ff"', "\ud7ff"), ('"\\ue000"', "\ue000"), ('{"a\\ud83d\\ude00": 1}', {"a\U0001f600": 1})],
                         ids=["pair", "below", "above", "pair-key"])
def test_real_text_reads_as_it_did(body, read):
    assert request_numbers.parse(body.encode()) == read


def test_a_body_with_no_escape_no_ref_and_few_brackets_isn_t_walked(small, monkeypatch):
    def walked(*_args):
        raise AssertionError("an ordinary body was walked")

    monkeypatch.setattr(request_numbers, "_cant_be_stored", walked)
    assert small.post("/direct", content='{"a": ["caf\u00e9", 1.5]}'.encode(), headers=JSON_HEADERS).status_code == 200


def test_a_key_sent_twice_still_gets_a_refusal_that_names_something(small):
    response = small.post("/direct", content='{"height": NaN, "height": 3}', headers=JSON_HEADERS)
    assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body"]
