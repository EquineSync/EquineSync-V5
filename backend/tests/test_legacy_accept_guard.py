"""The lead, 17 Nov 2026 (the reverse of #1554's race). The legacy acceptance (POST /horse-transfers/{id}/accept with
staged_transfers off; off in production since 16 Nov 11:07:45Z, the live path before then) read the horse, then wrote
the new owner with no check and apart from its request row. A management "completed" transfer landing in between was
overwritten, and the request row named as the earlier owner (from_owner_people) someone the acceptance never replaced.

Now the request row, the archive and the owner write are one transaction, and the write holds only while the horse's
barn and owner fields are as read, plus ownership_transfer_last_id, as the staged path's _horse_guard and #1554 do. The
loser is refused (409 horse_ownership_changed), and the request stays open.

Also the lead's decision (a): a finished transfer's from_owner_people is read by plain membership. A raw owner-record
id, recorded after a failed lookup, matches nobody (fail closed), never the person behind that record today.
Real app and Mongo.
"""
from __future__ import annotations

import pytest

from test_c103_minor_owner_writes import BARN, _headers, _person, _seed, _transfer


def _accept(client, transfer_id):
    return client.post(f"/api/horse-transfers/{transfer_id}/accept", headers=_headers("buyer"),
                       json={"request_id": f"guard-accept-{transfer_id}"[:60]})


def test_an_acceptance_refuses_when_the_owner_changed_since_it_read_the_horse(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    from core import leasee_grants
    real, raced = leasee_grants.people_behind, []

    async def lookup(mdb, owner_ids):
        if "adult" in owner_ids and not raced:   # the acceptance's read of the earlier owners: a management transfer lands
            raced.append(True)
            db.horses.update_one({"id": "h_adult"}, {"$set": {
                "owner_id": "rec_other", "primary_owner_id": "rec_other", "secondary_owner_ids": [],
                "ownership_transfer_last_id": "management_transfer"}, "$unset": {"owner_user_id": "", "owner_user_ids": ""}})
        return await real(mdb, owner_ids)

    monkeypatch.setattr(leasee_grants, "people_behind", lookup)
    refused = _accept(client, row["id"])
    assert raced and refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "horse_ownership_changed"
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})
    assert (horse["owner_id"], horse["ownership_transfer_last_id"]) == ("rec_other", "management_transfer")
    after = db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})
    assert after["status"] == row["status"] and "from_owner_people" not in after and "archive_id" not in after
    assert db.horse_transfer_archives.count_documents({"transfer_id": row["id"]}) == 0


def test_an_acceptance_with_no_race_still_writes_the_owner_and_its_row(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    done = _accept(client, row["id"])
    assert done.status_code == 200, done.text
    after = db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})
    assert (after["status"], horse["owner_id"], horse["ownership_transfer_last_id"]) == ("accepted", "buyer", row["id"])
    assert after["acceptance_effects"] == "done"
    assert db.audit_log.count_documents({"action": "horse_transfer.accepted", "resource_id": row["id"]}) == 1
    assert db.horse_transfer_archives.count_documents({"transfer_id": row["id"]}) == 1


def test_a_raw_owner_record_id_in_the_list_matches_nobody(client, isolated_app_database):
    """The lead's (a): read by plain membership, so a co-owner behind a record recorded raw is not shown the finished
    transfer (fail closed), while a person recorded by their account is."""
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("co", minor_status="adult"))
    db.owners.insert_one({"id": "rec_co", "barn_id": BARN, "name": "Co Owner", "user_id": "co"})
    db.horse_transfer_requests.insert_one({
        "id": "t_raw", "horse_id": "h_adult", "source_barn_id": BARN, "status": "accepted", "to_owner_user_id": "buyer",
        "from_owner_user_id": "adult", "created_by_user_id": "adult", "categories": [],
        "from_owner_people": ["adult", "rec_co"]})   # what a failed lookup records: the ids as they stood
    assert client.get("/api/horse-transfers/t_raw", headers=_headers("adult")).status_code == 200
    assert client.get("/api/horse-transfers/t_raw", headers=_headers("co")).status_code == 404


