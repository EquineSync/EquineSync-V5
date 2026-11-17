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
