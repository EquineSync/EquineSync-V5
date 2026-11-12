"""FF-06-R005 for the care writers #1400 did not reach (the lead, 12 Nov 2026): a profile merged into another takes no
new instruction fact, only an ending. Each writer, classified:

- Starting stall rest (route and the care editor's stall_start): new, refused.
- Ending stall rest (route and stall_end): an ending, let through, with either outcome; on a merged profile
  to_rehab keeps its true outcome but does not set the profile's status to rehab (a new phase; staff start it
  on the kept horse).
- Revising stall-rest restrictions (CARE_REHAB_LIMITS_ENABLED): a new version, refused.
- A turnout request (C72): asking is new, refused; approving writes the ledger's paddock or the horse's turnout
  fields, so it is new and refused before the request is claimed; declining is an ending, let through.

A refusal is 409 horse_merged naming the kept horse (only where the person can read it), comes after every permission
check, and writes nothing. Real application, normal JWT, test DB; the merged state is set as #1400's tests set it."""
from __future__ import annotations

import pytest

from core.auth import create_token
from test_merged_profile_refuses_ledger_writes import KEPT, MERGED, _validate
from test_provider_visits_screen_contract import BARN, MANAGER, OWNER, h, seed

TO_KEPT = "This profile was merged into Bella; make the change there."
START_THERE = "This profile was merged into Bella; start stall rest there."
REST = {"reason": "Tendon strain", "turnout": "hand_walk", "hand_walk_minutes": 10}


