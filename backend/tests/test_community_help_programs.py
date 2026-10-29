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
    assert admit(db, MANAGER, OWNER["id"], "confirm_qualification", label="Safe around hoses").status_code == 200
    assert "task-water" in board_ids(db, OWNER)
    assert _report(db, OWNER, "task-water").status_code == 200
    assert admit(db, MANAGER, OWNER["id"], "qualify", qualifications=["Safe around hoses"]).status_code == 422  # retired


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
    give = _client(TRAINER_2, db).post(f"{P}/admissions", json={**tr(TRAINER_2), "user_id": OWNER["id"],
                                                                  "action": "confirm_qualification", "label": "Safe around hoses"})
    assert give.status_code == 200
    db.tasks.rows.append({**next(t for t in db.tasks.rows if t["id"] == "task-water"), "id": "task-water-comet", "linked_horse_ids": ["horse-1"]})
    ids = board_ids(db, OWNER)
    assert "task-water" in ids            # Bella: trainer-2 requires nothing
    assert "task-water-comet" not in ids  # Comet: trainer-1 requires its own label, not trainer-2's


# ---- FF-22-R007, founder 27 Oct: claimed, confirmed, expiring labels and a starter list ----

def qual(db, actor, user_id, action, label, **extra):
    return admit(db, actor, user_id, action, label=label, **extra)


def test_a_claimed_label_counts_only_once_confirmed(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    assert rules(db, qualifications=["Safe around hoses"], task_requirements={"water_refill": ["Safe around hoses"]}).status_code == 200
    _opt_in(db, OWNER)
    claim = qual(db, OWNER, OWNER["id"], "claim_qualification", "safe around hoses", expires_on="2099-01-01",
                 evidence="Barn safety course, card 4411")
    assert claim.status_code == 200, claim.text
    assert claim.json()["eligible_labels"] == []  # waiting for review never counts
    assert "task-water" not in board_ids(db, OWNER)
    assert qual(db, OWNER, OWNER["id"], "confirm_qualification", "Safe around hoses").status_code == 403
    assert qual(db, OWNER, RIDER["id"], "claim_qualification", "Safe around hoses").status_code == 403  # only for yourself
    assert qual(db, OWNER, OWNER["id"], "claim_qualification", "Gate checks").status_code == 422  # not this program's
    # A direct record cannot silently take over the waiting claim.
    assert qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Safe around hoses").json()["detail"]["code"] == "claim_waiting"
    ok = qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Safe around hoses", from_claim=True, expires_on=None)
    assert ok.status_code == 200, ok.text
    record = ok.json()["qualification_records"][0]
    assert record["confirmed"]["expires_on"] == "2099-01-01" and record["confirmed"]["evidence"] == "Barn safety course, card 4411"
    assert record["pending"] is None and ok.json()["eligible_labels"] == ["Safe around hoses"]
    assert "task-water" in board_ids(db, OWNER)
    # A renewal waits as a claim while the confirmed label stays in force.
    qual(db, OWNER, OWNER["id"], "claim_qualification", "Safe around hoses", expires_on="2100-01-01")
    assert "task-water" in board_ids(db, OWNER)
    declined = qual(db, MANAGER, OWNER["id"], "decline_qualification", "Safe around hoses", note="Card not readable")
    assert declined.status_code == 200 and declined.json()["eligible_labels"] == ["Safe around hoses"]
    assert qual(db, MANAGER, OWNER["id"], "remove_qualification", "Safe around hoses").json()["eligible_labels"] == []
    assert "task-water" not in board_ids(db, OWNER)


def test_an_expired_label_never_makes_someone_eligible(monkeypatch, on):
    from datetime import date
    from core import community_help_programs as programs
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, qualifications=["Safe around hoses"], task_requirements={"water_refill": ["Safe around hoses"]})
    _opt_in(db, OWNER)
    assert qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Safe around hoses", expires_on="2020-01-01").status_code == 422
    assert qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Safe around hoses", expires_on="2030-06-30").status_code == 200
    assert "task-water" in board_ids(db, OWNER)
    async def later(db, barn_id):
        return date(2030, 7, 1)
    monkeypatch.setattr(programs, "barn_today", later)
    assert "task-water" not in board_ids(db, OWNER)
    row = _client(OWNER, db).get(P).json()["programs"][0]["my_admission"]
    assert row["eligible_labels"] == [] and row["qualification_records"][0]["confirmed"]["expires_on"] == "2030-06-30"


