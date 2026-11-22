"""FF-06-R007 (acceptance FF-06-AC007): "Apply a correction with a failed notification sink. Correction has one preserved
outcome; notice shows failed/retryable separately; requester can reopen the status without another correction.
Persisted record identity, actor, context, source version and operation ID are inspectable."

Founder 14b (2026-11-09T01:54:27Z): saving, notifying and deciding are separate. Here the same holds for the decision's
own notice to the person who asked: it is kept on the request as told or not told, and whoever decided may try telling
them again, which reuses the decision. A request carries the operation id it was sent with and the profile version it
was asked against. Behind HLC_FEATURES=identity_authority. Real app and Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from pymongo.errors import DuplicateKeyError

from core import horse_history, horse_identity_requests as requests
from test_ff06_r002_identity_requests import (BARN, OWNER, TRAINER, URL, _admin, _ask, _owner, _rid, _seed,
                                              _trainer, switched_on)  # noqa: F401 (switched_on is a fixture)


def _row(db, rid):
    return db[requests.COLLECTION].find_one({"id": rid}, {"_id": 0})


def _requester_notices(db, outcome):
    return db.notifications.count_documents({"user_id": TRAINER, "event_type": f"horse_identity.{outcome}"})


def _break_the_requesters_notice(monkeypatch):
    """The decision's notice to the requester fails; every other notice is written as usual."""
    real = requests._tell

    async def tell(db, **kwargs):
        if kwargs.get("user_ids") == [TRAINER]:
            raise RuntimeError("notice store unavailable")
        return await real(db, **kwargs)
    monkeypatch.setattr(requests, "_tell", tell)


def test_a_failed_outcome_notice_leaves_one_preserved_outcome_and_says_it_was_not_told(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    _break_the_requesters_notice(monkeypatch)
    accepted = client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner())
    assert accepted.status_code == 200, accepted.text
    row = _row(db, rid)
    assert row["status"] == "accepted"
    assert row["outcome_notice"]["state"] == "not_notified" and row["outcome_notice"]["reason"] == "delivery_failed"
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Arabian"
    assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 1
    assert _requester_notices(db, "accepted") == 0
    # The person who asked reopens its status in My Requests; nothing new is asked or applied.
    mine = client.get("/api/me/identity-requests", headers=_trainer())
    assert mine.status_code == 200, mine.text
    assert [(i["id"], i["status"]) for i in mine.json()["items"]] == [(rid, "accepted")]
    assert db[requests.COLLECTION].count_documents({}) == 1
    # The decider sees, apart from the decision, that the person who asked wasn't told.
    closed = client.get(f"{URL}/authority", headers=_owner()).json()["closed_requests"]
    assert closed[0]["outcome_notice"]["state"] == "not_notified" and closed[0]["can_retry_outcome_notice"] is True


def test_a_delivered_outcome_notice_is_kept_as_told(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "Papers say Morgan"}, headers=_owner()).status_code == 200
    assert _row(db, rid)["outcome_notice"]["state"] == "notified"
    assert _requester_notices(db, "declined") == 1
    closed = client.get(f"{URL}/authority", headers=_owner()).json()["closed_requests"]
    assert closed[0]["can_retry_outcome_notice"] is False


def test_whoever_decided_tries_again_and_it_reuses_the_decision_and_tells_them_once(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    working = requests._tell
    _break_the_requesters_notice(monkeypatch)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 200
    monkeypatch.setattr(requests, "_tell", working)   # the notice store is back
    again = client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_owner())
    assert again.status_code == 200, again.text
    assert again.json()["outcome_notice"]["state"] == "notified"
    assert _requester_notices(db, "accepted") == 1
    once_more = client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_owner())
    assert once_more.status_code == 200 and once_more.json()["outcome_notice"]["state"] == "notified"
    assert _requester_notices(db, "accepted") == 1   # already told: nothing sent twice
    row = _row(db, rid)
    assert row["status"] == "accepted" and row["outcome_notice_attempts"] == 2
    assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 1   # the decision is not made again


def test_only_someone_who_decides_tries_the_outcome_notice_again_and_only_once_decided(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_owner()).status_code == 409   # still waiting
    _break_the_requesters_notice(monkeypatch)
    assert client.post(f"{URL}/requests/{rid}/decline", json={}, headers=_owner()).status_code == 200
    assert client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_trainer()).status_code == 403   # the one who asked
    assert client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_admin()).status_code == 403   # not the decider here


def test_a_request_sent_again_with_its_operation_id_is_the_saved_request(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    body = {"updates": {"breed": "Arabian"}, "reason": "The registry paper says so", "operation_id": "op-7f3a"}
    first = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert first.status_code == 200, first.text
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 200, again.text
    assert again.json()["id"] == first.json()["id"] and again.json()["operation_id"] == "op-7f3a"
    assert db[requests.COLLECTION].count_documents({}) == 1
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1
    assert _row(db, first.json()["id"])["notify_attempts"] == 1   # nobody was told a second time
    # The same operation id for a different change is refused, never read as the first one.
    other = client.post(f"{URL}/requests", json={**body, "updates": {"age": 12}}, headers=_trainer())
    assert other.status_code == 409 and other.json()["detail"]["code"] == "operation_id_reused"


def test_a_request_keeps_the_profile_version_it_was_asked_against(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)   # the horse is at profile version 3
    made = _ask(client, _trainer(), {"breed": "Arabian"})
    rid = _rid(made)
    assert made.json()["base_profile_version"] == 3
    assert _row(db, rid)["base_profile_version"] == 3 and _row(db, rid)["requester_user_id"] == TRAINER
    assert _row(db, rid)["barn_id"] == BARN


def test_an_operation_id_that_is_not_a_plain_token_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    bad = client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "reason": "r", "operation_id": "a b$c"},
                      headers=_trainer())
    assert bad.status_code == 422
    assert db[requests.COLLECTION].count_documents({}) == 0


def test_a_failed_first_read_still_answers_that_the_saved_request_was_not_told():
    """The request is saved before anyone is told; a failure reading it back must not turn into an error answer."""
    class Broken:
        async def find_one(self, *args, **kwargs):
            raise RuntimeError("primary stepped down")

        async def update_one(self, *args, **kwargs):
            raise RuntimeError("primary stepped down")

    class Db(dict):
        def __getitem__(self, name):
            return Broken()

    state = asyncio.run(requests.notify_decider(Db(), {"id": "hir_x", "barn_id": BARN}, {"id": "h_comet"}, now="2026-11-22T06:00:00+00:00"))
    assert state == {"state": "not_notified", "reason": "delivery_failed", "at": "2026-11-22T06:00:00+00:00"}


def test_a_withdrawal_is_kept_in_the_horses_history(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer()).status_code == 200
    assert _row(db, rid)["status"] == "withdrawn"
    events = list(db.horse_lifecycle_events.find({"horse_id": "h_comet", "event_type": "horse.identity_request_withdrawn"}, {"_id": 0}))
    assert len(events) == 1 and events[0]["payload"]["request_id"] == rid and events[0]["payload"]["fields"] == ["breed"]
    item = horse_history._lifecycle_item(events[0], "h_comet", staff=False, passport_reader=False)
    assert item["payload_snapshot"] == {"title": "A requested change was withdrawn: breed"}