def merge(db):
    db.horses.update_one({"id": MERGED}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": KEPT}})


def start(client, horse=MERGED, uid=MANAGER):
    return client.post(f"/api/horses/{horse}/stall-rest", headers=h(uid), json=REST)


# ---------------- stall rest ----------------

def test_starting_stall_rest_on_a_merged_profile_is_refused_and_writes_nothing(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    merge(db)
    before = db.horses.find_one({"id": MERGED}, {"_id": 0})
    got = start(client)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": START_THERE}
    assert db.stall_rest_orders.count_documents({}) == 0
    assert db.horses.find_one({"id": MERGED}, {"_id": 0}) == before
    assert start(client, horse=KEPT).status_code == 200   # the kept horse still takes it


def test_a_permission_refusal_still_comes_first(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    merge(db)
    got = start(client, uid=OWNER)   # stall_rest:manage is the barn's
    assert got.status_code == 403 and "merged" not in got.text, got.text


@pytest.mark.parametrize("outcome", ["returned_to_work", "to_rehab"])
def test_ending_stall_rest_on_a_merged_profile_is_an_ending_and_goes_through(client, isolated_app_database, outcome):
    db = isolated_app_database
    seed(db)
    assert start(client).status_code == 200   # started before the merge
    merge(db)
    ended = client.post(f"/api/horses/{MERGED}/stall-rest/end", headers=h(MANAGER),
                        json={"reason": "Vet cleared", "outcome": outcome})
    assert ended.status_code == 200, ended.text
    order = db.stall_rest_orders.find_one({"horse_id": MERGED})
    assert order["ended_at"] and order["outcome"] == outcome   # the true outcome is kept
    horse = db.horses.find_one({"id": MERGED})
    assert horse["status"] != "rehab" and "stall_rest" not in horse   # rehab is a new phase, left to staff on the kept horse


def test_ending_to_rehab_on_a_horse_that_is_not_merged_still_starts_rehab(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    assert start(client, horse=KEPT).status_code == 200
    ended = client.post(f"/api/horses/{KEPT}/stall-rest/end", headers=h(MANAGER),
                        json={"reason": "Vet cleared", "outcome": "to_rehab"})
    assert ended.status_code == 200, ended.text
    assert db.horses.find_one({"id": KEPT})["status"] == "rehab"


def test_the_editor_refuses_starting_and_lets_ending_through_before_either_is_claimed(isolated_app_database):
    db = isolated_app_database
    seed(db)
    merge(db)
    assert _validate(db, "stall_start", "start", dict(REST), MERGED) == (409, {"code": "horse_merged", "message": START_THERE})
    assert _validate(db, "stall_start", "start", dict(REST), KEPT) is None
    assert _validate(db, "stall_end", "end", {"reason": "Vet cleared", "outcome": "returned_to_work"}, MERGED) is None


# ---------------- revised restrictions ----------------

def test_revising_restrictions_on_a_merged_profile_is_refused_and_writes_nothing(client, isolated_app_database, monkeypatch):
    from fastapi import HTTPException
    from core import care_rehab_limits as limits
    from test_provider_recommendations_orders import _core
    monkeypatch.setenv(limits.ENV, "1")
    db = isolated_app_database
    seed(db)
    assert start(client).status_code == 200
    merge(db)
    before = db.stall_rest_orders.find_one({"horse_id": MERGED}, {"_id": 0})
    horse = db.horses.find_one({"id": MERGED}, {"_id": 0})
    body = {"turnout": "hand_walk", "hand_walk_minutes": 15, "notes": "", "reason": "Vet recheck",
            "version": before.get("restrictions_version", 1)}

    async def call(mdb):
        try:
            await limits.revise_restrictions(mdb, horse, {"id": MANAGER, "role": "barn_manager", "barn_id": BARN}, body)
        except HTTPException as error:
            return error.status_code, error.detail
        return None
    assert _core(db, call) == (409, {"code": "horse_merged", "message": TO_KEPT})
    assert db.stall_rest_orders.find_one({"horse_id": MERGED}, {"_id": 0}) == before


# ---------------- turnout requests (C72) ----------------

T_BARN = "barn_mtr"
T_USERS = {"owner_o": "horse_owner", "mgr_m": "barn_manager", "trainer_t": "trainer"}
ROOT = "/api/trainer-authority"
TO_KEPT_ASK = "This profile was merged into Bolt; ask for the change there."
TO_KEPT_DECIDE = "This profile was merged into Bolt; decline this request and ask again there."


def th(user):
    return {"Authorization": f"Bearer {create_token(user, T_USERS[user], T_BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def turnout(isolated_app_database, monkeypatch, client):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    db = isolated_app_database
    db.barns.insert_one({"id": T_BARN, "name": "Merged Turnout Barn", "status": "active"})
    for uid, role in T_USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": T_BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_many([{"id": "h_ace", "barn_id": T_BARN, "name": "Ace", "owner_id": "owner_o"},
                           {"id": "h_bolt", "barn_id": T_BARN, "name": "Bolt", "owner_id": "owner_o"}])
    db.horse_care_profiles.insert_one({"id": "hcp_ace", "horse_id": "h_ace", "barn_id": T_BARN,
                                       "turnout": {"pasture_paddock_assignment": "North"}})
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=th("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200
    return db


def ask(client, horse="h_ace"):
    return client.post(f"{ROOT}/horses/{horse}/turnout-requests", headers=th("trainer_t"),
                       json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": "East"})


def merge_ace(db):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "h_bolt"}})


def test_a_new_turnout_request_on_a_merged_profile_is_refused(client, turnout):
    merge_ace(turnout)
    got = ask(client)
    assert got.status_code == 409, got.text
    assert got.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_ASK}
    assert turnout.turnout_change_requests.count_documents({}) == 0


def test_a_request_left_on_a_merged_profile_is_declined_not_approved(client, turnout):
    asked = ask(client)
    assert asked.status_code == 200, asked.text
    req = asked.json()
    merge_ace(turnout)
    approve = client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=th("mgr_m"),
                          json={"decision": "approve", "version": req["version"]})
    assert approve.status_code == 409, approve.text
    assert approve.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_DECIDE}
    row = turnout.turnout_change_requests.find_one({"id": req["id"]})
    assert row["state"] == "pending" and row["version"] == req["version"]   # never claimed
    profile = turnout.horse_care_profiles.find_one({"horse_id": "h_ace"})
    assert profile["turnout"]["pasture_paddock_assignment"] == "North"
    decline = client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=th("mgr_m"),
                          json={"decision": "decline", "reason": "Merged: ask on Bolt", "version": req["version"]})
    assert decline.status_code == 200, decline.text
    assert turnout.turnout_change_requests.find_one({"id": req["id"]})["state"] == "declined"


