"""C65's hold on every way a task settles as done (the lead's ruling of 13 Nov 2026).

A worker with an open need for an urgent care-instruction change cannot record that horse's task as done or partly done
until they review it (core/care_instruction_reviews.require_reviewed). Before this file, a correction of a recorded
outcome (POST /tasks/{id}/outcome-corrections, core/care_task_outcomes.correct) never met that hold: record "skipped",
then correct it to "done", and the task settled as completed with the urgent change unread. A correction to an outcome
the hold covers (done, partial) from anything but done (an uncovered outcome, or a partial, which leaves the task open)
meets the hold exactly as completing the task would (the lead, 15 Nov 2026); a correction away from done is never held.

Real app and a local replica set, as in test_care_instruction_reviews_merged; the correction routes are mounted over
the same database as the server mounts them (they exist only with CARE_TASK_OUTCOMES_ENABLED on). No screen sends a
correction yet, so the requests are the API's own. Dates are relative to now."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_instruction_reviews as cir
from core import care_task_outcomes as outcomes
from core.auth import create_token
from routes.care_instruction_reviews import build_router as build_reviews_router
from routes.care_task_corrections import build_router as build_corrections_router

BARN = "barn_corr"
USERS = {"mgr_c": "barn_manager", "groom_c": "groom", "groom_d": "groom", "trainer_c": "trainer"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "X-Active-Barn": BARN,
            "Content-Type": "application/json"}


def at(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setenv(outcomes.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Correction Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                           "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in USERS.items()])
    db.horses.insert_one({"id": "h_c", "barn_id": BARN, "name": "Juniper", "status": "active"})
    db.horse_care_profiles.insert_one({"id": "hcp_c", "horse_id": "h_c", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Senior", "amount": "2 qt"}})
    due = at(hours=-1)   # its window opened an hour ago
    db.tasks.insert_one({"id": "t_c", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Grain",
                         "linked_horse_ids": ["h_c"], "assignee_user_id": "groom_c", "assignee_role": None,
                         "scheduled_at": due, "window_start": due, "window_end": at(hours=2), "status": "scheduled",
                         "priority": "standard", "created_at": at(days=-1), "updated_at": at(days=-1)})
    return db


def change(client, *, urgent=True):
    r = client.post("/api/horse-ledger/h_c/care-plan-changes", headers=h("mgr_c"),
                    json={"reason": "Vet: no grain", "urgent": urgent, "sections": {"feeding": {"amount": "none"}}})
    assert r.status_code == 200, r.text
    return r.json()["instruction_review"]


def record(client, outcome, key, **extra):
    body = {"client_completion_id": key, "outcome": outcome, **extra}
    if outcome != "done":
        body.setdefault("notes", "Horse was out at the time")
    return client.post("/api/tasks/t_c/complete", headers=h("groom_c"), json=body)


def as_groom(db, method, path, *, uid="groom_c", **kw):
    """The correction and review routes as this person (the groom by default), over the same real database."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {"id": uid, "role": USERS[uid], "barn_id": BARN, "full_name": uid.title()}
        app = FastAPI()
        app.include_router(build_corrections_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        app.include_router(build_reviews_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                r = await getattr(c, method)(path, **kw)
                return r.status_code, r.json()
        finally:
            mongo.close()
    return asyncio.run(go())


def correct(db, completion_id, outcome, key="fix-000001", uid="groom_c"):
    return as_groom(db, "post", "/api/tasks/t_c/outcome-corrections", uid=uid,
                    json={"client_correction_id": key, "completion_id": completion_id, "outcome": outcome,
                          "reason": "I recorded the wrong outcome"})


def test_a_correction_to_done_meets_the_urgent_hold_as_completing_would(client, on, db):
    change(client)                                           # urgent: the groom must review before "done"
    held = record(client, "done", "corr-done-0001")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required", held.text
    skipped = record(client, "skipped", "corr-skip-0001")    # not a completing outcome: never held
    assert skipped.status_code == 200, skipped.text
    completion_id = skipped.json()["completion"]["id"]
    status, body = correct(db, completion_id, "done")        # ...and now say it was done after all
    assert status == 409 and body["detail"]["code"] == "instruction_review_required", body
    assert set(body["detail"]) == {"code", "message", "horse_ids", "versions"} and body["detail"]["horse_ids"] == ["h_c"]
    assert "Juniper" not in body["detail"]["message"]
    assert db.tasks.find_one({"id": "t_c"})["status"] == "skipped"                 # nothing settled
    assert db.task_completions.find_one({"id": completion_id})["outcome"] == "skipped"
    assert db[outcomes.CORRECTIONS].count_documents({}) == 0                        # nothing appended
    status, body = as_groom(db, "post", "/api/care/instruction-reviews/horses/h_c/review", json={"version": 1})
    assert status == 200, body
    status, body = correct(db, completion_id, "done", key="fix-000002")
    assert status == 200 and body["task_status"] == "completed", body


def test_a_correction_the_other_way_is_never_held(client, on, db):
    done = record(client, "done", "corr-done-0002")         # before any change: not held
    assert done.status_code == 200, done.text
    change(client)
    status, body = correct(db, done.json()["completion"]["id"], "skipped")
    assert status == 200 and body["task_status"] == "skipped", body


def test_a_correction_to_partial_is_held_and_between_uncovered_outcomes_is_not(client, on, db, monkeypatch):
    skipped = record(client, "skipped", "corr-skip-0002")
    change(client)
    cid = skipped.json()["completion"]["id"]
    status, body = correct(db, cid, "partial")
    assert status == 409 and body["detail"]["code"] == "instruction_review_required", body
    status, body = correct(db, cid, "issue", key="fix-000003")               # skipped to issue: neither covered
    assert status == 200, body


def test_a_real_partial_corrected_to_done_is_held_and_writes_nothing(client, on, db):
    """The lead, 15 Nov 2026: with outcomes on, a partial is a progress record and the task stays in progress, so
    correcting it to done completes the task and meets the hold. Recorded through the API before the change."""
    partial = record(client, "partial", "corr-part-0001")
    assert partial.status_code == 200, partial.text
    assert db.tasks.find_one({"id": "t_c"})["status"] == "in_progress"
    change(client)                                                          # urgent, after the partial
    status, body = correct(db, partial.json()["completion"]["id"], "done")
    assert status == 409 and body["detail"]["code"] == "instruction_review_required", body
    assert db.tasks.find_one({"id": "t_c"})["status"] == "in_progress"      # nothing settled
    assert db[outcomes.CORRECTIONS].count_documents({}) == 0
    assert db.task_events.count_documents({"event_type": outcomes.CORRECTED_EVENT}) == 0
    assert db.audit_log.count_documents({"action": "care.task_outcome.corrected"}) == 0


def test_done_corrected_to_partial_reopens_the_task_and_is_never_held(client, on, db):
    done = record(client, "done", "corr-done-0101")                         # before any change: not held
    assert done.status_code == 200, done.text
    change(client)
    status, body = correct(db, done.json()["completion"]["id"], "partial")
    assert status == 200 and body["task_status"] == "in_progress", body


def test_a_permission_refusal_comes_before_the_hold(client, on, db):
    """Another groom, who is owed the urgent change themself, may not correct groom_c's record: 403, never 409."""
    due = at(hours=-1)
    db.tasks.insert_one({"id": "t_d", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Hay",
                         "linked_horse_ids": ["h_c"], "assignee_user_id": "groom_d", "assignee_role": None,
                         "scheduled_at": due, "window_start": due, "window_end": at(hours=2), "status": "scheduled",
                         "priority": "standard", "created_at": at(days=-1), "updated_at": at(days=-1)})
    change(client)
    skipped = record(client, "skipped", "corr-skip-0101")
    status, body = correct(db, skipped.json()["completion"]["id"], "done", uid="groom_d")
    assert status == 403, body


def test_a_lead_correcting_someone_elses_record_meets_their_own_hold_not_the_recorders(client, on, db):
    """As complete_task does, the hold checks the person recording: a manager with no review owed corrects the groom's
    skipped to done. The groom's own unread urgent change still holds the groom."""
    change(client)
    skipped = record(client, "skipped", "corr-skip-0102")
    status, body = correct(db, skipped.json()["completion"]["id"], "done", uid="mgr_c")
    assert status == 200 and body["task_status"] == "completed", body


def test_a_lead_owed_the_urgent_change_is_held_correcting_someone_elses_record(client, on, db):
    """The other side of the test above: a trainer with their own task on the horse, owed an urgent change another
    person made, corrects the groom's skipped to done. The hold checks the trainer, so it refuses; once the trainer
    reviews, the same correction goes through."""
    due = at(hours=-1)
    db.tasks.insert_one({"id": "t_t", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Lunge",
                         "linked_horse_ids": ["h_c"], "assignee_user_id": "trainer_c", "assignee_role": None,
                         "scheduled_at": due, "window_start": due, "window_end": at(hours=2), "status": "scheduled",
                         "priority": "standard", "created_at": at(days=-1), "updated_at": at(days=-1)})
    change(client)                                                          # urgent, by mgr_c
    skipped = record(client, "skipped", "corr-skip-0103")
    cid = skipped.json()["completion"]["id"]
    status, body = correct(db, cid, "done", uid="trainer_c")
    assert status == 409 and body["detail"]["code"] == "instruction_review_required", body
    assert body["detail"]["horse_ids"] == ["h_c"]
    assert db.tasks.find_one({"id": "t_c"})["status"] == "skipped"          # nothing settled
    assert db[outcomes.CORRECTIONS].count_documents({}) == 0
    status, body = as_groom(db, "post", "/api/care/instruction-reviews/horses/h_c/review", uid="trainer_c",
                            json={"version": 1})
    assert status == 200, body
    status, body = correct(db, cid, "done", key="fix-000104", uid="trainer_c")
    assert status == 200 and body["task_status"] == "completed", body


def test_a_correction_carries_no_device_time_so_it_is_held_even_for_an_outcome_recorded_before_the_change(client, on, db):
    """The device-time exception reads a time the request reports for what it records; a correction reports none, so,
    like a completion sent without one, it has no exception, whenever the outcome it corrects was first recorded."""
    skipped = record(client, "skipped", "corr-skip-0003", completed_at=at(minutes=-30))   # device time, before the change
    assert skipped.status_code == 200, skipped.text
    change(client)
    status, body = correct(db, skipped.json()["completion"]["id"], "done")
    assert status == 409 and body["detail"]["code"] == "instruction_review_required", body


def test_reviews_off_a_correction_is_as_before(client, db, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")
    monkeypatch.delenv(cir.ENV, raising=False)
    skipped = record(client, "skipped", "corr-skip-0004")
    status, body = correct(db, skipped.json()["completion"]["id"], "done")
    assert status == 200 and body["task_status"] == "completed", body


def test_a_resent_correction_already_applied_is_replayed_not_held(client, on, db):
    skipped = record(client, "skipped", "corr-skip-0005")
    status, body = correct(db, skipped.json()["completion"]["id"], "done")   # no change yet: applied
    assert status == 200, body
    change(client)
    status, body = correct(db, skipped.json()["completion"]["id"], "done")   # the same correction id, resent
    assert status == 200 and body["replayed"] is True, body


@pytest.mark.parametrize("dose_rules", [True, False], ids=["c58_on", "c58_off"])
def test_a_refused_dose_never_becomes_given_past_the_hold(client, on, db, monkeypatch, dose_rules):
    """C58 on: refused to given is not a correction at all (void and record it again, which completing holds). C58
    off: the correction is allowed, and now meets the hold."""
    from core import care_dose_outcomes
    if dose_rules:
        monkeypatch.setenv(care_dose_outcomes.ENV, "1")
    else:
        monkeypatch.delenv(care_dose_outcomes.ENV, raising=False)
    db.tasks.update_one({"id": "t_c"}, {"$set": {"category": "medication", "title": "Bute"}})
    change(client)
    refused = record(client, "refused", "corr-dose-0001")   # after the change: refusing is never held
    assert refused.status_code == 200, refused.text
    status, body = correct(db, refused.json()["completion"]["id"], "done")
    code = "care_dose_correction_by_void" if dose_rules else "instruction_review_required"
    assert status == 409 and body["detail"]["code"] == code, body
    assert db.tasks.find_one({"id": "t_c"})["status"] != "completed"


# ---------------- the other ways a task settles as done (each meets the hold through complete_task) ----------------

def test_bulk_completion_is_held_row_by_row(client, on, db):
    change(client)
    r = client.post("/api/tasks/bulk-complete", headers=h("groom_c"),
                    json={"items": [{"task_id": "t_c", "client_completion_id": "corr-bulk-0001", "outcome": "done"}]})
    assert r.status_code == 200, r.text
    row = r.json()["results"][0]
    assert row["ok"] is False and row["error"]["code"] == "instruction_review_required", row
    assert db.tasks.find_one({"id": "t_c"})["status"] != "completed"


def test_voiding_and_recording_again_as_done_is_held(client, on, db):
    skipped = record(client, "skipped", "corr-skip-0006")
    change(client)
    r = client.post("/api/tasks/t_c/void", headers=h("groom_c"), json={"reason": "Wrong outcome"})
    assert r.status_code == 200, r.text
    again = record(client, "done", "corr-done-0003")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "instruction_review_required", again.text


def test_a_correction_to_done_on_a_task_a_merge_moved_is_held_on_the_old_profile(client, on, db, monkeypatch):
    """Design B (#1468): a task moved off profile S still follows S's urgent change. The correction reads the task
    with its stored _id, so correcting the moved task to done meets S's hold, as completing it would."""
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.MERGE_MOVES_RECORDS)
    db.horses.insert_one({"id": "h_kept", "barn_id": BARN, "name": "juniper", "status": "active"})
    db.horse_care_profiles.insert_one({"id": "hcp_kept", "horse_id": "h_kept", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Timothy", "amount": "1 qt"}})
    change(client)                                                    # urgent, on S (h_c)
    version = client.get("/api/horses/h_kept/merge-preview?source_horse_id=h_c", headers=h("mgr_c")).json()["version"]
    r = client.post("/api/horses/h_kept/merge", headers=h("mgr_c"),
                    json={"source_horse_id": "h_c", "reason": "Entered twice", "preview_version": version,
                          "urgent_change_read": True})
    assert r.status_code == 200, r.text
    run_id = r.json()["run"]["id"]
    for _ in range(20):
        if client.post(f"/api/horses/h_kept/merge-runs/{run_id}/continue", headers=h("mgr_c")).json()["state"] != "running":
            break
    assert db.tasks.find_one({"id": "t_c"})["linked_horse_ids"] == ["h_kept"]   # the task moved
    skipped = record(client, "skipped", "corr-skip-0009")
    assert skipped.status_code == 200, skipped.text
    status, body = correct(db, skipped.json()["completion"]["id"], "done")
    assert status == 409 and body["detail"]["code"] == "instruction_review_required", body
    assert body["detail"]["horse_ids"] == ["h_c"]
