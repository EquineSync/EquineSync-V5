"""FF-06-R010: a horse-detail edit never overwrites what someone else changed, and lands once.

PATCH /horses/{id} with ``request_id`` and ``base`` (the value of each changed field as the editor read it).
Against the real application and a real Mongo, because the guard is a Mongo query: edits to different fields
both land; an edit to a field someone else changed is refused, naming it; a retry lands once, including after
an interrupted attempt, after the value went A->B->A, and when the same request arrives four times at once;
``base`` carries no query operator and compares exactly. Without request_id the earlier behaviour holds.
"""
from __future__ import annotations

import asyncio
import os

from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_profile_writes as hpw
from core.auth import create_token

BARN = "barn_r010"
URL = "/api/horses/h_r010"


def _headers(uid, role):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}", "X-Active-Barn": BARN}


OWNER = ("r010_owner", "horse_owner")
MANAGER = ("r010_mgr", "barn_manager")


def _seed(db, **horse):
    db.barns.insert_one({"id": BARN, "name": "R010 Barn", "status": "active"})
    for uid, role in (OWNER, MANAGER):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.invalid", "full_name": uid, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h_r010", "barn_id": BARN, "name": "Rio", "status": "active", "owner_id": OWNER[0],
                          "color": "brown", "stall": "A-1", **horse})


def _horse(db):
    return db.horses.find_one({"id": "h_r010"}, {"_id": 0})


def _edit(client, who, request_id, base, **fields):
    return client.patch(URL, headers=_headers(*who), json={**fields, "request_id": request_id, "base": base})


def test_edits_to_different_fields_both_land(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, OWNER, "req-color-0001", {"color": "brown"}, color="bay").status_code == 200
    assert _edit(client, MANAGER, "req-stall-0001", {"stall": "A-1"}, stall="B-2").status_code == 200
    horse = _horse(db)
    assert (horse["color"], horse["stall"], horse[hpw.VERSION_FIELD]) == ("bay", "B-2", 2)


def test_an_edit_to_a_field_someone_else_changed_is_refused_and_names_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, OWNER, "req-color-0001", {"color": "brown"}, color="bay").status_code == 200
    late = _edit(client, MANAGER, "req-color-0002", {"color": "brown", "stall": "A-1"}, color="black", stall="C-3")
    assert late.status_code == 409, late.text
    assert late.json()["detail"]["changed_fields"] == ["color"] and late.json()["detail"]["current"] == {"color": "bay"}
    assert (_horse(db)["color"], _horse(db)["stall"]) == ("bay", "A-1")   # nothing of the late edit landed
    again = _edit(client, MANAGER, "req-color-0002", {"color": "brown", "stall": "A-1"}, color="black", stall="C-3")
    assert again.status_code == 409 and again.json()["detail"]["changed_fields"] == ["color"]


def test_a_retry_lands_once_and_a_reused_id_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, OWNER, "req-goal-00001", {"training_goals": None}, training_goals="flat").status_code == 200
    assert _edit(client, OWNER, "req-goal-00001", {"training_goals": None}, training_goals="flat").status_code == 200
    assert _horse(db)[hpw.VERSION_FIELD] == 1
    reused = _edit(client, OWNER, "req-goal-00001", {"training_goals": None}, training_goals="jumping")
    assert reused.status_code == 409 and _horse(db)["training_goals"] == "flat"


def test_after_a_to_b_to_a_a_retried_edit_is_not_applied_again(client, isolated_app_database):
    # The receipt is settled in the same commit as the edit, so a retry after a lost response answers from it,
    # whatever happened to the horse meanwhile.
    db = isolated_app_database
    _seed(db)
    assert _edit(client, OWNER, "req-r1-000001", {"color": "brown"}, color="bay").status_code == 200
    assert _edit(client, MANAGER, "req-u2-000001", {"color": "bay"}, color="brown").status_code == 200  # back to A
    retry = _edit(client, OWNER, "req-r1-000001", {"color": "brown"}, color="bay")
    assert retry.status_code == 200, retry.text
    horse = _horse(db)
    assert horse["color"] == "brown" and horse[hpw.VERSION_FIELD] == 2   # the revert stands; R1 landed once
    assert db[hpw.RECEIPTS].find_one({"_id": "req-r1-000001"})["status"] == hpw.APPLIED