def test_a_withdrawal_and_its_history_land_together_or_not_at_all(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    db.horse_lifecycle_events.insert_one({"id": "clash", "horse_id": "h_comet", "event_type": "horse.identity_request_withdrawn"})
    db.horse_lifecycle_events.create_index([("horse_id", 1), ("event_type", 1)], unique=True, name="r007_withdraw_clash")
    try:
        refused = client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer())
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "identity_withdrawal_retry"
        assert _row(db, rid)["status"] == "pending"
        assert not db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.withdrawn"})
    finally:
        db.horse_lifecycle_events.drop_index("r007_withdraw_clash")
    assert client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer()).status_code == 200


def test_a_decision_whose_notice_reaches_nobody_says_the_person_could_not_be_reached(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    real = requests._tell

    async def nobody(db, **kwargs):
        return [] if kwargs.get("user_ids") == [TRAINER] else await real(db, **kwargs)
    monkeypatch.setattr(requests, "_tell", nobody)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 200
    notice = _row(db, rid)["outcome_notice"]
    assert notice["state"] == "not_notified" and notice["reason"] == "requester_unreachable" and notice["outcome"] == "accepted"


def test_a_request_keeps_the_version_the_person_read_and_refuses_one_that_has_changed(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)   # the horse is at profile version 3
    stale = client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 2},
                        headers=_trainer())
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "horse_changed"
    assert db[requests.COLLECTION].count_documents({}) == 0
    made = client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3},
                       headers=_trainer())
    assert made.status_code == 200, made.text
    assert _row(db, made.json()["id"])["base_profile_version"] == 3


def test_a_request_against_details_that_have_changed_says_so_before_asking_why(client, isolated_app_database):
    """Asked against a version that has changed since, the request can't be saved whatever its reason. The person is
    told the horse changed first, not asked for a reason they would write only to be refused."""
    db = isolated_app_database
    _seed(db)   # profile version 3
    stale = client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "base_version": 2}, headers=_trainer())
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "horse_changed"
    assert db[requests.COLLECTION].count_documents({}) == 0


def test_a_request_sent_again_after_it_was_decided_is_the_decision_and_tells_nobody_again(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "operation_id": "op-after"}
    rid = _rid(client.post(f"{URL}/requests", json=body, headers=_trainer()))
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 200
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 200, again.text
    assert again.json()["id"] == rid and again.json()["status"] == "accepted"
    assert _row(db, rid)["notify_attempts"] == 1
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def test_a_request_saved_without_its_notice_state_tells_the_decider_when_sent_again(client, isolated_app_database):
    """The first send saved it and stopped before keeping whether anyone was told (a restart, a lost write)."""
    db = isolated_app_database
    _seed(db)
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "operation_id": "op-unkept"}
    rid = _rid(client.post(f"{URL}/requests", json=body, headers=_trainer()))
    db[requests.COLLECTION].update_one({"id": rid}, {"$unset": {"notification": ""},
                                                     "$set": {"created_at": "2026-11-22T05:00:00+00:00"}})
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 200, again.text
    assert again.json()["notification"]["state"] == "notified"
    assert _row(db, rid)["notification"]["state"] == "notified"
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def test_a_request_sent_again_after_the_horse_moved_barns_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "operation_id": "op-moved"}
    _rid(client.post(f"{URL}/requests", json=body, headers=_trainer()))
    db[requests.COLLECTION].update_many({}, {"$set": {"barn_id": "barn_elsewhere"}})   # asked at another barn
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 409 and again.json()["detail"]["code"] == "operation_id_reused"


def test_an_outcome_notice_to_an_account_that_is_no_longer_active_is_not_told(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    db.users.update_one({"id": TRAINER}, {"$set": {"account_status": "disabled"}})
    assert client.post(f"{URL}/requests/{rid}/decline", json={}, headers=_owner()).status_code == 200
    notice = _row(db, rid)["outcome_notice"]
    assert notice["state"] == "not_notified" and notice["reason"] == "requester_unreachable"


def test_the_same_request_sent_twice_at_once_is_one_request():
    """Both sends pass the first check before either has saved; the second save meets the first in the unique index
    and answers with it."""
    saved = {"id": "hir_first", "requester_user_id": "t", "operation_id": "op-race", "horse_id": "h", "barn_id": "b",
             "asked_sha256": requests._asked("h", {"breed": "Arabian"}, "Papers"), "status": "pending"}
    # the replay check, the replay in the save's transaction, the horse there, the already-asked check, the replay
    # after the clash
    row = _create(_fake_db([None, None, {"profile_version": 3}, None, saved]))
    assert row["id"] == "hir_first" and row["replayed"] is True


def test_a_resend_while_the_first_send_may_still_be_telling_tells_nobody_again(client, isolated_app_database):
    """Two sends at once: the second finds the request saved a moment ago with no notice state yet, and leaves the
    telling to the first."""
    db = isolated_app_database
    _seed(db)
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "operation_id": "op-overlap"}
    rid = _rid(client.post(f"{URL}/requests", json=body, headers=_trainer()))
    db[requests.COLLECTION].update_one({"id": rid}, {"$unset": {"notification": ""}})   # as if the first send is still telling
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 200, again.text
    assert _row(db, rid)["notify_attempts"] == 1
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def test_the_person_who_asked_never_retries_it_even_after_they_come_to_decide_for_the_horse(client, isolated_app_database, monkeypatch):
    """The decision's notice is theirs to receive, not to send: once they own the horse they decide others' requests,
    never re-send their own outcome."""
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    _break_the_requesters_notice(monkeypatch)
    assert client.post(f"{URL}/requests/{rid}/decline", json={}, headers=_owner()).status_code == 200
    db.horses.update_one({"id": "h_comet"}, {"$set": {"owner_id": TRAINER, "primary_owner_id": TRAINER}})   # they own it now
    assert client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_trainer()).status_code == 403


def _fake_db(reads, saves=False):
    """Collections whose reads answer in turn and whose save meets an earlier one in the unique index, with a client
    whose transaction just runs the save once."""
    reads = iter(reads)

    class Coll:
        def with_options(self, **kwargs):   # a replay read outside the transaction asks for majority concern
            return self

        async def find_one(self, *args, **kwargs):
            read = next(reads)
            if isinstance(read, Exception):   # a read that fails
                raise read
            return read

        async def insert_one(self, *args, **kwargs):
            if saves:
                return None
            raise DuplicateKeyError("E11000 duplicate key")

        async def update_one(self, *args, **kwargs):
            return None

        async def create_index(self, *args, **kwargs):
            return "uniq_identity_request_operation"

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def with_transaction(self, callback, **kwargs):
            return await callback(self)

    class Client:
        async def start_session(self):
            return Session()

    class Db(dict):
        client = Client()

        def __getitem__(self, name):
            return Coll()

        def __getattr__(self, name):
            return Coll()
    return Db()


def _create(db, operation_id="op-race"):
    from datetime import date
    horse = {"id": "h", "barn_id": "b", "breed": "Morgan", "owner_id": "o"}
    return asyncio.run(requests.create(db, user={"id": "t", "full_name": "T", "role": "trainer", "barn_id": "b"}, horse=horse,
                                       updates={"breed": "Arabian"}, reason="Papers", now="2026-11-22T06:00:00+00:00",
                                       today=date(2026, 11, 22), operation_id=operation_id, base_version=3))