def test_the_starter_list_can_be_switched_on(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    assert rules(db, task_requirements={"water_refill": ["Lunging"]}).status_code == 422
    assert rules(db, starter_list=True, task_requirements={"water_refill": ["lunging"]}).status_code == 200
    listed = _client(MANAGER, db).get(P).json()
    program = listed["programs"][0]
    assert program["starter_list"] is True and "First aid/CPR" in program["labels"]
    assert listed["starter_labels"][0] == "First aid/CPR"
    # A task still requires a starter label, so the list stays on until that requirement is removed.
    assert rules(db, starter_list=False).status_code == 422
    _opt_in(db, OWNER)
    assert qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Lunging").status_code == 200
    assert "task-water" in board_ids(db, OWNER)


def test_a_withdrawn_or_waiting_claim_never_cancels_a_confirmed_label(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, qualifications=["Safe around hoses"], task_requirements={"water_refill": ["Safe around hoses"]})
    _opt_in(db, OWNER)
    assert qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Safe around hoses", expires_on="2099-01-01").status_code == 200
    renewal = qual(db, OWNER, OWNER["id"], "claim_qualification", "Safe around hoses", expires_on="2100-01-01")
    assert renewal.json()["eligible_labels"] == ["Safe around hoses"]
    assert qual(db, OWNER, OWNER["id"], "withdraw_claim", "Safe around hoses").json()["eligible_labels"] == ["Safe around hoses"]
    # Recording again with a blank expiry keeps the label's expiry rather than dropping it.
    again = qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Safe around hoses")
    assert again.json()["qualification_records"][0]["confirmed"]["expires_on"] == "2099-01-01"
    # A claim withdrawn before any confirmation leaves nothing behind.
    _opt_in(db, RIDER)
    qual(db, RIDER, RIDER["id"], "claim_qualification", "Safe around hoses")
    assert qual(db, RIDER, RIDER["id"], "withdraw_claim", "Safe around hoses").json()["qualification_records"] == []


def test_a_retired_label_is_cleared_and_does_not_return(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, starter_list=True)
    _opt_in(db, OWNER)
    _opt_in(db, RIDER)
    assert qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Trailer driving").status_code == 200
    assert qual(db, RIDER, RIDER["id"], "claim_qualification", "Trailer driving").status_code == 200
    assert rules(db, starter_list=False).json()["labels_retired_from"] == 2
    assert rules(db, starter_list=True, task_requirements={"water_refill": ["Trailer driving"]}).status_code == 200
    assert "task-water" not in board_ids(db, OWNER)  # needs confirming again


def test_a_confirmation_from_before_a_label_returned_does_not_count(monkeypatch, on):
    from core import community_help_programs as programs
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, qualifications=["Safe around hoses"])
    _opt_in(db, OWNER)
    qual(db, MANAGER, OWNER["id"], "confirm_qualification", "Safe around hoses")

    async def skipped(*args, **kwargs):  # the tidy-up did not reach this member
        return 0
    monkeypatch.setattr(programs, "drop_retired_labels", skipped)
    rules(db, qualifications=[])
    rules(db, qualifications=["Safe around hoses"], task_requirements={"water_refill": ["Safe around hoses"]})
    assert "task-water" not in board_ids(db, OWNER)


def test_nothing_is_written_for_a_refused_request(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, qualifications=["Safe around hoses"])
    _opt_in(db, OWNER)
    assert qual(db, OWNER, OWNER["id"], "claim_qualification", "Safe around hoses", expires_on="2020-01-01").status_code == 422
    assert qual(db, MANAGER, RIDER["id"], "confirm_qualification", "Safe around hoses").status_code == 409  # not opted in
    assert db["community_help_admissions"].rows == []


def test_a_required_label_hides_a_task_but_never_blocks_an_alert(monkeypatch, on):
    """QR-095 (founder, 27 Oct, final): emergency or immediate-judgment action is never blocked."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, starter_list=True, task_requirements={"water_refill": ["Handling stallions"]})
    _opt_in(db, OWNER)
    assert "task-water" not in board_ids(db, OWNER)
    alert = _client(OWNER, db).post("/api/community-help/alerts", json={"horse_id": "horse-2", "kind": "injury",
                                                                        "message": "Cut on the left fore"})
    assert alert.status_code == 200, alert.text
    labels = _client(MANAGER, db).get(P).json()["starter_labels"]
    assert {"Injections", "Handling stallions"} <= set(labels) and len(labels) == 8


# ---- founder, 27 Oct: B31 (any opted-in member may alert) and B32 (the program's operator is copied) ----

def test_an_opted_in_member_not_yet_admitted_can_still_raise_an_alert(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    rules(db, join_mode="request")
    _opt_in(db, OWNER)
    board = _client(OWNER, db).get("/api/community-help/board").json()
    assert board["scope"]["mode"] == "not_admitted" and board["tasks"] == []  # tasks stay closed
    assert board["can_alert"] is True and "horse-2" in [h["id"] for h in board["alertable_horses"]]  # alerts are offered
    alert = _client(OWNER, db).post("/api/community-help/alerts", json={"horse_id": "horse-2", "kind": "injury",
                                                                        "message": "Swollen near hind"})
    assert alert.status_code == 200, alert.text



def test_the_page_alert_editor_admits_an_opted_in_member_not_yet_admitted(monkeypatch, on):
    """The page sends alerts through the care editor; its authorize step must use the alert scope (B31)."""
    import asyncio
    from fastapi import HTTPException
    from core import recovery_care_editors as editors
    db = _seeded_db()
    _enable_facility(db)
    rules(db, join_mode="request")
    _opt_in(db, OWNER)

    def authorize(name, subject):
        context = {"adapter": f"care_editor_{name}", "source_version": editors.SOURCE_VERSION,
                   "subject_id": subject, "record_id": None}
        try:
            asyncio.run(editors.authorize(db, OWNER, context))
            return 200
        except HTTPException as exc:
            return exc.status_code

    assert authorize("community_alert", OWNER["barn_id"]) == 200  # alerts need only opting in
    assert authorize("community_task", "task-water") == 403  # tasks still need admission

def test_an_alert_also_tells_the_program_operator(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    _enable_facility(db)
    _opt_in(db, RIDER)
    alert = _client(RIDER, db).post("/api/community-help/alerts", json={"horse_id": "horse-1", "kind": "injury",
                                                                        "message": "Lame on the right fore"})
    assert alert.status_code == 200, alert.text
    stored = db["community_help_alerts"].rows[-1]
    assert stored["route"] == "trainer" and stored["recipient_user_ids"][0] == "trainer-1"  # the built routing stands
    assert MANAGER["id"] in stored["operator_user_ids"]  # the facility program's operator, told
    assert stored["recipient_user_ids"] == ["trainer-1"]  # acknowledging and escalation stay with the built routing
    copies = [n for n in db["notifications"].rows if n["event_type"] == "community_help.alert_copy"]
    assert {n["user_id"] for n in copies} >= {MANAGER["id"]} and copies[0]["title"].startswith("For your information")
