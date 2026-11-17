"""The lead, 16 Nov 2026 (from CodeRabbit on #1548): two management "completed" transfers of one horse at once
(POST /horses/{id}/transfer). Each reads the horse as it was, then writes the new owner. Without a guard, the second
replaces the first's owner and records the owner both read as the earlier one, so its from_owner_id and
from_owner_people name someone it never replaced.

Now the owner write holds only while the horse's owner fields are still as read, and it lands in one transaction with
the transfer's row. The second is refused (409 horse_ownership_changed) and leaves nothing behind. A "pending" or
"approved" note changes no owner, so it is not guarded. Real app and Mongo.
"""
from __future__ import annotations

import pytest

from core import hlc_features
from test_ff06_r002_identity_requests import BARN, OWNER, _admin, _seed

URL = "/api/horses/h_comet/transfer"


@pytest.fixture(autouse=True)
def staged_transfers_off(monkeypatch):
    """A "completed" management transfer is refused while staged_transfers is on (FF-07-R005)."""
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)


def _world(db):
    _seed(db)
    db.owners.insert_many([{"id": "rec_new", "barn_id": BARN, "full_name": "Nell New"},
                           {"id": "rec_other", "barn_id": BARN, "full_name": "Otto Other"}])


def _transfer(client, status="completed", to="rec_new"):
    return client.post(URL, json={"to_owner_id": to, "transfer_status": status, "reason": "Sold"}, headers=_admin())


def _another_transfer_lands_after_the_read(db, monkeypatch):
    """Between this transfer's read of the horse and its write, another one completes: the horse now has rec_other."""
    from core import leasee_grants
    real, raced = leasee_grants.people_behind, []

    async def lookup(mdb, owner_ids):
        if OWNER in owner_ids and not raced:   # the route's read of the earlier owners: the other transfer commits now
            raced.append(True)
            db.horses.update_one({"id": "h_comet"}, {"$set": {
                "owner_id": "rec_other", "primary_owner_id": "rec_other", "secondary_owner_ids": [],
                "ownership_transfer_last_id": "other_transfer"}, "$unset": {"owner_user_id": "", "owner_user_ids": ""}})
        return await real(mdb, owner_ids)

    monkeypatch.setattr(leasee_grants, "people_behind", lookup)
    return raced


def test_a_completed_transfer_refuses_when_the_owner_changed_since_it_read_the_horse(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    raced = _another_transfer_lands_after_the_read(db, monkeypatch)
    refused = _transfer(client)
    assert raced and refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "horse_ownership_changed"
    horse = db.horses.find_one({"id": "h_comet"}, {"_id": 0})
    assert (horse["owner_id"], horse["ownership_transfer_last_id"]) == ("rec_other", "other_transfer")   # the other stands
    assert db.horse_transfers.count_documents({"horse_id": "h_comet"}) == 0   # no row naming an owner it never replaced
    assert db.horse_transfer_archives.count_documents({"horse_id": "h_comet"}) == 0
    assert db.horse_lifecycle_events.count_documents({"horse_id": "h_comet", "event_type": "horse.transfer_completed"}) == 0


def test_a_completed_transfer_with_no_race_writes_the_owner_and_its_row_together(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    done = _transfer(client)
    assert done.status_code == 200, done.text
    row = db.horse_transfers.find_one({"id": done.json()["id"]}, {"_id": 0})
    horse = db.horses.find_one({"id": "h_comet"}, {"_id": 0})
    assert (horse["owner_id"], horse["ownership_transfer_last_id"]) == ("rec_new", row["id"])
    assert (row["from_owner_id"], row["status"]) == (OWNER, "completed")


def test_a_pending_note_is_not_guarded(client, isolated_app_database, monkeypatch):
    """A note changes no owner, so an owner change meanwhile doesn't stop it."""
    db = isolated_app_database
    _world(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"owner_id": "rec_other"}})
    noted = _transfer(client, status="pending")
    assert noted.status_code == 200, noted.text
    assert db.horses.find_one({"id": "h_comet"}, {"_id": 0})["pending_owner_id"] == "rec_new"