def test_a_send_that_finds_its_own_request_already_asked_is_that_request():
    """Two sends at once: the first saves after the second's replay check. In its transaction the second finds it and
    is that request, not "You already asked"; a different request about the same detail still is."""
    saved = {"id": "hir_first", "requester_user_id": "t", "operation_id": "op-race", "horse_id": "h", "barn_id": "b",
             "asked_sha256": requests._asked("h", {"breed": "Arabian"}, "Papers"), "status": "pending"}
    row = _create(_fake_db([None, saved]))   # the replay check, then the replay in the save's transaction
    assert row["id"] == "hir_first" and row["replayed"] is True
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as refused:   # another request of theirs about the same detail
        _create(_fake_db([None, None, {"profile_version": 3}, {"id": "hir_other"}]))
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "identity_request_open"


def test_a_save_with_no_version_given_is_checked_against_the_horse_it_was_asked_about():
    """A passport upload asks without a version: the request is checked against the version of the horse it read,
    so an identity change since then refuses it, as it does a person's request."""
    import pytest
    from datetime import date
    from fastapi import HTTPException
    horse = {"id": "h", "barn_id": "b", "breed": "Morgan", "owner_id": "o", "profile_version": 3}
    with pytest.raises(HTTPException) as refused:   # the horse in the save's transaction is at version 4
        asyncio.run(requests.create(_fake_db([{"profile_version": 4}]), user={"id": "m", "full_name": "M", "role": "barn_manager",
                                    "barn_id": "b"}, horse=horse, updates={"microchip_number": "985"}, reason="From the passport document",
                                    now="2026-11-22T06:00:00+00:00", today=date(2026, 11, 22), source="passport"))
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "horse_changed"
    # At the version it read, it is saved, and keeps that version.
    row = asyncio.run(requests.create(_fake_db([{"profile_version": 3}, None], saves=True), user={"id": "m", "full_name": "M",
                                      "role": "barn_manager", "barn_id": "b"}, horse=horse, updates={"microchip_number": "985"},
                                      reason="From the passport document", now="2026-11-22T06:00:00+00:00",
                                      today=date(2026, 11, 22), source="passport"))
    assert row["base_profile_version"] == 3 and row["source"] == "passport"


def test_a_resend_whose_first_send_saved_before_the_horse_changed_is_that_request(client, isolated_app_database, monkeypatch):
    """Two sends at once, both missing each other at their first check. The first saves, an identity change then moves
    the version, and the second reaches its save: it is the saved request, not "this horse changed", so the browser
    keeps the operation it sent."""
    db = isolated_app_database
    _seed(db)
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3, "operation_id": "op-twin"}
    rid = _rid(client.post(f"{URL}/requests", json=body, headers=_trainer()))   # the first send
    real_replayed, real_ensure = requests._replayed, requests.ensure_serial
    missed = []

    async def missed_once(*args, **kwargs):   # the second send's first check ran before the first send had saved
        if not missed:
            missed.append(True)
            return None
        return await real_replayed(*args, **kwargs)

    async def an_edit_lands_first(db_, horse_id):   # then an identity change commits before the second send saves
        _an_edit_lands(db)
        return await real_ensure(db_, horse_id)
    monkeypatch.setattr(requests, "_replayed", missed_once)
    monkeypatch.setattr(requests, "ensure_serial", an_edit_lands_first)
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 200, again.text
    assert again.json()["id"] == rid
    assert db[requests.COLLECTION].count_documents({}) == 1


def test_a_request_sent_again_after_the_horse_changed_since_it_was_saved_is_that_request(client, isolated_app_database):
    """The first send saved but its answer was lost. The owner then changes another detail, which moves the horse's
    version, and the browser sends the same request again with the version it read: it is the saved request, never
    "this horse changed", so the browser keeps its operation and nobody is asked twice."""
    db = isolated_app_database
    _seed(db)   # profile version 3
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3, "operation_id": "op-after-edit"}
    rid = _rid(client.post(f"{URL}/requests", json=body, headers=_trainer()))
    edited = client.post(f"{URL}/edit", json={"updates": {"microchip_number": "222"}, "version": 3}, headers=_owner())
    assert edited.status_code == 200, edited.text
    assert db.horses.find_one({"id": "h_comet"})["profile_version"] == 4
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 200, again.text
    assert again.json()["id"] == rid and _row(db, rid)["status"] == requests.PENDING
    assert db[requests.COLLECTION].count_documents({}) == 1
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def _an_edit_lands(db):
    """What an identity change commits, as routes/horses._commit_identity does: the new version and the horse's serial."""
    db.horses.update_one({"id": "h_comet"}, {"$inc": {"profile_version": 1}, "$set": {"breed": "Thoroughbred"}})
    db[requests.SERIALS].update_one({"_id": "h_comet"}, {"$inc": {"n": 1}}, upsert=True)


def test_a_request_is_not_saved_when_the_horse_changes_while_it_is_being_saved(client, isolated_app_database, monkeypatch):
    """An edit commits after the save's transaction read the horse and before it commits: the save meets the edit on
    the horse's serial, is read again, and is refused, with or without the version sent. Nothing is kept, so the same
    operation sent again is refused too, never answered with a request that isn't there."""
    db = isolated_app_database
    _seed(db)   # profile version 3
    real = requests.authority.changed

    def changed_meanwhile(horse, wanted, birth):
        _an_edit_lands(db)
        return real(horse, wanted, birth)
    monkeypatch.setattr(requests.authority, "changed", changed_meanwhile)
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3, "operation_id": "op-mid"}
    sent = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert sent.status_code == 409 and sent.json()["detail"]["code"] == "horse_changed", sent.text
    monkeypatch.setattr(requests.authority, "changed", real)
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 409 and again.json()["detail"]["code"] == "horse_changed", again.text
    monkeypatch.setattr(requests.authority, "changed", changed_meanwhile)
    legacy = _ask(client, _trainer(), {"breed": "Arabian"})   # an older client that sends no version
    assert legacy.status_code == 409 and legacy.json()["detail"]["code"] == "horse_changed", legacy.text
    assert db[requests.COLLECTION].count_documents({}) == 0
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 0


