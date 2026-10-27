"""Honest task outcomes (FF-21-R004), behind CARE_TASK_OUTCOMES_ENABLED.

With the switch on, a partial outcome leaves the task open, every outcome
other than done needs a reason, and a later outcome still closes the task.
With it off, today's behaviour is unchanged. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import care_task_outcomes as outcomes
from core import community_help as ch
from task_engine import CompleteBody, TaskEngine

from .test_community_help import (GROOM, RIDER, TRAINER, _capture_audit, _client, _enable_facility,
                                  _opt_in, _report, _seeded_db)


def _complete(db, task_id, ccid, outcome="done", **body):
    return asyncio.run(TaskEngine(db).complete_task(
        task_id, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), GROOM))


def _task(db, task_id):
    return next(t for t in db.tasks.rows if t["id"] == task_id)


def _event_types(db, task_id):
    return [e["event_type"] for e in db.task_events.rows if e.get("task_id") == task_id]


@pytest.fixture
def honest(monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")


@pytest.fixture(autouse=True)
def claim_index(monkeypatch):
    """Give the fake collection the partial unique index Mongo enforces."""
    coll = type(_seeded_db().task_completions)
    real_insert = coll.insert_one

    async def create_index(self, keys, **kwargs):
        return kwargs.get("name")

    async def insert_one(self, doc):
        claim = doc.get(outcomes.CLAIM_FIELD)
        if self.name == "task_completions" and claim is not None and any(
                r.get(outcomes.CLAIM_FIELD) == claim and r.get("barn_id") == doc.get("barn_id")
                and r.get("tenant_id") == doc.get("tenant_id") for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key: " + outcomes.CLAIM_INDEX)
        return await real_insert(self, doc)

    monkeypatch.setattr(coll, "create_index", create_index, raising=False)
    monkeypatch.setattr(coll, "insert_one", insert_one)
    outcomes._claim_index_ready.clear()


def test_switch_reads_the_environment():
    assert not outcomes.enabled({})
    assert outcomes.enabled({outcomes.ENV: "true"}) and outcomes.enabled({outcomes.ENV: "1"})
    assert not outcomes.enabled({outcomes.ENV: "0"})


def test_off_keeps_todays_behaviour(monkeypatch):
    monkeypatch.delenv(outcomes.ENV, raising=False)
    db = _seeded_db()
    result = _complete(db, "task-feed", "groom-partial-1", "partial")
    assert result["task"]["status"] == "completed"
    assert _task(db, "task-feed")["status"] == "completed"
    assert _event_types(db, "task-feed") == ["task.completed"]


def test_partial_leaves_the_task_open_and_a_later_outcome_closes_it(honest):
    db = _seeded_db()
    first = _complete(db, "task-feed", "groom-partial-1", "partial",
                      payload_actual={"reason": "Ran out of hay", "fed_lbs": 4})
    assert first["task"]["status"] == outcomes.OPEN_STATUS
    stored = _task(db, "task-feed")
    assert stored["status"] == "in_progress" and stored["client_completion_id"] is None
    assert first["completion"]["outcome"] == "partial"
    assert _event_types(db, "task-feed") == [outcomes.PARTIAL_EVENT]

    # The partial is kept, never canonical: the next outcome closes the task.
    done = _complete(db, "task-feed", "groom-done-1", "done")
    assert done["deduped"] is False and "duplicate_note_appended" not in done
    assert _task(db, "task-feed")["status"] == "completed"
    live = [c["outcome"] for c in db.task_completions.rows if not c.get("voided")]
    assert sorted(live) == ["done", "partial"]
    assert _event_types(db, "task-feed") == [outcomes.PARTIAL_EVENT, "task.completed"]

    # Replaying the partial's key still returns the partial, not a new record.
    again = _complete(db, "task-feed", "groom-partial-1", "partial",
                      payload_actual={"reason": "Ran out of hay", "fed_lbs": 4})
    assert again["deduped"] is True and again["completion"]["outcome"] == "partial"


def test_outcomes_other_than_done_need_a_reason(honest):
    db = _seeded_db()
    for outcome in ("partial", "skipped", "refused", "issue"):
        with pytest.raises(HTTPException) as err:
            _complete(db, "task-feed", f"groom-{outcome}-1", outcome)
        assert err.value.status_code == 422 and err.value.detail["code"] == "care_outcome_reason_required"
    assert db.task_completions.rows == [] and _task(db, "task-feed")["status"] == "scheduled"

    # A note is a reason too; done needs none.
    assert _complete(db, "task-water", "groom-issue-1", "issue", notes="Trough cracked")["task"]["status"] == "completed"
    assert _complete(db, "task-custom-plain", "groom-done-2", "done")["task"]["status"] == "completed"


def test_a_partial_runs_no_category_side_effects_until_the_task_closes(honest):
    db = _seeded_db()
    _complete(db, "task-vet", "groom-vet-partial", "partial", notes="Vet ran late; one horse seen")
    assert db.vet_records.rows == []
    _complete(db, "task-vet", "groom-vet-done", "done")
    assert len(db.vet_records.rows) == 1


def test_a_staff_partial_does_not_supersede_a_members_report(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed").json()["report"]

    _complete(db, "task-feed", "groom-partial-2", "partial", notes="Half fed")
    stored = next(r for r in db[ch.REPORTS_COLLECTION].rows if r["id"] == report["id"])
    assert stored["status"] == ch.REPORT_PENDING

    # The reviewer can still approve it, and the member's done closes the task.
    r = _client(TRAINER, db).post(f"/api/community-help/reports/{report['id']}/approve")
    assert r.status_code == 200, r.text
    assert r.json()["task"]["status"] == "completed"


def test_an_approved_partial_report_leaves_the_task_open(honest, monkeypatch):
    """Facilities FF-23-R006: partial evidence does not close the task."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    report = _report(db, RIDER, "task-feed", outcome="partial", notes="Only one flake left").json()["report"]
    r = _client(TRAINER, db).post(f"/api/community-help/reports/{report['id']}/approve")
    assert r.status_code == 200, r.text
    assert r.json()["task"]["status"] == outcomes.OPEN_STATUS
    assert _complete(db, "task-feed", "groom-done-3", "done")["task"]["status"] == "completed"


