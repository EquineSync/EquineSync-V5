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
    listed = _client(actor, db).get(P).json().get("programs", [])
    current = next((p for p in listed if p["scope"] == body.get("scope", "facility")), {"version": 0})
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
    assert admit(db, MANAGER, OWNER["id"], "approve").status_code == 409  # nothing to approve before a request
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
    assert rules(db, qualifications=["Safe around hoses"], task_requirements={"water refill": ["Safe around hoses"]}).status_code == 422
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


def test_an_open_program_member_can_be_removed_and_can_withdraw(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    assert admit(db, MANAGER, OWNER["id"], "revoke").status_code == 200
    assert _client(OWNER, db).get("/api/community-help/board").json()["scope"]["mode"] == "not_admitted"
    assert _report(db, OWNER, "task-water").status_code == 403


def test_switching_to_request_mode_keeps_current_members(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, OWNER)
    switched = rules(db, join_mode="request")
    assert switched.status_code == 200 and switched.json()["carried_over"] == 1
    assert "task-water" in board_ids(db, OWNER)


def test_operators_only_admit_members_of_their_barn(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    db.users.rows.append({"id": "far-owner", "role": "horse_owner", "barn_id": "barn-2", "email": "f@example.test"})
    rules(db, join_mode="invitation")
    assert admit(db, MANAGER, "far-owner", "invite").status_code == 422


def test_each_trainer_program_keeps_its_own_qualifications(monkeypatch, on):
    _capture_audit(monkeypatch)
    from test_community_help import TRAINER_2
    db = _seeded_db()
    db.horses.rows[1]["trainer_id"] = "trainer-2"  # Bella (owner-1's horse) joins trainer-2's roster
    db.horses.rows[0]["owner_id"] = "owner-1"      # and Comet (trainer-1) is owner-1's too
    for trainer in (TRAINER, TRAINER_2):
        assert _client(trainer, db).put("/api/community-help/settings/trainer", json={"enabled": True}).status_code == 200
    _opt_in(db, OWNER)
    tr = lambda t: {"scope": "trainer", "trainer_user_id": t["id"]}
    put = lambda t, **b: _client(t, db).put(f"{P}/rules", json={**tr(t), "version": 0, **b})
    assert put(TRAINER, qualifications=["Safe around hoses"], task_requirements={"water_refill": ["Safe around hoses"]}).status_code == 200
    assert put(TRAINER_2, qualifications=["Safe around hoses"]).status_code == 200
    give = _client(TRAINER_2, db).post(f"{P}/admissions", json={**tr(TRAINER_2), "user_id": OWNER["id"], "action": "qualify",
                                                                  "qualifications": ["Safe around hoses"]})
    assert give.status_code == 200
    db.tasks.rows.append({**next(t for t in db.tasks.rows if t["id"] == "task-water"), "id": "task-water-comet", "linked_horse_ids": ["horse-1"]})
    ids = board_ids(db, OWNER)
    assert "task-water" in ids            # Bella: trainer-2 requires nothing
    assert "task-water-comet" not in ids  # Comet: trainer-1 requires its own label, not trainer-2's