def test_a_save_that_stops_before_it_commits_leaves_no_request(client, isolated_app_database, monkeypatch):
    """The process fails after the request was written and before it committed: nothing is kept for a replay to find,
    and the person is told it wasn't saved. Sent again, it saves once."""
    db = isolated_app_database
    _seed(db)
    real = requests.bump_serial

    from pymongo.errors import PyMongoError

    async def stops_mid_save(db_, horse_id, session):
        raise PyMongoError("connection reset")
    monkeypatch.setattr(requests, "bump_serial", stops_mid_save)
    body = {"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3, "operation_id": "op-stop"}
    sent = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert sent.status_code == 409 and sent.json()["detail"]["code"] == "identity_request_retry", sent.text
    assert db[requests.COLLECTION].count_documents({}) == 0
    monkeypatch.setattr(requests, "bump_serial", real)
    again = client.post(f"{URL}/requests", json=body, headers=_trainer())
    assert again.status_code == 200, again.text
    assert db[requests.COLLECTION].count_documents({}) == 1
    # A fresh save, not a replay of one kept: it tells the owner, once (a replay inside the grace tells nobody).
    assert again.json()["notification"]["state"] == "notified"
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def test_a_request_saved_while_an_edit_is_committing_goes_stale_when_the_edit_lands(client, isolated_app_database, monkeypatch):
    """A request is saved, for real, while the owner's edit is inside its transaction. The edit had read the requests
    before it existed; meeting it on the horse's serial, the edit is read again, sees it, and stales it."""
    from datetime import date
    db = isolated_app_database
    _seed(db)
    real = requests.stale_on_change
    saved = []

    async def saved_meanwhile(db_, horse, changed, **kwargs):
        if kwargs.get("session") is not None and not saved:
            asked = await requests.create(db_, user={"id": TRAINER, "full_name": TRAINER, "role": "trainer", "barn_id": BARN},
                                          horse=db.horses.find_one({"id": "h_comet"}, {"_id": 0}), updates={"breed": "Arabian"},
                                          reason="Papers", now="2026-11-22T06:00:00+00:00", today=date(2026, 11, 22),
                                          base_version=3, current_version=3)
            saved.append(asked["id"])
        return await real(db_, horse, changed, **kwargs)
    monkeypatch.setattr(requests, "stale_on_change", saved_meanwhile)
    view = client.get(f"{URL}/authority", headers=_owner()).json()
    edited = client.post(f"{URL}/edit", json={"version": view["version"], "updates": {"breed": "Thoroughbred"},
                                              "note": "Checked the registry papers"}, headers=_owner())
    assert edited.status_code == 200, edited.text
    row = _row(db, saved[0])
    assert row["status"] == "stale" and row["stale_fields"] == ["breed"]
    assert db.notifications.count_documents({"user_id": TRAINER, "event_id": f"identity_request:{saved[0]}:stale"}) == 1


def test_an_identity_change_bumps_the_horses_serial_and_a_request_save_does_too(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    view = client.get(f"{URL}/authority", headers=_owner()).json()
    assert client.post(f"{URL}/edit", json={"version": view["version"], "updates": {"color": "Bay"},
                                            "note": "Checked"}, headers=_owner()).status_code == 200
    assert db[requests.SERIALS].find_one({"_id": "h_comet"})["n"] == 1
    _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert db[requests.SERIALS].find_one({"_id": "h_comet"})["n"] == 2


def test_a_decision_whose_notice_state_was_never_kept_is_offered_again_once_its_send_has_had_time(client, isolated_app_database, monkeypatch):
    """The decision saves its notice as being sent; the process stops before the notice or its state is kept. While
    the send may still be under way nothing is offered; after that, whoever decided is offered to tell them again."""
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    real = requests.tell_the_requester

    async def stopped(*args, **kwargs):
        return {}
    monkeypatch.setattr(requests, "tell_the_requester", stopped)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 200
    assert _row(db, rid)["outcome_notice"]["state"] == "sending"
    closed = client.get(f"{URL}/authority", headers=_owner()).json()["closed_requests"]
    assert closed[0]["can_retry_outcome_notice"] is False   # the first send may still be telling
    db[requests.COLLECTION].update_one({"id": rid}, {"$set": {"outcome_notice.at": "2026-11-22T05:00:00+00:00"}})
    closed = client.get(f"{URL}/authority", headers=_owner()).json()["closed_requests"]
    assert closed[0]["can_retry_outcome_notice"] is True
    monkeypatch.setattr(requests, "tell_the_requester", real)
    again = client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_owner())
    assert again.status_code == 200 and again.json()["outcome_notice"]["state"] == "notified", again.text
    # A request decided before notices were kept says nothing either way, so nothing is offered for it.
    db[requests.COLLECTION].update_one({"id": rid}, {"$unset": {"outcome_notice": ""}})
    closed = client.get(f"{URL}/authority", headers=_owner()).json()["closed_requests"]
    assert closed[0]["can_retry_outcome_notice"] is False


def test_a_request_that_goes_stale_keeps_its_notice_as_being_sent_until_it_is_told(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))

    async def stopped(*args, **kwargs):
        return {}
    monkeypatch.setattr(requests, "tell_the_requester", stopped)
    view = client.get(f"{URL}/authority", headers=_owner()).json()
    edited = client.post(f"{URL}/edit", json={"version": view["version"], "updates": {"breed": "Thoroughbred"},
                                              "note": "Checked the registry papers"}, headers=_owner())
    assert edited.status_code == 200, edited.text
    row = _row(db, rid)
    assert row["status"] == "stale" and row["outcome_notice"]["state"] == "sending"


def test_whoever_decided_is_offered_the_retry_after_they_no_longer_decide_for_the_horse(client, isolated_app_database, monkeypatch):
    """Management decided while no owner was on file; an owner is on file now. Management still reads the request and,
    having decided it, may still tell the person who asked."""
    db = isolated_app_database
    _seed(db, owner=None)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    working = requests._tell
    _break_the_requesters_notice(monkeypatch)
    assert client.post(f"{URL}/requests/{rid}/decline", json={}, headers=_admin()).status_code == 200
    monkeypatch.setattr(requests, "_tell", working)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"owner_id": OWNER, "primary_owner_id": OWNER}})
    closed = client.get(f"{URL}/authority", headers=_admin()).json()["closed_requests"]
    assert closed[0]["id"] == rid and closed[0]["can_retry_outcome_notice"] is True
    assert "decided_by_user_id" not in closed[0]
    again = client.post(f"{URL}/requests/{rid}/outcome-notice", headers=_admin())
    assert again.status_code == 200 and again.json()["outcome_notice"]["state"] == "notified", again.text


def test_a_passport_upload_during_an_identity_change_still_asks_about_its_value(client, isolated_app_database, monkeypatch):
    """The upload read the horse, and an identity change landed before its request saved. It reads the horse again
    and asks, so the passport's differing value isn't lost, and the request keeps the version it was checked at."""
    db = isolated_app_database
    _seed(db)
    real = requests.authority.changed
    landed = []

    def changed_meanwhile(horse, wanted, birth):
        if not landed:
            landed.append(True)
            _an_edit_lands(db)
        return real(horse, wanted, birth)
    monkeypatch.setattr(requests.authority, "changed", changed_meanwhile)
    uploaded = client.post("/api/horses/h_comet/passport", json={"passport_number": "P-1", "microchip_number": "222"},
                           headers=_admin())
    assert uploaded.status_code == 200, uploaded.text
    rows = list(db[requests.COLLECTION].find({"source": "passport"}, {"_id": 0}))
    assert len(rows) == 1 and rows[0]["updates"] == {"microchip_number": "222"} and rows[0]["base_profile_version"] == 4
    assert "identity_request" not in uploaded.json()   # asked: nothing more to say


def test_a_passport_upload_that_keeps_meeting_changes_keeps_the_document_and_says_why(client, isolated_app_database,
                                                                                      monkeypatch, caplog):
    import logging
    db = isolated_app_database
    _seed(db)

    async def always_changed(*args, **kwargs):
        raise requests._horse_changed()
    monkeypatch.setattr(requests, "create", always_changed)
    with caplog.at_level(logging.WARNING):
        uploaded = client.post("/api/horses/h_comet/passport", json={"passport_number": "P-1", "microchip_number": "222"},
                               headers=_admin())
    assert uploaded.status_code == 200, uploaded.text
    assert db.horse_passports.find_one({"horse_id": "h_comet"})["microchip_number"] == "222"
    assert db[requests.COLLECTION].count_documents({}) == 0
    assert any("passport" in r.getMessage() and "h_comet" in r.getMessage() for r in caplog.records)
    # The person uploading is told, so they can ask the owner themselves.
    assert uploaded.json()["identity_request"] == {"state": "not_asked", "reason": "horse_changed"}


