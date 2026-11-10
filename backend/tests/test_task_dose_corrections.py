"""Founder C59 on the dose a person records on screen, a medication task's completion: the person who recorded it may
correct or void it within 24 hours (of the server receiving it), barn management (admin, barn owner, barn manager) at
any time, always with a reason, and the original is kept. Other care keeps its own rule. Fake DB, no network."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from core import dose_corrections
from core import care_task_outcomes as outcomes
from task_engine import TaskEngine

from .test_community_help import ADMIN, GROOM, MANAGER, TRAINER, _capture_audit, _seeded_db, _user
from .test_care_task_corrections import _app, _complete, _correct
from .test_care_task_outcomes import claim_index  # noqa: F401  (autouse: the fake enforces the claim index)

GROOM_2 = _user("groom-2", "groom")
BARN_OWNER = _user("barn-owner-1", "barn_owner")


@pytest.fixture
def honest(monkeypatch):   # the corrections route is mounted only with the switch on
    monkeypatch.setenv(outcomes.ENV, "1")
    _capture_audit(monkeypatch)


def _dose(db, *, by=GROOM, hours_ago=1.0, task_id="task-med", ccid="dose-given-1"):
    result = _complete(db, task_id, ccid, "done", user=by)
    row = next(r for r in db.task_completions.rows if r["id"] == result["completion"]["id"])
    row["server_received_at"] = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    return row


def _void(db, user, reason, task_id="task-med"):
    return _app(db, user).post(f"/api/tasks/{task_id}/void", json={} if reason is None else {"reason": reason})


# ---------------- correcting a dose ----------------

def test_the_recorder_corrects_within_24_hours_and_the_original_is_kept(honest):
    db = _seeded_db()
    row = _dose(db, hours_ago=23)
    fixed = _correct(db, GROOM, "task-med", row["id"], "refused", reason="horse spat it out")
    assert fixed.status_code == 200, fixed.text
    assert row["outcome"] == "refused" and row["original_outcome"] == "done"
    (kept,) = db[outcomes.CORRECTIONS].rows
    assert (kept["before"]["outcome"], kept["after"]["outcome"], kept["reason"]) == ("done", "refused", "horse spat it out")


@pytest.mark.parametrize("who,hours_ago,detail", [
    (GROOM, 25, dose_corrections.WINDOW_PASSED),
    (GROOM_2, 1, dose_corrections.NOT_YOURS),
    (TRAINER, 1, dose_corrections.NOT_YOURS),   # a trainer is not management for a dose (C59)
])
def test_only_the_recorder_within_24_hours_or_management_corrects_a_dose(honest, who, hours_ago, detail):
    db = _seeded_db()
    row = _dose(db, hours_ago=hours_ago)
    refused = _correct(db, who, "task-med", row["id"], "refused")
    assert (refused.status_code, refused.json()["detail"]) == (403, detail)
    assert row["outcome"] == "done" and db[outcomes.CORRECTIONS].rows == []


@pytest.mark.parametrize("who", [MANAGER, ADMIN, BARN_OWNER])
def test_management_corrects_a_dose_at_any_time(honest, who):
    db = _seeded_db()
    row = _dose(db, hours_ago=24 * 30)
    assert _correct(db, who, "task-med", row["id"], "refused").status_code == 200
    assert row["outcome"] == "refused"


def test_a_dose_whose_recording_time_is_unknown_is_managements_to_correct(honest):
    db = _seeded_db()
    row = _dose(db)
    row.pop("server_received_at")
    assert _correct(db, GROOM, "task-med", row["id"], "refused").status_code == 403
    assert _correct(db, MANAGER, "task-med", row["id"], "refused").status_code == 200


def test_a_dose_correction_reason_follows_the_dose_rule(honest):
    db = _seeded_db()
    row = _dose(db)
    refused = _correct(db, GROOM, "task-med", row["id"], "refused", reason="x" * 600)
    assert refused.status_code == 422 and row["outcome"] == "done"


def test_other_care_keeps_its_rule(honest):
    db = _seeded_db()
    done = _complete(db, "task-feed", "feed-given-1", "done", user=GROOM)
    row = next(r for r in db.task_completions.rows if r["id"] == done["completion"]["id"])
    row["server_received_at"] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    assert _correct(db, TRAINER, "task-feed", row["id"], "skipped").status_code == 200   # a trainer still may
    assert _correct(db, GROOM, "task-feed", row["id"], "refused", ccid="fix-000002").status_code == 200   # any time


# ---------------- voiding a dose ----------------

@pytest.mark.parametrize("reason", [None, "", "   "])
def test_voiding_a_dose_needs_a_reason(honest, reason):
    db = _seeded_db()
    row = _dose(db)
    refused = _void(db, GROOM, reason)
    assert (refused.status_code, refused.json()["detail"]) == (422, dose_corrections.REASON_REQUIRED)
    assert not row.get("voided")


def test_the_recorder_voids_a_dose_with_a_reason_and_the_record_stays(honest):
    db = _seeded_db()
    row = _dose(db, hours_ago=2)
    voided = _void(db, GROOM, "  entered on the wrong horse ")
    assert voided.status_code == 200, voided.text
    assert row["voided"] is True and row["voided_reason"] == "entered on the wrong horse"
    assert row["voided_by_user_id"] == GROOM["id"] and row["voided_at"]
    assert row["outcome"] == "done" and row in db.task_completions.rows   # kept, marked void


@pytest.mark.parametrize("who,hours_ago,detail", [
    (GROOM, 25, dose_corrections.WINDOW_PASSED),
    (GROOM_2, 1, dose_corrections.NOT_YOURS),
    (TRAINER, 1, dose_corrections.NOT_YOURS),
])
def test_only_the_recorder_within_24_hours_or_management_voids_a_dose(honest, who, hours_ago, detail):
    db = _seeded_db()
    row = _dose(db, hours_ago=hours_ago)
    refused = _void(db, who, "a reason")
    assert (refused.status_code, refused.json()["detail"]) == (403, detail)
    assert not row.get("voided")


def test_management_voids_an_old_dose(honest):
    db = _seeded_db()
    row = _dose(db, hours_ago=24 * 30)
    assert _void(db, BARN_OWNER, "duplicate").status_code == 200 and row["voided"] is True


def test_a_dose_voided_by_someone_else_meanwhile_is_not_voided_twice(honest, monkeypatch):
    db = _seeded_db()
    row = _dose(db)
    real = dose_corrections.require_reason

    def someone_voids_first(value):
        row.update({"voided": True, "voided_by_user_id": MANAGER["id"], "voided_reason": "theirs"})
        return real(value)
    monkeypatch.setattr(dose_corrections, "require_reason", someone_voids_first)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(TaskEngine(db).void_completion("task-med", "mine", GROOM))
    assert caught.value.status_code == 409
    assert row["voided_by_user_id"] == MANAGER["id"] and row["voided_reason"] == "theirs"


def test_other_care_is_still_voided_by_any_staff_with_no_reason(honest):
    db = _seeded_db()
    _complete(db, "task-feed", "feed-given-2", "done", user=GROOM)
    voided = _void(db, GROOM_2, None, task_id="task-feed")
    assert voided.status_code == 200, voided.text
    row = next(r for r in db.task_completions.rows if r["task_id"] == "task-feed")
    assert row["voided_reason"] == "voided" and "voided_at" not in row
