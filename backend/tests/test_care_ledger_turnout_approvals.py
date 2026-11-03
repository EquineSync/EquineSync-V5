"""The Care Ledger's turnout and stall under C72 (Facilities #992/#997; FACILITY_FEATURES=turnout_plans,
trainer_authority). Lead rulings, 3 Nov 2026: the horse record is the one source of the turnout group, stall and
turnout time; the ledger shows them and writes through to the horse record, keeping no copy (an old copy shows only
where the horse record has none, and a differing one is noted until a save clears it). The ledger's paddock and slot
paddocks stay on the ledger, gated as location. Location is the barn's or a trainer's decision, never the owner's;
time is the owner's say or the barn's under standing care authority. One owner notice per save. Off, the ledger is
exactly as before. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from core import care_ledger_turnout as clt
from core.auth import create_token

BARN = "barn_clt"
ROOT = "/api/trainer-authority"
PROFILE = "/api/horse-ledger/h_ace/care-profile"
CHANGES = "/api/horse-ledger/h_ace/care-plan-changes"
USERS = {"owner_o": "horse_owner", "mgr_m": "barn_manager", "trainer_t": "trainer"}
SLOT = [{"time": "07:00", "label": "Out", "paddock": "North"}]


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
    db.horses.insert_one({"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o", "turnout_group": "mares"})
    db.horse_care_profiles.insert_one({"id": "hcp_ace", "horse_id": "h_ace", "barn_id": BARN,
                                       "turnout": {"turnout_group": "geldings", "pasture_paddock_assignment": "North",
                                                   "buddies": "Juno", "schedule": SLOT},
                                       "stall_bedding": {"stall_number": "A1", "bedding_type": "shavings"},
                                       "feeding": {"amount": "2 qt"}})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")


def ledger(db):
    return db.horse_care_profiles.find_one({"horse_id": "h_ace"}, {"_id": 0})


def horse(db):
    return db.horses.find_one({"id": "h_ace"}, {"_id": 0})


def view(client, user="mgr_m"):
    return client.get("/api/horse-ledger/h_ace", headers=h(user)).json()


def notices(db):
    return list(db.notifications.find({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"}))


def withdraw_authority(client):
    r = client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    assert r.status_code == 200, r.text


def grant_trainer(client):
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200


def ask(client, value, user="trainer_t"):
    return client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h(user),
                       json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": value})


def decide(client, req, user="mgr_m"):
    return client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=h(user),
                       json={"decision": "approve", "version": req["version"]})


def turnout(**over):
    return {"turnout": {"pasture_paddock_assignment": "North", "buddies": "Juno", "schedule": SLOT, **over}}


# --- off: exactly as before -----------------------------------------------------------

def test_off_the_ledger_keeps_and_shows_its_own_turnout_and_never_takes_a_time(client, db, monkeypatch):
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    shown = view(client)["turnout"]["structured"]
    assert shown["turnout_group"] == "geldings" and "turnout_schedule" not in shown   # the ledger's own
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_group="pairs"))
    assert r.status_code == 200, r.text
    assert ledger(db)["turnout"]["turnout_group"] == "pairs" and horse(db)["turnout_group"] == "mares"
    assert client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_schedule": "night"}}).status_code == 422
    assert "turnout_schedule" not in horse(db) and notices(db) == []


# --- on: one source, read ----------------------------------------------------------------

def test_on_the_ledger_shows_the_horse_records_values_a_fallback_and_a_differing_old_copy(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"turnout_schedule": "night"}})
    shown = view(client)
    t, s = shown["turnout"]["structured"], shown["stall_bedding"]["structured"]
    assert t["turnout_group"] == "mares" and t["ledger_had"] == {"turnout_group": "geldings"}   # conflict noted
    assert t["turnout_schedule"] == "night"
    assert s["stall_number"] == "A1" and "ledger_had" not in s   # fallback: the horse record has no stall
    owner = view(client, "owner_o")["turnout"]["structured"]
    assert owner["turnout_group"] == "mares" and "ledger_had" not in owner   # the note is the barn's


# --- on: writes go to the horse record; one notice per save ------------------------------

def test_management_sets_location_directly_the_ledger_copy_clears_and_the_owner_is_told_once(client, db, on):
    withdraw_authority(client)   # location is the barn's decision either way
    r = client.patch(PROFILE, headers=h("mgr_m"), json={**turnout(turnout_group="geldings"),
                                                        "stall_bedding": {"stall_number": "B4", "bedding_type": "shavings"}})
    assert r.status_code == 200, r.text
    assert horse(db)["turnout_group"] == "geldings" and horse(db)["stall"] == "B4"
    assert "turnout_group" not in ledger(db)["turnout"] and "stall_number" not in ledger(db)["stall_bedding"]
    assert ledger(db)["turnout"]["buddies"] == "Juno" and ledger(db)["stall_bedding"]["bedding_type"] == "shavings"
    sent = notices(db)
    assert len(sent) == 1 and "turnout group" in sent[0]["summary"] and "stall" in sent[0]["summary"]
    assert "ledger_had" not in view(client)["turnout"]["structured"]


def test_a_save_that_resends_the_horse_records_value_clears_the_old_copy_without_a_change(client, db, on):
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_group="mares"))
    assert r.status_code == 200, r.text
    assert "turnout_group" not in ledger(db)["turnout"] and notices(db) == []
    assert "ledger_had" not in view(client)["turnout"]["structured"]


def test_a_time_change_needs_standing_authority_and_a_mixed_save_tells_the_owner_once(client, db, on):
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_schedule="night", pasture_paddock_assignment="South"))
    assert r.status_code == 200, r.text   # C73: standing authority starts granted
    assert horse(db)["turnout_schedule"] == "night" and ledger(db)["turnout"]["pasture_paddock_assignment"] == "South"
    sent = notices(db)
    assert len(sent) == 1 and "turnout time" in sent[0]["summary"] and "turnout location" in sent[0]["summary"]
    withdraw_authority(client)
    refused = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_schedule="day"))
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "owner_approval_required"
    assert horse(db)["turnout_schedule"] == "night"


def test_a_slot_paddock_is_gated_as_location_and_a_slot_time_is_not(client, db, on):
    moved = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(schedule=[{**SLOT[0], "paddock": "South"}]))
    assert moved.status_code == 200, moved.text
    assert len(notices(db)) == 1 and "turnout paddock" in notices(db)[0]["summary"]
    timed = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(schedule=[{**SLOT[0], "paddock": "South", "time": "08:30"}]))
    assert timed.status_code == 200 and len(notices(db)) == 1


def test_a_care_plan_change_to_the_horse_records_fields_is_kept_in_its_history(client, db, on):
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Summer nights", "sections": {"turnout": {"turnout_schedule": "night"}}})
    assert r.status_code == 200, r.text
    row = db.care_plan_changes.find_one({"id": r.json()["id"]})
    assert row["sections"]["turnout"]["turnout_schedule"] == "night" and row["previous"]["turnout"]["turnout_schedule"] is None
    assert "turnout.turnout_schedule" in row["changed_paths"] and horse(db)["turnout_schedule"] == "night"
    assert "turnout_schedule" not in ledger(db)["turnout"]


# --- on: requests ------------------------------------------------------------------------

def test_a_trainers_paddock_request_is_decided_by_the_barn_never_the_owner(client, db, on):
    grant_trainer(client)
    assert client.patch(PROFILE, headers=h("trainer_t"), json=turnout(pasture_paddock_assignment="South")).status_code == 403
    req = ask(client, "South")
    assert req.status_code == 200, req.text
    req = req.json()
    assert decide(client, req, "owner_o").status_code == 403
    ok = decide(client, req)
    assert ok.status_code == 200, ok.text
    assert ledger(db)["turnout"]["pasture_paddock_assignment"] == "South" and ledger(db)["turnout"]["buddies"] == "Juno"
    assert db.horse_ledger_audit.find_one({"action": "turnout_request_applied"})["field_paths"] == ["turnout.pasture_paddock_assignment"]


def test_an_owner_never_asks_for_the_ledgers_location(client, db, on):
    r = ask(client, "South", user="owner_o")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "turnout_location_is_the_barns"


def test_an_approved_paddock_request_never_overwrites_a_change_made_since_and_handles_odd_ledgers(client, db, on):
    grant_trainer(client)
    req = ask(client, "East").json()
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"turnout.pasture_paddock_assignment": "West"}})
    stale = decide(client, req)
    assert stale.status_code == 409 and ledger(db)["turnout"]["pasture_paddock_assignment"] == "West"
    db.horse_care_profiles.delete_many({"horse_id": "h_ace"})
    assert decide(client, ask(client, "South").json()).status_code == 200
    assert ledger(db)["turnout"] == {"pasture_paddock_assignment": "South"}
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"turnout": None}})
    assert decide(client, ask(client, "North").json()).status_code == 200
    assert ledger(db)["turnout"] == {"pasture_paddock_assignment": "North"}


def test_an_approved_request_asks_the_horses_workers_to_review_where_reviews_are_on(client, db, on, monkeypatch):
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "1")
    from core import care_instruction_reviews as cir
    monkeypatch.setattr(cir, "_indexed", set())
    db.users.insert_one({"id": "groom_g", "email": "g@example.test", "full_name": "Groom", "role": "groom", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Turn out",
                         "linked_horse_ids": ["h_ace"], "assignee_user_id": "groom_g", "status": "scheduled",
                         "scheduled_at": datetime.now(timezone.utc).isoformat()})
    grant_trainer(client)
    assert decide(client, ask(client, "South").json()).status_code == 200
    change = db.care_instruction_changes.find_one({"horse_id": "h_ace"})
    assert change["source"] == "turnout_request" and change["paths"] == ["turnout.pasture_paddock_assignment"]
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_g"})["status"] == "open"


# --- units ---------------------------------------------------------------------------------

def test_a_plan_only_writer_never_changes_the_horse_records_turnout_through_the_ledger():
    with pytest.raises(HTTPException) as refused:
        clt.horse_changes({"turnout_group": "mares"}, {"turnout_group": "geldings"}, plan_only=True)
    assert refused.value.status_code == 403 and refused.value.detail["code"] == "plan_fields_only"
    assert clt.horse_changes({"turnout_group": "mares"}, {"turnout_group": "mares"}, plan_only=True) == {}


# --- delta review, 3 Nov: the old copy moves silently; the note never leaves barn management --------------

def test_the_first_save_after_switch_on_moves_the_shown_old_copy_without_a_change(client, db, on):
    # The horse record has no stall; the ledger showed its own "A1". Saving the drawer as shown moves it.
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"stall_number": "A1", "bedding_type": "straw"}})
    assert r.status_code == 200, r.text
    assert horse(db)["stall"] == "A1" and "stall_number" not in ledger(db)["stall_bedding"]
    assert notices(db) == []
    assert not db.horse_ledger_audit.find_one({"field_paths": "stall_bedding.stall_number"})
    # A real change after that is a change.
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"stall_number": "B2", "bedding_type": "straw"}})
    assert r.status_code == 200, r.text
    assert horse(db)["stall"] == "B2" and len(notices(db)) == 1
    assert db.horse_ledger_audit.find_one({"field_paths": "stall_bedding.stall_number"})


def test_a_plan_change_resending_the_old_copy_keeps_no_history_of_it(client, db, on):
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Bedding", "sections": {
        "stall_bedding": {"stall_number": "A1", "bedding_type": "straw"}}})
    assert r.status_code == 200, r.text
    change = db.care_plan_changes.find_one({"horse_id": "h_ace"})
    assert "stall_bedding.stall_number" not in change["changed_paths"] and horse(db)["stall"] == "A1"
    assert notices(db) == []


def test_the_ledger_had_note_reaches_no_reader_but_barn_management(client, db, on):
    db.users.insert_one({"id": "groom_n", "email": "n@example.test", "full_name": "Groom N", "role": "groom",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    USERS["groom_n"] = "groom"
    try:
        assert view(client)["turnout"]["structured"]["ledger_had"] == {"turnout_group": "geldings"}
        groom = client.get("/api/horse-ledger/h_ace", headers=h("groom_n"))
        assert groom.status_code == 200, groom.text
        assert "ledger_had" not in (groom.json()["turnout"] or {}).get("structured", {})
        summary = client.get("/api/horse-ledger/h_ace/owner-summary", headers=h("owner_o"))
        assert summary.status_code == 200, summary.text
        assert "ledger_had" not in summary.text and "geldings" not in summary.text
    finally:
        USERS.pop("groom_n")


def test_the_granted_view_and_the_ai_handoff_read_the_horse_records_turnout(client, db, on):
    from core import ai_care_handoffs, leasee_grants
    db[leasee_grants.COLLECTION].insert_one({"id": "lg_clt", "horse_id": "h_ace", "grant_type": "ledger_view",
                                             "category": "provider", "redactions": [], "status": "active"})
    r = client.get("/api/horses/h_ace/ledger-view", params={"grant_id": "lg_clt"}, headers=h("owner_o"))
    assert r.status_code == 200, r.text
    care = r.json()["care_profile"]
    assert care["turnout"]["turnout_group"] == "mares" and "ledger_had" not in care["turnout"]
    assert care["stall_bedding"]["stall_number"] == "A1"   # the fallback, the horse record having none
    plan = ai_care_handoffs.planned_snapshot(horse(db), ledger(db))
    assert plan["turnout"]["turnout_group"] == "mares"


def test_a_ledger_written_at_another_barn_gives_no_fallback_and_its_copy_never_moves(client, db, on):
    # The horse arrived from another barn (the move cleared its stall); the ledger still holds that barn's "A1".
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"barn_id": "barn_before"}})
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": None}})
    assert "stall_number" not in (view(client)["stall_bedding"] or {}).get("structured", {})
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"stall_number": "A1", "bedding_type": "straw"}})
    assert r.status_code == 200, r.text
    assert horse(db)["stall"] == "A1" and len(notices(db)) == 1   # a change at this barn, told to the owner
    assert db.horse_ledger_audit.find_one({"field_paths": "stall_bedding.stall_number"})