def test_a_row_that_cannot_be_written_leaves_the_owner_unchanged(client, isolated_app_database, monkeypatch):
    """One transaction: when the row can't be written after the owner write, neither lands, and the caller is asked to
    try again."""
    db = isolated_app_database
    _world(db)
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import OperationFailure
    real = AsyncIOMotorCollection.insert_one

    async def refusing(self, document, *args, **kwargs):
        if self.name == "horse_transfers":
            raise OperationFailure("the row could not be written", code=2)
        return await real(self, document, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", refusing)
    refused = _transfer(client)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "horse_transfer_retry"
    horse = db.horses.find_one({"id": "h_comet"}, {"_id": 0})
    assert horse["owner_id"] == OWNER and "ownership_transfer_last_id" not in horse   # the owner write rolled back


def _commit_outcome_unknown(monkeypatch, *, committed):
    """The transaction's commit answers "unknown" (a failover mid-commit), after committing or before."""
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


def test_an_unknown_commit_that_did_land_finishes_the_transfer(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1554: the row and the owner write are one transaction, so the row says whether it landed. When it
    did, the rest (archive, grant hold, history) is done too, not left half applied."""
    db = isolated_app_database
    _world(db)
    _commit_outcome_unknown(monkeypatch, committed=True)
    done = _transfer(client)
    assert done.status_code == 200, done.text
    tid = done.json()["id"]
    assert db.horses.find_one({"id": "h_comet"}, {"_id": 0})["ownership_transfer_last_id"] == tid
    assert db.horse_transfer_archives.count_documents({"transfer_id": tid}) == 1
    assert db.horse_lifecycle_events.count_documents({"horse_id": "h_comet", "event_type": "horse.transfer_completed"}) == 1


def test_an_unknown_commit_with_no_row_yet_stays_unknown(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1554: an absent row is not proof the commit failed, so the answer never says it was not
    recorded. It names the transfer, and says to check the owner first."""
    db = isolated_app_database
    _world(db)
    _commit_outcome_unknown(monkeypatch, committed=False)
    unsure = _transfer(client)
    assert unsure.status_code == 409, unsure.text
    detail = unsure.json()["detail"]
    assert detail["code"] == "horse_transfer_outcome_unknown" and detail["transfer_id"]
    assert "not recorded" not in detail["message"]
    assert db.horses.find_one({"id": "h_comet"}, {"_id": 0})["owner_id"] == OWNER
    assert db.horse_transfers.count_documents({"horse_id": "h_comet"}) == 0


def test_an_unknown_commit_whose_row_shows_up_late_is_named_by_its_own_id(client, isolated_app_database, monkeypatch):
    """The commit lands, but the check reads before it is visible: the answer is unknown and names that very transfer,
    so it can be found. (A fresh attempt from the horse as it was is refused by the as-read guard, tested above.)"""
    db = isolated_app_database
    _world(db)
    _commit_outcome_unknown(monkeypatch, committed=True)
    from motor.motor_asyncio import AsyncIOMotorCollection
    real_find = AsyncIOMotorCollection.find_one

    async def not_yet(self, *args, **kwargs):
        if self.name == "horse_transfers":
            return None   # the majority read predates the commit
        return await real_find(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", not_yet)
    unsure = _transfer(client)
    assert unsure.status_code == 409 and unsure.json()["detail"]["code"] == "horse_transfer_outcome_unknown", unsure.text
    landed = db.horse_transfers.find_one({"horse_id": "h_comet"}, {"_id": 0})
    assert landed and unsure.json()["detail"]["transfer_id"] == landed["id"]
    assert db.horses.find_one({"id": "h_comet"}, {"_id": 0})["ownership_transfer_last_id"] == landed["id"]


def test_an_unknown_commit_whose_check_also_fails_stays_unknown(client, isolated_app_database, monkeypatch):
    """Delta review: the failover behind an unknown commit can fail the follow-up read too. That is still unknown,
    with the transfer id, not a server error."""
    db = isolated_app_database
    _world(db)
    _commit_outcome_unknown(monkeypatch, committed=False)
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import AutoReconnect
    real_find = AsyncIOMotorCollection.find_one

    async def unreachable(self, *args, **kwargs):
        if self.name == "horse_transfers":
            raise AutoReconnect("primary stepped down")
        return await real_find(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", unreachable)
    unsure = _transfer(client)
    assert unsure.status_code == 409, unsure.text
    assert unsure.json()["detail"]["code"] == "horse_transfer_outcome_unknown" and unsure.json()["detail"]["transfer_id"]


@pytest.mark.parametrize("change", [
    {"owner_id": "rec_other"},
    {"primary_owner_id": "rec_other"},
    {"owner_user_id": "someone_else"},
    {"secondary_owner_ids": ["rec_other"]},
    {"owner_user_ids": ["someone_else"]},
    {"ownership_transfer_last_id": "same_owner_transfer"},   # a same-owner transfer (#1343) lands: only the stamp moves
], ids=["owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids", "last_transfer_id"])
def test_each_guarded_field_alone_refuses(client, isolated_app_database, monkeypatch, change):
    """The lead's mutants (17 Nov): each field in the guard counts on its own, not only all of them together."""
    db = isolated_app_database
    _world(db)
    from core import leasee_grants
    real, raced = leasee_grants.people_behind, []

    async def lookup(mdb, owner_ids):
        if OWNER in owner_ids and not raced:
            raced.append(True)
            db.horses.update_one({"id": "h_comet"}, {"$set": change})
        return await real(mdb, owner_ids)

    monkeypatch.setattr(leasee_grants, "people_behind", lookup)
    refused = _transfer(client)
    assert raced and refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "horse_ownership_changed"
    assert db.horse_transfers.count_documents({"horse_id": "h_comet"}) == 0


def test_a_commit_that_fails_after_the_writes_leaves_no_row(client, isolated_app_database, monkeypatch):
    """The lead's mutants: both writes ran, then the transaction did not commit. Neither may stand, so the row must be
    written in the session, not beside it."""
    db = isolated_app_database
    _world(db)
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure

    async def aborted(self, callback, *args, **kwargs):
        self.start_transaction()
        await callback(self)
        await self.abort_transaction()
        raise OperationFailure("the commit failed", code=2)

    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", aborted)
    refused = _transfer(client)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_transfer_retry", refused.text
    assert db.horses.find_one({"id": "h_comet"}, {"_id": 0})["owner_id"] == OWNER
    assert db.horse_transfers.count_documents({"horse_id": "h_comet"}) == 0


def test_a_later_transfer_landing_before_the_list_pull_keeps_its_fence(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1560, the lead 17 Nov (live path): after the guarded commit, the new owner comes off the horse's
    removed list in a separate write. A later transfer landing in between, whose owner removed that person, keeps its
    fence: the pull matches this transfer as the horse's latest, in the same write."""
    db = isolated_app_database
    _world(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"removed_custodian_user_ids": ["rec_new"]}})
    from core import leasee_grants
    real, raced = leasee_grants.people_behind, []

    async def lookup(mdb, ids):
        committed = (db.horses.find_one({"id": "h_comet"}, {"_id": 0}) or {}).get("ownership_transfer_last_id")
        if list(ids) == ["rec_new"] and committed and not raced:   # inside take_off_the_list: this transfer committed
            raced.append(committed)
            db.horses.update_one({"id": "h_comet"}, {"$set": {"ownership_transfer_last_id": "later_transfer"}})
        return await real(mdb, ids)

    monkeypatch.setattr(leasee_grants, "people_behind", lookup)
    done = _transfer(client)
    assert done.status_code == 200, done.text
    assert raced == [done.json()["id"]]   # the later transfer landed after this one's commit, before its pull
    assert "rec_new" in db.horses.find_one({"id": "h_comet"}, {"_id": 0})["removed_custodian_user_ids"]


def test_with_no_race_the_new_owner_comes_off_the_list(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"removed_custodian_user_ids": ["rec_new"]}})
    assert _transfer(client).status_code == 200
    assert "rec_new" not in (db.horses.find_one({"id": "h_comet"}, {"_id": 0}).get("removed_custodian_user_ids") or [])
