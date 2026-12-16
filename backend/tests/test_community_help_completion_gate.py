"""FF-23-R006 / QR-081 (FACILITY_FEATURES=help_completion_gate): an accepted
report satisfies its task only when the performer, the instructions and the
evidence support it; otherwise it is accepted as a factual report."""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from test_community_help import MANAGER, OWNER, _capture_audit, _client, _enable_facility, _receipts, _report, _review_command, ch  # noqa: F401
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


def test_the_gate_needs_community_help_v2(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate")
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]
    approved = _approve(db, report["id"])
    assert approved.status_code == 200 and "accepted_as" not in approved.json()
    assert len(db.task_completions.rows) == 1


def test_a_report_filed_before_v2_has_no_completion_time_and_stays_factual(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]  # filed with v2 off: no performed_at
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate,community_help_v2")
    accepted = _approve(db, report["id"])
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["accepted_as"] == "factual_report" and body["report"]["accepted_as_reason"] == "no_completion_time"
    assert db.task_completions.rows == []
    assert "community_review_state" not in _task(db, "task-water")
    assert any(n["event_type"] == "community_help.report_accepted_factual" for n in db.notifications.rows)


def test_an_appealed_report_accepted_as_factual_releases_its_task(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]
    task = _task(db, "task-water")
    task.pop("community_report_id", None)  # as after a rejection and an appeal
    task["community_review_state"] = "pending"
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate,community_help_v2")
    assert _approve(db, report["id"]).json()["accepted_as"] == "factual_report"
    assert "community_review_state" not in _task(db, "task-water")


def test_a_task_staff_already_recorded_is_not_accepted_as_factual(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]
    _task(db, "task-water")["status"] = "completed"
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate,community_help_v2")
    refused = _approve(db, report["id"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "task_already_recorded"
    import asyncio
    from core import community_help_v2 as v2
    with pytest.raises(HTTPException):
        asyncio.run(v2.check_review(db, "barn-1", MANAGER, "approve", next(r for r in db[ch.REPORTS_COLLECTION].rows if r["id"] == report["id"])))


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


def test_an_unread_urgent_change_holds_an_approval_only_where_a_task_is_recorded(monkeypatch):
    from core import care_instruction_reviews as cir
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water").json()["report"]  # no performed_at: factual under the gate

    async def held(*args, **kwargs):
        raise HTTPException(409, {"code": "instruction_review_required", "message": cir.HOLD_MESSAGE})
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "require_reviewed", held)
    refused = _review_command(db, MANAGER, "approve", {"record_id": report["id"]}, "gate-off-00001")
    assert (refused.status_code, refused.json()["detail"]["message"], _receipts(db)) == (409, cir.HOLD_MESSAGE, [])
    monkeypatch.setenv("FACILITY_FEATURES", "help_completion_gate,community_help_v2")
    accepted = _review_command(db, MANAGER, "approve", {"record_id": report["id"]}, "gate-on-000001")
    assert accepted.status_code == 200 and accepted.json()["result"]["accepted_as"] == "factual_report", accepted.text
    assert _receipts(db) == [("gate-on-000001", "completed")] and db.task_completions.rows == []