def test_an_archive_that_cannot_be_written_leaves_the_request_and_horse_unchanged(client, isolated_app_database, monkeypatch):
    """One transaction: the request row is claimed first, so a failure after it must roll the claim back too."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import OperationFailure
    real = AsyncIOMotorCollection.insert_one

    async def refusing(self, document, *args, **kwargs):
        if self.name == "horse_transfer_archives":
            raise OperationFailure("the archive could not be written", code=2)
        return await real(self, document, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", refusing)
    refused = _accept(client, row["id"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_transfer_retry", refused.text
    after = db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})
    assert after["status"] == row["status"] and "archive_id" not in after
    assert db.horses.find_one({"id": "h_adult"}, {"_id": 0})["owner_id"] != "buyer"


def _commit_outcome_unknown(monkeypatch, *, committed):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    real = AsyncIOMotorClientSession.with_transaction

    async def unknown(self, callback, *args, **kwargs):
        if committed:
            await real(self, callback, *args, **kwargs)
        error = OperationFailure("commit outcome unknown", code=50)
        error._add_error_label("UnknownTransactionCommitResult")
        raise error

    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", unknown)


def test_an_unknown_commit_that_did_land_finishes_the_acceptance(client, isolated_app_database, monkeypatch):
    """The request row, archive and owner write are one transaction, so the row says whether it landed."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    _commit_outcome_unknown(monkeypatch, committed=True)
    done = _accept(client, row["id"])
    assert done.status_code == 200, done.text
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})
    assert (horse["owner_id"], horse["ownership_transfer_last_id"]) == ("buyer", row["id"])
    assert db.horse_transfer_archives.count_documents({"transfer_id": row["id"]}) == 1


def test_an_unknown_commit_with_no_accepted_row_yet_stays_unknown(client, isolated_app_database, monkeypatch):
    """As #1554 (CodeRabbit): an unaccepted row is no proof the commit failed, so the answer never says it wasn't."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    _commit_outcome_unknown(monkeypatch, committed=False)
    unsure = _accept(client, row["id"])
    assert unsure.status_code == 409, unsure.text
    assert unsure.json()["detail"] == {**unsure.json()["detail"], "code": "horse_transfer_outcome_unknown", "transfer_id": row["id"]}
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["status"] == row["status"]
    assert db.horse_transfer_archives.count_documents({"transfer_id": row["id"]}) == 0


def test_accepting_again_after_a_late_landing_is_refused(client, isolated_app_database, monkeypatch):
    """The commit lands but the check reads first: unknown. Accepting again then finds the request no longer open, so
    the owner is not written twice, and it runs the steps the first answer skipped: the list, the audit row (CodeRabbit
    on #1560), as it already finished the hold and the notices."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    db.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["buyer"]}})
    from motor.motor_asyncio import AsyncIOMotorClientSession, AsyncIOMotorCollection
    real_tx, real_find, late = AsyncIOMotorClientSession.with_transaction, AsyncIOMotorCollection.find_one, []
    _commit_outcome_unknown(monkeypatch, committed=True)

    async def not_yet(self, query=None, *args, **kwargs):
        if self.name == "horse_transfer_requests" and isinstance(query, dict) and query.get("status") == "accepted" and not late:
            late.append(True)
            return None   # the majority read predates the commit
        return await real_find(self, query, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", not_yet)
    unsure = _accept(client, row["id"])
    assert late and unsure.json()["detail"]["code"] == "horse_transfer_outcome_unknown", unsure.text
    landed = db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})
    assert (landed["status"], landed["acceptance_effects"]) == ("accepted", "due")
    assert db.audit_log.count_documents({"action": "horse_transfer.accepted", "resource_id": row["id"]}) == 0
    assert "buyer" in db.horses.find_one({"id": "h_adult"}, {"_id": 0})["removed_custodian_user_ids"]
    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", real_tx)   # the network is back
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", real_find)
    again = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("buyer"),
                        json={"request_id": f"guard-again-{row['id']}"[:60]})
    assert again.status_code == 409, again.text
    assert db.horse_transfer_archives.count_documents({"transfer_id": row["id"]}) == 1
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["acceptance_effects"] == "done"
    assert db.audit_log.count_documents({"action": "horse_transfer.accepted", "resource_id": row["id"]}) == 1
    assert "buyer" not in (db.horses.find_one({"id": "h_adult"}, {"_id": 0}).get("removed_custodian_user_ids") or [])
    third = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("buyer"),
                        json={"request_id": f"guard-third-{row['id']}"[:60]})
    assert third.status_code == 409   # once done, a further retry runs nothing again
    assert db.audit_log.count_documents({"action": "horse_transfer.accepted", "resource_id": row["id"]}) == 1