def test_the_passport_editor_says_when_its_value_could_not_be_asked_and_otherwise_says_nothing_new():
    from core.editor_commands import validate_projection
    from routes.horses import passport_acknowledgement
    not_asked = {"state": "not_asked", "reason": "horse_changed"}
    ack = passport_acknowledgement({"id": "p1", "horse_id": "h", "microchip_number": "222", "identity_request": not_asked})
    assert ack == {"id": "p1", "identity_request": not_asked}
    validate_projection(ack)   # an acknowledgement carries no private input
    assert passport_acknowledgement({"id": "p1", "microchip_number": "222"}) == {"id": "p1"}


def test_a_passport_upload_whose_horse_is_merged_meanwhile_asks_nothing_on_the_merged_profile(client, isolated_app_database,
                                                                                            monkeypatch):
    """The first try met an identity change, and a merge committed before the retry read the horse again. A request on
    the merged profile could never be decided or withdrawn there, so none is made; the document stands."""
    db = isolated_app_database
    _seed(db)
    real = requests.create
    tries = []

    async def changed_then_merged(*args, **kwargs):
        tries.append(True)
        if len(tries) == 1:
            db.horses.update_one({"id": "h_comet"}, {"$set": {"lifecycle_state": "merged", "merged_into": "h_other"}})
            raise requests._horse_changed()
        return await real(*args, **kwargs)
    monkeypatch.setattr(requests, "create", changed_then_merged)
    uploaded = client.post("/api/horses/h_comet/passport", json={"passport_number": "P-1", "microchip_number": "222"},
                           headers=_admin())
    assert uploaded.status_code == 200, uploaded.text
    assert db[requests.COLLECTION].count_documents({}) == 0
    assert len(tries) == 1


def test_a_request_whose_commit_answer_was_lost_is_read_back_and_told_if_it_saved(client, isolated_app_database,
                                                                                monkeypatch):
    """The commit's answer was lost (UnknownTransactionCommitResult, after the driver's own retries). The request is
    read back by its own id: saved, it is the saved request and the owner is told, as for any other; not saved, the
    person is asked to send it again."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import PyMongoError
    db = isolated_app_database
    _seed(db)
    real = AsyncIOMotorClientSession.with_transaction
    lost = PyMongoError("connection closed during commit", error_labels=["UnknownTransactionCommitResult"])

    async def committed_answer_lost(self, callback, **kwargs):
        await real(self, callback, **kwargs)
        raise lost
    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", committed_answer_lost)
    sent = client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3},
                       headers=_trainer())
    assert sent.status_code == 200, sent.text
    assert sent.json()["notification"]["state"] == "notified"
    assert db[requests.COLLECTION].count_documents({}) == 1
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1

    async def never_committed(self, callback, **kwargs):
        raise lost
    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", never_committed)
    unsure = client.post(f"{URL}/requests", json={"updates": {"age": 12}, "reason": "Papers", "base_version": 3},
                         headers=_trainer())
    assert unsure.status_code == 409 and unsure.json()["detail"]["code"] == "identity_request_unknown", unsure.text
    assert db[requests.COLLECTION].count_documents({}) == 1


def test_a_request_whose_notice_state_was_never_kept_reads_as_not_told_and_can_be_tried_again(client, isolated_app_database,
                                                                                             monkeypatch):
    """The request saved, and its notice to the owner never kept whether they were told (a restart, a lost write). Once
    the first send has had time, it reads as not told wherever its requester sees it, with the retry, which reuses the
    saved request."""
    db = isolated_app_database
    _seed(db)
    real = requests.notify_decider

    async def never_kept(db_, row, horse, *, now):
        return {}
    monkeypatch.setattr(requests, "notify_decider", never_kept)
    rid = _rid(client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "reason": "Papers"},
                           headers=_trainer()))
    monkeypatch.setattr(requests, "notify_decider", real)
    assert client.get(f"{URL}/authority", headers=_trainer()).json()["requests"][0]["notification"] is None   # may still be telling
    made = _row(db, rid)["created_at"]
    from datetime import datetime, timedelta
    earlier = (datetime.fromisoformat(made.replace("Z", "+00:00")) - timedelta(minutes=1)).isoformat()
    db[requests.COLLECTION].update_one({"id": rid}, {"$set": {"created_at": earlier}})   # a minute has passed
    not_told = {"state": "not_notified", "reason": "never_kept"}
    assert client.get(f"{URL}/authority", headers=_trainer()).json()["requests"][0]["notification"] == not_told
    mine = client.get("/api/me/identity-requests", headers=_trainer()).json()["items"]
    assert [row["notification"] for row in mine if row["id"] == rid] == [not_told]
    retried = client.post(f"{URL}/requests/{rid}/notify", headers=_trainer())
    assert retried.status_code == 200 and retried.json()["notification"]["state"] == "notified", retried.text
    assert db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"}) == 1


def test_a_passport_upload_whose_request_was_not_saved_or_may_not_have_been_says_so(client, isolated_app_database,
                                                                                    monkeypatch):
    """The upload's request to the owner was refused as not saved, or its save's answer was lost: the document stands,
    and the uploader is told the number wasn't sent, never only "Passport recorded"."""
    from fastapi import HTTPException
    db = isolated_app_database
    _seed(db)
    for number, (code, reason) in enumerate((("identity_request_retry", "not_saved"), ("identity_request_unknown", "unknown"))):
        async def refused(*args, code=code, **kwargs):
            raise HTTPException(409, {"code": code, "message": "The request was not saved."})
        monkeypatch.setattr(requests, "create", refused)
        uploaded = client.post("/api/horses/h_comet/passport",
                               json={"passport_number": f"P-{number}", "microchip_number": "222"}, headers=_admin())
        assert uploaded.status_code == 200, uploaded.text
        assert db.horse_passports.find_one({"horse_id": "h_comet"})["passport_number"] == f"P-{number}"
        assert uploaded.json()["identity_request"] == {"state": "not_asked", "reason": reason}


def _a_merge_lands(db):
    """What a merge commits on the profile it merges away, as routes/horses.merge_horse does: merged, and its serial."""
    db.horses.update_one({"id": "h_comet"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "h_twin"}})
    db[requests.SERIALS].update_one({"_id": "h_comet"}, {"$inc": {"n": 1}}, upsert=True)


