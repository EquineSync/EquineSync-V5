"""FD-2026-09-09-27: the owner may remove any party from viewing the horse's care records at any time, and that's about a person,
not about a barn. A move (FD-2026-10-05-49) clears what's barn-specific, and the old barn keeps its notes, but neither hands a
removed person the horse's records back. Through the real move and care routes."""
from __future__ import annotations

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.horse_ledger_grants import REMOVED_FIELD
from routes import care as care_routes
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


def _moved(db):
    move = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    done = _client(db, MGR_B).post(f"/api/horse-moves/{move}/approve")
    assert done.status_code == 200 and done.json()["status"] == "completed", done.text


def _meds(db, user):
    return sorted(r["id"] for r in _care(db, user).get("/api/medications").json())


def test_a_removed_trainer_doesnt_regain_what_stayed_in_the_old_barn():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    assert _meds(db, TR_A1) == []   # fenced before the move
    _moved(db)
    assert _meds(db, TR_A1) == []
    assert _care(db, TR_A1).get("/api/medications?horse_id=h-1").status_code == 404


def test_the_removal_goes_with_the_horse():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    assert _horse(db)[REMOVED_FIELD] == [TR_A1["id"]]


def test_the_old_barn_keeps_its_records_for_everyone_else():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    assert _meds(db, MGR_A) == ["med-1"]
