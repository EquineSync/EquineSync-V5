"""FF-09-R003 / C3: a recorded task outcome keeps the instruction versions in force when it was written.

Care and Safety review (24 Dec 2026, Q5): the completion record stores, as ``instruction_versions_seen``, the
instruction head version read at write time for every linked horse plus the W1 hay version of a feed task a versioned
instruction manages. Compared with nothing and never a reason to refuse; the request is unchanged, so old copies of
the app write as before. Fake DB, no Mongo.
"""
from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_instruction_versions_seen as seen
from task_engine import CompleteBody, TaskEngine, build_router as build_task_router

from .test_care_hay_view import NOW as HAY_NOW, _at, _instruction
from .test_community_help import BARN, GROOM, _seeded_db, _task

FIELD = seen.FIELD


def _change(horse_id, version, *, barn_id=BARN, created_at="2026-12-01T08:00:00Z"):
    # What core/care_instruction_reviews.py records for a material change (only these fields are read here).
    return {"id": f"change-{horse_id}-{barn_id}-{version}", "horse_id": horse_id, "barn_id": barn_id,
            "version": version, "created_at": created_at, "paths": ["feeding.amount"], "urgent": False}


def _db():
    db = _seeded_db()
    db.seed("tasks", [_task("task-two", "custom", ["horse-1", "horse-2", "horse-far"])])
    db.seed("care_instruction_changes", [_change("horse-1", 1), _change("horse-1", 3), _change("horse-1", 2),
                                         _change("horse-1", 9, barn_id="barn-2")])
    return db


def _record(db, task_id, ccid, user=GROOM, **body):
    return asyncio.run(TaskEngine(db).complete_task(task_id, CompleteBody(client_completion_id=ccid, **body), user))


def _stored(db, completion_id):
    return next(r for r in db.task_completions.rows if r["id"] == completion_id)


def test_a_record_keeps_each_linked_horses_instruction_version_as_it_is_written():
    db = _db()
    done = _record(db, "task-two", "groom-two-1")["completion"]
    kept = _stored(db, done["id"])[FIELD]
    # horse-1's newest change here is 3 (another barn's 9 is never read); horse-2 has none; horse-far is not here.
    assert kept["horses"] == {"horse-1": 3, "horse-2": None, "horse-far": None}
    assert isinstance(kept["read_at"], str) and kept["read_at"]
    assert "hay" not in kept   # not a feed task


def test_a_version_that_moved_is_recorded_as_it_now_is_and_a_replay_keeps_the_first():
    db = _db()
    first = _record(db, "task-two", "groom-two-1")["completion"]
    assert _stored(db, first["id"])[FIELD]["horses"]["horse-1"] == 3
    db.seed("care_instruction_changes", [_change("horse-1", 4)])
    # Nothing is compared and nothing refuses: a record written after the change keeps the new version...
    later = _record(db, "task-custom-plain", "groom-plain-1")["completion"]
    assert _stored(db, later["id"])[FIELD]["horses"] == {"horse-1": 4}
    # ...and a replay of the first answers the first record as written, never read again.
    replay = _record(db, "task-two", "groom-two-1")
    assert replay["deduped"] is True and replay["completion"][FIELD]["horses"]["horse-1"] == 3


def test_a_change_from_before_the_horse_came_back_is_not_its_current_version():
    db = _db()
    next(h for h in db.horses.rows if h["id"] == "horse-1")["moved_at"] = "2026-12-10T00:00:00Z"
    done = _record(db, "task-custom-plain", "groom-plain-1")["completion"]
    assert _stored(db, done["id"])[FIELD]["horses"] == {"horse-1": None}


def test_a_feed_task_a_versioned_instruction_manages_keeps_its_hay_version(monkeypatch):
    db = _db()
    monkeypatch.setattr(seen, "now_utc", lambda: HAY_NOW)
    _instruction(db, [(_at(days=-1), _at(days=30))])   # binding bind-1, template template-bind-1, version bind-1-v1
    db.seed("tasks", [_task("task-hay", "feed", ["horse-1"], template_id="template-bind-1")])
    done = _record(db, "task-hay", "groom-hay-1")["completion"]
    assert _stored(db, done["id"])[FIELD]["hay"] == {"binding_id": "bind-1", "version_id": "bind-1-v1"}


def test_an_unreadable_hay_instruction_is_kept_as_unknown_never_guessed_or_refused(monkeypatch):
    db = _db()
    monkeypatch.setattr(seen, "now_utc", lambda: HAY_NOW)
    _instruction(db, [(_at(days=-1), _at(days=30))])
    db.care_instruction_versions.rows.clear()   # the version record is missing
    db.seed("tasks", [_task("task-hay", "feed", ["horse-1"], template_id="template-bind-1")])
    done = _record(db, "task-hay", "groom-hay-1")["completion"]
    assert _stored(db, done["id"])[FIELD]["hay"] == {"binding_id": "bind-1", "version_id": None}


def _client(db, user=GROOM):
    async def current():
        return dict(user)

    async def active():
        return None

    app = FastAPI()
    app.include_router(build_task_router(db, current, require_active_facility=active), prefix="/api")
    return TestClient(app)


def test_the_request_is_unchanged_and_a_version_the_app_sends_is_never_taken():
    db = _db()
    r = _client(db).post("/api/tasks/task-two/complete", json={
        "client_completion_id": "groom-two-1", "instruction_versions_seen": {"horses": {"horse-1": 99}}})
    assert r.status_code == 200, r.text[:300]
    assert _stored(db, r.json()["completion"]["id"])[FIELD]["horses"]["horse-1"] == 3


def test_each_row_recorded_in_bulk_keeps_its_versions_too():
    db = _db()
    r = _client(db).post("/api/tasks/bulk-complete", json={"items": [
        {"task_id": "task-two", "client_completion_id": "bulk-two-1"},
        {"task_id": "task-custom-plain", "client_completion_id": "bulk-plain-1"}]})
    assert r.status_code == 200, r.text[:300]
    kept = {c["task_id"]: c[FIELD]["horses"] for c in db.task_completions.rows}
    assert kept == {"task-two": {"horse-1": 3, "horse-2": None, "horse-far": None},
                    "task-custom-plain": {"horse-1": 3}}