def test_a_request_is_never_saved_on_a_profile_merged_before_or_while_it_saves(client, isolated_app_database, monkeypatch):
    """A merge commits after the route read the horse, or while the save's transaction is open. A request on the
    merged profile could never be decided or withdrawn there, so it is refused as changed and nothing is kept."""
    db = isolated_app_database
    _seed(db)
    real_ensure, real_changed = requests.ensure_serial, requests.authority.changed

    async def merged_before_the_save(db_, horse_id):
        db.horses.update_one({"id": "h_comet"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "h_twin"}})
        return await real_ensure(db_, horse_id)
    monkeypatch.setattr(requests, "ensure_serial", merged_before_the_save)
    before = client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3},
                         headers=_trainer())
    assert before.status_code == 409 and before.json()["detail"]["code"] == "horse_changed", before.text
    assert db[requests.COLLECTION].count_documents({}) == 0

    monkeypatch.setattr(requests, "ensure_serial", real_ensure)
    db.horses.update_one({"id": "h_comet"}, {"$unset": {"lifecycle_state": "", "merged_into_horse_id": ""}})
    landed = []

    def merged_meanwhile(horse, wanted, birth):   # after the save read the horse, before it commits
        if not landed:
            landed.append(True)
            _a_merge_lands(db)
        return real_changed(horse, wanted, birth)
    monkeypatch.setattr(requests.authority, "changed", merged_meanwhile)
    during = client.post(f"{URL}/requests", json={"updates": {"breed": "Arabian"}, "reason": "Papers", "base_version": 3},
                         headers=_trainer())
    assert during.status_code == 409 and during.json()["detail"]["code"] == "horse_changed", during.text
    assert db[requests.COLLECTION].count_documents({}) == 0


def _twin(db):
    db.horses.insert_one({"id": "h_twin", "barn_id": BARN, "name": "Comet", "status": "active", "breed": "Morgan",
                          "owner_id": OWNER, "primary_owner_id": OWNER, "profile_version": 1})


def _serial(db):
    return (db[requests.SERIALS].find_one({"_id": "h_comet"}) or {}).get("n", 0)


def test_a_profile_with_a_change_request_waiting_is_not_merged_away_until_it_is_closed(client, isolated_app_database):
    """A request waiting on the profile a merge would take away could never be decided or withdrawn there, so the merge
    waits for it (founder C81: an open process on the duplicate holds the merge). It is refused before its transaction
    starts; a request saving after that check is found by the transaction itself (tested below)."""
    db = isolated_app_database
    _seed(db)
    _twin(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    before = _serial(db)
    held = client.post("/api/horses/h_twin/merge", json={"source_horse_id": "h_comet", "reason": "Entered twice"},
                       headers=_admin())
    assert held.status_code == 409, held.text
    assert held.json()["detail"]["code"] == "horse_merge_identity_request_open"
    assert db.horses.find_one({"id": "h_comet"}).get("lifecycle_state") != "merged"
    assert _serial(db) == before   # refused before the transaction: nothing bumped
    assert client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer()).status_code == 200
    before = _serial(db)
    merged = client.post("/api/horses/h_twin/merge", json={"source_horse_id": "h_comet", "reason": "Entered twice"},
                         headers=_admin())
    assert merged.status_code == 200, merged.text
    assert db.horses.find_one({"id": "h_comet"})["lifecycle_state"] == "merged"
    assert _serial(db) == before + 1   # so a request saving at the same time meets the merge and is read again


def test_a_passport_upload_whose_request_meets_a_database_error_still_answers_that_the_document_stands(
        client, isolated_app_database, monkeypatch):
    from pymongo.errors import PyMongoError
    db = isolated_app_database
    _seed(db)

    async def stepped_down(*args, **kwargs):
        raise PyMongoError("primary stepped down")
    monkeypatch.setattr(requests, "ensure_serial", stepped_down)
    uploaded = client.post("/api/horses/h_comet/passport", json={"passport_number": "P-9", "microchip_number": "222"},
                           headers=_admin())
    assert uploaded.status_code == 200, uploaded.text
    assert db.horse_passports.find_one({"horse_id": "h_comet"})["passport_number"] == "P-9"
    assert uploaded.json()["identity_request"] == {"state": "not_asked", "reason": "not_saved"}


def test_a_slower_failed_notice_to_the_decider_never_says_an_owner_who_was_told_was_not():
    """The first send's notice to the owner is slow; a retry tells them; then the first send fails. They were told, and
    the request keeps saying so."""
    kept = {"id": "hir_2", "status": "pending", "notification": {"state": "notified", "at": "2026-11-22T10:00:01+00:00"}}
    reads = []

    class Requests:
        async def find_one(self, flt, projection=None, **kwargs):
            reads.append(flt)
            return {"status": "pending"} if len(reads) == 1 else dict(kept)   # the first send read before the retry

        async def update_one(self, flt, change, **kwargs):
            guard = flt.get("notification.state")
            ok = flt.get("id") == kept["id"] and not (guard and kept["notification"]["state"] == guard.get("$ne"))
            if ok:
                kept.update(change.get("$set", {}))

            class Result:
                matched_count = int(ok)
                modified_count = int(ok)
            return Result()

    class Db(dict):
        def __getitem__(self, name):
            return Requests()

    async def slow_then_failed(*args, **kwargs):
        raise RuntimeError("notice store unavailable")
    real = requests.tell_the_decider
    requests.tell_the_decider = slow_then_failed
    try:
        row = {"id": "hir_2", "barn_id": BARN, "requester_user_id": TRAINER, "fields": ["breed"]}
        state = asyncio.run(requests.notify_decider(Db(), row, {"id": "h_comet", "name": "Comet", "barn_id": BARN},
                                                    now="2026-11-22T10:00:05+00:00"))
    finally:
        requests.tell_the_decider = real
    assert kept["notification"]["state"] == "notified"
    assert state["state"] == "notified"


def test_a_slower_failed_outcome_notice_never_says_someone_who_was_told_was_not():
    """Two sends of the decision's notice overlap: a retry tells the person, then the first send fails. They were told,
    and the request keeps saying so."""
    kept = {"id": "hir_1", "outcome_notice": {"state": "notified", "at": "2026-11-22T10:00:00+00:00", "outcome": "declined"}}

    class Requests:
        async def update_one(self, flt, change, **kwargs):
            ok = all(kept.get(k) == v for k, v in flt.items() if not k.startswith("outcome_notice"))
            guard = flt.get("outcome_notice.state")
            if guard is not None and kept["outcome_notice"]["state"] == guard.get("$ne"):
                ok = False
            if ok:
                kept.update(change.get("$set", {}))

            class Result:
                matched_count = int(ok)
                modified_count = int(ok)
            return Result()

        async def find_one(self, flt, projection=None, **kwargs):
            return dict(kept) if kept["id"] == flt.get("id") else None

    class Db(dict):
        def __getitem__(self, name):
            return Requests()

    async def failing_tell(*args, **kwargs):
        raise RuntimeError("notice store unavailable")
    real = requests._tell
    requests._tell = failing_tell
    try:
        row = {"id": "hir_1", "barn_id": BARN, "requester_user_id": TRAINER, "fields": ["breed"]}
        state = asyncio.run(requests.tell_the_requester(Db(), row, {"id": "h_comet", "name": "Comet"}, outcome="declined",
                                                        now="2026-11-22T10:00:05+00:00"))
    finally:
        requests._tell = real
    assert kept["outcome_notice"]["state"] == "notified"
    assert state["state"] == "notified"


