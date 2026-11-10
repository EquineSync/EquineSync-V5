"""Explicit outcomes and append-only corrections (FF-21-R005, FF-09-R003,
FF-09-R007), behind CARE_TASK_OUTCOMES_ENABLED. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_task_outcomes as outcomes
from routes.care_task_corrections import build_router as build_corrections_router
from task_engine import CompleteBody, TaskEngine, build_router as build_task_router

from .test_community_help import GROOM, MANAGER, OWNER, RIDER, _capture_audit, _seeded_db, _user
from .test_care_task_outcomes import claim_index  # noqa: F401  (autouse: the fake enforces the claim index)

GROOM_2 = _user("groom-2", "groom")


@pytest.fixture
def honest(monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")


def _app(db, user):
    async def current():
        return dict(user)

    async def active():
        return None

    app = FastAPI()
    app.include_router(build_task_router(db, current, require_active_facility=active), prefix="/api")
    app.include_router(build_corrections_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _complete(db, task_id, ccid, outcome="done", user=GROOM, **body):
    return asyncio.run(TaskEngine(db).complete_task(
        task_id, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), user))


def _task(db, task_id):
    return next(t for t in db.tasks.rows if t["id"] == task_id)


def _correct(db, user, task_id, completion_id, outcome, reason="Recorded the wrong outcome", ccid="fix-000001"):
    return _app(db, user).post(f"/api/tasks/{task_id}/outcome-corrections", json={
        "client_correction_id": ccid, "completion_id": completion_id, "outcome": outcome, "reason": reason})


# ---------------- explicit outcomes ----------------

def test_a_completion_without_an_outcome_is_refused_when_on(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, GROOM)
    r = client.post("/api/tasks/task-feed/complete", json={"client_completion_id": "groom-no-outcome"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "care_outcome_required"
    assert db.task_completions.rows == []
    r = client.post("/api/tasks/task-feed/complete", json={"client_completion_id": "groom-said-done", "outcome": "done"})
    assert r.status_code == 200, r.text


def test_off_a_missing_outcome_still_means_done(monkeypatch):
    monkeypatch.delenv(outcomes.ENV, raising=False)
    _capture_audit(monkeypatch)
    db = _seeded_db()
    r = _app(db, GROOM).post("/api/tasks/task-feed/complete", json={"client_completion_id": "groom-no-outcome"})
    assert r.status_code == 200 and r.json()["completion"]["outcome"] == "done"


def test_bulk_validates_each_row_and_never_defaults_to_done(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    r = _app(db, GROOM).post("/api/tasks/bulk-complete", json={"items": [
        {"task_id": "task-feed", "client_completion_id": "bulk-feed-1", "outcome": "done"},
        {"task_id": "task-water", "client_completion_id": "bulk-water-1"},
        {"task_id": "task-custom-plain", "client_completion_id": "bulk-custom-1", "outcome": "skipped"},
    ]})
    assert r.status_code == 200
    rows = {x["task_id"]: x for x in r.json()["results"]}
    assert rows["task-feed"]["ok"] is True
    assert rows["task-water"]["ok"] is False and rows["task-water"]["error"]["code"] == "care_outcome_required"
    assert rows["task-custom-plain"]["ok"] is False
    assert rows["task-custom-plain"]["error"]["code"] == "care_outcome_reason_required"
    assert r.json()["succeeded"] == 1
    assert _task(db, "task-water")["status"] == "scheduled"


# ---------------- corrections ----------------

def test_a_correction_appends_and_keeps_the_original(honest, monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    done = _complete(db, "task-feed", "groom-done-1", "done", notes="Fed")
    cid = done["completion"]["id"]
    r = _correct(db, GROOM, "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["task_status"] == "skipped" and _task(db, "task-feed")["status"] == "skipped"
    row = body["correction"]
    assert row["before"]["outcome"] == "done" and row["after"]["outcome"] == "skipped"
    assert row["reason"] == "Horse was at the vet clinic" and row["corrected_by_user_id"] == "groom-1"
    stored = next(c for c in db.task_completions.rows if c["id"] == cid)
    assert stored["outcome"] == "skipped" and stored["original_outcome"] == "done"
    assert stored["notes"] == "Fed" and stored["correction_ids"] == [row["id"]]
    assert [e["event_type"] for e in db.task_events.rows][-1] == outcomes.CORRECTED_EVENT
    assert captured[-1]["action"] == "care.task_outcome.corrected"

    # A second correction keeps the first original outcome; the history lists both.
    r2 = _correct(db, MANAGER, "task-feed", cid, "done", reason="Vet visit was the day before", ccid="fix-000002")
    assert r2.status_code == 200 and _task(db, "task-feed")["status"] == "completed"
    stored = next(c for c in db.task_completions.rows if c["id"] == cid)
    assert stored["original_outcome"] == "done" and len(stored["correction_ids"]) == 2
    hist = _app(db, GROOM).get("/api/tasks/task-feed/outcome-corrections").json()["items"]
    assert [(h["before"]["outcome"], h["after"]["outcome"]) for h in hist] == [("done", "skipped"), ("skipped", "done")]


def test_a_correction_is_idempotent_and_refuses_a_reused_id(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-done-2", "done")["completion"]["id"]
    first = _correct(db, GROOM, "task-feed", cid, "issue", reason="Water trough cracked")
    again = _correct(db, GROOM, "task-feed", cid, "issue", reason="Water trough cracked")
    assert first.status_code == again.status_code == 200 and again.json()["replayed"] is True
    assert len(db.task_outcome_corrections.rows) == 1
    reused = _correct(db, GROOM, "task-feed", cid, "skipped", reason="Changed my mind")
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "care_correction_operation_reused"


def test_who_may_correct(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("users", [GROOM_2])
    cid = _complete(db, "task-feed", "groom-done-3", "done")["completion"]["id"]
    assert _correct(db, GROOM_2, "task-feed", cid, "skipped").status_code == 403  # another groom
    assert _correct(db, RIDER, "task-feed", cid, "skipped").status_code == 403    # not barn staff
    assert _correct(db, OWNER, "task-feed", cid, "skipped").status_code == 403
    assert _correct(db, MANAGER, "task-feed", cid, "skipped").status_code == 200  # barn lead


def test_correcting_to_partial_reopens_and_from_partial_closes(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-done-4", "done")["completion"]["id"]
    assert _correct(db, GROOM, "task-feed", cid, "partial", reason="Only half the hay").json()["task_status"] == "in_progress"
    stored = next(c for c in db.task_completions.rows if c["id"] == cid)
    assert stored[outcomes.PROGRESS_FIELD] is True
    # The task can now be finished, and the partial corrected back closes it again.
    r = _correct(db, GROOM, "task-feed", cid, "done", reason="Rest was given after all", ccid="fix-000003")
    assert r.status_code == 200 and _task(db, "task-feed")["status"] == "completed"


def test_a_partial_cannot_be_corrected_into_a_second_close(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _complete(db, "task-feed", "groom-partial-1", "partial", notes="Half")["completion"]["id"]
    _complete(db, "task-feed", "groom-done-5", "done")
    r = _correct(db, GROOM, "task-feed", pid, "done", reason="It was all done")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_task_closed"


def test_no_change_blank_reason_voided_and_other_barn(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-done-6", "done")["completion"]["id"]
    assert _correct(db, GROOM, "task-feed", cid, "done").status_code == 409
    assert _correct(db, GROOM, "task-feed", cid, "skipped", reason="  ").status_code == 422
    other = _user("manager-b2", "barn_manager", barn_id="barn-2")
    assert _correct(db, other, "task-feed", cid, "skipped").status_code == 404
    asyncio.run(TaskEngine(db).void_completion("task-feed", "mistake", GROOM))
    assert _correct(db, GROOM, "task-feed", cid, "skipped").status_code == 404


def test_turnout_and_vet_tasks_are_not_corrected_here(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("task_completions", [
        {"id": "c-turn", "task_id": "task-turnout", "barn_id": "barn-1", "tenant_id": "default", "outcome": "done",
         "completed_by_user_id": "groom-1", "voided": False},
        {"id": "c-vet", "task_id": "task-vet", "barn_id": "barn-1", "tenant_id": "default", "outcome": "done",
         "completed_by_user_id": "groom-1", "voided": False},
    ])
    for task_id, cid in (("task-turnout", "c-turn"), ("task-vet", "c-vet")):
        r = _correct(db, MANAGER, task_id, cid, "skipped")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_not_supported"
    assert db.task_outcome_corrections.rows == []


def test_skipped_and_done_move_both_ways(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-skip-1", "skipped", notes="Horse away")["completion"]["id"]
    assert _task(db, "task-feed")["status"] == "skipped"
    assert _correct(db, GROOM, "task-feed", cid, "done", reason="He was back by noon").json()["task_status"] == "completed"
    assert _correct(db, GROOM, "task-feed", cid, "refused", reason="He would not eat",
                    ccid="fix-000009").json()["task_status"] == "skipped"


def test_a_failure_after_the_ledger_row_resumes_on_retry(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-done-7", "done")["completion"]["id"]
    calls = {"n": 0}
    real_settle = outcomes._settle_status

    async def flaky_settle(*args, **kwargs):
        if calls["n"] == 0:
            calls["n"] += 1
            raise RuntimeError("process died")
        return await real_settle(*args, **kwargs)

    monkeypatch.setattr(outcomes, "_settle_status", flaky_settle)
    captured = _capture_audit(monkeypatch)
    with pytest.raises(RuntimeError):
        _correct(db, GROOM, "task-feed", cid, "partial", reason="Only half the hay")
    assert db.task_outcome_corrections.rows[0]["state"] == "applying"
    # The same correction, retried: it resumes instead of answering "no change".
    r = _correct(db, GROOM, "task-feed", cid, "partial", reason="Only half the hay")
    assert r.status_code == 200, r.text
    assert r.json()["correction"]["state"] == "applied" and _task(db, "task-feed")["status"] == "in_progress"
    stored = next(c for c in db.task_completions.rows if c["id"] == cid)
    assert stored["correction_ids"] == [db.task_outcome_corrections.rows[0]["id"]]
    assert len(db.task_outcome_corrections.rows) == 1
    # The resumed correction is audited and its event emitted exactly once.
    assert [c["action"] for c in captured].count("care.task_outcome.corrected") == 1
    assert [e["event_type"] for e in db.task_events.rows].count(outcomes.CORRECTED_EVENT) == 1
    again = _correct(db, GROOM, "task-feed", cid, "partial", reason="Only half the hay")
    assert again.json()["replayed"] is True
    assert [c["action"] for c in captured].count("care.task_outcome.corrected") == 1
    assert [e["event_type"] for e in db.task_events.rows].count(outcomes.CORRECTED_EVENT) == 1


def test_a_failure_after_the_applied_mark_still_records_the_audit(honest, monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-done-10", "done")["completion"]["id"]
    real_mark = outcomes.mark_audited
    calls = {"n": 0}

    async def die_before_mark(db_, key):
        if calls["n"] == 0:
            calls["n"] += 1
            raise RuntimeError("process died")
        return await real_mark(db_, key)

    monkeypatch.setattr(outcomes, "mark_audited", die_before_mark)
    with pytest.raises(RuntimeError):
        _correct(db, GROOM, "task-feed", cid, "skipped", reason="Away")
    assert db.task_outcome_corrections.rows[0]["state"] == "applied"
    r = _correct(db, GROOM, "task-feed", cid, "skipped", reason="Away")
    assert r.status_code == 200 and db.task_outcome_corrections.rows[0]["audited"] is True
    # Repeated rather than lost; the event was not repeated.
    assert [c["action"] for c in captured].count("care.task_outcome.corrected") == 2
    assert [e["event_type"] for e in db.task_events.rows].count(outcomes.CORRECTED_EVENT) == 1


def test_a_resend_that_loses_the_race_still_succeeds(honest, monkeypatch):
    """Same key twice: the slower request finds its own correction applied."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-done-9", "done")["completion"]["id"]
    real_update = type(db.task_completions).update_one
    state = {"raced": False}

    async def race_first(self, query, update, upsert=False):
        if self.name == "task_completions" and not state["raced"] and "correction_ids" in (update.get("$set") or {}):
            state["raced"] = True  # the first request's write lands just before this one's
            await real_update(self, query, update, upsert)
        return await real_update(self, query, update, upsert)

    monkeypatch.setattr(type(db.task_completions), "update_one", race_first)
    r = _correct(db, GROOM, "task-feed", cid, "skipped", reason="Away")
    assert r.status_code == 200, r.text
    assert db.task_outcome_corrections.rows[0]["state"] == "applied"


