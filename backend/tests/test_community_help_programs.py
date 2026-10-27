"""FF-23-R001 / FF-22-R007 (FACILITY_FEATURES=help_programs), QR-080: each
program chooses open, invitation-only or request-to-join with approval, names
its own qualifications, and may require them for a task type."""
from __future__ import annotations

import pytest

from test_community_help import MANAGER, OWNER, RIDER, TRAINER, _capture_audit, _client, _enable_facility, _opt_in, _report, _seeded_db  # noqa: F401

P = "/api/community-help/programs"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "help_programs")


def rules(db, actor=MANAGER, **body):
    current = next(p for p in _client(actor, db).get(P).json()["programs"] if p["scope"] == body.get("scope", "facility"))
    return _client(actor, db).put(f"{P}/rules", json={"scope": "facility", "trainer_user_id": None,
                                                      "version": current["version"], **body})


def admit(db, actor, user_id, action, **extra):
    return _client(actor, db).post(f"{P}/admissions", json={"scope": "facility", "trainer_user_id": None,
                                                            "user_id": user_id, "action": action, **extra})


def board_ids(db, member):
    return {t["id"] for t in _client(member, db).get("/api/community-help/board").json()["tasks"]}


def test_switch_off_keeps_open_joining_and_hides_programs(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    assert _client(MANAGER, db).get(P).status_code == 404
    assert "task-water" in board_ids(db, OWNER)


def test_request_to_join_needs_approval_before_participation(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    assert rules(db, join_mode="request").status_code == 200
    _opt_in(db, OWNER)
    assert _client(OWNER, db).get("/api/community-help/board").json()["scope"]["mode"] == "not_admitted"
    assert _report(db, OWNER, "task-water").status_code in (403, 404)
    assert admit(db, OWNER, OWNER["id"], "request").status_code == 200
    assert admit(db, OWNER, OWNER["id"], "approve").status_code == 403  # members do not approve themselves
    assert admit(db, MANAGER, OWNER["id"], "approve").status_code == 200
    assert "task-water" in board_ids(db, OWNER)
    assert admit(db, MANAGER, OWNER["id"], "revoke").status_code == 200
    assert _client(OWNER, db).get("/api/community-help/board").json()["scope"]["mode"] == "not_admitted"


def test_invitation_only_programs_admit_by_invitation(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, join_mode="invitation")
    _opt_in(db, OWNER)
    assert admit(db, OWNER, OWNER["id"], "request").status_code == 409
    assert admit(db, OWNER, OWNER["id"], "accept").status_code == 409
    assert admit(db, MANAGER, OWNER["id"], "invite").status_code == 200
    assert admit(db, OWNER, OWNER["id"], "accept").status_code == 200
    assert "task-water" in board_ids(db, OWNER)
    assert admit(db, MANAGER, MANAGER["id"], "invite").status_code == 422  # staff are not community members


def test_a_task_type_can_require_a_program_qualification(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    assert rules(db, qualifications=["Safe around hoses"], task_requirements={"water_refill": ["Gate checks"]}).status_code == 422
    assert rules(db, qualifications=["Safe around hoses"], task_requirements={"water_refill": ["safe around hoses"]}).status_code == 200
    _opt_in(db, OWNER)
    assert "task-water" not in board_ids(db, OWNER)
    assert _report(db, OWNER, "task-water").status_code == 403
    assert admit(db, MANAGER, OWNER["id"], "qualify", qualifications=["Safe around hoses"]).status_code == 200
    assert "task-water" in board_ids(db, OWNER)
    assert _report(db, OWNER, "task-water").status_code == 200


def test_only_the_program_operator_changes_its_rules(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    assert rules(db, actor=TRAINER, join_mode="request").status_code == 403
    assert rules(db, join_mode="request").status_code == 200
    stale = _client(MANAGER, db).put(f"{P}/rules", json={"scope": "facility", "trainer_user_id": None, "version": 0, "join_mode": "open"})
    assert stale.status_code == 409
