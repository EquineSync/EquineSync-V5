"""FD-2026-10-05-49: after a move the old barn keeps its rows and the new barn holds copies of what travels
(horse_moves.CARRIED_FIELDS). The horse ledger and the owner summary read what the horse's current barn holds, never the old
barn's originals, whose untravelled fields (a vet bill's cost) stay with that barn. Seeded as a move leaves them."""
from __future__ import annotations

import asyncio
import os

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
from test_c103_minor_owner_writes import BARN, _headers, _seed

OLD = "barn_c103_b"


def _moved(db):
    db.horses.update_one({"id": "h_adult"}, {"$set": {"moved_from_barn_id": OLD}})
    db.vet_records.insert_many([
        {"id": "vet_old", "barn_id": OLD, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines", "date": "2026-04-01",
         "cost": 420, "linked_task_id": "task_old"},
        {"id": "vet_copy", "barn_id": BARN, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines", "date": "2026-04-01",
         "carried_origin_id": "vet_old", "carried_from_move_id": "mv_1"}])
    db.medications.insert_many([
        {"id": "med_old", "barn_id": OLD, "horse_id": "h_adult", "name": "Bute", "dosage": "1 g", "frequency": "daily",
         "pharmacy_account": "old-barn-account"},
        {"id": "med_copy", "barn_id": BARN, "horse_id": "h_adult", "name": "Bute", "dosage": "1 g", "frequency": "daily",
         "carried_origin_id": "med_old"}])
    db.horse_provider_assignments.insert_one({"id": "pa_old", "barn_id": OLD, "horse_id": "h_adult", "category": "vet",
                                               "provider_id": "old_vet"})


def test_the_new_barns_ledger_reads_what_the_move_carried(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _moved(db)
    page = client.get("/api/horse-ledger/h_adult", headers=_headers("manager", "barn_manager"))
    assert page.status_code == 200, page.text
    body = page.json()
    assert [r["id"] for r in body["health"]["vet_records_recent"]] == ["vet_copy"]
    assert [r["id"] for r in body["health"]["medications"]] == ["med_copy"]
    assert "old-barn-account" not in page.text and "task_old" not in page.text and '"cost"' not in page.text
    assert "old_vet" not in page.text


def test_the_owner_summary_reads_the_same(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _moved(db)
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult"))
    assert page.status_code == 200, page.text
    assert [r["id"] for r in page.json()["visible_sections"]["health"]["vet_records_recent"]] == ["vet_copy"]
    assert "old-barn-account" not in page.text and "task_old" not in page.text


def test_a_sale_to_another_barn_carries_what_a_move_carries(client, isolated_app_database):
    """The accept path with staged_transfers off: the new barn gets the cleaned copies, the old barn keeps its originals,
    and the new owner's summary reads the copies."""
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "buyer"}, {"$set": {"barn_id": OLD}})
    db.vet_records.insert_one({"id": "vet_here", "barn_id": BARN, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines",
                               "date": "2026-04-01", "cost": 420})
    db.injuries.insert_one({"id": "inj_here", "barn_id": BARN, "horse_id": "h_adult", "title": "Heel cut", "status": "active",
                            "treatment_cost": 90})
    sale = client.post("/api/horse-transfers", headers=_headers("adult"),
                       json={"horse_id": "h_adult", "new_owner_user_id": "buyer", "destination_barn_id": OLD})
    assert sale.status_code in (200, 201), sale.text
    assert client.post(f"/api/horse-transfers/{sale.json()['id']}/barn-approve", headers=_headers("manager", "barn_manager"),
                       json={"reason": "Sold"}).status_code == 200
    accepted = client.post(f"/api/horse-transfers/{sale.json()['id']}/accept", headers=_headers("buyer"), json={"request_id": "sale-0001"})
    assert accepted.status_code == 200, accepted.text
    copy = db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})
    assert copy and copy["title"] == "Spring vaccines" and "cost" not in copy and copy["carried_origin_id"] == "vet_here"
    assert db.vet_records.find_one({"id": "vet_here"})["barn_id"] == BARN   # the original stays
    assert "treatment_cost" not in db.injuries.find_one({"horse_id": "h_adult", "barn_id": OLD})
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("buyer"))
    assert page.status_code == 200, page.text
    assert [r["title"] for r in page.json()["visible_sections"]["health"]["vet_records_recent"]] == ["Spring vaccines"]
    assert '"cost"' not in page.text


