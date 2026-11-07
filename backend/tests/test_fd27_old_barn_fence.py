"""FD-2026-09-09-27 with FD-2026-10-05-49: someone the owner removed doesn't regain what the old barn kept when a horse moves, and
starts clean at the new barn. Through the real move and care routes. The list is seeded by hand, as a custodian removal leaves it."""
from __future__ import annotations

import asyncio
import os
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_access
from core.horse_ledger_grants import REMOVED_FIELD
from core.horse_scope import LEFT_BEHIND_FIELD, take_off_the_list
from routes import care as care_routes
from routes import horses as horse_routes
from test_horse_moves_fd49 import FACILITY, MGR_A, MGR_B, OLIVE, TR_A1, _client, _db, _horse, _quiet  # noqa: F401 (an autouse fixture)


def _care(db, user) -> TestClient:
    async def get_current_user():
        return dict(user)

    async def list_collection(coll, query=None, sort_field=None, limit=500):
        return await db[coll].find(query or {}, {"_id": 0}).to_list(limit)

    app = FastAPI()
    app.include_router(care_routes.build_router(db=db, get_current_user=get_current_user, list_collection=list_collection,
                                                clean=lambda doc: doc, new_id=lambda: str(uuid.uuid4())), prefix="/api")
    return TestClient(app)


def _moved(db, to=FACILITY, approver=MGR_B):
    move = _client(db, OLIVE).post("/api/horse-moves/facility", json=to).json()["id"]
    done = _client(db, approver).post(f"/api/horse-moves/{move}/approve")
    assert done.status_code == 200 and done.json()["status"] == "completed", done.text


def _meds(db, user):
    return sorted(r["id"] for r in _care(db, user).get("/api/medications").json())


def test_a_removed_trainer_doesnt_regain_what_stayed_in_the_old_barn():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    assert _meds(db, TR_A1) == []
    _moved(db)
    assert _meds(db, TR_A1) == []


def test_the_medication_logs_stay_hidden_too():
    """A log row carries no horse id, so they're fenced through the medication, which stayed behind with them."""
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    assert _care(db, TR_A1).get("/api/medication-logs").json() == []
    assert [row["id"] for row in _care(db, MGR_A).get("/api/medication-logs").json()] == ["log-1"]


def test_the_old_barn_keeps_its_records_for_everyone_else():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    assert _meds(db, MGR_A) == ["med-1"]


def test_someone_on_the_list_starts_clean_at_the_new_barn():
    """Nobody at the destination is left with a horse they can't see. Reached by someone who has since changed barns, or holds a
    place in both."""
    db = _db()
    _horse(db)[REMOVED_FIELD] = [MGR_B["id"]]
    _moved(db)
    assert _horse(db)[REMOVED_FIELD] is None
    assert len(_meds(db, MGR_B)) == 1


def test_a_horse_that_comes_back_brings_the_removal_with_it():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    db.users.rows = [{**u, "barn_id": "barn-b"} if u["id"] == "olive" else u for u in db.users.rows]
    home = {"horse_id": "h-1", "destination_barn_id": "barn-a"}
    _moved(db, home, MGR_A)
    assert _horse(db)[REMOVED_FIELD] == [TR_A1["id"]] and _horse(db)[LEFT_BEHIND_FIELD] == []


def _home(db, approver):
    db.users.rows = [{**u, "barn_id": "barn-b"} if u["id"] == "olive" else u for u in db.users.rows]
    _moved(db, {"horse_id": "h-1", "destination_barn_id": "barn-a"}, approver)


def test_a_return_doesnt_put_an_owner_back_on_the_list():
    """A fence never reaches an owner. Seeded: a transfer takes them off every list, so this is someone named on the horse some
    other way while it was away."""
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    _horse(db)["secondary_owner_ids"] = [TR_A1["id"]]
    _home(db, MGR_A)
    assert not _horse(db)[REMOVED_FIELD] and _horse(db)[LEFT_BEHIND_FIELD] == []