def test_a_concurrent_change_marks_the_correction_as_a_conflict(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-done-8", "done")["completion"]["id"]
    real_insert = type(db.task_outcome_corrections).insert_one

    async def insert_then_change(self, doc):
        await real_insert(self, doc)
        if self.name == outcomes.CORRECTIONS:  # someone else corrects the same row meanwhile
            next(c for c in db.task_completions.rows if c["id"] == cid)["outcome"] = "issue"

    monkeypatch.setattr(type(db.task_outcome_corrections), "insert_one", insert_then_change)
    r = _correct(db, GROOM, "task-feed", cid, "skipped", reason="Away")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_conflict"
    assert db.task_outcome_corrections.rows[0]["state"] == "conflict"
    assert _app(db, GROOM).get("/api/tasks/task-feed/outcome-corrections").json()["items"] == []


def test_corrections_move_the_closing_claim(honest, monkeypatch):
    """FF-09-R010 with corrections: to partial releases the claim, back takes it."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    cid = _complete(db, "task-feed", "groom-claim-c1", "done")["completion"]["id"]
    row = lambda: next(c for c in db.task_completions.rows if c["id"] == cid)  # noqa: E731
    assert row()[outcomes.CLAIM_FIELD] == "task-feed"
    _correct(db, GROOM, "task-feed", cid, "partial", reason="Only half the hay")
    assert outcomes.CLAIM_FIELD not in row()
    # With the claim released, a real closing completion is not a duplicate.
    later = _complete(db, "task-feed", "groom-claim-c2", "done")
    assert "duplicate_note_appended" not in later and later["completion"][outcomes.CLAIM_FIELD] == "task-feed"
    # And the partial cannot be corrected back into a second close.
    r = _correct(db, GROOM, "task-feed", cid, "done", reason="It was all done", ccid="fix-claim-2")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_task_closed"


def test_a_partial_corrected_to_done_takes_the_claim(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _complete(db, "task-feed", "groom-claim-p1", "partial", notes="Half")["completion"]["id"]
    r = _correct(db, GROOM, "task-feed", pid, "done", reason="The rest was given")
    assert r.status_code == 200 and _task(db, "task-feed")["status"] == "completed"
    stored = next(c for c in db.task_completions.rows if c["id"] == pid)
    assert stored[outcomes.CLAIM_FIELD] == "task-feed" and stored[outcomes.PROGRESS_FIELD] is False


def test_a_partial_corrected_to_done_takes_no_claim_without_the_index(honest, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _complete(db, "task-feed", "groom-claim-p2", "partial", notes="Half")["completion"]["id"]

    async def unavailable(*args, **kwargs):
        return False
    monkeypatch.setattr(outcomes, "ensure_claim_index", unavailable)
    r = _correct(db, GROOM, "task-feed", pid, "done", reason="The rest was given")
    assert r.status_code == 200, r.text
    assert outcomes.CLAIM_FIELD not in next(c for c in db.task_completions.rows if c["id"] == pid)


def test_a_correction_that_loses_the_claim_race_is_refused(honest, monkeypatch):
    """The index, not only the pre-check: another closer lands after it."""
    from pymongo.errors import DuplicateKeyError
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _complete(db, "task-feed", "groom-claim-p2", "partial", notes="Half")["completion"]["id"]
    coll = type(db.task_completions)
    real_update = coll.update_one

    async def claim_enforcing_update(self, query, update, upsert=False):
        claim = (update.get("$set") or {}).get(outcomes.CLAIM_FIELD)
        if self.name == "task_completions" and claim is not None:
            # A competing closing completion claimed the task meanwhile.
            raise DuplicateKeyError("E11000 duplicate key: " + outcomes.CLAIM_INDEX)
        return await real_update(self, query, update, upsert)

    monkeypatch.setattr(coll, "update_one", claim_enforcing_update)
    r = _correct(db, GROOM, "task-feed", pid, "done", reason="All done")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_task_closed"
    assert db.task_outcome_corrections.rows[0]["state"] == "conflict"
    stored = next(c for c in db.task_completions.rows if c["id"] == pid)
    assert stored["outcome"] == "partial" and outcomes.CLAIM_FIELD not in stored


def test_the_correction_event_keeps_when_its_reason_was_typed(honest):
    """Owner transparency T4: a replayed correction is emitted later, so the event carries the reason's own time."""
    db = _seeded_db()
    done = _complete(db, "task-feed", "groom-done-9", "done", notes="Fed")
    assert _correct(db, GROOM, "task-feed", done["completion"]["id"], "skipped").status_code == 200
    event = next(e for e in db.task_events.rows if e["event_type"] == outcomes.CORRECTED_EVENT)
    row = db.task_outcome_corrections.rows[0]
    assert row["corrected_at"] and event["payload_snapshot"]["corrected_at"] == row["corrected_at"]