def _sell_across(client, db):
    db.users.update_one({"id": "buyer"}, {"$set": {"barn_id": OLD}})
    db.vet_records.insert_one({"id": "vet_here", "barn_id": BARN, "horse_id": "h_adult", "type": "exam", "title": "Spring vaccines",
                               "date": "2026-04-01", "cost": 420})
    sale = client.post("/api/horse-transfers", headers=_headers("adult"),
                       json={"horse_id": "h_adult", "new_owner_user_id": "buyer", "destination_barn_id": OLD})
    assert sale.status_code in (200, 201), sale.text
    assert client.post(f"/api/horse-transfers/{sale.json()['id']}/barn-approve", headers=_headers("manager", "barn_manager"),
                       json={"reason": "Sold"}).status_code == 200
    return sale.json()["id"]


def test_a_retry_finishes_carrying_the_history_a_failure_cut_short(client, isolated_app_database, monkeypatch):
    from core import horse_moves
    db = isolated_app_database
    _seed(db, client)
    tid = _sell_across(client, db)
    real = horse_moves.carry_health_history

    async def cut_short(*args, **kwargs):
        raise RuntimeError("lost the database mid-copy")
    monkeypatch.setattr(horse_moves, "carry_health_history", cut_short)
    with pytest.raises(RuntimeError):
        client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0002"})
    assert db.horse_transfer_requests.find_one({"id": tid})["status"] == "accepted"
    assert not db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})
    monkeypatch.setattr(horse_moves, "carry_health_history", real)
    client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0002"})
    copies = list(db.vet_records.find({"horse_id": "h_adult", "barn_id": OLD}))
    assert len(copies) == 1 and copies[0]["carried_from_transfer_id"] == tid
    assert db.horse_transfer_requests.find_one({"id": tid})["arrival"] == "done"
    db.vet_records.insert_one({"id": "vet_after", "barn_id": BARN, "horse_id": "h_adult", "title": "Old barn's late entry",
                               "date": "2026-11-02"})
    client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0002"})
    assert db.vet_records.count_documents({"horse_id": "h_adult", "barn_id": OLD}) == 1   # never twice, nor rescanned


def test_a_pass_already_carrying_isnt_doubled_by_an_overlapping_retry(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    tid = _sell_across(client, db)
    assert client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0004"}).status_code == 200
    db.vet_records.delete_many({"horse_id": "h_adult", "barn_id": OLD})
    from datetime import datetime, timezone
    db.horse_transfer_requests.update_one({"id": tid}, {"$set": {"arrival": "carrying", "arrival_claimed_at": datetime.now(timezone.utc).isoformat()}})
    client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0004"})
    assert not db.vet_records.find_one({"horse_id": "h_adult", "barn_id": OLD})   # the live pass owns it


def test_a_share_after_a_sale_shows_each_record_once_without_what_stayed_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    tid = _sell_across(client, db)
    assert client.post(f"/api/horse-transfers/{tid}/accept", headers=_headers("buyer"), json={"request_id": "sale-0003"}).status_code == 200
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})

    async def view():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(mongo[db.name], horse, {"id": "g1", "category": "provider", "redactions": []})
        finally:
            mongo.close()
    shared = asyncio.run(view())
    assert [r["title"] for r in shared["health"]["vet_records"]] == ["Spring vaccines"]
    assert "cost" not in shared["health"]["vet_records"][0]

