"""FF-23 second pass (FACILITY_FEATURES=community_help_v2): when the work was
done, flat recorded values, a member's trimmed board, roster-scoped trainer
review, withdrawal flags and the approval recheck."""
from __future__ import annotations

import pytest

from test_community_help import (  # noqa: F401  (shared in-memory harness)
    ADMIN, MANAGER, OWNER, RIDER, TRAINER, TRAINER_2, _capture_audit, _client, _enable_facility, _opt_in,
    _report, _seeded_db, ch,
)

DONE_AT = "2026-10-25T07:30:00-05:00"
EARLIER = "2026-10-01T00:00:00+00:00"


def _seeded():
    # Tasks exist before the fixed done time used below.
    db = _seeded_db()
    for task in db.tasks.rows:
        task["created_at"] = EARLIER
    return db


def _join(db, member):
    # ...and so does the member's place in the program.
    result = _opt_in(db, member)
    for row in db[ch.MEMBERS_COLLECTION].rows:
        if row.get("user_id") == member["id"]:
            row["opted_in_at"] = EARLIER
    return result


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "community_help_v2")


def test_capabilities_say_what_is_not_built(monkeypatch):
    db = _seeded()
    off = _client(OWNER, db).get("/api/community-help/capabilities").json()
    assert off["v2"] is False and off["unavailable"] == {}
    monkeypatch.setenv("FACILITY_FEATURES", "community_help_v2")
    on_caps = _client(OWNER, db).get("/api/community-help/capabilities").json()
    assert on_caps["v2"] is True and {"photos", "join_modes", "qualifications"} <= set(on_caps["unavailable"])
    assert on_caps["views"] == ["available", "mine", "helped"]


