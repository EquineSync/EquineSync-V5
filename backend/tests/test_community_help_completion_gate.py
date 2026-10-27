"""FF-23-R006 / QR-081 (FACILITY_FEATURES=help_completion_gate): an accepted
report satisfies its task only when the performer, the instructions and the
evidence support it; otherwise it is accepted as a factual report."""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from test_community_help import MANAGER, OWNER, _capture_audit, _client, _enable_facility, _report, ch  # noqa: F401
from test_community_help_v2 import DONE_AT, _join, _seeded


def _approve(db, report_id):
    return _client(MANAGER, db).post(f"/api/community-help/reports/{report_id}/approve", json={})


def _task(db, task_id):
    return next(t for t in db.tasks.rows if t["id"] == task_id)


def test_without_the_gate_approval_records_the_task_as_before(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]
    assert _approve(db, report["id"]).status_code == 200
    assert len(db.task_completions.rows) == 1


def test_a_report_with_no_completion_time_stays_a_factual_report(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate")
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]
    accepted = _approve(db, report["id"])
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["accepted_as"] == "factual_report" and body["report"]["accepted_as_reason"] == "no_completion_time"
    assert db.task_completions.rows == []
    assert "community_review_state" not in _task(db, "task-water")
    assert any(n["event_type"] == "community_help.report_accepted_factual" for n in db.notifications.rows)


def test_an_instruction_bound_task_is_not_completed_by_a_member_report(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate,community_help_v2")
    db = _seeded()
    _task(db, "task-water")["care_instruction_binding_id"] = "binding-1"
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water", performed_at=DONE_AT).json()["report"]
    body = _approve(db, report["id"]).json()
    assert body["accepted_as"] == "factual_report" and body["report"]["accepted_as_reason"] == "instruction_bound"
    assert db.task_completions.rows == []


def test_a_supported_report_still_completes_the_task(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate,community_help_v2")
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water", performed_at=DONE_AT).json()["report"]
    approved = _approve(db, report["id"])
    assert approved.status_code == 200 and "accepted_as" not in approved.json()
    assert len(db.task_completions.rows) == 1


def test_a_held_care_assignment_leaves_a_factual_report(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate,community_help_v2")
    from task_engine import TaskEngine

    async def held(self, *args, **kwargs):
        raise HTTPException(409, {"code": "care_assignment_held", "message": "held"})
    monkeypatch.setattr(TaskEngine, "complete_task", held)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water", performed_at=DONE_AT).json()["report"]
    body = _approve(db, report["id"]).json()
    assert body["accepted_as"] == "factual_report" and body["report"]["accepted_as_reason"] == "care_assignment_held"
