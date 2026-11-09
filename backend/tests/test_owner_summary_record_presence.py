"""Owner summary labels reflect recorded data, including recorded zero/false.

Normal JWT requests use the assembled application and isolated local Mongo.
Summary presence is separate from care-status policy and clinical completion.
"""
import json
from copy import deepcopy

import pytest

from test_owner_care_read_boundaries import headers, seed


ACTORS = [("alex", "horse_owner"), ("manager", "barn_manager")]


def summary(client, actor):
    response = client.get("/api/horse-ledger/Juniper/owner-summary", headers=headers(*actor))
    assert response.status_code == 200, response.text
    body = response.json()
    return body, {card["key"]: card for card in body["summary_cards"]}


@pytest.mark.parametrize("actor", ACTORS)
def test_empty_equipment_and_health_do_not_claim_up_to_date(client, isolated_app_database, actor):
    db = isolated_app_database
    profile = seed(db)
    body, cards = summary(client, actor)
    evidence = json.dumps({"equipment": body["visible_sections"]["equipment"], "health": body["visible_sections"]["health"], "summary_cards": {key: cards[key] for key in ("equipment", "health")}}, sort_keys=True)
    assert body["visible_sections"]["equipment"] == []
    assert all(not value for value in body["visible_sections"]["health"].values())
    for key in ("equipment", "health"):
        assert cards[key]["status"] == "not_recorded", evidence
        assert cards[key]["message"] == "Nothing recorded yet."
    assert cards["identity"]["status"] == "up_to_date"
    assert cards["feeding"]["status"] == "up_to_date"
    assert body["care_status"] == "all_clear"
    assert db.horse_care_profiles.find_one({"id": profile["id"]}, {"_id": 0}) == profile


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("feeding", [
    {"schedule": []},
    {"schedule": [{}]},
    {"schedule": [{"label": None, "time": "   ", "instructions": {"steps": []}}]},
    {"schedule": [{"instructions": {"steps": [None, {}, []]}}]},
])
def test_nested_empty_section_wrappers_are_not_recorded(client, isolated_app_database, actor, feeding):
    db = isolated_app_database
    profile = seed(db)
    db.horse_care_profiles.update_one({"id": profile["id"]}, {"$set": {"feeding": deepcopy(feeding)}})
    body, cards = summary(client, actor)
    assert cards["feeding"]["status"] == "not_recorded", body["visible_sections"]["feeding"]
    assert body["visible_sections"]["feeding"]["structured"] == feeding
    assert body["care_status"] == "all_clear"


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("feeding", [
    {"amount_value": 0},
    {"water_check_required": False},
    {"schedule": [{"amount": 0, "required": False}]},
    {"grain_feed_type": "Recorded feed"},
])
def test_recorded_zero_false_and_actual_values_remain_recorded(client, isolated_app_database, actor, feeding):
    db = isolated_app_database
    profile = seed(db)
    db.horse_care_profiles.update_one({"id": profile["id"]}, {"$set": {"feeding": deepcopy(feeding)}})
    body, cards = summary(client, actor)
    assert cards["feeding"]["status"] == "up_to_date"
    assert body["visible_sections"]["feeding"]["structured"] == feeding
    assert body["care_status"] == "all_clear"
    assert db.horse_care_profiles.find_one({"id": profile["id"]})["feeding"] == feeding


@pytest.mark.parametrize("actor", ACTORS)
def test_real_equipment_and_health_rows_remain_recorded_without_changing_care_status(client, isolated_app_database, actor):
    db = isolated_app_database
    seed(db)
    db.horse_equipment.insert_one({"id": "synthetic-gear", "horse_id": "Juniper", "barn_id": "owner_care_read_fixture", "status": "active", "label": "Assigned blanket", "quantity": 0})
    db.wellness.insert_one({"id": "synthetic-check", "horse_id": "Juniper", "barn_id": "owner_care_read_fixture", "score": 0, "completed": False, "created_at": "2026-10-19T01:00:00Z"})
    body, cards = summary(client, actor)
    assert cards["equipment"]["status"] == cards["health"]["status"] == "up_to_date"
    assert body["visible_sections"]["equipment"][0]["quantity"] == 0
    assert body["visible_sections"]["health"]["wellness_latest"]["score"] == 0
    assert body["visible_sections"]["health"]["wellness_latest"]["completed"] is False
    assert body["care_status"] == "all_clear"


@pytest.mark.parametrize("actor", ACTORS)
def test_retired_equipment_and_blank_legacy_allergies_do_not_fill_empty_sections(client, isolated_app_database, actor):
    db = isolated_app_database
    seed(db)
    db.horse_equipment.insert_one({"id": "retired-gear", "horse_id": "Juniper", "barn_id": "owner_care_read_fixture", "status": "retired", "label": "Old blanket"})
    db.horses.update_one({"id": "Juniper"}, {"$set": {"allergies": [" ", ""]}})
    body, cards = summary(client, actor)
    assert cards["equipment"]["status"] == cards["health"]["status"] == "not_recorded"
    assert body["visible_sections"]["equipment"] == []
    assert body["visible_sections"]["health"]["allergies_legacy"] == [" ", ""]
    assert body["care_status"] == "all_clear"


@pytest.mark.parametrize("alert,open_request,expected", [(True,True,"barn_reviewing"), (False,True,"follow_up_available"), (False,False,"all_clear")])
def test_empty_section_labels_do_not_change_existing_care_status_precedence(client, isolated_app_database, alert, open_request, expected):
    db = isolated_app_database
    seed(db)
    if alert: db.horse_ledger_alerts.insert_one({"id":"synthetic-alert","horse_id":"Juniper","barn_id":"owner_care_read_fixture","status":"open"})
    if open_request: db.service_requests.insert_one({"id":"synthetic-request","horse_id":"Juniper","barn_id":"owner_care_read_fixture","source":"owner_care_ledger","owner_user_id":"alex","status":"new"})
    body,cards = summary(client, ACTORS[0])
    assert body["care_status"] == expected
    assert cards["equipment"]["status"] == cards["health"]["status"] == "not_recorded"
