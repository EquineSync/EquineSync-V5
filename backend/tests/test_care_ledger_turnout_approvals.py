"""The Care Ledger's turnout and stall fields under C72 (Facilities #992; FACILITY_FEATURES=turnout_plans,
trainer_authority). Barn management changes them directly only under the owner's standing care authority, and the
owner is told; otherwise, and for anyone else, the change is a turnout request on the "care_ledger" target, applied
when approved. Off, the ledger behaves as before. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_clt"
ROOT = "/api/trainer-authority"
PROFILE = "/api/horse-ledger/h_ace/care-profile"
CHANGES = "/api/horse-ledger/h_ace/care-plan-changes"
USERS = {"owner_o": "horse_owner", "mgr_m": "barn_manager", "trainer_t": "trainer"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Ledger Turnout Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o"})
    db.horse_care_profiles.insert_one({"id": "hcp_ace", "horse_id": "h_ace", "barn_id": BARN,
                                       "turnout": {"turnout_group": "geldings", "pasture_paddock_assignment": "North",
                                                   "buddies": "Juno",
                                                   "schedule": [{"time": "07:00", "label": "Out", "paddock": "North"}]},
                                       "stall_bedding": {"stall_number": "A1", "bedding_type": "shavings"},
                                       "feeding": {"amount": "2 qt"}})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")


def ledger(db):
    return db.horse_care_profiles.find_one({"horse_id": "h_ace"}, {"_id": 0})


def owner_told(db):
    return db.notifications.count_documents({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"})


def withdraw_authority(client):
    r = client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    assert r.status_code == 200, r.text


def test_off_management_edits_the_ledger_turnout_as_before(client, db, monkeypatch):
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_group": "mares", "pasture_paddock_assignment": "South"}})
    assert r.status_code == 200, r.text
    assert ledger(db)["turnout"]["turnout_group"] == "mares"
    assert owner_told(db) == 0


def test_under_standing_authority_management_changes_directly_and_the_owner_is_told(client, db, on):
    # C73's default: a horse with no record of the owner's choice starts with the barn holding authority.
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_group": "mares", "pasture_paddock_assignment": "North",
                                                                    "buddies": "Juno",
                                                                    "schedule": [{"time": "07:00", "label": "Out", "paddock": "North"}]}})
    assert r.status_code == 200, r.text
    assert ledger(db)["turnout"]["turnout_group"] == "mares"
    assert owner_told(db) == 1
    note = db.notifications.find_one({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"})
    assert "turnout group" in note["summary"]
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Moved to the barn", "sections": {"stall_bedding": {"stall_number": "B4"}}})
    assert r.status_code == 200, r.text
    assert ledger(db)["stall_bedding"]["stall_number"] == "B4" and owner_told(db) == 2


def test_without_standing_authority_the_turnout_write_is_refused_and_other_fields_still_change(client, db, on):
    withdraw_authority(client)
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"stall_number": "C9", "bedding_type": "shavings"}})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "owner_approval_required"
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "x", "sections": {"turnout": {"pasture_paddock_assignment": "South"}}})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "owner_approval_required"
    assert ledger(db)["stall_bedding"]["stall_number"] == "A1" and ledger(db)["turnout"]["pasture_paddock_assignment"] == "North"
    # A write that leaves the governed fields as they are is not a turnout change.
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_group": "geldings", "pasture_paddock_assignment": "North",
                                                                    "buddies": "Max",
                                                                    "schedule": [{"time": "07:00", "label": "Out", "paddock": "North"}]}})
    assert r.status_code == 200, r.text
    assert client.post(CHANGES, headers=h("mgr_m"), json={"reason": "less grain", "sections": {"feeding": {"amount": "1 qt"}}}).status_code == 200
    assert owner_told(db) == 0


def test_a_trainer_asks_with_a_ledger_turnout_request_and_the_owner_approves(client, db, on):
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200
    # The trainer edits nothing directly.
    assert client.patch(PROFILE, headers=h("trainer_t"), json={"turnout": {"turnout_group": "mares"}}).status_code == 403
    r = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_t"),
                    json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": "South"})
    assert r.status_code == 200, r.text
    req = r.json()
    assert req["target"] == "care_ledger" and req["base"] == "North" and req["state"] == "pending"
    ok = client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=h("owner_o"),
                     json={"decision": "approve", "version": req["version"]})
    assert ok.status_code == 200, ok.text
    assert ledger(db)["turnout"]["pasture_paddock_assignment"] == "South"
    assert ledger(db)["turnout"]["buddies"] == "Juno"   # the rest of the section stays


def test_an_approved_ledger_request_does_not_overwrite_a_change_made_since(client, db, on):
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200
    req = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_t"),
                      json={"target": "care_ledger", "field": "stall_number", "value": "D2"}).json()
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding.stall_number": "E7"}})
    r = client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=h("owner_o"),
                    json={"decision": "approve", "version": req["version"]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "turnout_changed"
    assert ledger(db)["stall_bedding"]["stall_number"] == "E7"


def test_an_approved_ledger_request_asks_the_horses_workers_to_review_where_reviews_are_on(client, db, on, monkeypatch):
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "1")
    from core import care_instruction_reviews as cir
    monkeypatch.setattr(cir, "_indexed", set())
    db.users.insert_one({"id": "groom_g", "email": "g@example.test", "full_name": "Groom", "role": "groom", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Turn out",
                         "linked_horse_ids": ["h_ace"], "assignee_user_id": "groom_g", "status": "scheduled",
                         "scheduled_at": datetime.now(timezone.utc).isoformat()})
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200
    req = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_t"),
                      json={"target": "care_ledger", "field": "turnout_group", "value": "mares"}).json()
    assert client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=h("owner_o"),
                       json={"decision": "approve", "version": req["version"]}).status_code == 200
    change = db.care_instruction_changes.find_one({"horse_id": "h_ace"})
    assert change["source"] == "turnout_request" and change["paths"] == ["turnout.turnout_group"]
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_g"})["status"] == "open"


# --- the turnout schedule: one source of truth, the horse record's ----------------------

def test_the_ledger_shows_and_writes_the_horse_records_schedule_and_never_stores_its_own(client, db, monkeypatch):
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"turnout_schedule": "day"}})
    view = client.get("/api/horse-ledger/h_ace", headers=h("mgr_m")).json()
    assert view["turnout"]["structured"]["turnout_schedule"] == "day"
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_schedule": "night"}})
    assert r.status_code == 200, r.text
    assert db.horses.find_one({"id": "h_ace"})["turnout_schedule"] == "night"
    stored = ledger(db)["turnout"]
    assert "turnout_schedule" not in stored                       # never on the ledger
    assert stored["turnout_group"] == "geldings" and stored["buddies"] == "Juno"   # the section was not cleared
    assert client.get("/api/horse-ledger/h_ace", headers=h("owner_o")).json()["turnout"]["structured"]["turnout_schedule"] == "night"
    # The horse page writes the same value the ledger shows.
    assert client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_schedule": "day"}).status_code == 200
    assert client.get("/api/horse-ledger/h_ace", headers=h("mgr_m")).json()["turnout"]["structured"]["turnout_schedule"] == "day"
    bad = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_schedule": "evening"}})
    assert bad.status_code == 422


def test_a_care_plan_change_to_the_schedule_is_kept_in_its_history(client, db, monkeypatch):
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Summer nights out", "sections": {"turnout": {"turnout_schedule": "night"}}})
    assert r.status_code == 200, r.text
    assert db.horses.find_one({"id": "h_ace"})["turnout_schedule"] == "night"
    row = db.care_plan_changes.find_one({"id": r.json()["id"]})
    assert row["sections"]["turnout"]["turnout_schedule"] == "night" and row["previous"]["turnout"]["turnout_schedule"] is None
    assert "turnout.turnout_schedule" in row["changed_paths"]
    assert "turnout_schedule" not in (ledger(db).get("turnout") or {})


def test_with_c72_on_the_ledger_schedule_follows_the_horse_pages_rule(client, db, on):
    withdraw_authority(client)
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_schedule": "night"}})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "owner_approval_required"
    assert db.horses.find_one({"id": "h_ace"}).get("turnout_schedule") is None
    assert client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_schedule": "night"}).status_code == 403   # same rule


# --- the schedule slots: times are the barn's detail, a slot's paddock is a location (lead, 3 Nov) ----------

SLOTS = lambda **slot: {"turnout": {"turnout_group": "geldings", "pasture_paddock_assignment": "North", "buddies": "Juno",
                                    "schedule": [{"time": "07:00", "label": "Out", "paddock": "North", **slot}]}}


def test_a_slot_paddock_change_is_gated_like_the_turnout_location_and_a_time_change_is_not(client, db, on):
    withdraw_authority(client)
    paddock = client.patch(PROFILE, headers=h("mgr_m"), json=SLOTS(paddock="South"))
    location = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {**SLOTS()["turnout"], "pasture_paddock_assignment": "South"}})
    assert paddock.status_code == location.status_code == 403
    assert paddock.json()["detail"]["code"] == location.json()["detail"]["code"] == "owner_approval_required"
    added = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "x", "sections": {"turnout": {"schedule": [
        {"time": "07:00", "label": "Out", "paddock": "North"}, {"time": "16:00", "label": "Second", "paddock": "East"}]}}})
    assert added.status_code == 403 and added.json()["detail"]["code"] == "owner_approval_required"
    # Times, labels and durations, and reordering the same paddocks, are the barn's operational detail.
    timed = client.patch(PROFILE, headers=h("mgr_m"), json=SLOTS(time="08:30", label="Later out", duration="4h"))
    assert timed.status_code == 200, timed.text
    assert ledger(db)["turnout"]["schedule"][0]["time"] == "08:30" and owner_told(db) == 0


def test_a_trainer_changing_a_slot_paddock_is_refused_exactly_like_changing_the_turnout_location(client, db, on):
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200
    paddock = client.patch(PROFILE, headers=h("trainer_t"), json=SLOTS(paddock="South"))
    location = client.patch(PROFILE, headers=h("trainer_t"), json={"turnout": {**SLOTS()["turnout"], "pasture_paddock_assignment": "South"}})
    assert paddock.status_code == location.status_code == 403
    assert ledger(db)["turnout"]["schedule"][0]["paddock"] == "North"
    # The trainer's way to move the horse is a turnout request, which the owner approves.
    req = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_t"),
                      json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": "South"})
    assert req.status_code == 200 and req.json()["state"] == "pending"


def test_under_standing_authority_a_slot_paddock_change_is_made_and_the_owner_is_told(client, db, on):
    r = client.patch(PROFILE, headers=h("mgr_m"), json=SLOTS(paddock="South"))
    assert r.status_code == 200, r.text
    assert owner_told(db) == 1
    assert "turnout paddock" in db.notifications.find_one({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"})["summary"]


def _approve_trainer_request(client, field, value):
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200
    req = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_t"),
                      json={"target": "care_ledger", "field": field, "value": value})
    assert req.status_code == 200, req.text
    req = req.json()
    return client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=h("mgr_m"),
                       json={"decision": "approve", "version": req["version"]})


def test_an_approved_ledger_request_makes_a_ledger_when_the_horse_has_none_and_is_audited(client, db, on):
    db.horse_care_profiles.delete_many({"horse_id": "h_ace"})
    r = _approve_trainer_request(client, "stall_number", "F3")
    assert r.status_code == 200, r.text
    assert ledger(db)["stall_bedding"] == {"stall_number": "F3"}
    row = db.horse_ledger_audit.find_one({"horse_id": "h_ace", "action": "turnout_request_applied"})
    assert row["field_paths"] == ["stall_bedding.stall_number"] and row["actor_role"] == "turnout_request"


def test_an_approved_ledger_request_replaces_a_section_stored_as_something_else(client, db, on):
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding": None}})
    r = _approve_trainer_request(client, "stall_number", "G1")
    assert r.status_code == 200, r.text
    assert ledger(db)["stall_bedding"] == {"stall_number": "G1"}


def test_a_plan_only_writer_never_changes_the_schedule_through_the_ledger():
    import asyncio
    from fastapi import HTTPException
    from core import care_ledger_turnout as clt
    with pytest.raises(HTTPException) as refused:
        asyncio.run(clt.check_schedule(None, {"id": "x"}, {"id": "h", "barn_id": "b", "turnout_schedule": "day"}, "night", True))
    assert refused.value.status_code == 403 and refused.value.detail["code"] == "plan_fields_only"
    # No change, nothing to refuse.
    assert asyncio.run(clt.check_schedule(None, {"id": "x"}, {"id": "h", "barn_id": "b", "turnout_schedule": "day"}, "day", True)) is False