def test_voiding_after_partial_then_done_voids_the_done(honest):
    db = _seeded_db()
    _complete(db, "task-feed", "groom-partial-4", "partial", notes="Half fed")
    done = _complete(db, "task-feed", "groom-done-4", "done")
    asyncio.run(TaskEngine(db).void_completion("task-feed", "recorded by mistake", GROOM))
    rows = {c["id"]: c for c in db.task_completions.rows}
    assert rows[done["completion"]["id"]].get("voided") is True
    assert not any(c.get("voided") for c in rows.values() if c["outcome"] == "partial")
    assert _complete(db, "task-feed", "groom-done-5", "done")["task"]["status"] == "completed"


def test_turning_the_switch_off_never_strands_a_partly_done_task(honest, monkeypatch):
    db = _seeded_db()
    _complete(db, "task-feed", "groom-partial-5", "partial", notes="Half fed")
    assert _task(db, "task-feed")["status"] == "in_progress"
    monkeypatch.delenv(outcomes.ENV)
    done = _complete(db, "task-feed", "groom-done-6", "done")
    assert "duplicate_note_appended" not in done and _task(db, "task-feed")["status"] == "completed"


def test_a_late_partial_never_reopens_a_closed_task(honest):
    db = _seeded_db()
    _task(db, "task-feed")["status"] = "completed"  # closed by an outcome that raced ahead
    result = _complete(db, "task-feed", "groom-partial-6", "partial", notes="Half fed")
    assert result["task"]["status"] == "completed" and _task(db, "task-feed")["status"] == "completed"


def test_skip_needs_a_reason_when_on(honest):
    db = _seeded_db()
    from task_engine import SkipBody
    with pytest.raises(HTTPException) as err:
        asyncio.run(TaskEngine(db).skip_task("task-feed", SkipBody(client_completion_id="groom-skip-1"), GROOM))
    assert err.value.status_code == 422
    skipped = asyncio.run(TaskEngine(db).skip_task(
        "task-feed", SkipBody(client_completion_id="groom-skip-2", reason="Horse away at a show"), GROOM))
    assert skipped["task"]["status"] == "skipped"


def test_off_needs_no_reason_for_skipped_or_refused(monkeypatch):
    monkeypatch.delenv(outcomes.ENV, raising=False)
    db = _seeded_db()
    assert _complete(db, "task-feed", "groom-skip-3", "skipped")["task"]["status"] == "skipped"
    assert _complete(db, "task-water", "groom-refused-3", "refused")["task"]["status"] == "skipped"


def test_a_partial_recorded_by_mistake_can_be_voided(honest):
    db = _seeded_db()
    _complete(db, "task-feed", "groom-partial-7", "partial", notes="Wrong horse")
    asyncio.run(TaskEngine(db).void_completion("task-feed", "wrong horse", GROOM))
    assert all(c.get("voided") for c in db.task_completions.rows)
    assert _task(db, "task-feed")["status"] in ("due", "overdue", "scheduled")

    # With two partials, voiding one leaves the task partly done.
    _complete(db, "task-feed", "groom-partial-8", "partial", notes="Half fed")
    _complete(db, "task-feed", "groom-partial-9", "partial", notes="Rest of the hay")
    asyncio.run(TaskEngine(db).void_completion("task-feed", "duplicate entry", GROOM))
    assert _task(db, "task-feed")["status"] == "in_progress"