def test_an_interrupted_edit_that_never_landed_is_applied_on_retry(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    base = {"stall": "A-1"}
    db[hpw.RECEIPTS].insert_one({"_id": "req-int-00002", "horse_id": "h_r010", "user_id": OWNER[0],
                                 "fingerprint": hpw._fingerprint("h_r010", OWNER[0], {"stall": "D-4"}, base),
                                 "status": hpw.PENDING})
    assert _edit(client, OWNER, "req-int-00002", base, stall="D-4").status_code == 200
    assert (_horse(db)["stall"], _horse(db)[hpw.VERSION_FIELD]) == ("D-4", 1)


def test_the_same_request_four_times_at_once_lands_once(isolated_app_database):
    db_name = isolated_app_database.name
    _seed(isolated_app_database)

    async def run():
        mdb = AsyncIOMotorClient(os.environ["MONGO_URL"])[db_name]
        user = {"id": OWNER[0], "role": OWNER[1], "barn_id": BARN}
        call = lambda: hpw.guarded_write(mdb, scope={"id": "h_r010", "barn_id": BARN}, horse_id="h_r010",  # noqa: E731
                                         user=user, updates={"color": "grey"}, request_id="req-burst-0001",
                                         base={"color": "brown"})
        return await asyncio.gather(*(call() for _ in range(4)), return_exceptions=True)
    for outcome in asyncio.run(run()):
        assert outcome is None, outcome                                   # every caller is told it landed
    horse = _horse(isolated_app_database)
    assert horse["color"] == "grey" and horse[hpw.VERSION_FIELD] == 1
    assert isolated_app_database[hpw.RECEIPTS].find_one({"_id": "req-burst-0001"})["status"] == hpw.APPLIED


def test_base_carries_no_operator_and_compares_exactly(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, behavior_flags=["kicks", "bites"], insurance={"carrier": "Acme", "policy": "P1"})
    assert _edit(client, OWNER, "req-op-000001", {"color": {"$ne": None}}, color="bay").status_code == 422
    # A plain value is not "an array containing it".
    flags = _edit(client, OWNER, "req-flags-0001", {"behavior_flags": "kicks"}, behavior_flags=["calm"])
    assert flags.status_code == 409 and _horse(db)["behavior_flags"] == ["kicks", "bites"]
    # An embedded document read with its keys in another order is the same value: the edit lands.
    ins = _edit(client, OWNER, "req-ins-00001", {"insurance": {"policy": "P1", "carrier": "Acme"}},
                insurance={"carrier": "Acme", "policy": "P2"})
    assert ins.status_code == 200, ins.text
    assert _horse(db)["insurance"]["policy"] == "P2"


def test_the_write_controls_are_checked_and_the_legacy_path_holds(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, OWNER, "short", {"color": "brown"}, color="bay").status_code == 422
    assert _edit(client, OWNER, "req-base-00001", {}, color="bay").status_code == 422
    assert client.patch(URL, headers=_headers(*OWNER), json={"color": "bay", "request_id": "req-nobase-001"}).status_code == 422
    assert client.patch(URL, headers=_headers(*OWNER), json={"color": "chestnut"}).status_code == 200
    assert (_horse(db)["color"], _horse(db)[hpw.VERSION_FIELD]) == ("chestnut", 1)


def test_a_receipt_index_that_cannot_be_made_never_fails_an_edit(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.drop_collection(hpw.RECEIPTS)   # cleanup keeps indexes; start from an index made with other options
    db[hpw.RECEIPTS].create_index("created_at", expireAfterSeconds=5, name="an_older_ttl")
    monkeypatch.setattr(hpw, "_indexed", False)
    assert _edit(client, OWNER, "req-idx-00001", {"color": "brown"}, color="bay").status_code == 200


def test_a_number_read_as_12_matches_12_0_and_a_change_still_lands(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, age=12.0)
    out = _edit(client, OWNER, "req-age-00001", {"age": 12}, age=13)
    assert out.status_code == 200, out.text
    assert _horse(db)["age"] == 13


def test_a_save_that_keeps_colliding_answers_try_again_quickly_and_a_retry_lands(client, isolated_app_database,
                                                                                 monkeypatch):
    import time
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    db = isolated_app_database
    _seed(db)
    calls = []

    def colliding(self, *args, **kwargs):
        calls.append(1)
        raise OperationFailure("WriteConflict", code=112, details={"errorLabels": ["TransientTransactionError"]})
    with monkeypatch.context() as m:
        m.setattr(AsyncIOMotorClientSession, "start_transaction", colliding)
        m.setattr(hpw, "RETRY_SECONDS", 0.5)
        began = time.monotonic()
        out = _edit(client, OWNER, "req-busy-00001", {"color": "brown"}, color="bay")
        took = time.monotonic() - began
    assert out.status_code == 409 and out.json()["detail"]["code"] == "horse_profile_retry"
    assert len(calls) > 1 and took < 5                     # retried, within the bound, not the driver's two minutes
    assert db[hpw.RECEIPTS].find_one({"_id": "req-busy-00001"})["status"] == hpw.PENDING and _horse(db)["color"] == "brown"
    assert _edit(client, OWNER, "req-busy-00001", {"color": "brown"}, color="bay").status_code == 200
    assert (_horse(db)["color"], _horse(db)[hpw.VERSION_FIELD]) == ("bay", 1)
    assert hpw.RETRY_SECONDS == 10


def test_a_retry_that_sends_12_0_for_12_is_the_same_request(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, age=12)
    assert _edit(client, OWNER, "req-num-00001", {"age": 12}, age=13).status_code == 200
    assert _edit(client, OWNER, "req-num-00001", {"age": 12.0}, age=13.0).status_code == 200
    assert _horse(db)[hpw.VERSION_FIELD] == 1


def test_a_stored_datetime_compares_as_the_api_shows_it():
    from datetime import datetime, timezone
    stored = datetime(2026, 11, 2, 9, 30, tzinfo=timezone.utc)
    assert hpw._same(stored, stored.isoformat()) and not hpw._same(stored, "2026-11-02")


def test_a_request_id_is_one_persons_edit_of_one_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.insert_one({"id": "h_r011", "barn_id": BARN, "name": "Rex", "status": "active", "owner_id": OWNER[0],
                          "color": "brown"})
    assert _edit(client, OWNER, "req-own-00001", {"color": "brown"}, color="bay").status_code == 200
    by_another = _edit(client, MANAGER, "req-own-00001", {"color": "brown"}, color="bay")   # same edit, other person
    assert by_another.status_code == 409 and "already used" in by_another.text
    other_horse = client.patch("/api/horses/h_r011", headers=_headers(*OWNER),
                               json={"color": "bay", "request_id": "req-own-00001", "base": {"color": "brown"}})
    assert other_horse.status_code == 409 and db.horses.find_one({"id": "h_r011"})["color"] == "brown"


def test_a_provider_never_receives_who_last_edited_the_horse():
    from core import provider_access
    horse = {"id": "h1", "name": "Synthetic", "barn_id": "barn-1", "profile_updated_by": "staff-7",
             "profile_last_request_id": "req-x-000001", "profile_version": 3}
    shown = provider_access.provider_horse_view(horse, [{"horse_id": "h1", "redactions": []}])
    assert "profile_updated_by" not in shown and "profile_last_request_id" not in shown
    assert shown["name"] == "Synthetic"
