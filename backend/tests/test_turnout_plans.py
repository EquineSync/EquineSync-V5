"""FF-18-R004 (FACILITY_FEATURES=turnout_plans), QR-094: operators, trainers
(their roster) and their designees decide turnout and living locations;
others carry out the plan by its status, kept as move history. Also FF-18-R011:
the locations capabilities name the V3.1 lifecycle boundary. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tp"
PASTURE = "/api/feature-modules/pasture-schedule"
STALLS = "/api/feature-modules/stall-map"
USERS = {"mgr_tp": "barn_manager", "trainer_tp": "trainer", "groom_tp": "groom", "groom2_tp": "groom"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Turnout Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "trainer_user_id": "trainer_tp"})
    db.horses.insert_one({"id": "h_duke", "barn_id": BARN, "name": "Duke"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")


def block(client, user, **data):
    return client.post(f"{PASTURE}/records", headers=h(user), json={"data": {"pasture": "North", "horse_names": "Comet",
                                                                             "status": "planned", **data}})


def test_without_the_switch_anyone_working_operations_plans(client, db):
    assert block(client, "groom_tp").status_code == 200


def test_only_operators_trainers_and_designees_decide_the_plan(client, db, on):
    assert block(client, "groom_tp").json()["detail"]["code"] == "plan_authority_required"
    assert block(client, "trainer_tp").status_code == 200
    assert block(client, "trainer_tp", horse_names="Duke").json()["detail"]["code"] == "plan_authority_scope"
    assert block(client, "trainer_tp", horse_names="Nobody").json()["detail"]["code"] == "plan_authority_scope"
    made = block(client, "mgr_tp", horse_names="Duke")
    assert made.status_code == 200
    moved = client.patch(f"{PASTURE}/records/{made.json()['id']}", headers=h("groom_tp"), json={"data": {"pasture": "South"}})
    assert moved.status_code == 403
    assert client.post(f"{STALLS}/records", headers=h("groom_tp"), json={"data": {"stall_id": "A1", "horse_name": "Duke"}}).status_code == 403


def test_carrying_out_the_plan_is_open_and_kept_as_history(client, db, on):
    made = block(client, "mgr_tp").json()
    out = client.patch(f"{PASTURE}/records/{made['id']}", headers=h("groom_tp"), json={"data": {"status": "active"}})
    assert out.status_code == 200, out.text
    client.patch(f"{PASTURE}/records/{made['id']}", headers=h("groom_tp"), json={"data": {"status": "complete"}})
    history = db.pasture_schedules.find_one({"id": made["id"]})["move_history"]
    assert [(m["from"], m["to"], m["by_user_id"]) for m in history] == [("planned", "active", "groom_tp"), ("active", "complete", "groom_tp")]


def test_a_trainers_designee_plans_within_that_roster(client, db, on):
    assert client.post("/api/turnout-plans/designees", headers=h("groom_tp"), json={"user_id": "groom2_tp"}).status_code == 403
    assert client.post("/api/turnout-plans/designees", headers=h("trainer_tp"), json={"user_id": "groom_tp"}).status_code == 200
    assert block(client, "groom_tp").status_code == 200
    assert block(client, "groom_tp", horse_names="Duke").status_code == 403
    client.post("/api/turnout-plans/designees", headers=h("mgr_tp"), json={"user_id": "groom2_tp"})
    assert block(client, "groom2_tp", horse_names="Duke").status_code == 200
    assert client.post("/api/turnout-plans/designees", headers=h("trainer_tp"), json={"user_id": "groom_tp", "revoke": True}).status_code == 200
    assert block(client, "groom_tp").status_code == 403


def test_the_locations_capabilities_name_the_lifecycle_boundary(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations")
    caps = client.get("/api/facility-locations/capabilities", headers=h("mgr_tp")).json()
    stages = caps["lifecycle"]["stages"]
    assert len(stages) == 7 and stages[3]["supported"] is True and stages[6]["supported"] is False
    assert caps["lifecycle"]["closure_continuity"]["supported"] is False