def test_an_unknown_commit_whose_check_also_fails_stays_unknown(client, isolated_app_database, monkeypatch):
    """As #1554: a failing follow-up read is still unknown, with the transfer id, not a server error."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    _commit_outcome_unknown(monkeypatch, committed=False)
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import AutoReconnect
    real_find = AsyncIOMotorCollection.find_one

    async def unreachable(self, query=None, *args, **kwargs):
        if self.name == "horse_transfer_requests" and isinstance(query, dict) and query.get("status") == "accepted":
            raise AutoReconnect("primary stepped down")
        return await real_find(self, query, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", unreachable)
    unsure = _accept(client, row["id"])
    assert unsure.status_code == 409, unsure.text
    assert unsure.json()["detail"]["code"] == "horse_transfer_outcome_unknown"
    assert unsure.json()["detail"]["transfer_id"] == row["id"]


@pytest.mark.parametrize("change", [
    {"barn_id": "barn_elsewhere"},
    {"owner_id": "rec_other"},
    {"primary_owner_id": "rec_other"},
    {"owner_user_id": "someone_else"},
    {"secondary_owner_ids": ["rec_other"]},
    {"owner_user_ids": ["someone_else"]},
    {"ownership_transfer_last_id": "same_owner_transfer"},   # a same-owner transfer lands: only the stamp moves
], ids=["barn_id", "owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids",
        "last_transfer_id"])
def test_each_guarded_field_alone_refuses(client, isolated_app_database, monkeypatch, change):
    """As #1554's mutants (the lead, 17 Nov): each field in the guard counts on its own, not only all of them together."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    from core import leasee_grants
    real, raced = leasee_grants.people_behind, []

    async def lookup(mdb, owner_ids):
        if "adult" in owner_ids and not raced:
            raced.append(True)
            db.horses.update_one({"id": "h_adult"}, {"$set": change})
        return await real(mdb, owner_ids)

    monkeypatch.setattr(leasee_grants, "people_behind", lookup)
    refused = _accept(client, row["id"])
    assert raced and refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "horse_ownership_changed"
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["status"] == row["status"]
    assert db.horse_transfer_archives.count_documents({"transfer_id": row["id"]}) == 0


