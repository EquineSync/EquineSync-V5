"""FD-2026-09-18-02 (rehearsal finding F-2): a trainer publishes a training
session to the owner's ledger with one control, and only shared sessions
reach the owner-summary. Fake DB, no live infrastructure.
"""
from __future__ import annotations

import os
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

from routes.horse_ledger import build_router as build_horse_ledger_router  # noqa: E402
from routes.operations import build_router as build_operations_router  # noqa: E402


def _value_for(doc: Dict[str, Any], key: str) -> Any:
    value: Any = doc
    for part in key.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in expected):
                return False
            continue
        actual = _value_for(doc, key)
        if isinstance(expected, dict):
            if "$exists" in expected and (key in doc) != expected["$exists"]: return False
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
            if "$nin" in expected:
                members = actual if isinstance(actual, list) else [actual]
                if any(m in expected["$nin"] for m in members):
                    return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection) -> Dict[str, Any]:
    if not projection or projection == {"_id": 0}:
        return {k: v for k, v in doc.items() if k != "_id"}
    included = {k for k, v in projection.items() if v and k != "_id"}
    return {k: _value_for(doc, k) for k in included if _value_for(doc, k) is not None}


class _Cursor:
    def __init__(self, rows: List[Dict[str, Any]], projection=None):
        self.rows, self.projection = rows, projection

    def sort(self, field, direction=1):
        if isinstance(field, list):
            for f, d in reversed(field):
                self.rows.sort(key=lambda r: str(_value_for(r, f) or ""), reverse=d < 0)
        elif field:
            self.rows.sort(key=lambda r: str(_value_for(r, field) or ""), reverse=direction < 0)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    async def to_list(self, n):
        return [_project(r, self.projection) for r in self.rows[:n]]


class _Collection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.writes = 0

    async def find_one(self, query, projection=None, *, session=None):
        for row in self.rows:
            if _matches(row, query):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([r for r in self.rows if _matches(r, query or {})], projection)

    async def insert_one(self, doc, *, session=None):
        self.writes += 1
        self.rows.append(dict(doc))

    async def update_one(self, query, update, *, session=None):
        self.writes += 1
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


