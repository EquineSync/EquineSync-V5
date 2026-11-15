"""FF-08-R005 reviews on a profile merged into another (FF-06-R005, the lead's ruling of 12 Nov 2026). The hold follows
the task: while a task on a merged profile can still be completed (merge moves off), its needs open, hold and are
reviewed there as on any horse, a review being that need's ending. A need closed there because its worker has no task
left on it and none worked that a merge moved off it (design B, test_care_instruction_reviews_moved_work) says
``profile_merged``; a review with nothing to review there sends the person to the kept horse
(409 ``horse_merged``); the status read says where the profile went.

The changes are written and the horses merged through the real app (preview, merge, run to completed); the review
routes run through their router over the same real MongoDB, as in test_care_instruction_reviews."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_instruction_reviews as cir
from core import hlc_features
from core.auth import create_token
from routes.care_instruction_reviews import build_router

BARN = "barn_cirm"
USERS = {"admin_m": "admin", "mgr_m": "barn_manager", "trainer_m": "trainer", "groom_a": "groom", "groom_b": "groom"}
MERGED = "This profile was merged into Comet; there is nothing to review here."


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "X-Active-Barn": BARN,
            "Content-Type": "application/json"}


def at(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Merged Review Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                           "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in USERS.items()])
    db.horses.insert_many([{"id": "h_kept", "barn_id": BARN, "name": "Comet", "status": "active"},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active"}])
    db.horse_care_profiles.insert_one({"id": "hcp_dup", "horse_id": "h_dup", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Senior", "amount": "2 qt"}})
    return db


def task(db, tid, user, horse="h_dup"):
    due = at(days=1)
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": f"Task {tid}",
                         "linked_horse_ids": [horse], "assignee_user_id": user, "assignee_role": None,
                         "scheduled_at": due, "window_start": due, "window_end": due, "status": "scheduled",
                         "priority": "standard", "created_at": at(), "updated_at": at()})


def change(client, horse, *, urgent=False):
    r = client.post(f"/api/horse-ledger/{horse}/care-plan-changes", headers=h("mgr_m"),
                    json={"reason": "Vet: soak all feed", "urgent": urgent, "sections": {"feeding": {"soaking": True}}})
    assert r.status_code == 200, r.text
    return r.json()["instruction_review"]


def merge(client, *, moves):
    if not moves:
        r = client.post("/api/horses/h_kept/merge", headers=h("admin_m"), json={"source_horse_id": "h_dup", "reason": "Twice"})
        assert r.status_code == 200 and not r.json().get("run"), r.text
        return
    version = client.get("/api/horses/h_kept/merge-preview?source_horse_id=h_dup", headers=h("admin_m")).json()["version"]
    r = client.post("/api/horses/h_kept/merge", headers=h("admin_m"),
                    json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version})
    assert r.status_code == 200, r.text
    run_id = r.json()["run"]["id"]
    for _ in range(20):
        state = client.post(f"/api/horses/h_kept/merge-runs/{run_id}/continue", headers=h("admin_m")).json()["state"]
        if state != "running":
            assert state == "completed", state
            return
    raise AssertionError("the run never finished")


def rows(db):
    """Everything these reviews keep, to show a call wrote nothing."""
    return {name: sorted((r for r in db[name].find({}, {"_id": 0})), key=lambda r: sorted(r.items()))
            for name in (cir.HEADS, cir.CHANGES, cir.REVIEWS)}


def need(db, horse, worker):
    return db[cir.REVIEWS].find_one({"horse_id": horse, "worker_id": worker}, {"_id": 0})


def run(db, steps):
    """Drive the review router as several people over the same real database."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {}
        app = FastAPI()
        app.include_router(build_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                async def as_(uid, method, path, **kw):
                    actor.clear()
                    actor.update({"id": uid, "role": USERS[uid], "barn_id": BARN, "full_name": uid.title()})
                    r = await getattr(client, method)(path, **kw)
                    return r.status_code, r.json()
                return await steps(as_)
        finally:
            mongo.close()
    return asyncio.run(go())


def call(db, uid, method, path, **kw):
    async def steps(as_):
        return await as_(uid, method, path, **kw)
    return run(db, steps)


def complete(client, user, tid, key):
    return client.post(f"/api/tasks/{tid}/complete", headers=h(user), json={"client_completion_id": key, "outcome": "done"})


def review(db, user, horse, version=1):
    return call(db, user, "post", f"/api/care/instruction-reviews/horses/{horse}/review", json={"version": version})


# ---------------- merge moves off (the default): the task stays, so the hold and the review stay ----------------

def test_with_moves_off_an_urgent_change_holds_the_task_and_is_reviewed_there(client, on, db, monkeypatch):
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client, moves=False)
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_dup"]   # nothing moved
    held = complete(client, "groom_a", "t_a", "cirm-done-0001")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required", held.text
    status, body = review(db, "groom_a", "h_dup")
    assert status == 200 and body["review"]["status"] == "reviewed", body   # the need's ending: no deadlock
    assert complete(client, "groom_a", "t_a", "cirm-done-0002").status_code == 200