def test_a_commit_that_fails_after_the_writes_leaves_nothing(client, isolated_app_database, monkeypatch):
    """All three writes ran, then the transaction did not commit: none may stand, so each is in the session."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    owner_before = db.horses.find_one({"id": "h_adult"}, {"_id": 0}).get("owner_id")
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure

    async def aborted(self, callback, *args, **kwargs):
        self.start_transaction()
        await callback(self)
        await self.abort_transaction()
        raise OperationFailure("the commit failed", code=2)

    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", aborted)
    refused = _accept(client, row["id"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_transfer_retry", refused.text
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["status"] == row["status"]
    assert db.horse_transfer_archives.count_documents({"transfer_id": row["id"]}) == 0
    assert db.horses.find_one({"id": "h_adult"}, {"_id": 0}).get("owner_id") == owner_before


def _accepted_then(db, client, **left):
    """An accepted transfer whose steps are left as given, as a late landing or a pass that died leaves them."""
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    assert _accept(client, row["id"]).status_code == 200
    db.horse_transfer_requests.update_one({"id": row["id"]}, {"$set": left})
    return row["id"]


def _audit_rows(db, tid):
    return db.audit_log.count_documents({"action": "horse_transfer.accepted", "resource_id": tid})


def _retry(client, tid, n="r"):
    return client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"),
                       json={"request_id": f"guard-{n}-{tid}"[:60]})


def test_a_failing_step_hands_its_claim_back_and_a_retry_finishes(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1560: "done" only after the steps ran. A step that fails hands the claim back (due), so the new
    owner's retry runs them, and the audit row is still written once. The transfer committed, so the acceptance
    still answers that it did."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    from core import horse_scope
    real, failed = horse_scope.take_off_the_list, []

    async def failing_once(*args, **kwargs):
        if not failed:
            failed.append(True)
            raise RuntimeError("the list could not be written")
        return await real(*args, **kwargs)

    monkeypatch.setattr(horse_scope, "take_off_the_list", failing_once)
    assert _accept(client, row["id"]).status_code == 200
    after = db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})
    assert (after["status"], after["acceptance_effects"]) == ("accepted", "due") and _audit_rows(db, row["id"]) == 0
    assert _retry(client, row["id"]).status_code == 409
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["acceptance_effects"] == "done"
    assert _audit_rows(db, row["id"]) == 1


def test_a_stale_running_claim_is_taken_over_and_a_fresh_one_is_not(client, isolated_app_database):
    """A pass that died leaves "running": after ten minutes a retry takes it over; the audit row it may already have
    written is not written again. A fresh claim belongs to the pass still running it."""
    db = isolated_app_database
    from datetime import datetime, timedelta, timezone
    fresh = datetime.now(timezone.utc).isoformat()
    tid = _accepted_then(db, client, acceptance_effects="running", acceptance_effects_claimed_at=fresh)
    assert _retry(client, tid, "a").status_code == 409
    assert db.horse_transfer_requests.find_one({"id": tid}, {"_id": 0})["acceptance_effects"] == "running"
    old = (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()
    db.horse_transfer_requests.update_one({"id": tid}, {"$set": {"acceptance_effects_claimed_at": old}})
    assert _retry(client, tid, "b").status_code == 409
    assert db.horse_transfer_requests.find_one({"id": tid}, {"_id": 0})["acceptance_effects"] == "done"
    assert _audit_rows(db, tid) == 1


def test_a_retry_carries_the_care_ledger_step_for_a_move_between_barns(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1560: a late landing across barns leaves the Care Ledger step due as well; the retry runs it."""
    db = isolated_app_database
    tid = _accepted_then(db, client, acceptance_effects="due", arrived_from_barn_id="barn_before")
    from core import care_ledger_turnout
    moved = []

    async def spy(mdb, horse_id):
        moved.append(horse_id)

    monkeypatch.setattr(care_ledger_turnout, "horse_moved", spy)
    assert _retry(client, tid).status_code == 409
    assert moved == ["h_adult"]
    assert db.horse_transfer_requests.find_one({"id": tid}, {"_id": 0})["acceptance_effects"] == "done"
    assert _audit_rows(db, tid) == 1   # the acceptance wrote it; the retry does not write it twice


