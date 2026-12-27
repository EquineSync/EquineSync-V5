"""FF-09-R003 / C3: a recorded task outcome keeps the instruction versions in force when it was written.

Care and Safety review (24 Dec 2026, Q5): the completion record stores, as ``instruction_versions_seen``, the
instruction head version read at write time for every linked horse plus the W1 hay version of a feed task a versioned
instruction manages. Compared with nothing and never a reason to refuse; the request is unchanged, so old copies of
the app write as before. Fake DB, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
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
    # Another barn's horse with the same id as a horse linked here, and its own change: never read for this barn.
    db.seed("horses", [{"id": "horse-far", "barn_id": "barn-2", "name": "Far"}])
    db.seed("care_instruction_changes", [_change("horse-1", 1), _change("horse-1", 3), _change("horse-1", 2),
                                         _change("horse-1", 9, barn_id="barn-2"),
                                         _change("horse-far", 7, barn_id="barn-2")])
    return db


def _record(db, task_id, ccid, user=GROOM, **body):
    return asyncio.run(TaskEngine(db).complete_task(task_id, CompleteBody(client_completion_id=ccid, **body), user))


def _stored(db, completion_id):
    return next(r for r in db.task_completions.rows if r["id"] == completion_id)


def test_a_record_keeps_each_linked_horses_instruction_version_as_it_is_written():
    db = _db()
    done = _record(db, "task-two", "groom-two-1")["completion"]
    stored = _stored(db, done["id"])
    assert FIELD in stored, sorted(stored)   # the record keeps its versions at all
    kept = stored[FIELD]
    # horse-1's newest change here is 3 (another barn's 9 is never read); horse-2 has none; horse-far is another
    # barn's horse, so its change there is never read.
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
    assert (_stored(db, done["id"]).get(FIELD) or {}).get("hay") == {"binding_id": "bind-1", "version_id": None}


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
    kept = {c["task_id"]: (c.get(FIELD) or {}).get("horses") for c in db.task_completions.rows}
    assert kept == {"task-two": {"horse-1": 3, "horse-2": None, "horse-far": None},
                    "task-custom-plain": {"horse-1": 3}}


def test_a_skip_or_a_refusal_keeps_them_too():
    # The skip route records through complete_task, so a Not Done or Refused record keeps them like any other.
    db = _db()
    client = _client(db)
    for task_id, refused in (("task-two", False), ("task-custom-plain", True)):
        r = client.post(f"/api/tasks/{task_id}/skip",
                        json={"client_completion_id": f"skip-{task_id}", "refused": refused, "reason": "Farrier came"})
        assert r.status_code == 200, r.text[:300]
    kept = {c["task_id"]: (c["outcome"], c[FIELD]["horses"]["horse-1"]) for c in db.task_completions.rows}
    assert kept == {"task-two": ("skipped", 3), "task-custom-plain": ("refused", 3)}


@pytest.mark.requires_mongo
def test_a_turnout_record_keeps_its_horses_versions_too(_require_mongo):
    # Turnout writes its own record (core/turnout_recording.py), in a transaction: real MongoDB.
    from .test_turnout_held_exceptions import MOVED, client_for, command, fixture
    from .test_turnout_truth import run

    async def check(db):
        _, task, app = await fixture(db, horses=("juniper", "willow"))
        await db.care_instruction_changes.insert_many([_change("juniper", 1, barn_id="barn"),
                                                       _change("juniper", 2, barn_id="barn")])
        juniper = {**MOVED, "horse_id": "juniper"}
        async with client_for(app) as client:
            r = await client.post("/api/tasks/turnout/complete",
                                  json=command(task, [juniper, MOVED], "done", explained=False))
            assert r.status_code == 200, r.text
        stored = await db.task_completions.find_one({"task_id": "turnout"})
        assert stored and FIELD in stored, stored   # the turnout record keeps its versions at all
        kept = stored[FIELD]
        assert kept["horses"] == {"juniper": 2, "willow": None} and "hay" not in kept
    run(check)


def test_an_owner_reading_a_shared_dose_never_gets_another_familys_horse_or_its_version(monkeypatch):
    """Care and Safety review (24 Dec 2026, 8029154037): ``horses`` holds every horse on the task, other families'
    included, so no read outside barn staff may pass it on. Every reply that carries the whole completion document is
    behind barn_scope.require_barn_staff (complete, skip, a completion's receipt). The medications-given list is the
    owner-side read that loads whole completion documents (core/care_dose_list.doses_for_horse), for an owner, a
    lessee or someone who speaks for the horse; each row is built from named fields, so the field never reaches them."""
    import json

    from core import care_dose_list, care_note_release

    from .test_care_owner_dose_list import PATH, _items, _world
    from .test_owner_sees_everything import OWNER, _client
    monkeypatch.setenv(care_dose_list.ENV, "1")
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    monkeypatch.delenv(care_note_release.REVIEW_ENV, raising=False)
    db = _world("c-shared")
    # A dose on Bella and another family's horse, given on one task: the event names both horses, and the record keeps
    # both horses' versions, in the shape complete_task stores (the first test in this file).
    db.task_events.rows[-1]["subject_horse_ids"] = ["h-bella", "h-other-family"]
    db.task_completions.rows[-1][FIELD] = {"read_at": "2026-12-24T08:00:00+00:00",
                                           "horses": {"h-bella": 2, "h-other-family": 5}}
    row = _items(db, OWNER)["c-shared"]
    assert row["medication"] == "Bute" and row["outcome"] == "done"   # the owner reads the dose itself
    assert FIELD not in row
    text = json.dumps(_client(db, OWNER).get(PATH).json())
    assert "h-other-family" not in text and FIELD not in text
