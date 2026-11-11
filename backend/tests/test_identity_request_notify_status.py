"""Founder 14b (9 Nov 2026): saving, notifying and deciding are separate. A horse identity change request is saved even
when the owner can't be told, says "Request saved. The owner has not been notified." and why (no account to reach, or
the notice failed), and its requester can try again, which reuses the saved request. Behind
HLC_FEATURES=identity_authority. Real app and Mongo.
"""
from __future__ import annotations

import pytest

from core import horse_identity_requests as requests
from test_ff06_r002_identity_requests import (ADMIN, BARN, OWNER, URL, _admin, _ask, _minor_owned, _owner, _rid, _seed,
                                              _trainer, switched_on)  # noqa: F401 (switched_on is a fixture)


def _row(db, rid):
    return db[requests.COLLECTION].find_one({"id": rid}, {"_id": 0})


def _no_account_owner(db):
    """An owner is on file (an owner record), but nobody behind it has an EquineSync account."""
    _seed(db, owner="own_rec")
    db.owners.insert_one({"id": "own_rec", "barn_id": BARN, "full_name": "Pat Owner"})


def test_an_owner_who_is_reached_is_notified(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    made = _ask(client, _trainer(), {"breed": "Arabian"})
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["status"] == "pending" and body["notification"]["state"] == "notified"
    assert _row(db, body["id"])["notification"]["state"] == "notified"
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def _nobody_at_the_barn(db):
    """Founder answer 18 sends a request whose owner can't be reached to the profile's manager (here, with no creator
    on record, the barn's management). Without anyone there either, nobody who can decide is reached."""
    db.users.delete_one({"id": ADMIN})


def test_an_owner_with_no_account_and_nobody_at_the_barn_leaves_the_request_saved_and_says_why(client, isolated_app_database):
    db = isolated_app_database
    _no_account_owner(db)
    _nobody_at_the_barn(db)
    made = _ask(client, _trainer(), {"breed": "Arabian"})
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["status"] == "pending"
    assert body["notification"]["state"] == "not_notified" and body["notification"]["reason"] == "no_decider"
    assert db.notifications.count_documents({"event_type": "horse_identity.requested"}) == 0
    listed = client.get(f"{URL}/authority", headers=_trainer()).json()["requests"]
    assert listed[0]["notification"]["reason"] == "no_decider"


def test_trying_again_reuses_the_saved_request_and_tells_the_owner_once(client, isolated_app_database):
    db = isolated_app_database
    _no_account_owner(db)
    _nobody_at_the_barn(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    db.owners.update_one({"id": "own_rec"}, {"$set": {"user_id": OWNER}})   # the owner now has an account
    again = client.post(f"{URL}/requests/{rid}/notify", headers=_trainer())
    assert again.status_code == 200, again.text
    assert again.json()["notification"]["state"] == "notified"
    assert db[requests.COLLECTION].count_documents({}) == 1   # the same request, not a new one
    row = _row(db, rid)
    assert row["notify_attempts"] == 2 and row["status"] == "pending"
    once_more = client.post(f"{URL}/requests/{rid}/notify", headers=_trainer())
    assert once_more.status_code == 200 and _row(db, rid)["notify_attempts"] == 2   # already told: nothing sent
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def test_a_notice_that_fails_leaves_the_request_saved_and_says_so(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)

    async def broken(*args, **kwargs):
        raise RuntimeError("notice store unavailable")
    monkeypatch.setattr(requests, "_tell", broken)
    made = _ask(client, _trainer(), {"breed": "Arabian"})
    assert made.status_code == 200, made.text
    assert made.json()["notification"] == {"state": "not_notified", "reason": "delivery_failed", "at": made.json()["notification"]["at"]}
    assert _row(db, made.json()["id"])["status"] == "pending"


def test_only_the_requester_tries_again_and_only_while_it_waits(client, isolated_app_database):
    db = isolated_app_database
    _no_account_owner(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/notify", headers=_admin()).status_code == 403
    assert client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer()).status_code == 200
    assert client.post(f"{URL}/requests/{rid}/notify", headers=_trainer()).status_code == 409
    _seed_decided = _rid(_ask(client, _trainer(), {"age": 10}))
    db.owners.update_one({"id": "own_rec"}, {"$set": {"user_id": OWNER}})
    assert client.post(f"{URL}/requests/{_seed_decided}/decline", json={}, headers=_owner()).status_code == 200
    assert client.post(f"{URL}/requests/{_seed_decided}/notify", headers=_trainer()).status_code == 409   # decided


def test_my_requests_shows_whether_the_owner_was_told(client, isolated_app_database):
    db = isolated_app_database
    _no_account_owner(db)
    _nobody_at_the_barn(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    mine = {r["id"]: r for r in client.get("/api/me/identity-requests", headers=_trainer()).json()["items"]}
    assert mine[rid]["notification"]["reason"] == "no_decider"


@pytest.mark.parametrize("policy,kid_told", [("", True), ("minor_sender_policy", False)])
def test_a_minor_owner_told_alone_is_not_someone_who_decides(client, isolated_app_database, monkeypatch, policy, kid_told):
    """A 13-17 owner whose guardian link no longer stands. Without the minor sender policy they are told alone, "your
    guardian decides this"; with it, not at all. Either way nobody who can decide was reached: not notified, and the
    requester is told a guardian is missing."""
    db = isolated_app_database
    _minor_owned(db, "minor_13_to_17")
    monkeypatch.setenv("COMMS_FEATURES", policy)
    db.guardian_links.update_one({"id": "gl-kid"}, {"$set": {"status": "revoked"}})
    body = _ask(client, _trainer(), {"breed": "Arabian"}).json()
    told = [n["user_id"] for n in db.notifications.find({"event_type": "horse_identity.requested"})]
    assert told == (["r002_kid"] if kid_told else [])
    assert body["notification"]["state"] == "not_notified" and body["notification"]["reason"] == "no_guardian"


def test_a_minor_owners_standing_guardian_is_someone_who_decides(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _minor_owned(db, "minor_13_to_17")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    assert _ask(client, _trainer(), {"breed": "Arabian"}).json()["notification"]["state"] == "notified"


def test_an_owner_whose_account_is_not_active_goes_to_the_profiles_manager(client, isolated_app_database):
    """Founder answer 18: "should the horse's owner not be enrolled, or is inactive then it goes to whomever made the
    profile". No creator is on record for this horse, so the barn's management decides."""
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})
    body = _ask(client, _trainer(), {"breed": "Arabian"}).json()
    assert body["notification"]["state"] == "notified" and body["notification"]["via"] == "profile_manager"
    told = db.notifications.find_one({"user_id": ADMIN, "event_type": "horse_identity.requested"})
    assert told and "can't be reached in EquineSync, so you decide" in told["summary"]
    assert not db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.requested"})


def test_no_owner_on_file_and_nobody_at_the_barn_to_decide(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner=None)
    db.users.delete_one({"id": ADMIN})   # the barn's only management account
    body = _ask(client, _trainer(), {"breed": "Arabian"}).json()
    assert body["notification"]["reason"] == "no_decider"


def test_a_minor_owners_only_guardian_whose_account_is_not_active_reads_as_no_guardian(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _minor_owned(db, "minor_13_to_17")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    db.users.update_one({"id": "r002_parent"}, {"$set": {"account_status": "suspended"}})
    body = _ask(client, _trainer(), {"breed": "Arabian"}).json()
    assert body["notification"]["state"] == "not_notified" and body["notification"]["reason"] == "no_guardian"


def test_an_owner_record_linked_to_an_account_that_does_not_exist_is_an_owner_not_enrolled(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner="own_rec")
    db.owners.insert_one({"id": "own_rec", "barn_id": BARN, "full_name": "Pat Owner", "user_id": "gone_user"})
    body = _ask(client, _trainer(), {"breed": "Arabian"}).json()
    assert body["notification"]["via"] == "profile_manager"
    assert not db.notifications.find_one({"user_id": "gone_user"})


def test_a_retry_on_a_request_decided_meanwhile_tells_nobody_and_writes_nothing(isolated_app_database):
    """The race the route can't see: decided between its read and the notice."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    db = isolated_app_database
    _seed(db)
    row = {"id": "hir_raced", "barn_id": BARN, "horse_id": "h_comet", "status": "declined", "fields": ["breed"],
           "requester_user_id": "r002_trainer", "notification": {"state": "not_notified", "reason": "no_account"}}
    db[requests.COLLECTION].insert_one(dict(row))
    horse = db.horses.find_one({"id": "h_comet"}, {"_id": 0})

    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await requests.notify_decider(mongo[db.name], {**row, "status": "pending"}, horse, now="2026-11-09T00:00:00Z")
        finally:
            mongo.close()
    assert asyncio.run(run()) == row["notification"]
    assert db.notifications.count_documents({"event_type": "horse_identity.requested"}) == 0
    assert "notify_attempts" not in _row(db, "hir_raced")


def test_no_owner_on_file_and_the_barns_only_manager_is_not_active(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner=None)
    db.users.update_one({"id": ADMIN}, {"$set": {"account_status": "suspended"}})
    body = _ask(client, _trainer(), {"breed": "Arabian"}).json()
    assert body["notification"]["reason"] == "no_decider"