def test_a_late_retry_never_lifts_a_fence_a_later_owner_set(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1560 (TOCTOU): the retry checks this transfer is the horse's latest, then takes the new owner off
    the removed list. A later transfer landing in between, whose owner removed this person, keeps its fence: the pull
    itself matches this transfer as the latest."""
    db = isolated_app_database
    tid = _accepted_then(db, client, acceptance_effects="due")
    db.horses.update_one({"id": "h_adult"}, {"$set": {"removed_custodian_user_ids": ["buyer"]}})
    from core import leasee_grants
    real, raced = leasee_grants.people_behind, []

    async def lookup(mdb, ids):
        if ids == ["buyer"] and not raced:   # inside take_off_the_list, after the retry's latest check
            raced.append(True)
            db.horses.update_one({"id": "h_adult"}, {"$set": {"ownership_transfer_last_id": "later_transfer"}})
        return await real(mdb, ids)

    monkeypatch.setattr(leasee_grants, "people_behind", lookup)
    assert _retry(client, tid).status_code == 409
    assert raced and "buyer" in db.horses.find_one({"id": "h_adult"}, {"_id": 0})["removed_custodian_user_ids"]


def test_a_lost_audit_row_is_seen_and_written_on_the_retry(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1560: the best-effort audit writer swallows a failed insert, which would leave the steps "done"
    with no audit row. The acceptance requires it, so a failed insert keeps the steps due and the retry writes it."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import OperationFailure
    real, failed = AsyncIOMotorCollection.insert_one, []

    async def losing_once(self, document, *args, **kwargs):
        if self.name == "audit_log" and document.get("action") == "horse_transfer.accepted" and not failed:
            failed.append(True)
            raise OperationFailure("the audit row could not be written", code=2)
        return await real(self, document, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", losing_once)
    assert _accept(client, row["id"]).status_code == 200
    after = db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})
    assert failed and (after["status"], after["acceptance_effects"]) == ("accepted", "due") and _audit_rows(db, row["id"]) == 0
    assert _retry(client, row["id"]).status_code == 409
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["acceptance_effects"] == "done"
    assert _audit_rows(db, row["id"]) == 1


def test_the_audit_row_is_still_owed_after_a_later_transfer(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1560: a later transfer doesn't cancel this one's required audit row. The Care Ledger move, which
    belongs to the horse's latest move, is left to that one."""
    db = isolated_app_database
    tid = _accepted_then(db, client, acceptance_effects="due", arrived_from_barn_id="barn_before")
    db.audit_log.delete_many({"action": "horse_transfer.accepted", "resource_id": tid})   # its row was lost
    db.horses.update_one({"id": "h_adult"}, {"$set": {"ownership_transfer_last_id": "later_transfer"}})
    from core import care_ledger_turnout
    moved = []

    async def spy(mdb, horse_id):
        moved.append(horse_id)

    monkeypatch.setattr(care_ledger_turnout, "horse_moved", spy)
    assert _retry(client, tid).status_code == 409
    assert _audit_rows(db, tid) == 1 and moved == []
    assert db.horse_transfer_requests.find_one({"id": tid}, {"_id": 0})["acceptance_effects"] == "done"


def _bookkeeping_fails_once(monkeypatch, marker):
    """The claim's own write setting acceptance_effects to `marker` fails once, as in a database outage."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import AutoReconnect
    real, failed = AsyncIOMotorCollection.update_one, []

    async def failing(self, query, update, *args, **kwargs):
        if (self.name == "horse_transfer_requests" and not failed
                and update.get("$set") == {"acceptance_effects": marker}):   # the claim's own write, not the acceptance
            failed.append(True)
            raise AutoReconnect("the database went away")
        return await real(self, query, update, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", failing)
    return failed


def _make_stale(db, tid):
    from datetime import datetime, timedelta, timezone
    db.horse_transfer_requests.update_one({"id": tid}, {"$set": {
        "acceptance_effects_claimed_at": (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()}})


def test_a_failing_hand_back_still_answers_accepted_and_the_takeover_finishes(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1560: a step fails and so does handing the claim back. The acceptance still answers that it
    committed; the claim stays running, and after ten minutes a retry takes it over and finishes."""
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    from core import horse_scope
    real_list, step_failed = horse_scope.take_off_the_list, []

    async def failing_once(*args, **kwargs):
        if not step_failed:
            step_failed.append(True)
            raise RuntimeError("the list could not be written")
        return await real_list(*args, **kwargs)

    monkeypatch.setattr(horse_scope, "take_off_the_list", failing_once)
    hand_back_failed = _bookkeeping_fails_once(monkeypatch, "due")
    assert _accept(client, row["id"]).status_code == 200
    assert step_failed and hand_back_failed
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["acceptance_effects"] == "running"
    _make_stale(db, row["id"])
    assert _retry(client, row["id"]).status_code == 409
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["acceptance_effects"] == "done"
    assert _audit_rows(db, row["id"]) == 1


def test_a_failing_done_write_still_answers_accepted_and_a_takeover_repeats_nothing_twice(client, isolated_app_database,
                                                                                          monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    done_failed = _bookkeeping_fails_once(monkeypatch, "done")
    assert _accept(client, row["id"]).status_code == 200
    assert done_failed and _audit_rows(db, row["id"]) == 1
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["acceptance_effects"] == "running"
    _make_stale(db, row["id"])
    assert _retry(client, row["id"]).status_code == 409
    assert db.horse_transfer_requests.find_one({"id": row["id"]}, {"_id": 0})["acceptance_effects"] == "done"
    assert _audit_rows(db, row["id"]) == 1