def test_a_report_says_when_the_work_was_done_and_approval_records_that_time(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    assert _report(db, OWNER, "task-water").status_code == 422
    assert _report(db, OWNER, "task-water", performed_at="2099-01-01T00:00:00+00:00").status_code == 422
    assert _report(db, OWNER, "task-water", performed_at="2026-10-25T07:30:00").status_code == 422
    nested = _report(db, OWNER, "task-water", performed_at=DONE_AT, payload_actual={"amount": {"$gt": 1}})
    assert nested.status_code == 422
    made = _report(db, OWNER, "task-water", performed_at=DONE_AT, payload_actual={"litres": 40, "checked": True})
    assert made.status_code == 200, made.text
    report = made.json()["report"]
    assert report["performed_at"] == "2026-10-25T12:30:00+00:00"
    approved = _client(MANAGER, db).post(f"/api/community-help/reports/{report['id']}/approve", json={})
    assert approved.status_code == 200, approved.text
    completion = db.task_completions.rows[0]
    assert completion["completed_at"].startswith("2026-10-25T12:30:00")


def test_the_member_board_shows_no_staff_notes(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    next(t for t in db.tasks.rows if t["id"] == "task-water")["notes"] = "Staff only: owner disputes the bill"
    _enable_facility(db)
    _join(db, OWNER)
    tasks = _client(OWNER, db).get("/api/community-help/board").json()["tasks"]
    assert tasks and all("notes" not in t for t in tasks)


def test_a_trainer_reviews_only_their_own_roster(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, RIDER)
    report = _report(db, RIDER, "task-feed", performed_at=DONE_AT).json()["report"]  # horse-1, trainer-1's roster
    assert [r["id"] for r in _client(TRAINER_2, db).get("/api/community-help/review-queue").json()["reports"]] == []
    assert [r["id"] for r in _client(TRAINER, db).get("/api/community-help/review-queue").json()["reports"]] == [report["id"]]
    assert _client(TRAINER_2, db).post(f"/api/community-help/reports/{report['id']}/approve", json={}).status_code == 403
    assert _client(TRAINER_2, db).post(f"/api/community-help/reports/{report['id']}/reject", json={"note": "x"}).status_code == 403
    assert len(_client(MANAGER, db).get("/api/community-help/review-queue").json()["reports"]) == 1


def test_leaving_flags_waiting_reports_and_approval_rechecks_the_member(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water", performed_at=DONE_AT).json()["report"]
    assert _client(OWNER, db).put("/api/community-help/membership", json={"opted_in": False}).status_code == 200
    stored = next(r for r in db[ch.REPORTS_COLLECTION].rows if r["id"] == report["id"])
    assert stored["member_withdrawn_at"]
    refused = _client(MANAGER, db).post(f"/api/community-help/reports/{report['id']}/approve", json={})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "reporter_not_eligible"
    assert db.task_completions.rows == []
    # Rejecting with a reason is still possible.
    assert _client(MANAGER, db).post(f"/api/community-help/reports/{report['id']}/reject", json={"note": "Member left"}).status_code == 200


def test_editor_commands_refuse_before_the_receipt_is_claimed(monkeypatch, on):
    # The editor command claims a receipt after its preflight; these refusals
    # must come from the preflight so no attempt is left held.
    import asyncio
    from core.care_editor_commands import validate_registered
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, RIDER)
    future = {"client_report_id": "report-000009", "outcome": "done", "performed_at": "2099-01-01T00:00:00+00:00"}
    with pytest.raises(Exception) as refused:
        asyncio.run(validate_registered(db, "community_task", "report", future, RIDER, {"subject_id": "task-feed"}))
    assert refused.value.status_code == 422
    report = _report(db, RIDER, "task-feed", performed_at=DONE_AT).json()["report"]
    with pytest.raises(Exception) as outside:
        asyncio.run(validate_registered(db, "community_review", "approve", {"record_id": report["id"]}, TRAINER_2, {}))
    assert outside.value.status_code == 403
    _client(RIDER, db).put("/api/community-help/membership", json={"opted_in": False})
    with pytest.raises(Exception) as left:
        asyncio.run(validate_registered(db, "community_review", "approve", {"record_id": report["id"]}, MANAGER, {}))
    assert left.value.status_code == 409
    asyncio.run(validate_registered(db, "community_review", "reject", {"record_id": report["id"], "note": "Left"}, MANAGER, {}))


def test_turnout_reports_also_say_when_the_work_was_done(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    seen = {}

    async def fake_submit(db_, task, body, user, scope, request, performed_at=None):
        seen.update(performed_at=performed_at, payload=body.payload_actual)
        return {"report": {"id": "r-turnout", "performed_at": performed_at}, "deduped": False}
    monkeypatch.setattr("core.turnout_recording.submit_member_report", fake_submit)
    assert _report(db, OWNER, "task-turnout").status_code == 422
    assert _report(db, OWNER, "task-turnout", performed_at=DONE_AT, payload_actual={"gate": {"a": 1}}).status_code == 422
    assert _report(db, OWNER, "task-turnout", performed_at=DONE_AT, payload_actual={"paddock": "North"}).status_code == 200
    assert seen == {"performed_at": "2026-10-25T12:30:00+00:00", "payload": {"paddock": "North"}}


def test_a_clock_a_little_ahead_is_clamped_not_refused():
    from datetime import datetime, timezone
    from core import community_help_v2 as v2
    now = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)
    assert v2.performed_at("2026-10-26T12:02:00+00:00", now=now) == now.isoformat()
    with pytest.raises(Exception):
        v2.performed_at("2026-10-26T12:10:00+00:00", now=now)


def test_rejoining_clears_the_withdrawal_flag(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    report = _report(db, OWNER, "task-water", performed_at=DONE_AT).json()["report"]
    _client(OWNER, db).put("/api/community-help/membership", json={"opted_in": False})
    _join(db, OWNER)
    stored = next(r for r in db[ch.REPORTS_COLLECTION].rows if r["id"] == report["id"])
    assert "member_withdrawn_at" not in stored
    assert _client(MANAGER, db).post(f"/api/community-help/reports/{report['id']}/approve", json={}).status_code == 200


def test_approval_reads_the_reporters_role_in_this_barn(monkeypatch, on):
    # FD-50: a person whose home barn is elsewhere acts here with the role
    # their membership here gives them.
    from test_community_help import BARN
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    visitor = {"id": "visitor-1", "role": "trainer", "barn_id": "barn-elsewhere", "email": "v@example.test", "full_name": "Visitor"}
    db.users.rows.append(dict(visitor))
    db.account_memberships.rows.append({"id": "m1", "user_id": "visitor-1", "barn_id": BARN, "account_type": "facility",
                                        "membership_status": "active", "role": "horse_owner"})
    acting = {**visitor, "barn_id": BARN, "role": "horse_owner"}
    _join(db, acting)
    report = _report(db, acting, "task-water", performed_at=DONE_AT).json()["report"]
    from core import community_help_v2 as v2
    import asyncio
    assert asyncio.run(v2.reporter_still_eligible(db, BARN, report)) is None
    db.account_memberships.rows[0]["membership_status"] = "ended"
    assert "no longer a member" in asyncio.run(v2.reporter_still_eligible(db, BARN, report))


def test_the_work_cannot_predate_the_task_or_joining(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _opt_in(db, OWNER)  # joined now
    before_joining = _report(db, OWNER, "task-water", performed_at=DONE_AT)
    assert before_joining.status_code == 422 and "joined" in before_joining.json()["detail"]
    db = _seeded()
    _enable_facility(db)
    _join(db, OWNER)
    next(t for t in db.tasks.rows if t["id"] == "task-water")["created_at"] = "2026-10-25T13:00:00+00:00"
    before_task = _report(db, OWNER, "task-water", performed_at=DONE_AT)
    assert before_task.status_code == 422 and "task was created" in before_task.json()["detail"]


def test_trainers_see_and_decide_only_their_roster_and_facility_work(monkeypatch, on):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _join(db, RIDER)
    report = _report(db, RIDER, "task-feed", performed_at=DONE_AT).json()["report"]  # trainer-1's roster
    assert _client(TRAINER_2, db).post(f"/api/community-help/reports/{report['id']}/recuse", json={"note": "x"}).status_code == 403
    assert _client(TRAINER, db).post(f"/api/community-help/reports/{report['id']}/reject", json={"note": "Not done"}).status_code == 200
    assert _client(TRAINER_2, db).get("/api/community-help/review-queue").json()["recent_decisions"] == []
    assert len(_client(TRAINER, db).get("/api/community-help/review-queue").json()["recent_decisions"]) == 1
    # A facility task (no horse) is on no roster: any reviewer may decide it.
    task = next(t for t in db.tasks.rows if t["id"] == "task-water")
    task["linked_horse_ids"] = []
    _join(db, OWNER)
    facility = _report(db, OWNER, "task-water", client_report_id="report-000777", performed_at=DONE_AT)
    assert facility.status_code == 200, facility.text
    rid = facility.json()["report"]["id"]
    assert rid in [r["id"] for r in _client(TRAINER_2, db).get("/api/community-help/review-queue").json()["reports"]]
    from core import community_help_v2 as v2
    assert v2.roster_covers({"horse-1"}, []) and v2.roster_covers(None, ["horse-9"]) and not v2.roster_covers({"horse-1"}, ["horse-2"])


def test_with_the_switch_off_approval_records_the_report_time(monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded()
    _enable_facility(db)
    _opt_in(db, OWNER)
    report = _report(db, OWNER, "task-water", performed_at=DONE_AT).json()["report"]
    assert report["performed_at"] is None
    assert _client(MANAGER, db).post(f"/api/community-help/reports/{report['id']}/approve", json={}).status_code == 200
    stored = next(r for r in db[ch.REPORTS_COLLECTION].rows if r["id"] == report["id"])
    assert db.task_completions.rows[0]["completed_at"].startswith(stored["reported_at"][:16])
