"""A number read by hand from a dict body can't be "inf" or "NaN".

float() takes both from a string, and NaN passes every range check. No field type reaches these three paths: an emergency
authorization's limit, a vet or farrier cost, and a number field on a feature record. The real routes and MongoDB, except where
a test calls the record check itself to read every module.
"""
from __future__ import annotations

import json

import pytest

from fastapi import HTTPException

from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
from core.quick_add_commands import COLLECTION
from core.recovery_care_editors import SOURCE_VERSION
from routes.backlog import MODULES, NUMBER, _require_finite_numbers
from test_safeguarding_e5a import BARN, _headers, _seed

NOT_FINITE = ["NaN", "nan", "inf", "Infinity", "-inf", "1e999"]
OWNER = _headers("e5_owner", "horse_owner")
MANAGER = _headers("e5_mgr", "barn_manager")
EMERGENCY = "/api/horses/h_comet/emergency-authorization"
RECORDS = "/api/feature-modules/time-clock/records"
CLOCKED = {"staff_user_id": "e5_groom", "staff_name": "Gus Groom", "clock_in": "2026-10-01T08:00:00+00:00", "clock_out": "2026-10-01T16:30:00+00:00", "notes": ""}


@pytest.fixture
def db(client, isolated_app_database):
    _seed(isolated_app_database)
    return isolated_app_database


def task(db, category="vet", task_id="t_vet"):
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "category": category, "title": "Visit", "status": "pending",
                         "linked_horse_ids": ["h_comet"], "payload": {}, "scheduled_at": "2026-10-01T08:00:00+00:00"})


def complete(client, cost, task_id="t_vet", key="complete-one", outcome="done"):
    return client.post(f"/api/tasks/{task_id}/complete", headers=MANAGER,
                       json={"client_completion_id": key, "outcome": outcome, "payload_actual": {"cost": cost}})


@pytest.mark.parametrize("value, detail", [("NaN", "Enter the amount as a number"), ("nan", "Enter the amount as a number"), ("inf", "Enter the amount as a number"),
                                           ("Infinity", "Enter the amount as a number"), ("-inf", "Enter the amount as a number"), ("1e999", "Enter the amount as a number"),
                                           (10 ** 400, "max_amount is out of range")], ids=["NaN", "nan", "inf", "Infinity", "-inf", "1e999", "huge"])
def test_an_emergency_limit_refuses_it_and_stores_nothing(client, db, value, detail):
    response = client.put(EMERGENCY, headers=OWNER, json={"authorized": True, "max_amount": value})
    assert response.status_code == 422 and response.json()["detail"] == detail
    assert "emergency_vet_authorization" not in db.horses.find_one({"id": "h_comet"})


@pytest.mark.parametrize("value", ["NaN", "inf"])
def test_the_card_s_editor_command_refuses_it_before_its_claim(client, db, value):
    source = client.get("/api/editor-sources/care_editor_emergency", headers=OWNER, params={"subject_id": "h_comet"}).json()
    body = {"request_id": "emergency-probe-1", "context": {"subject_id": "h_comet", "record_id": None, "source_version": SOURCE_VERSION},
            "base_version": source["source_version"], "data": {"authorized": True, "max_amount": value}}
    response = client.post("/api/editor-commands/care_editor_emergency/save", headers=OWNER, json=body)
    assert response.status_code == 422 and "Enter the amount as a number" in str(response.json()["detail"])
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    assert "emergency_vet_authorization" not in db.horses.find_one({"id": "h_comet"})


def test_a_bare_number_on_the_card_s_command_is_refused_and_not_a_500(client, db):
    source = client.get("/api/editor-sources/care_editor_emergency", headers=OWNER, params={"subject_id": "h_comet"}).json()
    body = json.dumps({"request_id": "emergency-probe-2", "context": {"subject_id": "h_comet", "record_id": None, "source_version": SOURCE_VERSION},
                       "base_version": source["source_version"], "data": {"authorized": True, "max_amount": "PLACE"}}).replace('"PLACE"', "1e999")
    response = client.post("/api/editor-commands/care_editor_emergency/save", headers={**OWNER, "Content-Type": "application/json"}, content=body)
    assert response.status_code == 422 and response.json()["detail"][0]["type"] == "finite_number"
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


def test_a_real_emergency_limit_still_saves(client, db):
    response = client.put(EMERGENCY, headers=OWNER, json={"authorized": True, "max_amount": "2500"})
    assert response.status_code == 200, response.text
    assert db.horses.find_one({"id": "h_comet"})["emergency_vet_authorization"]["max_amount"] == 2500.0


