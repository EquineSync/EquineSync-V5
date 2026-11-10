"""A whole number MongoDB can't hold is refused, and a Quick Add receipt can't stick on one.

It used to reach the write and fail as a 500. The parser stops the plain number, and whatever gets past it ends at bson's own
refusal. Through the real routes and MongoDB.
"""
from __future__ import annotations

import json

import bson
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core import quick_add_commands, refusal_detail, request_numbers, safeguarding
from core.quick_add_commands import COLLECTION
from routes.backlog import _not_finite
from task_engine import CompleteBody, TaskEngine
from test_safeguarding_e5a import BARN, _headers, _seed

MANAGER = {**_headers("e5_mgr", "barn_manager"), "Content-Type": "application/json"}
RIDER = {**_headers("e5_teen", "rider"), "Content-Type": "application/json"}
RECORDS = "/api/feature-modules/time-clock/records"
CLOCKED = {"staff_user_id": "e5_groom", "staff_name": "Gus Groom", "clock_in": "2026-10-01T08:00:00+00:00", "clock_out": "2026-10-01T16:30:00+00:00", "notes": ""}
TOO_LARGE = [2 ** 63, -2 ** 63 - 1, 10 ** 20, 10 ** 400]


@pytest.fixture
def db(client, isolated_app_database):
    _seed(isolated_app_database)
    return isolated_app_database


def entry(break_minutes):
    return json.dumps({"data": {**CLOCKED, "break_minutes": "PLACE"}}).replace('"PLACE"', str(break_minutes))


@pytest.mark.parametrize("value", TOO_LARGE, ids=["2^63", "below", "21-digits", "401-digits"])
def test_a_record_refuses_it_and_stores_nothing(client, db, value):
    response = client.post(RECORDS, headers=MANAGER, content=entry(value))
    assert response.status_code == 422
    assert response.json()["detail"] == [{"type": "int_too_large", "loc": ["body", "data", "break_minutes"], "msg": request_numbers.TOO_LARGE_MESSAGE}]
    assert db.time_clock_entries.count_documents({}) == 0


@pytest.mark.parametrize("value", [2 ** 63 - 1, -2 ** 63], ids=["largest", "smallest"])
def test_the_largest_mongodb_can_hold_still_saves(client, db, value):
    response = client.post(RECORDS, headers=MANAGER, content=entry(value))
    assert response.status_code in (200, 201), response.text
    assert db.time_clock_entries.find_one({})["data"]["break_minutes"] == value


def test_a_quick_add_refusal_leaves_no_receipt_and_the_form_can_try_again(client, db):
    headers = {**MANAGER, "X-Editor-Request-ID": "quick-add-big-1"}
    refused = client.post(RECORDS, headers=headers, content=entry(10 ** 20))
    assert refused.status_code == 422 and refused.json()["code"] == "quick_add_rejected"
    assert db[COLLECTION].count_documents({}) == 0
    assert client.post(RECORDS, headers=headers, content=entry(30)).status_code in (200, 201)


def test_a_cost_on_a_task_that_never_reads_it_is_refused_too(client, db):
    db.tasks.insert_one({"id": "t_any", "tenant_id": "default", "barn_id": BARN, "category": "maintenance", "title": "Visit", "status": "pending",
                         "linked_horse_ids": ["h_comet"], "payload": {}, "scheduled_at": "2026-10-01T08:00:00+00:00"})
    body = '{"client_completion_id": "big-cost-1", "payload_actual": {"cost": 100000000000000000000}}'
    response = client.post("/api/tasks/t_any/complete", headers=MANAGER, content=body)
    assert response.status_code == 422 and response.json()["detail"][0]["type"] == "int_too_large"
    assert db.task_completions.count_documents({}) == 0


def test_a_float_field_is_held_to_it_too_and_an_exponent_still_passes(client, db):
    too_large = client.post("/api/feed-templates", headers=MANAGER, content='{"meal": "morning", "hay_lbs": 100000000000000000000}')
    assert too_large.status_code == 422 and too_large.json()["detail"][0]["type"] == "int_too_large"
    assert client.post("/api/feed-templates", headers=MANAGER, content='{"meal": "morning", "hay_lbs": 1e20}').status_code in (200, 201)


STRING_INTEGER = '{"name": "Probe", "owner_id": "e5_owner", "age": "9223372036854775808"}'


def test_a_whole_number_sent_as_text_is_a_refusal_and_not_a_500(client, db, caplog):
    response = client.post("/api/horses", headers=MANAGER, content=STRING_INTEGER)
    assert response.status_code == 422 and response.json()["detail"] == refusal_detail.TOO_LARGE
    assert db.horses.count_documents({"name": "Probe"}) == 0
    assert "can't store" in caplog.text and "9223372036854775808" not in caplog.text