def test_a_passport_upload_whose_retry_meets_a_database_error_still_answers_that_the_document_stands(
        client, isolated_app_database, monkeypatch):
    """The first try met an identity change, and reading the horse again failed (a primary stepping down): the passport
    is recorded already, so the upload says the number wasn't sent, never a 500."""
    db = isolated_app_database
    _seed(db)
    calls = []

    async def changed(*args, **kwargs):
        calls.append(True)
        raise requests._horse_changed()
    monkeypatch.setattr(requests, "create", changed)
    import routes.horses as horses_routes
    real = horses_routes.horse_read_filter

    def fails_on_the_retry(user, query):
        if calls:
            raise RuntimeError("primary stepped down")
        return real(user, query)
    monkeypatch.setattr(horses_routes, "horse_read_filter", fails_on_the_retry)
    uploaded = client.post("/api/horses/h_comet/passport", json={"passport_number": "P-7", "microchip_number": "222"},
                           headers=_admin())
    assert uploaded.status_code == 200, uploaded.text
    assert db.horse_passports.find_one({"horse_id": "h_comet"})["passport_number"] == "P-7"
    assert uploaded.json()["identity_request"] == {"state": "not_asked", "reason": "not_saved"}


def test_a_request_sent_again_is_read_back_only_as_a_majority_has_it_outside_its_transaction():
    """A replay read outside the save's transaction (before it, or after two sends met on the operation id) reads with
    majority concern, so a request a failover could still roll back is never answered as saved. Inside the transaction
    it reads at the transaction's own snapshot."""
    seen = []

    class Requests:
        def __init__(self, level=None):
            self.level = level

        def with_options(self, read_concern=None, **kwargs):
            return Requests(read_concern.level if read_concern is not None else self.level)

        async def find_one(self, flt, projection=None, session=None):
            seen.append((self.level, session))
            return None

    class Db(dict):
        def __getitem__(self, name):
            return Requests()

    horse = {"id": "h_comet", "barn_id": BARN}
    assert asyncio.run(requests._replayed(Db(), {"id": TRAINER}, horse, "op-1", "sha")) is None
    assert asyncio.run(requests._replayed(Db(), {"id": TRAINER}, horse, "op-1", "sha", session="in-transaction")) is None
    assert seen == [("majority", None), (None, "in-transaction")]


def test_a_request_whose_serial_cannot_be_set_up_asks_to_be_sent_again(client, isolated_app_database, monkeypatch):
    """Setting up the horse's serial fails before the save starts (a primary stepping down): nothing was saved, and the
    person is asked to send it again, never a 500."""
    from pymongo.errors import PyMongoError
    db = isolated_app_database
    _seed(db)

    async def stepped_down(*args, **kwargs):
        raise PyMongoError("primary stepped down")
    monkeypatch.setattr(requests, "ensure_serial", stepped_down)
    sent = _ask(client, _trainer(), {"breed": "Arabian"})
    assert sent.status_code == 409 and sent.json()["detail"]["code"] == "identity_request_retry", sent.text
    assert db[requests.COLLECTION].count_documents({}) == 0


def _upload(client, chip, number="P-1"):
    uploaded = client.post("/api/horses/h_comet/passport", json={"passport_number": number, "microchip_number": chip},
                           headers=_admin())
    assert uploaded.status_code == 200, uploaded.text
    return uploaded.json()


def _owner_asked(db):
    return db.notifications.count_documents({"user_id": OWNER, "event_type": "horse_identity.requested"})


def test_a_passport_saved_again_tells_the_owner_about_its_request_if_its_first_send_never_did(client, isolated_app_database,
                                                                                         monkeypatch):
    """The first upload saved its request, and its notice never kept whether the owner was told (a lost answer, a
    restart). Saving the passport again finds that request and, once the first send has had time, tells the owner, as a
    resend does. Within that time the first send may still be telling, so it doesn't, and the uploader is told it isn't
    confirmed yet that the owner was told; once told, nothing is sent twice and nothing more is said."""
    from datetime import datetime, timedelta, timezone
    import routes.horses as horses_routes
    db = isolated_app_database
    _seed(db)
    first = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
    clock = [first]
    monkeypatch.setattr(horses_routes, "_now_utc", lambda: clock[0])   # the route's own clock, so CI's pace can't matter
    real = requests.notify_decider

    async def never_kept(db_, row, horse, *, now):
        return {}
    monkeypatch.setattr(requests, "notify_decider", never_kept)
    _upload(client, "222")
    monkeypatch.setattr(requests, "notify_decider", real)
    row = db[requests.COLLECTION].find_one({"source": "passport"}, {"_id": 0})
    assert row["updates"] == {"microchip_number": "222"} and not row.get("notification")
    clock[0] = first + timedelta(seconds=5)   # within the grace: the first send may still be telling
    within = _upload(client, "222", "P-2")
    assert within["identity_request"] == {"state": "unconfirmed"}
    assert _owner_asked(db) == 0 and not _row(db, row["id"]).get("notification")
    clock[0] = first + timedelta(minutes=1)   # past it
    assert "identity_request" not in _upload(client, "222", "P-3")
    assert _row(db, row["id"])["notification"]["state"] == "notified" and _owner_asked(db) == 1
    assert "identity_request" not in _upload(client, "222", "P-4")
    assert _owner_asked(db) == 1 and db[requests.COLLECTION].count_documents({}) == 1


def test_a_passport_with_another_number_than_the_uploaders_waiting_request_says_it_was_not_sent(client,
                                                                                               isolated_app_database):
    """The uploader asked the owner about microchip number 333 (the horse has 111), and that request is still waiting.
    A passport with 222 is recorded, but the owner is never asked about 222 while the first request stands, and the
    uploader is told so."""
    db = isolated_app_database
    _seed(db)
    assert "identity_request" not in _upload(client, "333")
    saved = _upload(client, "222", "P-2")
    assert saved["identity_request"] == {"state": "not_asked", "reason": "request_open"}
    assert db.horse_passports.find_one({"horse_id": "h_comet"})["microchip_number"] == "222"
    assert [r["updates"] for r in db[requests.COLLECTION].find({}, {"_id": 0})] == [{"microchip_number": "333"}]
    assert _owner_asked(db) == 1


def test_a_passport_whose_waiting_request_closed_meanwhile_asks_about_its_number(client, isolated_app_database,
                                                                                 monkeypatch):
    """The save met the uploader's own waiting request, which was decided or withdrawn before the upload read it: the
    passport's number is asked again, so it isn't lost."""
    from fastapi import HTTPException
    db = isolated_app_database
    _seed(db)
    real = requests.create
    tries = []

    async def open_then_closed(*args, **kwargs):
        tries.append(True)
        if len(tries) == 1:
            raise HTTPException(409, {"code": "identity_request_open", "message": "You already asked about this."})
        return await real(*args, **kwargs)
    monkeypatch.setattr(requests, "create", open_then_closed)
    assert "identity_request" not in _upload(client, "222")
    assert len(tries) == 2
    assert [r["updates"] for r in db[requests.COLLECTION].find({}, {"_id": 0})] == [{"microchip_number": "222"}]
    assert _owner_asked(db) == 1


def _merge(client):
    return client.post("/api/horses/h_twin/merge", json={"source_horse_id": "h_comet", "reason": "Entered twice"},
                       headers=_admin())