@pytest.mark.parametrize("category, collection", [("vet", "vet_records"), ("farrier", "farrier_history")])
@pytest.mark.parametrize("value", [*NOT_FINITE, 10 ** 400], ids=[*NOT_FINITE, "huge"])
def test_a_visit_cost_refuses_it_and_writes_nothing(client, db, category, collection, value):
    task(db, category)
    response = complete(client, value)
    assert response.status_code == 422 and response.json()["detail"] == "cost must be a number"
    assert db[collection].count_documents({}) == 0 and db.task_completions.count_documents({}) == 0
    assert db.tasks.find_one({"id": "t_vet"})["status"] == "pending"


def test_bulk_complete_refuses_that_task_alone(client, db):
    task(db, "vet", "t_bad")
    task(db, "farrier", "t_good")
    items = [{"task_id": "t_bad", "client_completion_id": "bulk-one", "payload_actual": {"cost": "inf"}},
             {"task_id": "t_good", "client_completion_id": "bulk-two", "payload_actual": {"cost": 40}}]
    response = client.post("/api/tasks/bulk-complete", headers=MANAGER, json={"items": items})
    assert response.status_code == 200, response.text
    assert [(r["task_id"], r["ok"], r.get("error")) for r in response.json()["results"]] == [("t_bad", False, "cost must be a number"), ("t_good", True, None)]
    assert db.vet_records.count_documents({}) == 0 and db.farrier_history.find_one({})["cost"] == 40.0
    assert db.tasks.find_one({"id": "t_bad"})["status"] == "pending" and db.task_completions.count_documents({"task_id": "t_bad"}) == 0


@pytest.mark.parametrize("value, stored", [(150.5, 150.5), ("150.5", 150.5), (0, 0.0), (None, 0.0), ("", 0.0)])
def test_a_real_cost_still_saves(client, db, value, stored):
    task(db)
    assert complete(client, value).status_code == 200
    assert db.vet_records.find_one({})["cost"] == stored


def test_a_word_for_a_cost_keeps_its_old_path(client, db):
    task(db)
    assert complete(client, "lots").status_code == 200
    assert db.vet_records.count_documents({}) == 0 and db.task_completions.count_documents({}) == 1


def test_another_task_s_cost_isn_t_read_so_it_isn_t_refused(client, db):
    task(db, "maintenance")
    assert complete(client, "inf").status_code == 200


def test_a_partial_visit_is_read_so_it_s_refused(client, db):
    task(db)
    response = complete(client, "inf", outcome="partial")
    assert response.status_code == 422 and response.json()["detail"] == "cost must be a number"
    assert db.task_completions.count_documents({}) == 0 and db.vet_records.count_documents({}) == 0


def test_a_skipped_visit_s_cost_isn_t_read_so_it_isn_t_refused(client, db):
    task(db)
    assert complete(client, "inf", outcome="skipped").status_code == 200


def test_a_replay_of_a_finished_completion_still_answers(client, db):
    task(db)
    assert complete(client, 10).status_code == 200
    replay = complete(client, "inf")
    assert replay.status_code == 200 and replay.json()["deduped"] is True


@pytest.mark.parametrize("value", [*NOT_FINITE, 10 ** 400], ids=[*NOT_FINITE, "huge"])
def test_a_time_entry_refuses_it_and_stores_nothing(client, db, value):
    response = client.post(RECORDS, headers=MANAGER, json={"data": {**CLOCKED, "break_minutes": value}})
    assert response.status_code == 422 and response.json()["detail"] == "Break minutes must be a number"
    assert db.time_clock_entries.count_documents({}) == 0


def test_an_edit_refuses_it_and_changes_nothing(client, db):
    saved = client.post(RECORDS, headers=MANAGER, json={"data": {**CLOCKED, "break_minutes": 30}})
    assert saved.status_code in (200, 201), saved.text
    row = saved.json()["id"]
    response = client.patch(f"{RECORDS}/{row}", headers=MANAGER, json={"data": {"break_minutes": "NaN"}})
    assert response.status_code == 422 and db.time_clock_entries.find_one({"id": row})["data"]["break_minutes"] == 30