def test_a_quick_add_past_the_parser_releases_its_claim_so_the_form_can_try_again(client, db, caplog):
    headers = {**MANAGER, "X-Editor-Request-ID": "quick-add-big-2"}
    refused = client.post("/api/horses", headers=headers, content=STRING_INTEGER)
    assert refused.status_code == 422 and refused.json()["code"] == "quick_add_rejected", refused.text
    assert "can't store" in caplog.text and "9223372036854775808" not in caplog.text
    assert db[COLLECTION].count_documents({}) == 0
    assert client.post("/api/horses", headers=headers, content='{"name": "Probe", "owner_id": "e5_owner", "age": 12}').status_code in (200, 201)


def test_any_other_overflow_after_a_claim_keeps_it_held(client, db, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise OverflowError("math range error")

    monkeypatch.setattr(quick_add_commands, "insert_record", broken)
    headers = {**MANAGER, "X-Editor-Request-ID": "quick-add-big-3"}
    with pytest.raises(OverflowError):
        client.post("/api/horses", headers=headers, content='{"name": "Probe", "owner_id": "e5_owner", "age": 12}')
    assert db[COLLECTION].count_documents({"state": "pending"}) == 1


def test_a_query_value_past_the_parser_is_a_refusal_and_not_a_500(client, db):
    response = client.get("/api/audit-logs", params={"offset": 2 ** 63}, headers=_headers("e5_admin", "admin"))
    assert response.status_code == 422 and response.json()["detail"] == refusal_detail.TOO_LARGE


@pytest.mark.parametrize("params", [{"min_days": 2 ** 63}, {"cooldown_hours": 2 ** 63}, {"min_days": -(2 ** 63)}, {"min_days": 10 ** 7}], ids=["days", "hours", "negative", "date-range"])
def test_date_arithmetic_is_bounded_before_it_can_raise(client, db, params):
    response = client.get("/api/reports/nudge-candidates", params=params, headers=_headers("e5_admin", "admin"))
    assert response.status_code == 422, response.text


def test_the_widest_window_a_live_test_uses_still_reads(client, db):
    assert client.get("/api/reports/nudge-candidates", params={"min_days": 9999}, headers=_headers("e5_admin", "admin")).status_code == 200


def test_a_nudge_body_is_bounded_too(client, db):
    response = client.post("/api/admin/send-nudges", content='{"min_days": "9223372036854775808"}', headers={**_headers("e5_admin", "admin"), "Content-Type": "application/json"})
    assert response.status_code == 422, response.text


def test_a_normal_nudge_list_still_reads(client, db):
    assert client.get("/api/reports/nudge-candidates", params={"min_days": 3}, headers=_headers("e5_admin", "admin")).status_code == 200


def test_bson_still_says_what_the_handler_looks_for():
    with pytest.raises(OverflowError) as caught:
        bson.encode({"a": 2 ** 63})
    assert refusal_detail.too_large_to_store(caught.value)


def test_any_other_overflow_stays_a_real_fault():
    app = FastAPI()
    refusal_detail.install(app)

    @app.get("/a")
    def a():
        raise OverflowError("math range error")

    assert TestClient(app, raise_server_exceptions=False).get("/a").status_code == 500


def test_a_number_beyond_python_s_limit_answers_as_it_did(client, db):
    response = client.post(RECORDS, headers=MANAGER, content=entry("9" * 5000))
    assert response.status_code == 400


def test_both_kinds_are_named_in_one_refusal():
    with pytest.raises(HTTPException) as caught:
        request_numbers.parse(b'{"a": NaN, "b": 100000000000000000000, "c": 1}')
    assert [(e["type"], e["loc"]) for e in caught.value.detail] == [("finite_number", ["body", "a"]), ("int_too_large", ["body", "b"])]


def test_a_key_sent_twice_still_names_the_body():
    with pytest.raises(HTTPException) as caught:
        request_numbers.parse(b'{"a": 100000000000000000000, "a": 1}')
    assert caught.value.detail[0]["type"] == "int_too_large" and caught.value.detail[0]["loc"] == ["body"]


def test_the_checks_behind_the_parser_still_hold():
    with pytest.raises(HTTPException) as caught:
        safeguarding.validate_authorization({"authorized": True, "max_amount": 10 ** 400})
    assert caught.value.detail == "max_amount is out of range"
    assert _not_finite(10 ** 400) is True
    with pytest.raises(HTTPException) as caught:
        TaskEngine._require_finite_cost({"category": "vet"}, CompleteBody(client_completion_id="big-cost-2", payload_actual={"cost": 10 ** 400}))
    assert caught.value.detail == "cost must be a number"


@pytest.mark.parametrize("field", ["preferred_name", "goals", "availability_notes", "emergency_contact_phone"])
@pytest.mark.parametrize("value", [[], 1, {}], ids=["list", "number", "dict"])
def test_a_rider_profile_refuses_the_wrong_type(client, db, field, value):
    response = client.patch("/api/rider/profile", headers=RIDER, content=json.dumps({field: value}))
    assert response.status_code == 422 and response.json()["detail"][0]["loc"] == ["body", field]


def test_a_rider_profile_still_trims_and_saves(client, db):
    response = client.patch("/api/rider/profile", headers=RIDER, content=json.dumps({"preferred_name": "  Tina  "}))
    assert response.status_code == 200, response.text
    assert "Tina" in response.text and "  Tina  " not in response.text