def test_a_merge_whose_serial_cannot_be_set_up_is_a_merge_not_saved(client, isolated_app_database, monkeypatch):
    from pymongo.errors import PyMongoError
    db = isolated_app_database
    _seed(db)
    _twin(db)

    async def stepped_down(*args, **kwargs):
        raise PyMongoError("primary stepped down")
    monkeypatch.setattr(requests, "ensure_serial", stepped_down)
    held = _merge(client)
    assert held.status_code == 409 and held.json()["detail"]["code"] == "horse_merge_retry", held.text
    assert db.horses.find_one({"id": "h_comet"}).get("lifecycle_state") != "merged"


def _editor_merge(client, request_id):
    """The merge as the screen's form sends it (/editor-commands/care_editor_reconcile/merge)."""
    from core.recovery_care_editors import SOURCE_VERSION
    source = client.get("/api/editor-sources/care_editor_reconcile", headers=_admin(), params={"subject_id": "h_twin"}).json()
    return client.post("/api/editor-commands/care_editor_reconcile/merge", headers=_admin(), json={
        "request_id": request_id, "context": {"subject_id": "h_twin", "record_id": None, "source_version": SOURCE_VERSION},
        "base_version": source["source_version"], "data": {"source_horse_id": "h_comet", "reason": "Entered twice"}})


def test_through_the_screens_editor_a_waiting_request_refuses_the_merge_before_a_receipt_is_held(client,
                                                                                                isolated_app_database):
    """As the form sends it: the refusal comes before the receipt is held (founder C91), so the form is left free, and
    once the request is withdrawn the same form merges and its receipt completes."""
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db)
    _twin(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    refused = _editor_merge(client, "merge-held-1")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected", refused.text
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    assert db.horses.find_one({"id": "h_comet"}).get("lifecycle_state") != "merged"
    assert client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer()).status_code == 200
    done = _editor_merge(client, "merge-held-2")
    assert done.status_code == 200, done.text
    assert [r["state"] for r in db[COMMAND_RECEIPTS].find({})] == ["completed"]
    assert db.horses.find_one({"id": "h_comet"})["lifecycle_state"] == "merged"


def test_with_identity_authority_off_a_request_left_waiting_still_holds_the_merge(client, isolated_app_database,
                                                                                 monkeypatch):
    """Saved while the switch was on, a request waiting on the profile still holds the merge once it's off: switching
    it off never lets a merge leave a request where nobody could decide or withdraw it. The screen's form is refused
    before its receipt is held, as with the switch on."""
    from core import hlc_features
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db)
    _twin(db)
    _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    monkeypatch.setenv(hlc_features.ENV_VAR, "")
    refused = _editor_merge(client, "merge-off-1")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected", refused.text
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    held = _merge(client)
    assert held.status_code == 409 and held.json()["detail"]["code"] == "horse_merge_identity_request_open", held.text
    # Nobody can decide or withdraw it while the switch is off, so the refusal never says to.
    assert held.json()["detail"]["message"] == ("This profile has a change request waiting for the owner. Keep that "
                                                "profile instead: change requests are switched off here, so it can't be "
                                                "decided or withdrawn until they're back on.")
    assert db.horses.find_one({"id": "h_comet"}).get("lifecycle_state") != "merged"


@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_request_saved_after_the_merges_first_check_is_found_by_its_transaction(client, isolated_app_database,
                                                                                 monkeypatch, switch):
    """A request commits after the merge's first check and before its transaction: the transaction finds it and refuses,
    with the identity switch on or off, and its bump of the profile's serial is undone with it."""
    from core import hlc_features
    db = isolated_app_database
    _seed(db)
    _twin(db)
    if switch == "off":
        monkeypatch.setenv(hlc_features.ENV_VAR, "")
    real = requests.ensure_serial

    async def a_request_saves_meanwhile(db_, horse_id):
        db[requests.COLLECTION].insert_one({"id": "hir_meanwhile", "barn_id": BARN, "horse_id": "h_comet",
                                            "status": requests.PENDING, "fields": ["breed"], "requester_user_id": TRAINER})
        return await real(db_, horse_id)
    monkeypatch.setattr(requests, "ensure_serial", a_request_saves_meanwhile)
    before = _serial(db)
    held = _merge(client)
    assert held.status_code == 409 and held.json()["detail"]["code"] == "horse_merge_identity_request_open", held.text
    assert db.horses.find_one({"id": "h_comet"}).get("lifecycle_state") != "merged"
    assert _serial(db) == before


def test_two_sends_that_meet_before_the_first_is_safely_saved_ask_to_be_sent_again():
    """Two sends of one operation id meet on the unique index while the first's save isn't yet held by a majority: the
    replay read finds nothing it can trust, so the person is told it may not have been saved and to send it again (it
    won't be asked twice), never a 500."""
    from fastapi import HTTPException
    # the replay check, the replay in the save's transaction, the horse there, the already-asked check, the replay
    # after the clash (nothing a majority holds yet)
    with pytest.raises(HTTPException) as refused:
        _create(_fake_db([None, None, {"profile_version": 3}, None, None]))
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "identity_request_unknown"


def test_an_identity_change_whose_serial_cannot_be_set_up_is_a_change_not_saved(client, isolated_app_database,
                                                                                monkeypatch):
    from pymongo.errors import PyMongoError
    db = isolated_app_database
    _seed(db)

    async def stepped_down(*args, **kwargs):
        raise PyMongoError("primary stepped down")
    monkeypatch.setattr(requests, "ensure_serial", stepped_down)
    view = client.get(f"{URL}/authority", headers=_owner()).json()
    edited = client.post(f"{URL}/edit", json={"version": view["version"], "updates": {"breed": "Thoroughbred"},
                                              "note": "Checked the registry papers"}, headers=_owner())
    assert edited.status_code == 409 and edited.json()["detail"]["code"] == "horse_correction_retry", edited.text
    assert db.horses.find_one({"id": "h_comet"})["breed"] != "Thoroughbred"
    assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 0


def test_two_sends_that_meet_and_cannot_read_the_first_back_ask_to_be_sent_again():
    """Two sends of one operation id meet on the unique index, and reading the first back fails (a primary stepping
    down): it may have been saved, so the person is told so and to send it again, never a 500."""
    from fastapi import HTTPException
    from pymongo.errors import PyMongoError
    with pytest.raises(HTTPException) as refused:
        _create(_fake_db([None, None, {"profile_version": 3}, None, PyMongoError("primary stepped down")]))
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "identity_request_unknown"


def test_a_passport_answers_with_what_this_upload_saved_even_if_another_saved_since(client, isolated_app_database,
                                                                                    monkeypatch):
    """Another upload saves a different passport while this one asks the owner about its number: this upload's answer
    is the passport it saved, with its own word about its own number, never the other upload's passport."""
    db = isolated_app_database
    _seed(db)
    real = requests.create

    async def another_upload_saves_meanwhile(*args, **kwargs):
        db.horse_passports.update_one({"horse_id": "h_comet"}, {"$set": {"passport_number": "P-B", "microchip_number": "333"}})
        return await real(*args, **kwargs)
    monkeypatch.setattr(requests, "create", another_upload_saves_meanwhile)
    answer = _upload(client, "222", "P-A")
    assert (answer["passport_number"], answer["microchip_number"]) == ("P-A", "222")
    assert answer["id"] == db.horse_passports.find_one({"horse_id": "h_comet"})["id"]
