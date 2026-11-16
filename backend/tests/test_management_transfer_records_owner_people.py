"""The lead, 16 Nov 2026 (for comms-files-reports' F5a): a management "completed" transfer (POST /horses/{id}/transfer)
records who owned the horse before it, as the staged and legacy acceptances do (from_owner_people: everyone behind the
owner fields at the moment of transfer, through leasee_grants.people_behind). F5a's before-sale fence exempts them, so
a co-owner who becomes the sole owner is not fenced from what they could read the day before. Unswitched: it records
one more field, going forward; older rows stay without it and F5a treats them as fenced.

The field is for the record only: the route's answer and the lifecycle event's payload stay as they were, so the
earlier owners' account ids reach nobody new. Real app and Mongo.
"""
from __future__ import annotations

import pytest

from core import hlc_features
from test_ff06_r002_identity_requests import BARN, OWNER, _admin, _seed

URL = "/api/horses/h_comet/transfer"
CO_PERSON = "fop_co_person"


@pytest.fixture(autouse=True)
def staged_transfers_off(monkeypatch):
    """A "completed" management transfer is refused while staged_transfers is on (FF-07-R005), so these run with it off,
    as production did until 16 Nov 2026 11:07:45Z and as earlier rows were written."""
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)


def _world(db):
    _seed(db)
    db.users.insert_one({"id": CO_PERSON, "email": f"{CO_PERSON}@example.test", "full_name": "Cora Co", "role": "horse_owner",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    # A co-owner on file as an owner record, its linked person behind it; and one with no account behind it.
    db.owners.insert_many([{"id": "rec_co", "barn_id": BARN, "full_name": "Cora Co", "linked_user_id": CO_PERSON},
                           {"id": "rec_nobody", "barn_id": BARN, "full_name": "Noel Nobody"},
                           {"id": "rec_new", "barn_id": BARN, "full_name": "Nell New"}])
    db.horses.update_one({"id": "h_comet"}, {"$set": {"secondary_owner_ids": ["rec_co", "rec_nobody"], "owner_user_ids": [OWNER]}})


def _transfer(client, status, to="rec_new"):
    return client.post(URL, json={"to_owner_id": to, "transfer_status": status, "reason": "Sold"}, headers=_admin())


def test_a_completed_management_transfer_records_the_people_behind_the_earlier_owner(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    done = _transfer(client, "completed")
    assert done.status_code == 200, done.text
    row = db.horse_transfers.find_one({"id": done.json()["id"]}, {"_id": 0})
    assert row["from_owner_people"] == sorted([OWNER, CO_PERSON])   # an owner record is its people; no account, nobody
    assert row["from_owner_id"] == OWNER   # the earlier owner, from the same read of the horse
    horse = db.horses.find_one({"id": "h_comet"}, {"_id": 0})
    assert horse["owner_id"] == "rec_new" and horse["ownership_transfer_last_id"] == row["id"]


def test_the_answer_and_the_history_event_do_not_carry_the_people(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    done = _transfer(client, "completed")
    assert done.status_code == 200, done.text
    assert "from_owner_people" not in done.json()
    event = db.horse_lifecycle_events.find_one({"horse_id": "h_comet", "event_type": "horse.transfer_completed"}, {"_id": 0})
    assert event and "from_owner_people" not in event["payload"]


def test_a_transfer_that_changes_no_owner_records_none(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    noted = _transfer(client, "pending")
    assert noted.status_code == 200, noted.text
    assert "from_owner_people" not in db.horse_transfers.find_one({"id": noted.json()["id"]}, {"_id": 0})


def test_a_failed_lookup_never_stops_the_transfer_and_records_the_ids(client, isolated_app_database, monkeypatch, caplog):
    """As the accept paths: the transfer completes, and the row keeps the owner ids as they stood."""
    db = isolated_app_database
    _world(db)
    from core import leasee_grants
    real = leasee_grants.people_behind

    async def down(mdb, owner_ids):   # only the earlier owners' lookup fails; the new owner's minor check still reads
        if OWNER in owner_ids:
            raise RuntimeError("owners lookup unavailable")
        return await real(mdb, owner_ids)

    monkeypatch.setattr(leasee_grants, "people_behind", down)
    done = _transfer(client, "completed")
    assert done.status_code == 200, done.text
    row = db.horse_transfers.find_one({"id": done.json()["id"]}, {"_id": 0})
    assert row["from_owner_people"] == [OWNER, "rec_co", "rec_nobody"]   # raw ids: a record id matches no person (fail closed)
    assert "management transfer owner lookup failed for h_comet" in caplog.text
    assert db.horses.find_one({"id": "h_comet"}, {"_id": 0, "owner_id": 1})["owner_id"] == "rec_new"   # the sale went through