def test_a_turnout_permission_refusal_still_comes_first_on_a_merged_profile(client, turnout):
    asked = ask(client)
    assert asked.status_code == 200, asked.text
    req = asked.json()
    merge_ace(turnout)
    # An owner asking for a location change: the barn's to set, refused before the merge is mentioned.
    own = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=th("owner_o"),
                      json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": "West"})
    assert own.status_code == 403 and "merged" not in own.text, own.text
    # The trainer who asked can't decide their own request.
    self_decide = client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=th("trainer_t"),
                              json={"decision": "approve", "version": req["version"]})
    assert self_decide.status_code == 403 and "merged" not in self_decide.text, self_decide.text


def test_a_retry_after_the_merge_replays_the_stored_answer_and_never_acts_again(client, turnout):
    """A request made before the merge, retried with its request_id after it: the stored request comes back as it
    was; nothing new is asked, the stored row is not touched, and the paddock is unchanged."""
    first = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=th("trainer_t"),
                        json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": "East",
                              "request_id": "retry-before-merge"})
    assert first.status_code == 200, first.text
    merge_ace(turnout)
    again = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=th("trainer_t"),
                        json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": "East",
                              "request_id": "retry-before-merge"})
    assert again.status_code == 200, again.text
    assert again.json()["id"] == first.json()["id"] and again.json()["replayed"] is True
    assert again.json()["state"] == "pending" and again.json()["version"] == first.json()["version"]
    assert turnout.turnout_change_requests.count_documents({}) == 1
    stored = turnout.turnout_change_requests.find_one({"id": first.json()["id"]}, {"_id": 0})
    assert stored["state"] == "pending" and stored["version"] == first.json()["version"]
    assert turnout.horse_care_profiles.find_one({"horse_id": "h_ace"})["turnout"]["pasture_paddock_assignment"] == "North"


def test_a_merge_between_the_check_and_the_horse_write_leaves_the_horse_unchanged(client, turnout, monkeypatch):
    """The horse's own turnout fields: the merge condition is in the write, so a merge committing after decide()'s
    check still writes nothing; the request is reopened and the answer names the merge."""
    from core import horse_scope
    asked = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=th("trainer_t"),
                        json={"field": "turnout_schedule", "value": "night"})   # the owner decides a time change
    assert asked.status_code == 200, asked.text
    req = asked.json()
    real = horse_scope.refuse_merged
    calls = []

    async def merge_after_the_check(db, user, horse, then):
        calls.append(horse["id"])
        if len(calls) == 1:                 # the check passes on the snapshot, then the merge commits
            await real(db, user, horse, then=then)
            merge_ace(turnout)
            return
        await real(db, user, horse, then=then)
    monkeypatch.setattr(horse_scope, "refuse_merged", merge_after_the_check)
    approve = client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=th("owner_o"),
                          json={"decision": "approve", "version": req["version"]})
    assert approve.status_code == 409, approve.text
    assert approve.json()["detail"] == {"code": "horse_merged", "message": TO_KEPT_DECIDE}
    assert len(calls) == 2
    assert "turnout_schedule" not in turnout.horses.find_one({"id": "h_ace"})
    row = turnout.turnout_change_requests.find_one({"id": req["id"]})
    assert row["state"] == "pending" and row["version"] == req["version"] + 2   # claimed, then reopened
    assert turnout.notifications.count_documents({"event_type": {"$in": [
        "turnout.request_approved", "turnout.changed_by_facility"]}}) == 0   # nobody is told it was approved
