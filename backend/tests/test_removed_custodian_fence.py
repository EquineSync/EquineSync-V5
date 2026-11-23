"""FD-2026-09-09-27 follow-up — the removed-custodian fence outside the ledger.

A barn manager (or barn owner, or trainer) the horse owner removed from a
horse already gets 404 on every horse-ledger read (test_owner_sees_everything).
These tests pin core/horse_scope.py through the real horse and care routers:
the same person now also loses the horse from the barn-scoped horse list and
detail, the PATCH, the passport, the care lists keyed by horse, and gets the
same 404 as a horse in another barn when asking for it by id. Everyone else
in the barn, and the owner, still sees it.

Fake DB: the launch-migrations harness widened by test_owner_sees_everything
(no Mongo, no mocking of real Motor calls).
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_owner_sees_everything import _RichDB  # noqa: E402

from core import horse_scope  # noqa: E402
from core.horse_ledger_grants import REMOVED_FIELD  # noqa: E402
from routes import care as care_routes  # noqa: E402
from routes import horses as horse_routes  # noqa: E402

OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "olive@x.test"}
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-1", "email": "m@x.test"}
REMOVED_MANAGER = {"id": "mgr-0", "role": "barn_manager", "barn_id": "barn-1", "email": "m0@x.test"}
OTHER_BARN_ADMIN = {"id": "adm-9", "role": "admin", "barn_id": "barn-9", "email": "a9@x.test"}


def _db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(u) for u in (OWNER, MANAGER, REMOVED_MANAGER, OTHER_BARN_ADMIN)]
    db.horses.rows += [
        {"id": "h-bella", "barn_id": "barn-1", "name": "Bella", "primary_owner_id": "owner-1",
         "owner_id": "owner-1", "status": "active", REMOVED_FIELD: ["mgr-0"], "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "h-duke", "barn_id": "barn-1", "name": "Duke", "primary_owner_id": "owner-1",
         "owner_id": "owner-1", "status": "active", "created_at": "2026-09-02T00:00:00+00:00"},
        {"id": "h-far", "barn_id": "barn-9", "name": "Far", "status": "active", "created_at": "2026-09-03T00:00:00+00:00"},
    ]
    db.medications.rows += [
        {"id": "med-bella", "barn_id": "barn-1", "horse_id": "h-bella", "name": "bute", "created_at": "2026-09-05T00:00:00+00:00"},
        {"id": "med-duke", "barn_id": "barn-1", "horse_id": "h-duke", "name": "omeprazole", "created_at": "2026-09-06T00:00:00+00:00"},
    ]
    db.medication_logs.rows += [
        {"id": "log-bella", "barn_id": "barn-1", "horse_id": "h-bella", "medication_id": "med-bella",
         "status": "scheduled", "scheduled_time": "2026-09-07T07:00:00+00:00"},
        {"id": "log-duke", "barn_id": "barn-1", "horse_id": "h-duke", "medication_id": "med-duke",
         "status": "scheduled", "scheduled_time": "2026-09-07T08:00:00+00:00"},
    ]
    db.feed_tasks.rows += [
        {"id": "feed-bella", "barn_id": "barn-1", "horse_id": "h-bella", "date": "2026-09-07", "created_at": "2026-09-07T05:00:00+00:00"},
        {"id": "feed-duke", "barn_id": "barn-1", "horse_id": "h-duke", "date": "2026-09-07", "created_at": "2026-09-07T05:01:00+00:00"},
    ]
    db.horse_passports.rows.append({"id": "pp-bella", "barn_id": "barn-1", "horse_id": "h-bella", "passport_number": "P-1"})
    return db


def _client(db: _RichDB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    def clean(doc):
        if doc:
            doc.pop("_id", None)
        return doc

    async def list_collection(coll, query=None, sort_field=None, limit=500):
        cursor = db[coll].find(query or {}, {"_id": 0})
        if sort_field:
            cursor = cursor.sort(sort_field, -1)
        return [clean(r) for r in await cursor.to_list(limit)]

    app = FastAPI()
    kwargs = dict(db=db, get_current_user=get_current_user, list_collection=list_collection,
                  clean=clean, new_id=lambda: str(uuid.uuid4()))
    app.include_router(horse_routes.build_router(**kwargs), prefix="/api")
    app.include_router(care_routes.build_router(**kwargs), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


def _ids(rows) -> list:
    return sorted(r["id"] for r in rows)


def test_horse_read_filter_carries_the_exclusion_and_never_loses_the_barn_scope():
    q = horse_scope.horse_read_filter(REMOVED_MANAGER, {"id": "h-bella", "barn_id": "barn-9"})
    assert q["barn_id"] == "barn-1"  # caller-supplied barn never wins (tenancy hardening)
    assert q["id"] == "h-bella"
    assert q["$and"][0]["$or"][0] == {REMOVED_FIELD: {"$nin": ["mgr-0"]}}
    assert horse_scope.removed_custodian_exclusion({}) == {}
    assert "$and" not in horse_scope.horse_read_filter({"barn_id": "barn-1"})


def test_a_removed_manager_gets_404_on_the_horse_and_never_sees_it_in_the_list():
    db = _db()
    removed = _client(db, REMOVED_MANAGER)

    assert _ids(removed.get("/api/horses").json()) == ["h-duke"]
    assert removed.get("/api/horses/h-bella").status_code == 404
    assert removed.get("/api/horses/h-bella").json()["detail"] == "Horse not found"
    assert removed.get("/api/horses/h-duke").status_code == 200
    # the same 404 a horse in another barn gives: existence is not confirmed
    assert removed.get("/api/horses/h-far").status_code == 404
    assert removed.get("/api/horses/h-far").json() == removed.get("/api/horses/h-bella").json()

    # writes by id go through the same scope
    assert removed.patch("/api/horses/h-bella", json={"stall": "B-2"}).status_code == 404
    assert next(h for h in db.horses.rows if h["id"] == "h-bella").get("stall") is None
    assert removed.post("/api/horses/h-bella/passport", json={"passport_number": "P-9"}).status_code == 404
    assert db.horse_passports.rows[0]["passport_number"] == "P-1"
    assert removed.post("/api/horses/h-duke/passport", json={"passport_number": "P-2"}).status_code == 200


def test_the_care_lists_drop_the_fenced_horse_and_a_fenced_horse_id_is_404():
    db = _db()
    removed = _client(db, REMOVED_MANAGER)

    assert _ids(removed.get("/api/medications").json()) == ["med-duke"]
    assert _ids(removed.get("/api/medication-logs").json()) == ["log-duke"]
    assert _ids(removed.get("/api/feed-tasks").json()) == ["feed-duke"]
    assert _ids(removed.get("/api/feed-tasks?date_str=2026-09-07").json()) == ["feed-duke"]

    r = removed.get("/api/medications?horse_id=h-bella")
    assert r.status_code == 404 and r.json()["detail"] == "Horse not found"
    assert _ids(removed.get("/api/medications?horse_id=h-duke").json()) == ["med-duke"]
    # the log filter by a fenced horse's medication returns nothing, not a leak
    assert removed.get("/api/medication-logs?medication_id=med-bella").json() == []


def test_everyone_else_in_the_barn_and_the_owner_still_see_the_horse():
    db = _db()
    for user in (MANAGER, OWNER):
        client = _client(db, user)
        assert _ids(client.get("/api/horses").json()) == ["h-bella", "h-duke"], user["id"]
        assert client.get("/api/horses/h-bella").status_code == 200, user["id"]
        assert _ids(client.get("/api/medications").json()) == ["med-bella", "med-duke"], user["id"]
        assert _ids(client.get("/api/medication-logs").json()) == ["log-bella", "log-duke"], user["id"]
        assert _ids(client.get("/api/feed-tasks").json()) == ["feed-bella", "feed-duke"], user["id"]
    # another barn's admin sees none of barn-1 regardless of the fence
    far = _client(db, OTHER_BARN_ADMIN)
    assert _ids(far.get("/api/horses").json()) == ["h-far"]
    assert far.get("/api/horses/h-bella").status_code == 404


def test_the_fence_reaches_the_onboarding_and_operations_reads_and_the_care_scope_helper():
    """The barn-wide reads outside horses.py and care.py use the same helper, and
    the helper's own contract holds: fenced ids, a 404 for a fenced horse_id,
    and an untouched filter when nothing is fenced."""
    import asyncio

    db = _db()
    assert asyncio.run(horse_scope.fenced_horse_ids(db, REMOVED_MANAGER)) == ["h-bella"]
    assert asyncio.run(horse_scope.fenced_horse_ids(db, MANAGER)) == []
    q = asyncio.run(horse_scope.care_read_filter(db, REMOVED_MANAGER, {"date": "2026-09-07"}))
    assert q == {"date": "2026-09-07", "barn_id": "barn-1", "horse_id": {"$nin": ["h-bella"]}}
    assert asyncio.run(horse_scope.care_read_filter(db, MANAGER, {"date": "2026-09-07"})) == {
        "date": "2026-09-07", "barn_id": "barn-1"}
    with pytest.raises(Exception) as excinfo:
        asyncio.run(horse_scope.care_read_filter(db, REMOVED_MANAGER, horse_id="h-bella"))
    assert getattr(excinfo.value, "status_code", None) == 404

    onboarding = (BACKEND / "routes" / "onboarding.py").read_text(encoding="utf-8")
    operations = (BACKEND / "routes" / "operations.py").read_text(encoding="utf-8")
    horses = (BACKEND / "routes" / "horses.py").read_text(encoding="utf-8")
    care = (BACKEND / "routes" / "care.py").read_text(encoding="utf-8")
    import_kinds = (BACKEND / "core" / "onboarding_import_kinds.py").read_text(encoding="utf-8")
    assert 'db.horses.find(barn_filter(user)' not in onboarding
    # G1 WS-D5 moved the CSV import's horse reads into the kind registry; the
    # fence went with them, and onboarding.py no longer reads horses itself.
    assert "db.horses.find(" not in onboarding
    assert "db.horses.find(barn_filter(" not in import_kinds
    assert import_kinds.count('db.horses.find(horse_read_filter(user)') == 1
    assert "db.horses.find_one(barn_filter(" not in operations.replace("\n", "").replace(" ", "")
    # FF-15-R006 impact read and R005 actual horse are fenced too, and so is FF-41-R002's care exception reader,
    # 19d's list of horses a trainer may log on, and FF-15-R008 A2a's move approval reading the horse's stop flags.
    assert operations.count('horse_read_filter(user, {"id": ') == 11
    assert 'db.horses.find_one(barn_filter(user, {"id": ' not in horses
    assert "account_horse_read_filter(db, user" in horses
    assert "await care_read_filter(db, user" in care and 'barn_filter(user, extra)' not in care