def test_two_completion_ids_racing_cannot_both_close_a_task(honest, monkeypatch):
    """FF-09-R010: both requests read "no canonical"; the index lets one win."""
    db = _seeded_db()
    real_find = type(db.task_completions).find_one
    blind = {"n": 0}

    async def stale_read(self, query, *args, **kwargs):
        # The second request read before the first one's write landed.
        if self.name == "task_completions" and outcomes.PROGRESS_FIELD in query and blind["n"] < 2:
            blind["n"] += 1
            return None
        return await real_find(self, query, *args, **kwargs)

    monkeypatch.setattr(type(db.task_completions), "find_one", stale_read)
    first = _complete(db, "task-feed", "groom-race-a", "done")
    second = _complete(db, "task-feed", "groom-race-b", "done")
    assert first["deduped"] is False and "duplicate_note_appended" not in first
    assert second["duplicate_note_appended"] is True
    assert second["completion"]["id"] == first["completion"]["id"]
    live = [c for c in db.task_completions.rows if not c.get("voided")]
    assert [c["client_completion_id"] for c in live] == ["groom-race-a"]
    loser = next(c for c in db.task_completions.rows if c["client_completion_id"] == "groom-race-b")
    assert loser["voided_reason"] == "duplicate_concurrent_completion" and outcomes.CLAIM_FIELD not in loser
    assert [e["event_type"] for e in db.task_events.rows].count("task.completed") == 1


def test_a_void_releases_the_claim_so_the_task_can_close_again(honest):
    db = _seeded_db()
    first = _complete(db, "task-feed", "groom-claim-1", "done")
    assert first["completion"][outcomes.CLAIM_FIELD] == "task-feed"
    asyncio.run(TaskEngine(db).void_completion("task-feed", "recorded on the wrong horse", GROOM))
    voided = next(c for c in db.task_completions.rows if c["id"] == first["completion"]["id"])
    assert outcomes.CLAIM_FIELD not in voided
    again = _complete(db, "task-feed", "groom-claim-2", "done")
    assert again["deduped"] is False and _task(db, "task-feed")["status"] == "completed"


def test_a_partial_carries_no_claim_and_off_writes_none(honest, monkeypatch):
    db = _seeded_db()
    part = _complete(db, "task-feed", "groom-claim-p", "partial", notes="Half")
    assert outcomes.CLAIM_FIELD not in part["completion"]
    monkeypatch.delenv(outcomes.ENV)
    off = _complete(db, "task-water", "groom-claim-off", "done")
    assert outcomes.CLAIM_FIELD not in off["completion"]


def test_a_queued_retry_racing_its_original_is_a_replay_not_a_duplicate(honest, monkeypatch):
    """Same client_completion_id twice past the idempotency read: the older
    (task_id, client_completion_id) index refuses the second insert."""
    db = _seeded_db()
    coll = type(db.task_completions)
    claimed_insert = coll.insert_one

    async def ccid_unique(self, doc):
        if self.name == "task_completions" and any(
                r.get("task_id") == doc.get("task_id") and r.get("client_completion_id") == doc.get("client_completion_id")
                for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key: task_id_1_client_completion_id_1",
                                    details={"keyPattern": {"task_id": 1, "client_completion_id": 1}})
        return await claimed_insert(self, doc)

    real_find = coll.find_one
    blind = {"n": 0}

    async def stale_idempotency_read(self, query, *args, **kwargs):
        if self.name == "task_completions" and "client_completion_id" in query and blind["n"] < 2:
            blind["n"] += 1
            return None
        return await real_find(self, query, *args, **kwargs)

    monkeypatch.setattr(coll, "insert_one", ccid_unique)
    monkeypatch.setattr(coll, "find_one", stale_idempotency_read)
    first = _complete(db, "task-feed", "groom-retry-1", "done")
    second = _complete(db, "task-feed", "groom-retry-1", "done")
    assert first["deduped"] is False
    assert second["deduped"] is True and second["completion"]["id"] == first["completion"]["id"]
    assert len(db.task_completions.rows) == 1


def test_an_index_that_cannot_be_built_never_blocks_recording_care(honest, monkeypatch):
    db = _seeded_db()

    async def broken(self, keys, **kwargs):
        raise RuntimeError("not authorized to create index")

    monkeypatch.setattr(type(db.task_completions), "create_index", broken, raising=False)
    outcomes._claim_index_ready.clear()
    result = _complete(db, "task-feed", "groom-noindex-1", "done")
    assert result["task"]["status"] == "completed"
    assert outcomes._claim_index_ready == set()  # retried on the next claimed write
    with pytest.raises(RuntimeError):  # startup bootstrap still reports it
        asyncio.run(outcomes.ensure_claim_index(db, strict=True))


def test_claim_conflicts_are_told_apart_from_other_unique_indexes():
    claim = DuplicateKeyError("E11000 duplicate key error index: " + outcomes.CLAIM_INDEX)
    ccid = DuplicateKeyError("E11000", details={"keyPattern": {"task_id": 1, "client_completion_id": 1}})
    by_pattern = DuplicateKeyError("E11000", details={"keyPattern": {"tenant_id": 1, "barn_id": 1,
                                                                     outcomes.CLAIM_FIELD: 1}})
    assert outcomes.is_claim_conflict(claim) and outcomes.is_claim_conflict(by_pattern)
    assert not outcomes.is_claim_conflict(ccid)