def test_with_moves_off_a_worker_put_on_a_task_there_after_the_merge_is_asked_and_held(client, on, db, monkeypatch):
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    change(client, "h_dup", urgent=True)   # nobody works the horse yet
    merge(client, moves=False)
    task(db, "t_b", "groom_b")             # a task on the merged profile, assigned after the merge
    status, body = call(db, "groom_b", "get", "/api/care/instruction-reviews/mine")
    assert status == 200 and [(i["horse_id"], i["version"]) for i in body["items"]] == [("h_dup", 1)], body
    held = complete(client, "groom_b", "t_b", "cirm-done-0003")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required", held.text


# ---------------- merge moves on, the kept horse had no instruction: everything moved ----------------

def test_with_nothing_left_a_review_there_names_the_kept_horse_and_the_need_reviews_there(client, on, db, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    task(db, "t_a", "groom_a")
    assert change(client, "h_dup")["version"] == 1
    merge(client, moves=True)
    assert need(db, "h_kept", "groom_a")["status"] == "open" and need(db, "h_dup", "groom_a") is None   # moved
    before = rows(db)
    status, body = review(db, "groom_a", "h_dup")
    assert (status, body["detail"]) == (409, {"code": "horse_merged", "message": MERGED})
    assert rows(db) == before
    status, body = review(db, "groom_a", "h_kept")
    assert status == 200 and body["review"]["status"] == "reviewed", body


# ---------------- merge moves on, the kept horse has its own: the duplicate's instruction stays ----------------

def _kept_has_its_own(client, db, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    db.horse_care_profiles.insert_one({"id": "hcp_kept", "horse_id": "h_kept", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Timothy", "amount": "1 qt"}})
    task(db, "t_a", "groom_a")
    task(db, "t_b", "groom_b")
    dup = change(client, "h_dup")
    change(client, "h_kept")          # the kept horse's own version 1; nobody works it yet
    merge(client, moves=True)
    assert db.horses.find_one({"id": "h_dup"})["lifecycle_state"] == "merged"
    assert need(db, "h_dup", "groom_a")["status"] == "open"   # left behind: an instruction moves whole or not at all
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_kept"]   # the task moved
    # Design B: a task moved off the profile keeps its worker on that profile's change while it is worked, so here the
    # moved tasks end and each groom's work on the kept horse is its own; only then does the need left behind close.
    # (test_care_instruction_reviews_moved_work covers the moved task still being worked.)
    db.tasks.update_many({"id": {"$in": ["t_a", "t_b"]}}, {"$set": {"status": "cancelled"}})
    task(db, "t_a_kept", "groom_a", horse="h_kept")
    task(db, "t_b_kept", "groom_b", horse="h_kept")
    return dup["change_id"]


def test_a_need_left_behind_closes_as_profile_merged_on_the_next_read(client, on, db, monkeypatch):
    dup_change = _kept_has_its_own(client, db, monkeypatch)
    status, body = call(db, "groom_a", "get", "/api/care/instruction-reviews/mine")
    assert status == 200 and [i["horse_id"] for i in body["items"]] == ["h_kept"], body   # its own version
    closed = need(db, "h_dup", "groom_a")
    assert (closed["status"], closed["closed_reason"]) == ("unassigned", "profile_merged") and closed["closed_at"]
    # Nothing of the duplicate's reaches the kept horse: its needs are for its own change, for the two who now work it.
    kept = list(db[cir.REVIEWS].find({"horse_id": "h_kept"}, {"_id": 0}))
    assert sorted((r["worker_id"], r["version"], r["status"]) for r in kept) == [("groom_a", 1, "open"), ("groom_b", 1, "open")]
    assert all(r["change_id"] != dup_change for r in kept)
    # The review there is refused and sends them on, as it is for someone who never had a need there; read again,
    # nothing more is written.
    before = rows(db)
    status, body = review(db, "groom_a", "h_dup")
    assert (status, body["detail"]) == (409, {"code": "horse_merged", "message": MERGED})
    status, body = review(db, "mgr_m", "h_dup")   # the author: no need of their own
    assert (status, body["detail"]) == (409, {"code": "horse_merged", "message": MERGED})
    call(db, "groom_a", "get", "/api/care/instruction-reviews/mine")
    assert rows(db) == before


def test_the_status_read_says_where_the_profile_went(client, on, db, monkeypatch):
    _kept_has_its_own(client, db, monkeypatch)
    status, body = call(db, "mgr_m", "get", "/api/care/instruction-reviews/horses/h_dup")
    assert status == 200, body
    assert body["merged_into"] == {"id": "h_kept", "name": "Comet"}
    assert body["current"]["version"] == 1
    assert sorted((n["worker_id"], n["status"]) for n in body["needs"]) == [("groom_a", "unassigned"), ("groom_b", "unassigned")]
    assert {r["closed_reason"] for r in db[cir.REVIEWS].find({"horse_id": "h_dup"})} == {"profile_merged"}


def test_a_worker_back_on_the_merged_profile_has_the_need_reopened_without_the_label(client, on, db, monkeypatch):
    _kept_has_its_own(client, db, monkeypatch)
    call(db, "groom_a", "get", "/api/care/instruction-reviews/mine")
    assert need(db, "h_dup", "groom_a")["closed_reason"] == "profile_merged"
    task(db, "t_back", "groom_a")   # a task left on the merged profile, or one assigned there again
    call(db, "groom_a", "get", "/api/care/instruction-reviews/mine")
    reopened = need(db, "h_dup", "groom_a")
    assert reopened["status"] == "open" and "closed_reason" not in reopened and reopened["closed_at"] is None


# ---------------- merge moves on, the kept horse has a care plan but no instruction (HLC's case C) ----------------

def test_with_a_care_plan_on_the_kept_horse_the_instruction_stays_and_is_reviewed_on_the_merged_profile(client, on, db, monkeypatch):
    """HLC #1440 keeps a care plan and its instruction history together: the kept horse has its own plan, so the
    duplicate's instruction stays on the merged profile (case C). The need there is reviewed while the worker's moved
    task is still worked (design B), and closes as profile_merged once it is not."""
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    db.horse_care_profiles.insert_one({"id": "hcp_kept", "horse_id": "h_kept", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Timothy", "amount": "1 qt"}})
    task(db, "t_a", "groom_a")
    task(db, "t_b", "groom_b")
    change(client, "h_dup")
    merge(client, moves=True)
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_kept"]   # the task moved
    assert need(db, "h_dup", "groom_a") is not None                             # the instruction stayed
    status, body = review(db, "groom_a", "h_dup")   # the moved task still follows this change
    assert status == 200 and body["review"]["status"] == "reviewed", body
    db.tasks.update_one({"id": "t_b"}, {"$set": {"status": "cancelled"}})   # groom_b's moved task ends
    call(db, "groom_b", "get", "/api/care/instruction-reviews/mine")
    before = rows(db)
    status, body = review(db, "groom_b", "h_dup")
    assert (status, body["detail"]) == (409, {"code": "horse_merged", "message": MERGED})
    assert rows(db) == before
    closed = need(db, "h_dup", "groom_b")
    assert (closed["status"], closed["closed_reason"]) == ("unassigned", "profile_merged")
    assert db[cir.REVIEWS].count_documents({"horse_id": "h_kept"}) == 0   # nothing of the duplicate's moved


def test_with_no_care_plan_on_the_kept_horse_the_instruction_moves_and_is_reviewed_there(client, on, db, monkeypatch):
    """The kept horse has no plan, so the duplicate's plan, instruction history and needs move with the work (case A):
    the moved need is reviewed on the kept horse."""
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    task(db, "t_a", "groom_a")
    change(client, "h_dup")
    merge(client, moves=True)
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_kept"]
    assert need(db, "h_dup", "groom_a") is None and need(db, "h_kept", "groom_a")["status"] == "open"
    status, body = review(db, "groom_a", "h_kept")
    assert status == 200 and body["review"]["status"] == "reviewed", body


# ---------------- who can read the kept horse ----------------

def test_a_person_who_cannot_read_the_kept_horse_is_not_told_its_name(client, on, db, monkeypatch):
    _kept_has_its_own(client, db, monkeypatch)
    db.horses.update_one({"id": "h_kept"}, {"$set": {"removed_custodian_user_ids": ["groom_b", "trainer_m"]}})
    status, body = review(db, "groom_b", "h_dup")
    assert (status, body["detail"]["message"]) == (409, "This profile was merged into another horse; there is nothing to review here.")
    status, body = call(db, "trainer_m", "get", "/api/care/instruction-reviews/horses/h_dup")
    assert status == 200 and body["merged_into"] == {"id": None, "name": None}, body   # neither, for one who can't read it


# ---------------- a horse that is not merged: exactly as before ----------------

def test_a_horse_that_is_not_merged_is_answered_and_written_exactly_as_before(client, on, db):
    task(db, "t_a", "groom_a")
    task(db, "t_b", "groom_b")
    change(client, "h_dup")
    db.tasks.update_one({"id": "t_b"}, {"$set": {"status": "cancelled"}})   # groom_b comes off the horse

    def status_read():
        return call(db, "mgr_m", "get", "/api/care/instruction-reviews/horses/h_dup")

    status, first = status_read()
    assert status == 200 and set(first) == {"horse_id", "horse_name", "current", "needs", "history"}
    assert sorted((n["worker_id"], n["status"]) for n in first["needs"]) == [("groom_a", "open"), ("groom_b", "unassigned")]
    assert set(need(db, "h_dup", "groom_b")) == {
        "id", "horse_id", "barn_id", "worker_id", "version", "change_id", "status", "urgent", "urgent_carried",
        "urgent_since", "opened_at", "closed_at", "reviewed_at", "review_digest", "superseded_by_version"}
    db.tasks.update_one({"id": "t_b"}, {"$set": {"status": "scheduled"}})     # back on: reopened as always
    status_read()
    assert set(need(db, "h_dup", "groom_b")) == {
        "id", "horse_id", "barn_id", "worker_id", "version", "change_id", "status", "urgent", "urgent_carried",
        "urgent_since", "opened_at", "closed_at", "reviewed_at", "review_digest", "superseded_by_version", "reopened_at"}
    db.horses.update_one({"id": "h_dup"}, {"$set": {"lifecycle_state": "active"}})
    status, again = status_read()
    assert status == 200 and set(again) == set(first)                         # an active horse reads the same
    status, body = review(db, "groom_a", "h_kept")
    assert (status, body["detail"]["code"]) == (404, "instruction_review_not_needed")   # not merged: the 404 as before
    status, body = review(db, "groom_a", "h_dup")
    assert status == 200 and body["review"]["status"] == "reviewed" and "closed_reason" not in body["review"]
