"""FD-2026-09-09-27 with FD-2026-10-05-49: someone the owner removed doesn't regain what the old barn kept when a horse moves, and
starts clean at the new barn. Through the real move and care routes. The list is seeded by hand, as a custodian removal leaves it."""
from __future__ import annotations

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import provider_access
from core.horse_ledger_grants import REMOVED_FIELD
from core.horse_scope import LEFT_BEHIND_FIELD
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


def test_the_old_barn_keeps_its_records_for_everyone_else():
    db = _db()
    _horse(db)[REMOVED_FIELD] = [TR_A1["id"]]
    _moved(db)
    assert _meds(db, MGR_A) == ["med-1"]


def test_someone_on_the_list_starts_clean_at_the_new_barn():
    """Nobody at the destination is left with a horse they can't see."""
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