def test_the_trainer_taking_the_horse_back_can_see_it():
    """They'd be its assigned trainer on a list that hides it from them."""
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    _home(db, TR_A1)
    assert _horse(db)["trainer_id"] == TR_A1["id"] and not _horse(db)[REMOVED_FIELD]


def test_a_transfer_to_them_ends_it_in_every_barn(isolated_app_database):
    db = isolated_app_database
    db.horses.insert_one({"id": "h-t", "barn_id": "barn-b", LEFT_BEHIND_FIELD: ["barn-a|tr", "barn-c|tr", "barn-c|someone"]})

    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await take_off_the_list(mongo[db.name], "h-t", "tr")
        finally:
            mongo.close()
    asyncio.run(run())
    assert db.horses.find_one({"id": "h-t"})[LEFT_BEHIND_FIELD] == ["barn-c|someone"]


def _staff_list(db, user):
    async def get_current_user():
        return dict(user)

    async def list_collection(coll, query=None, sort_field=None, limit=500):
        return await db[coll].find(query or {}, {"_id": 0}).to_list(limit)

    app = FastAPI()
    app.include_router(horse_routes.build_router(db=db, get_current_user=get_current_user, list_collection=list_collection,
                                                 clean=lambda doc: doc, new_id=lambda: str(uuid.uuid4())), prefix="/api")
    return TestClient(app).get("/api/horses/h-1")


def test_the_new_barns_staff_dont_read_who_was_removed():
    """Every role on staff reads this row, and the removal is the old barn's business."""
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    response = _staff_list(db, MGR_B)
    assert response.status_code == 200 and response.json()["id"] == "h-1"
    assert LEFT_BEHIND_FIELD not in response.json() and TR_A1["id"] not in response.text


def test_a_second_move_keeps_the_first_barns_fence():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _horse(db)[LEFT_BEHIND_FIELD] = ["barn-c|someone"]
    _moved(db)
    assert sorted(_horse(db)[LEFT_BEHIND_FIELD]) == ["barn-a|tr-a1", "barn-c|someone"]


def test_a_move_with_no_removal_writes_nothing_new():
    db = _db()
    _moved(db)
    assert LEFT_BEHIND_FIELD not in _horse(db)


def test_a_provider_never_gets_the_field():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    assert _horse(db)[LEFT_BEHIND_FIELD] == ["barn-a|tr-a1"]
    assert LEFT_BEHIND_FIELD not in provider_access.provider_horse_view(_horse(db), [])


def test_a_sale_across_barns_keeps_the_fence_as_a_move_does(client, isolated_app_database):
    """The accept path with staged_transfers off writes the new barn itself."""
    from test_c103_minor_owner_writes import _headers, _seed
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "buyer"}, {"$set": {"barn_id": "barn_c103_b"}})
    db.horses.update_one({"id": "h_adult"}, {"$set": {REMOVED_FIELD: ["left_out"]}})
    sale = client.post("/api/horse-transfers", headers=_headers("adult"), json={"horse_id": "h_adult", "new_owner_user_id": "buyer", "destination_barn_id": "barn_c103_b"})
    assert sale.status_code in (200, 201), sale.text
    approved = client.post(f"/api/horse-transfers/{sale.json()['id']}/barn-approve", headers=_headers("manager", "barn_manager"), json={"reason": "Yes"})
    assert approved.status_code == 200, approved.text
    accepted = client.post(f"/api/horse-transfers/{sale.json()['id']}/accept", headers=_headers("buyer"), json={"request_id": "sale-accept-0001"})
    assert accepted.status_code == 200, accepted.text
    row = db.horses.find_one({"id": "h_adult"})
    assert row["barn_id"] == "barn_c103_b" and not row[REMOVED_FIELD] and row[LEFT_BEHIND_FIELD] == ["barn_c103|left_out"]


def test_a_report_never_carries_the_list():
    from core.report_exports import sheet_from_records
    sheet = sheet_from_records("Horses", [{"id": "h-1", LEFT_BEHIND_FIELD: ["barn-a|tr-a1"]}])
    assert LEFT_BEHIND_FIELD not in str(sheet.columns) and "tr-a1" not in str(sheet.rows)