class _Session:
    """Run the happy-path callback here. The replica tests exercise rollback and replay."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def with_transaction(self, callback, **options):
        return await callback(self)


class _Client:
    async def start_session(self):
        return _Session()


class _FakeDB:
    def __init__(self):
        self.client = _Client()
        self.horses = _Collection([
            {"id": "horse-1", "barn_id": "barn-1", "name": "Valencia", "owner_id": "owner-1", "status": "active"},
        ])
        self.training = _Collection([
            {"id": "t-own", "barn_id": "barn-1", "horse_id": "horse-1", "horse_name": "Valencia",
             "trainer_id": "trainer-1", "trainer_name": "Avery Trainer", "date": "2026-09-17",
             "discipline": "flatwork", "exercises": "Transitions", "notes": "Staff-only critique must not leak"},
            {"id": "t-other-trainer", "barn_id": "barn-1", "horse_id": "horse-1", "trainer_id": "trainer-2",
             "date": "2026-09-16", "notes": "Other trainer's private note"},
            {"id": "t-cancelled", "barn_id": "barn-1", "horse_id": "horse-1", "trainer_id": "trainer-1",
             "date": "2026-09-15", "cancelled": True, "status": "cancelled"},
        ])
        self.lesson_training_events = _Collection([])
        self.owners = _Collection([])
        self.owner_updates = _Collection([
            {"id": "ou-1", "barn_id": "barn-1", "horse_id": "horse-1", "kind": "training",
             "body": "Narrative update from Owner Updates", "owner_facing": True},
        ])
        for name in ("users", "horse_care_profiles", "horse_owner_visibility_policy", "horse_equipment",
                     "horse_provider_assignments", "medications", "medication_logs", "vet_records",
                     "injuries", "wellness", "horse_ledger_alerts", "service_requests", "lessons",
                     "training_plans", "riders", "student_profiles",
                     # read by the owner summary's care_state (FF-11-R006)
                     "task_events", "task_completions", "horse_daily_check_logs", "horse_provider_visit_entries"):
            setattr(self, name, _Collection([]))

    def __getitem__(self, name):
        return getattr(self, name)


def _app(db, user):
    async def get_current_user():
        return dict(user)

    async def list_collection(name, query, sort_field=None):
        rows = await db[name].find(query, {"_id": 0}).sort(sort_field or "id").to_list(500)
        return rows

    app = FastAPI()
    app.include_router(build_operations_router(
        db=db, get_current_user=get_current_user, list_collection=list_collection,
        clean=lambda d: {k: v for k, v in (d or {}).items() if k != "_id"}, new_id=lambda: uuid.uuid4().hex,
    ), prefix="/api")
    app.include_router(build_horse_ledger_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


TRAINER = {"id": "trainer-1", "barn_id": "barn-1", "role": "trainer", "full_name": "Avery Trainer"}
OWNER = {"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"}


def _owner_training_ids(db) -> List[str]:
    body = _app(db, OWNER).get("/api/horse-ledger/horse-1/owner-summary").json()
    return [r["id"] for r in body["training_summary"]["recent_training"]]


def test_shared_session_appears_to_owner_and_unshared_does_not():
    db = _FakeDB()
    assert _owner_training_ids(db) == []  # nothing shared yet: the F-2 state

    r = _app(db, TRAINER).post("/api/training/t-own/share", json={"owner_visible": True})
    assert r.status_code == 200, r.text
    assert r.json()["owner_visible"] is True and r.json()["visibility"] == "owner_visible"
    assert r.json()["owner_shared_by_user_id"] == "trainer-1"

    assert _owner_training_ids(db) == ["t-own"]
    summary = _app(db, OWNER).get("/api/horse-ledger/horse-1/owner-summary")
    row = summary.json()["training_summary"]["recent_training"][0]
    assert row["exercises"] == "Transitions" and row["shared_at"]
    assert "Staff-only critique must not leak" not in summary.text
    assert "Other trainer's private note" not in summary.text
    assert [e["event_type"] for e in db.lesson_training_events.rows] == ["training.shared_with_owner"]


def test_unshare_withdraws_the_session_from_the_owner():
    db = _FakeDB()
    client = _app(db, TRAINER)
    client.post("/api/training/t-own/share", json={"owner_visible": True})
    r = client.post("/api/training/t-own/share", json={"owner_visible": False})
    assert r.status_code == 200 and r.json()["owner_visible"] is False
    assert r.json()["visibility"] == "internal" and r.json()["owner_unshared_by_user_id"] == "trainer-1"
    assert _owner_training_ids(db) == []
    assert [e["event_type"] for e in db.lesson_training_events.rows] == [
        "training.shared_with_owner", "training.unshared_from_owner",
    ]


def test_trainer_cannot_share_another_trainers_session():
    db = _FakeDB()
    r = _app(db, TRAINER).post("/api/training/t-other-trainer/share", json={"owner_visible": True})
    assert r.status_code == 404
    assert _owner_training_ids(db) == []


def test_barn_manager_can_share_any_session_in_the_barn():
    db = _FakeDB()
    manager = {"id": "mgr-1", "barn_id": "barn-1", "role": "barn_manager"}
    r = _app(db, manager).post("/api/training/t-other-trainer/share", json={"owner_visible": True})
    assert r.status_code == 200
    assert _owner_training_ids(db) == ["t-other-trainer"]


def test_cancelled_session_cannot_be_shared_and_repeat_share_is_idempotent():
    db = _FakeDB()
    client = _app(db, TRAINER)
    assert client.post("/api/training/t-cancelled/share", json={"owner_visible": True}).status_code == 409
    client.post("/api/training/t-own/share", json={"owner_visible": True})
    again = client.post("/api/training/t-own/share", json={"owner_visible": True})
    assert again.status_code == 200
    assert len(db.lesson_training_events.rows) == 1  # no second event for a no-op


def test_sharing_leaves_owner_updates_untouched():
    """Owner Updates stays the narrative channel and is independent of the
    session share control (FD-2026-09-18-02 clarification)."""
    db = _FakeDB()
    _app(db, TRAINER).post("/api/training/t-own/share", json={"owner_visible": True})
    assert db.owner_updates.writes == 0
    assert db.owner_updates.rows[0]["body"] == "Narrative update from Owner Updates"
    assert db.training.writes == 1 and db.lesson_training_events.writes == 1