def test_a_stored_value_doesn_t_stop_an_edit_of_another_field(client, db):
    db.time_clock_entries.insert_one({"id": "t_old", "barn_id": BARN, "created_at": CLOCKED["clock_in"], "data": {**CLOCKED, "clock_out": "", "break_minutes": "NaN"}})
    response = client.patch(f"{RECORDS}/t_old", headers=MANAGER, json={"data": {"clock_out": CLOCKED["clock_out"]}})
    assert response.status_code == 200, response.text
    assert db.time_clock_entries.find_one({"id": "t_old"})["data"]["clock_out"] == CLOCKED["clock_out"]


def test_a_stored_value_can_be_corrected(client, db):
    db.time_clock_entries.insert_one({"id": "t_old", "barn_id": BARN, "created_at": CLOCKED["clock_in"], "data": {**CLOCKED, "break_minutes": "NaN"}})
    response = client.patch(f"{RECORDS}/t_old", headers=MANAGER, json={"data": {"break_minutes": 15}})
    assert response.status_code == 200, response.text
    assert db.time_clock_entries.find_one({"id": "t_old"})["data"]["break_minutes"] == 15


def test_a_bare_number_on_a_quick_add_is_refused_and_not_a_500(client, db):
    body = json.dumps({"data": {**CLOCKED, "break_minutes": "PLACE"}}).replace('"PLACE"', "NaN")
    response = client.post(RECORDS, headers={**MANAGER, "X-Editor-Request-ID": "quick-add-two", "Content-Type": "application/json"}, content=body)
    assert response.status_code == 422 and db[COLLECTION].count_documents({}) == 0


def test_a_quick_add_refusal_releases_its_claim_so_the_form_can_try_again(client, db):
    headers = {**MANAGER, "X-Editor-Request-ID": "quick-add-one"}
    refused = client.post(RECORDS, headers=headers, json={"data": {**CLOCKED, "break_minutes": "NaN"}})
    assert refused.status_code == 422 and refused.json()["code"] == "quick_add_rejected"
    assert db[COLLECTION].count_documents({}) == 0 and db.time_clock_entries.count_documents({}) == 0
    again = client.post(RECORDS, headers=headers, json={"data": {**CLOCKED, "break_minutes": 30}})
    assert again.status_code in (200, 201), again.text


def filled(module_key):
    return {field["key"]: "Probe" for field in MODULES[module_key]["fields"] if field.get("required")}


def test_the_setup_editor_refuses_it_before_its_claim(client, db):
    body = {"request_id": "setup-probe-1", "base_version": "new", "data": {"data": {**filled("supply-inventory"), "quantity": "NaN"}}}
    response = client.post("/api/onboarding/commands/supply-inventory", headers=MANAGER, json=body)
    assert response.status_code == 422 and response.json()["detail"]["message"] == "Quantity must be a number"
    assert db[MODULES["supply-inventory"]["collection"]].count_documents({}) == 0


def test_the_workspace_editor_has_no_number_to_check():
    numbers = [f["key"] for key in ("equipment", "arena-schedule") for f in MODULES[key]["fields"] if f.get("type") == NUMBER]
    assert numbers == [], f"{numbers} can be edited at /editor-commands/workspace_module/update: call _require_finite_numbers there."


def test_a_note_can_say_it(client, db):
    response = client.post(RECORDS, headers=MANAGER, json={"data": {**CLOCKED, "break_minutes": 30, "notes": "NaN"}})
    assert response.status_code in (200, 201), response.text


@pytest.mark.parametrize("value", [30, "30", 0, "", None, "lunch", 1e308])
def test_only_a_number_with_no_value_is_refused(value):
    assert _require_finite_numbers({"fields": [{"key": "n", "label": "N", "type": NUMBER}]}, {"n": value, "other": 1}) is None


def test_every_number_field_in_every_module_is_held_to_it():
    fields = [(mod, field) for mod in MODULES.values() for field in mod["fields"] if field.get("type") == NUMBER]
    assert len(fields) > 10  # the check reads the real modules
    for mod, field in fields:
        with pytest.raises(HTTPException) as caught:
            _require_finite_numbers(mod, {field["key"]: "inf"})
        assert caught.value.detail == f"{field['label']} must be a number"


def test_a_stored_entry_reads_as_needing_review_and_can_t_break_the_total(client, db):
    db.time_clock_entries.insert_one({"id": "t_old", "barn_id": BARN, "created_at": CLOCKED["clock_in"],
                                      "data": {**CLOCKED, "break_minutes": "NaN"}})
    response = client.post("/api/staff-portal/payroll-export", headers=MANAGER, json={})
    assert response.status_code == 200, response.text
    assert response.json()["rows"][0]["hours_state"] == "invalid" and response.json()["total_hours"] == 0
