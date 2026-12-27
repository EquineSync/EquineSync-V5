"""Version-specific review of material care-instruction changes (FF-08-R005), behind
CARE_INSTRUCTION_REVIEWS_ENABLED. The writers run in the real app; the review routes run through their router over
the same real MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_instruction_reviews as cir
from core.auth import create_token
from routes.care_instruction_reviews import build_router

BARN = "barn_cir"
USERS = {"mgr_cir": "barn_manager", "admin_cir": "admin", "trainer_cir": "trainer", "groom_a": "groom",
         "groom_b": "groom", "groom_far": "groom", "groom_gone": "groom", "owner_cir": "horse_owner"}
PROFILE = "/api/horse-ledger/h_comet/care-profile"
CHANGES = "/api/horse-ledger/h_comet/care-plan-changes"
BACKEND = Path(__file__).resolve().parents[1]
HANDOFFS = "/api/feature-modules/handoff-reports/records"


def handoff_of(task_id):
    return {"data": {"shift_date": "2026-11-03", "outgoing_staff_user_id": "mgr_cir", "incoming_staff_user_id": "groom_a",
                     "summary": "Comet: feed changed, see care plan", "status": "submitted", "linked_task_ids": task_id}}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


def at(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Review Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.users.update_one({"id": "groom_gone"}, {"$set": {"account_status": "suspended"}})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "owner_id": "owner_cir",
                          "status": "active"})
    db.horses.insert_one({"id": "h_duke", "barn_id": BARN, "name": "Duke", "status": "active"})
    db.horse_care_profiles.insert_one({"id": "hcp_comet", "horse_id": "h_comet", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Senior", "amount": "2 qt"},
                                       "riding_training": {"goals_short_term": "Hack out"}})
    return db


def task(db, tid, *, user=None, role=None, due=None, status="scheduled", horse="h_comet"):
    due = due or at(days=1)
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "custom",
                         "title": f"Task {tid}", "linked_horse_ids": [horse], "assignee_user_id": user,
                         "assignee_role": role, "scheduled_at": due, "window_start": due, "window_end": due,
                         "status": status, "priority": "standard", "created_at": at(), "updated_at": at()})


def needs(db, version=None):
    q = {"horse_id": "h_comet", **({"version": version} if version else {})}
    return {(r["worker_id"], r["version"]): r["status"] for r in db.care_instruction_reviews.find(q)}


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
                    return await getattr(client, method)(path, **kw)
                return await steps(as_, mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


# ---------------- what is material ----------------

def test_only_a_changed_staff_executed_field_is_material():
    before = {"feeding": {"amount": "2 qt", "soaking": True}, "riding_training": {"goals_short_term": "Hack"}}
    assert cir.material_paths(before, before, ["feeding", "riding_training"]) == []   # resent unchanged
    after = {**before, "riding_training": {"goals_short_term": "Jump"}}
    assert cir.material_paths(before, after, ["riding_training"]) == []                # descriptive only
    after = {**before, "feeding": {"amount": "3 qt"}}                                  # a section replaced whole
    assert cir.material_paths(before, after, ["feeding"]) == ["feeding.amount", "feeding.soaking"]
    assert cir.material_paths({}, {"turnout": {"buddies": "Juno"}}, ["turnout"]) == ["turnout.buddies"]


def test_the_profile_after_a_write_is_computed_from_its_sets():
    existing = {"feeding": {"amount": "2 qt", "soaking": True}, "turnout": None}
    assert cir.profile_after(existing, {"feeding.amount": "3 qt"})["feeding"] == {"amount": "3 qt", "soaking": True}
    assert cir.profile_after(existing, {"feeding": {"amount": "1 qt"}})["feeding"] == {"amount": "1 qt"}
    assert cir.profile_after(existing, {"turnout.buddies": "Juno"})["turnout"] == {"buddies": "Juno"}
    assert existing["feeding"] == {"amount": "2 qt", "soaking": True}   # never changed in place


def test_every_descriptive_field_is_a_real_care_profile_field():
    source = (BACKEND / "routes" / "horse_ledger.py").read_text()
    for section, fields in cir.NOT_MATERIAL.items():
        assert f'"{section}": {{' in source
        for field in fields:
            assert f'"{field}"' in source, field


# ---------------- the writers ----------------

def test_a_profile_edit_asks_each_worker_on_the_horse_to_review_except_the_author(client, on, db):
    task(db, "t_a", user="groom_a")
    task(db, "t_role", role="groom")                     # every current groom holds this one
    task(db, "t_far", user="groom_far", due=at(days=10))  # beyond the 7 days
    task(db, "t_done", user="trainer_cir", status="completed", due=at(days=-3))
    db.tasks.update_one({"id": "t_done"}, {"$set": {"updated_at": at(days=-3)}})   # recorded days ago
    task(db, "t_cancel", user="owner_cir", status="cancelled")                    # cancelled, and not staff
    task(db, "t_author", user="mgr_cir")
    r = client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"grain_feed_type": "Senior", "amount": "3 qt"}})
    assert r.status_code == 200, r.text
    review = r.json()["instruction_review"]
    assert review["recorded"] is True and review["version"] == 1 and review["opened"] == 3
    # groom_far through the groom role; groom_gone is suspended; the author, old and cancelled tasks are out.
    assert needs(db) == {("groom_a", 1): "open", ("groom_b", 1): "open", ("groom_far", 1): "open"}
    change = db.care_instruction_changes.find_one({"horse_id": "h_comet"})
    assert change["source"] == "care_profile_edit" and change["paths"] == ["feeding.amount"]
    told = sorted(n["user_id"] for n in db.notifications.find({"category": cir.NOTICE_CATEGORY}))
    assert told == ["groom_a", "groom_b", "groom_far"]


def test_a_descriptive_or_unchanged_edit_asks_nobody(client, on, db):
    task(db, "t_a", user="groom_a")
    r = client.patch(PROFILE, headers=h("mgr_cir"), json={"riding_training": {"goals_short_term": "Jump a course"}})
    assert r.status_code == 200 and "instruction_review" not in r.json()
    r = client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"grain_feed_type": "Senior", "amount": "2 qt"}})
    assert r.status_code == 200 and "instruction_review" not in r.json()
    assert db.care_instruction_heads.count_documents({}) == 0 and db.care_instruction_reviews.count_documents({}) == 0


def test_a_care_plan_change_supersedes_the_open_needs_and_an_urgent_one_tells_management(client, on, db):
    task(db, "t_a", user="groom_a")
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}}).status_code == 200
    r = client.post(CHANGES, headers=h("mgr_cir"), json={"reason": "Colic watch: soak all feed",
                                                         "sections": {"feeding": {"soaking": True}}, "urgent": True})
    assert r.status_code == 200, r.text
    review = r.json()["instruction_review"]
    assert review["version"] == 2 and review["superseded"] == 1 and review["escalated"] == 1
    assert needs(db) == {("groom_a", 1): "superseded", ("groom_a", 2): "open"}
    change = db.care_instruction_changes.find_one({"version": 2})
    assert change["source"] == "care_plan_change" and change["source_id"] == r.json()["id"]
    assert change["urgent"] is True and change["reason"] == "Colic watch: soak all feed"
    urgent = [n["user_id"] for n in db.notifications.find({"event_type": f"{cir.NOTICE_CATEGORY}.urgent_change"})]
    assert urgent == ["admin_cir"]   # the barn admin and managers, never the author
    assert db.care_instruction_reviews.find_one({"version": 2})["urgent"] is True


def test_starting_and_ending_stall_rest_is_a_change_to_review(client, on, db):
    task(db, "t_a", user="groom_a")
    started = client.post("/api/horses/h_comet/stall-rest", headers=h("admin_cir"),
                          json={"reason": "Suspensory strain", "turnout": "none"})
    assert started.status_code == 200, started.text
    assert started.json()["instruction_review"]["version"] == 1
    ended = client.post("/api/horses/h_comet/stall-rest/end", headers=h("admin_cir"),
                        json={"reason": "Vet cleared", "outcome": "returned_to_work"})
    assert ended.status_code == 200 and ended.json()["instruction_review"]["version"] == 2
    assert [c["source"] for c in db.care_instruction_changes.find().sort("version", 1)] == [
        "stall_rest_started", "stall_rest_ended"]
    assert needs(db) == {("groom_a", 1): "superseded", ("groom_a", 2): "open"}


def test_off_nothing_is_written_and_nothing_changes_in_the_response(client, monkeypatch, db):
    monkeypatch.delenv(cir.ENV, raising=False)
    task(db, "t_a", user="groom_a")
    started = client.post("/api/horses/h_comet/stall-rest", headers=h("admin_cir"),
                          json={"reason": "Suspensory strain", "turnout": "none"})
    assert started.status_code == 200 and "instruction_review" not in started.json()
    r = client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    assert r.status_code == 200 and "instruction_review" not in r.json()
    r = client.post(CHANGES, headers=h("mgr_cir"), json={"reason": "x", "sections": {"feeding": {"amount": "4"}}})
    assert r.status_code == 200 and "instruction_review" not in r.json()
    assert all(db[name].count_documents({}) == 0 for name in (cir.HEADS, cir.CHANGES, cir.REVIEWS))
    assert db.notifications.count_documents({"category": cir.NOTICE_CATEGORY}) == 0


def test_a_failure_to_record_is_reported_and_the_change_stands(client, on, db, monkeypatch):
    async def broken(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(cir, "record_change", broken)
    r = client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    assert r.status_code == 200 and r.json()["instruction_review"] == {"recorded": False}
    assert db.horse_care_profiles.find_one({"horse_id": "h_comet"})["feeding"] == {"amount": "3 qt"}


# ---------------- reviewing ----------------

def test_a_worker_reviews_only_the_current_version_and_a_replay_changes_nothing(client, on, db):
    task(db, "t_a", user="groom_a")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "4 qt"}})

    async def steps(as_, mdb):
        mine = (await as_("groom_a", "get", "/api/care/instruction-reviews/mine")).json()["items"]
        assert [(m["horse_name"], m["version"]) for m in mine] == [("Comet", 2)]
        # Never reviewed: both changes since their first need are shown, newest first.
        assert [c["version"] for c in mine[0]["changes"]] == [2, 1]
        old = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 1})
        assert old.status_code == 409 and old.json()["detail"]["code"] == "instruction_version_superseded"
        assert old.json()["detail"]["current_version"] == 2
        bad = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": "2"})
        assert bad.status_code == 422
        ok = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 2})
        assert ok.status_code == 200 and ok.json()["replayed"] is False
        assert ok.json()["review"]["status"] == "reviewed" and len(ok.json()["review"]["review_digest"]) == 64
        assert ok.json()["review"]["reviewed_versions"] == [2, 1]
        again = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 2})
        assert again.json()["replayed"] is True
        assert (await as_("groom_a", "get", "/api/care/instruction-reviews/mine")).json()["items"] == []
        nobody = await as_("groom_b", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 2})
        assert nobody.status_code == 404
        owner = await as_("owner_cir", "get", "/api/care/instruction-reviews/mine")
        assert owner.status_code == 403
    run(db, steps)
    assert db.audit_log.count_documents({"action": "care.instruction_review.reviewed"}) == 1


def test_a_worker_assigned_later_picks_up_the_need_and_one_removed_is_closed_as_unassigned(client, on, db):
    task(db, "t_a", user="groom_a")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    assert needs(db) == {("groom_a", 1): "open"}
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_b"}})   # moved before groom_a reviewed

    async def steps(as_, mdb):
        mine = (await as_("groom_b", "get", "/api/care/instruction-reviews/mine")).json()["items"]
        assert [m["version"] for m in mine] == [1]
        status = await as_("mgr_cir", "get", "/api/care/instruction-reviews/horses/h_comet")
        assert status.status_code == 200
        got = {n["worker_id"]: n["status"] for n in status.json()["needs"]}
        assert got == {"groom_a": "unassigned", "groom_b": "open"}   # never "reviewed"
        assert status.json()["current"]["version"] == 1 and len(status.json()["history"]) == 1
        gone = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 1})
        assert gone.status_code == 404
        assert (await as_("groom_a", "get", "/api/care/instruction-reviews/horses/h_comet")).status_code == 403
    run(db, steps)
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_a"}})   # and back again

    async def back(as_, mdb):
        mine = (await as_("groom_a", "get", "/api/care/instruction-reviews/mine")).json()["items"]
        assert [m["version"] for m in mine] == [1]
    run(db, back)
    assert needs(db)[("groom_a", 1)] == "open"


def test_completing_the_task_or_reviewing_a_handoff_never_closes_a_need(client, on, db):
    task(db, "t_a", user="groom_a", due=at(minutes=5))
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    handed = client.post(HANDOFFS, headers=h("mgr_cir"), json=handoff_of("t_a"))
    assert handed.status_code == 200, handed.text
    reviewed = client.patch(f"{HANDOFFS}/{handed.json()['id']}", headers=h("admin_cir"), json={"data": {"status": "reviewed"}})
    assert reviewed.status_code == 200, reviewed.text
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_a"})["status"] == "open"
    done = client.post("/api/tasks/t_a/complete", headers=h("groom_a"),
                       json={"client_completion_id": "cir-complete-0001", "outcome": "done"})
    assert done.status_code == 200, done.text
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_a"})["status"] == "open"
    # Only this module and its route write the reviews; no handoff, task or acknowledgement path names them.
    writers = []
    for path in list((BACKEND / "core").glob("*.py")) + list((BACKEND / "routes").glob("*.py")) + [BACKEND / "task_engine.py"]:
        text = path.read_text()
        if "care_instruction_reviews" in text or "instruction-reviews" in text:
            writers.append(path.relative_to(BACKEND).as_posix())
    assert sorted(writers) == ["core/care_capability_matrix.py",
                               "core/care_editor_commands.py",   # approving a member's report: asks the hold before the claim
                               "core/care_hay_notices.py",       # what a hay save owes: through record_once
                               "core/care_instruction_reviews.py",
                               "core/care_ledger_turnout.py", "core/care_notice_configuration.py",
                               "core/care_rehab_limits.py",
                               "core/care_task_outcomes.py",     # a correction to done asks the hold, as completing does
                               "core/horse_merge_preview.py",    # reads whether reviews are on; writes nothing
                               "core/horse_merge_registry.py",   # a name in a list of collections writes nothing
                               "core/horse_merge_run.py",        # a care plan brought across: through record_change
                               "core/notification_actions.py",   # FF-29-R012: reads open needs for Action needed; writes nothing
                               "routes/backlog.py",              # a Health Care Logs dose given: asks the hold
                               "routes/care.py",
                               "routes/care_instruction_reviews.py", "routes/care_lifecycle.py",
                               "routes/horse_ledger.py",
                               "routes/sync_conflicts.py",       # a held queued dose written: asks the hold
                               "task_engine.py"]
    for path in ("routes/backlog.py", "routes/sync_conflicts.py"):   # a dose given only asks; it never writes a need
        text = (BACKEND / path).read_text()
        assert "cir.require_reviewed(" in text and "REVIEWS" not in text and "record_change(" not in text
    for path in ("routes/care.py", "task_engine.py", "core/care_editor_commands.py"):   # completion only asks; it never writes a need
        text = (BACKEND / path).read_text()
        assert "care_instruction_reviews.require_reviewed(" in text and "REVIEWS" not in text
        assert "record_change(" not in text and "after_write(" not in text
    outcomes_text = (BACKEND / "core/care_task_outcomes.py").read_text()
    assert "cir.require_reviewed(" in outcomes_text and "REVIEWS" not in outcomes_text
    for path in ("routes/care_lifecycle.py", "routes/horse_ledger.py", "core/care_ledger_turnout.py",
                 "core/care_rehab_limits.py"):
        assert "cir.after_write(" in (BACKEND / path).read_text() and "REVIEWS" not in (BACKEND / path).read_text()
    merge_run = (BACKEND / "core/horse_merge_run.py").read_text()
    assert "cir.record_change(" in merge_run and "REVIEWS" not in merge_run
    hay = (BACKEND / "core/care_hay_notices.py").read_text()
    assert "reviews.record_once(" in hay and "REVIEWS" not in hay and "record_change(" not in hay


# ---------------- a task assigned to nobody (a hay instruction's feedings are made so) ----------------

STAFF = {"admin_cir", "trainer_cir", "groom_a", "groom_b", "groom_far"}   # but its author, and the suspended one


def with_reviews(db, act):
    """``act`` on the same real database, as the services call the module."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await act(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def recorded(db, source="hay_instruction", *, urgent=False, by="mgr_cir", source_id="save-1", meal="morning", paths=None):
    async def act(mdb):
        change = dict(horse=await mdb.horses.find_one({"id": "h_comet"}, {"_id": 0}), source=source, source_id=source_id,
                      actor={"id": by}, paths=paths or [f"hay.{meal}" if source == "hay_instruction" else "feeding.amount"],
                      urgent=urgent)
        await (cir.record_once if source == "hay_instruction" else cir.record_change)(mdb, **change)
    with_reviews(db, act)


def asked(db, version):
    return {worker for (worker, v), status in needs(db, version).items() if status == "open"}


def held(db, *people):
    """Those of these people who are kept from recording the horse's care as done."""
    async def act(mdb):
        out = set()
        for uid in people:
            try:
                await cir.require_reviewed(mdb, {"id": uid, "role": USERS.get(uid, "groom")}, BARN, ["h_comet"])
            except HTTPException as refused:
                assert refused.detail["code"] == "instruction_review_required"
                out.add(uid)
        return out
    return with_reviews(db, act)


def _reader(uid):
    return {"id": uid, "role": USERS.get(uid, "groom"), "barn_id": BARN}


def read_it(db, uid, version):
    with_reviews(db, lambda mdb: cir.review(mdb, _reader(uid), BARN, "h_comet", version))


def joins(db, uid="groom_new"):
    db.users.insert_one({**_reader(uid), "email": f"{uid}@example.test", "account_status": "active", "role_status": "active"})
    return uid


def listed(db, uid):
    """[(version, urgent, [the version of each change it shows])] of this person's list."""
    items = with_reviews(db, lambda mdb: cir.mine(mdb, _reader(uid), BARN))["items"]
    return [(i["version"], i["urgent"], [c["version"] for c in i["changes"]]) for i in items if i["horse_id"] == "h_comet"]


def told_of(db, version):
    change = db.care_instruction_changes.find_one({"horse_id": "h_comet", "version": version})
    return {n["user_id"] for n in db.notifications.find({"event_id": change["id"],
                                                         "event_type": f"{cir.NOTICE_CATEGORY}.review_needed"})}


def taken_off(db, tid, *, user=None, due=None, reason=None):
    from core import care_hay_change as change
    from core.care_instruction_versions import MARKER
    task(db, tid, user=user, due=due, status="cancelled")
    db.tasks.update_one({"id": tid}, {"$set": {"cancel_reason": reason or change.END_REASON, MARKER: "binding-1"}})


@pytest.mark.parametrize("is_urgent", [False, True], ids=["ordinary", "urgent"])
def test_a_hay_change_asks_all_current_staff_while_a_task_is_assigned_to_nobody(db, on, is_urgent):
    """And holds them only when it is urgent, each until they have read it."""
    task(db, "t_nobody")
    recorded(db, urgent=is_urgent)
    assert asked(db, 1) == (STAFF if is_urgent or cir.UNASSIGNED_ASKS_ON_EVERY_SAVE else set())
    assert held(db, *USERS) == (STAFF if is_urgent else set())
    if is_urgent:
        read_it(db, "groom_a", 1)
        assert held(db, *USERS) == STAFF - {"groom_a"}


def test_a_hay_change_asks_only_those_on_its_tasks_when_every_one_is_assigned(db, on):
    task(db, "t_a", user="groom_a")
    task(db, "t_grooms", role="trainer")
    task(db, "t_duke", horse="h_duke")
    recorded(db, urgent=True)
    assert asked(db, 1) == held(db, *USERS) == {"groom_a", "trainer_cir"}


@pytest.mark.parametrize("source", sorted(set(cir.SOURCES) - {"hay_instruction"}))
def test_any_other_change_asks_nobody_about_a_task_assigned_to_nobody(db, on, source):
    """The list is written out, not read from UNASSIGNED_COUNTS_AS_EVERYONES, so adding a source there fails here."""
    task(db, "t_nobody")
    task(db, "t_b", user="groom_b")
    recorded(db, source, urgent=True)
    assert asked(db, 1) == held(db, *USERS) == {"groom_b"}


def test_someone_the_owner_removed_is_neither_asked_nor_held(db, on):
    from core.horse_scope import REMOVED_FIELD
    db.horses.update_one({"id": "h_comet"}, {"$set": {REMOVED_FIELD: ["trainer_cir"]}})
    task(db, "t_nobody")
    recorded(db, urgent=True)
    assert asked(db, 1) == held(db, *USERS) == STAFF - {"trainer_cir"}


@pytest.mark.parametrize("feeding, who", [
    ({"user": "groom_a"}, {"groom_a"}), ({}, STAFF), ({"user": "groom_a", "reason": "Horse shows today"}, set()),
    ({"user": "groom_a", "due": at(hours=-20)}, {"groom_a"}), ({"user": "groom_a", "due": at(days=-2)}, set()),
    ({"user": "groom_a", "due": at(days=9)}, set())],
    ids=["its_persons", "nobodys", "cancelled_by_the_barn", "in_the_last_day", "two_days_ago", "beyond_the_window"])
def test_a_feeding_a_hay_change_took_off_is_still_its_persons_work(db, on, feeding, who):
    """It can be recorded all the same, from a page opened earlier."""
    taken_off(db, "t_off", **feeding)
    recorded(db, urgent=True)
    assert asked(db, 1) == held(db, *USERS) == who


def test_a_feeding_taken_off_makes_nobody_a_worker_for_another_change(db, on):
    taken_off(db, "t_off", user="groom_a")
    recorded(db, "care_plan_change", urgent=True)
    assert asked(db, 1) == held(db, *USERS) == set()


def test_an_unread_hay_change_is_asked_about_again_when_another_change_follows_it(db, on):
    """That change by itself asks nobody about a task assigned to nobody, and it supersedes every need for the hay."""
    task(db, "t_nobody")
    recorded(db, urgent=not cir.UNASSIGNED_ASKS_ON_EVERY_SAVE)
    read_it(db, "groom_a", 1)
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    assert asked(db, 2) == STAFF - {"groom_a", "admin_cir"}   # who read it, and who made the new one
    read_it(db, "groom_b", 2)
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-2")
    assert asked(db, 3) == STAFF - {"groom_a", "admin_cir", "groom_b"}


def test_reading_an_older_hay_change_is_not_reading_the_newest(db, on):
    task(db, "t_nobody")
    recorded(db)
    read_it(db, "groom_a", 1)
    recorded(db, source_id="save-2")
    read_it(db, "groom_b", 2)
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    assert asked(db, 3) == STAFF - {"groom_b", "admin_cir"}


def test_a_hay_change_from_an_earlier_stay_asks_nobody_after_the_horse_is_back(db, on):
    task(db, "t_nobody")
    recorded(db, urgent=True)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"moved_at": at()}})
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    new = joins(db)
    assert asked(db, 2) == held(db, new, *USERS) == set() and listed(db, new) == []
    task(db, "t_new", user=new)   # and who works it now is asked about the later change alone
    assert listed(db, new) == [(2, False, [2])] and held(db, new, *USERS) == set()


def test_a_try_that_stopped_before_it_closed_an_earlier_stays_needs_closes_them_at_the_next(db, on, monkeypatch):
    task(db, "t_a", user="groom_a")
    recorded(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"moved_at": at()}})
    real = cir._close_earlier_stay

    async def stops(*args, **kwargs):
        raise RuntimeError("the server stopped here")
    monkeypatch.setattr(cir, "_close_earlier_stay", stops)
    with pytest.raises(RuntimeError):
        recorded(db, source_id="save-2")
    monkeypatch.setattr(cir, "_close_earlier_stay", real)
    recorded(db, source_id="save-2")
    assert needs(db) == {("groom_a", 1): "unassigned", ("groom_a", 2): "open"}


def test_a_hay_change_is_looked_for_in_everyones_list_but_its_makers_and_its_readers(db, on):
    """Each horse it names there is settled at every read of the list."""
    def looked_for(uid):
        return with_reviews(db, lambda mdb: cir._unread_everyones(mdb, BARN, uid))
    task(db, "t_nobody")
    recorded(db)
    read_it(db, "groom_a", 1)
    assert [looked_for(uid) for uid in ("mgr_cir", "groom_a", "groom_b")] == [[], [], ["h_comet"]]
    recorded(db, by="groom_b", source_id="save-2")
    assert [looked_for(uid) for uid in ("mgr_cir", "groom_a", "groom_b")] == [["h_comet"]] * 3   # groom_b: the first


def test_someone_who_joins_after_a_hay_change_finds_it_in_their_list(db, on):
    task(db, "t_nobody")
    recorded(db, urgent=True)
    assert listed(db, joins(db)) == [(1, True, [1])]


@pytest.mark.parametrize("is_urgent", [False, True], ids=["ordinary", "urgent"])
@pytest.mark.parametrize("then", ["care_plan_change", "hay_instruction"], ids=["a_care_plan", "another_meals_hay"])
def test_someone_who_joins_after_a_hay_change_and_the_next_one_reads_both(db, on, then, is_urgent):
    """Reading the next one counts as reading the hay change, so it is shown with it, and holds them when it is urgent."""
    task(db, "t_nobody")
    recorded(db, urgent=is_urgent)
    recorded(db, then, by="admin_cir", source_id="next", meal="evening")
    new = joins(db)
    assert listed(db, new) == [(2, is_urgent, [2, 1])]
    assert held(db, new) == ({new} if is_urgent else set())
    read_it(db, new, 2)
    assert held(db, new) == set() and listed(db, new) == []
    assert db.care_instruction_reviews.find_one({"worker_id": new, "version": 2})["reviewed_versions"] == [2, 1]


def test_someone_who_joins_is_shown_each_meals_hay(db, on):
    task(db, "t_nobody")
    recorded(db, urgent=True)
    recorded(db, source_id="save-2", meal="evening")
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    assert listed(db, joins(db)) == [(3, True, [3, 2, 1])]


def test_someone_who_joins_is_not_shown_hay_that_was_changed_again(db, on):
    task(db, "t_nobody")
    recorded(db, urgent=True)
    recorded(db, by="admin_cir", source_id="save-2")
    new = joins(db)
    assert listed(db, new) == [(2, False, [2])] and held(db, new) == set()


def test_only_another_hay_change_takes_the_place_of_one(db, on):
    """Whatever paths a change of another kind names."""
    task(db, "t_nobody")
    recorded(db, urgent=True)
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1", paths=["hay.morning"])
    assert listed(db, joins(db)) == [(2, True, [2, 1])]


def test_someone_who_joins_and_makes_the_next_change_is_held_by_the_urgent_hay_before_it(db, on):
    task(db, "t_nobody")
    recorded(db, urgent=True)
    new = joins(db)
    recorded(db, "care_plan_change", by=new, source_id="plan-1")
    assert new in asked(db, 2)   # at once, not at the next read
    assert held(db, new) == {new} and listed(db, new) == [(2, True, [2, 1])]


def test_whoever_changed_the_hay_is_not_held_by_it_when_another_change_follows(db, on):
    task(db, "t_nobody")
    task(db, "t_theirs", user="mgr_cir")
    recorded(db, urgent=True)
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    assert held(db, "mgr_cir") == set() and listed(db, "mgr_cir") == [(2, False, [2])]


def test_whoever_made_the_newest_hay_change_still_reads_the_other_meals_before_it(db, on):
    """As both were saved, each task on the horse was somebody else's."""
    task(db, "t_a", user="groom_a")
    recorded(db, urgent=True, meal="evening")
    recorded(db, by="trainer_cir", source_id="save-2")
    task(db, "t_nobody")
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    assert held(db, "trainer_cir") == {"trainer_cir"} and listed(db, "trainer_cir") == [(3, True, [3, 2, 1])]


def test_whoever_changed_that_meals_hay_again_is_not_asked_about_the_change_before_it(db, on):
    task(db, "t_a", user="groom_a")
    recorded(db, urgent=True)
    recorded(db, by="trainer_cir", source_id="save-2")
    task(db, "t_nobody")
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    assert "trainer_cir" not in asked(db, 3) and "groom_b" in asked(db, 3)


def test_a_hay_change_that_stopped_before_it_asked_is_read_with_the_one_that_follows(db, on, monkeypatch):
    """Whoever has not read it by the next try is still told that it is urgent."""
    task(db, "t_nobody")
    real = cir.reconcile

    async def stops(*args, **kwargs):
        raise RuntimeError("the server stopped here")
    monkeypatch.setattr(cir, "reconcile", stops)
    with pytest.raises(RuntimeError):
        recorded(db, urgent=True)
    monkeypatch.setattr(cir, "reconcile", real)
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    assert held(db, "groom_a", "groom_b") == {"groom_a", "groom_b"} and listed(db, "groom_a") == [(2, True, [2, 1])]
    assert told_of(db, 1) == set()
    read_it(db, "groom_a", 2)
    db.users.update_one({"id": "groom_far"}, {"$set": {"account_status": "suspended"}})
    recorded(db, urgent=True)
    assert held(db, "groom_a", "groom_b") == {"groom_b"} and listed(db, "groom_a") == []
    assert told_of(db, 1) == STAFF - {"groom_a", "groom_far"}


@pytest.mark.parametrize("read", ["neither", "the_next_one", "an_earlier_one"])
def test_an_urgent_hay_change_finished_after_that_meals_next_one(db, on, monkeypatch, read):
    """The next one takes its place, so it alone counts for who has read that. Whoever has not is held and told, also when
    they have read one before both."""
    task(db, "t_nobody")
    if read == "an_earlier_one":
        task(db, "t_theirs", user="groom_a")
        recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
        read_it(db, "groom_a", 1)
    real, first = cir.reconcile, 2 if read == "an_earlier_one" else 1

    async def stops(*args, **kwargs):
        raise RuntimeError("the server stopped here")
    monkeypatch.setattr(cir, "reconcile", stops)
    with pytest.raises(RuntimeError):
        recorded(db, urgent=True)
    monkeypatch.setattr(cir, "reconcile", real)
    recorded(db, by="admin_cir", source_id="save-2")
    if read == "the_next_one":
        read_it(db, "groom_a", first + 1)
    recorded(db, urgent=True)
    waits = read != "the_next_one"
    assert held(db, "groom_a", "groom_b") == ({"groom_a", "groom_b"} if waits else {"groom_b"})
    assert listed(db, "groom_a") == ([(first + 1, True, [first + 1, first])] if waits else [])
    assert ("groom_a" in told_of(db, first)) is waits and "groom_b" in told_of(db, first)


def test_two_who_read_at_once_give_a_new_member_one_need_for_the_hay_change(db, on, monkeypatch):
    task(db, "t_nobody")
    recorded(db, urgent=True)
    recorded(db, "care_plan_change", by="admin_cir", source_id="plan-1")
    new, need = joins(db), cir._need

    def given_just_before(horse, change, worker, at):
        mine = need(horse, change, worker, at)
        if (worker, change["version"]) == (new, 1):
            db.care_instruction_reviews.insert_one({**mine, "id": "the-other-readers", "status": "superseded"})
        return mine
    monkeypatch.setattr(cir, "_need", given_just_before)
    assert listed(db, new) == [(2, True, [2, 1])] and needs(db, 1)[(new, 1)] == "superseded"


# ---------------- C65: an urgent version holds "done" ----------------

def complete(client, user, tid, key, outcome="done"):
    return client.post(f"/api/tasks/{tid}/complete", headers=h(user),
                       json={"client_completion_id": key, "outcome": outcome})


def urgent(client, sections=None, user="mgr_cir"):
    r = client.post(CHANGES, headers=h(user), json={"reason": "Hold all grain: vet colic watch", "urgent": True,
                                                    "sections": sections or {"feeding": {"grain_feed_type": "None"}}})
    assert r.status_code == 200, r.text
    return r.json()["instruction_review"]


def review_now(db, user, version):
    async def steps(as_, mdb):
        r = await as_(user, "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": version})
        assert r.status_code == 200, r.text
    run(db, steps)


def test_an_urgent_change_holds_done_until_that_worker_reviews(client, on, db):
    task(db, "t_a", user="groom_a")
    task(db, "t_b", user="groom_b")
    task(db, "t_other", user="groom_a", horse="h_duke")
    urgent(client)
    held = complete(client, "groom_a", "t_a", "cir-c65-0001")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required"
    assert held.json()["detail"]["horse_ids"] == ["h_comet"] and held.json()["detail"]["versions"] == {"h_comet": 1}
    assert complete(client, "groom_a", "t_a", "cir-c65-0002", outcome="partial").status_code == 409
    # Lead-confirmed 3 Nov: only "done" and "partial" are held; not done, refused or an issue still records.
    for n, outcome in enumerate(("skipped", "refused", "issue")):
        task(db, f"t_rec{n}", user="groom_a")
        r = complete(client, "groom_a", f"t_rec{n}", f"cir-c65-00{n}3", outcome=outcome)
        assert r.status_code == 200, (outcome, r.text)
    assert complete(client, "groom_a", "t_other", "cir-c65-0004").status_code == 200   # another horse
    review_now(db, "groom_b", 1)   # someone else's review lifts nothing for groom_a
    task(db, "t_a2", user="groom_a")
    assert complete(client, "groom_a", "t_a2", "cir-c65-0005").status_code == 409
    assert complete(client, "groom_b", "t_b", "cir-c65-0006").status_code == 200
    review_now(db, "groom_a", 1)
    assert complete(client, "groom_a", "t_a2", "cir-c65-0007").status_code == 200


def approve_report(client, user, rid, key):
    """The review queue's own button: the registered editor command, not the plain route behind it."""
    from core.recovery_care_editors import SOURCE_VERSION
    editor = "care_editor_community_review"
    source = client.get(f"/api/community-help/editor-sources/{editor}", headers=h(user), params={"subject_id": BARN})
    assert source.status_code == 200, source.text
    return client.post(f"/api/community-help/editor-commands/{editor}/approve", headers=h(user), json={
        "request_id": key, "base_version": source.json()["source_version"], "data": {"record_id": rid},
        "context": {"subject_id": BARN, "record_id": None, "source_version": SOURCE_VERSION}})


def test_approving_a_members_report_meets_the_hold_before_the_editor_holds_anything(client, on, db):
    # Met after the receipt is claimed, the hold would leave the approval unconfirmed and the reviewer's whole queue off.
    def reported(rid, **kw):
        task(db, f"t_{rid}", user="groom_b", due=at(minutes=-40))
        db.community_help_reports.insert_one({"id": rid, "barn_id": BARN, "task_id": f"t_{rid}", "task_title": "Hay", "outcome": "done",
            "status": "pending_community_review", "reported_by_user_id": "owner_cir", "reported_by_name": "Owner", "reported_by_role": "horse_owner",
            "linked_horse_ids": ["h_comet"], "reported_at": at(), "created_at": at(), **kw})

    def receipts():
        return {r["request_id"]: r["state"] for r in db.registered_editor_command_receipts.find()}

    task(db, "t_trainer", user="trainer_cir")
    reported("rep_before", reported_at=at(minutes=-20))
    urgent(client)
    reported("rep_after")
    reported("rep_half")
    refused = approve_report(client, "trainer_cir", "rep_after", "cir-appr-0001")
    assert (refused.status_code, refused.json()["detail"]["message"]) == (409, cir.HOLD_MESSAGE), refused.text
    assert receipts() == {} and db.task_completions.count_documents({}) == 0
    assert db.community_help_reports.find_one({"id": "rep_after"})["status"] == "pending_community_review"
    # Work done before the change, and an approval whose completion was already written, are not held, as in the route.
    db.task_completions.insert_one({"id": "done_half", "tenant_id": "default", "barn_id": BARN, "task_id": "t_rep_half", "outcome": "done",
                                    "client_completion_id": "community-help:rep_half", "completed_by_user_id": "trainer_cir"})
    for rid, key in (("rep_before", "cir-appr-0002"), ("rep_half", "cir-appr-0003")):
        passed = approve_report(client, "trainer_cir", rid, key)
        assert passed.status_code == 200 and passed.json()["state"] == "completed", passed.text
    review_now(db, "trainer_cir", 1)
    assert approve_report(client, "trainer_cir", "rep_after", "cir-appr-0004").json()["state"] == "completed"
    assert receipts() == {"cir-appr-0002": "completed", "cir-appr-0003": "completed", "cir-appr-0004": "completed"}


def test_a_routine_change_never_holds_done(client, on, db):
    task(db, "t_a", user="groom_a")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    assert needs(db) == {("groom_a", 1): "open"}
    assert complete(client, "groom_a", "t_a", "cir-c65-0101").status_code == 200


def test_lead_rule_a_superseded_unread_urgent_change_stays_urgent_and_a_reviewer_gets_a_routine_need(client, on, db):
    """Lead-confirmed 3 Nov: a routine change over an urgent one keeps the worker who had not read the urgent one
    held (urgent_carried); a worker who had reviewed it gets an ordinary routine need."""
    task(db, "t_a", user="groom_a")
    task(db, "t_b", user="groom_b")
    urgent(client)
    review_now(db, "groom_b", 1)
    client.patch(PROFILE, headers=h("mgr_cir"), json={"turnout": {"buddies": "Juno"}})
    unread = db.care_instruction_reviews.find_one({"worker_id": "groom_a", "version": 2})
    assert unread["status"] == "open" and unread["urgent"] is True and unread["urgent_carried"] is True
    read = db.care_instruction_reviews.find_one({"worker_id": "groom_b", "version": 2})
    assert read["status"] == "open" and read["urgent"] is False and read["urgent_carried"] is False
    assert complete(client, "groom_a", "t_a", "cir-c65-0201").status_code == 409
    assert complete(client, "groom_b", "t_b", "cir-c65-0202").status_code == 200
    review_now(db, "groom_a", 2)   # reviewing the newest version covers both
    task(db, "t_a2", user="groom_a")
    assert complete(client, "groom_a", "t_a2", "cir-c65-0203").status_code == 200


def test_closing_as_unassigned_keeps_the_hold_until_they_review(client, on, db):
    """The lead, 15 Nov 2026 (reversing the old rule): an urgent change follows the worker for the whole stay. A need
    closed as unassigned no longer lifts the hold; reviewing it, with no open need, does."""
    task(db, "t_a", user="groom_a")
    urgent(client)
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_b"}})   # moved off before reviewing
    task(db, "t_far", user="groom_a", due=at(days=12))   # their only Comet task is beyond the 7 days
    held = complete(client, "groom_a", "t_far", "cir-c65-0211")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required", held.text
    assert needs(db)[("groom_a", 1)] == "unassigned"

    async def steps(as_, mdb):
        return (await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review",
                          json={"version": 1})).status_code
    assert run(db, steps) == 200
    assert needs(db)[("groom_a", 1)] == "reviewed"
    assert complete(client, "groom_a", "t_far", "cir-c65-0212").status_code == 200


def test_an_author_with_an_unread_urgent_change_stays_held_after_their_own_change(client, on, db):
    task(db, "t_m", user="mgr_cir")
    urgent(client, user="admin_cir")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"turnout": {"buddies": "Juno"}})   # mgr_cir's own change
    row = db.care_instruction_reviews.find_one({"worker_id": "mgr_cir", "version": 2})
    assert row["status"] == "open" and row["urgent_carried"] is True
    assert complete(client, "mgr_cir", "t_m", "cir-c65-0221").status_code == 409


def test_the_carry_holds_when_a_reader_opened_the_newer_need_before_the_supersede(client, on, db):
    task(db, "t_a", user="groom_a")
    urgent(client)
    # Routine version 2 is recorded and a reader opened groom_a's need on it before the writer superseded version 1.
    v1 = db.care_instruction_changes.find_one({"version": 1}, {"_id": 0})
    db.care_instruction_heads.update_one({"horse_id": "h_comet"}, {"$inc": {"version": 1}})
    db.care_instruction_changes.insert_one({**v1, "id": "cic_race_v2", "version": 2, "urgent": False,
                                            "paths": ["turnout.buddies"], "created_at": at()})
    db.care_instruction_reviews.insert_one({"id": "cir_race", "horse_id": "h_comet", "barn_id": BARN,
                                            "worker_id": "groom_a", "version": 2, "change_id": "cic_race_v2",
                                            "status": "open", "urgent": False, "urgent_carried": False,
                                            "urgent_since": None, "opened_at": at(), "closed_at": None})
    assert complete(client, "groom_a", "t_a", "cir-c65-0231").status_code == 409
    assert needs(db)[("groom_a", 1)] == "superseded"
    assert db.care_instruction_reviews.find_one({"id": "cir_race"})["urgent_carried"] is True


def test_recording_an_outcome_does_not_close_an_urgent_need(client, on, db):
    task(db, "t_a", user="groom_a")
    urgent(client)
    assert complete(client, "groom_a", "t_a", "cir-c65-0241", outcome="skipped").status_code == 200

    async def steps(as_, mdb):
        mine = (await as_("groom_a", "get", "/api/care/instruction-reviews/mine")).json()["items"]
        assert [m["version"] for m in mine] == [1]
    run(db, steps)
    assert needs(db)[("groom_a", 1)] == "open"
    task(db, "t_a2", user="groom_a")
    assert complete(client, "groom_a", "t_a2", "cir-c65-0242").status_code == 409


def test_a_queued_completion_recorded_before_the_urgent_change_is_not_held(client, on, db):
    task(db, "t_a", user="groom_a", due=at(minutes=30))
    task(db, "t_a2", user="groom_a", due=at(minutes=30))
    task(db, "t_a3", user="groom_a", due=at(minutes=30))
    before = at()
    urgent(client)
    early = client.post("/api/tasks/t_a/complete", headers=h("groom_a"),
                        json={"client_completion_id": "cir-c65-0251", "outcome": "done", "completed_at": before})
    assert early.status_code == 200, early.text
    late = client.post("/api/tasks/t_a2/complete", headers=h("groom_a"),
                       json={"client_completion_id": "cir-c65-0252", "outcome": "done", "completed_at": at()})
    assert late.status_code == 409
    # A time that cannot be true for the task (long before its window, or in the future) is held.
    for n, when in enumerate(("2000-01-01T00:00:00Z", at(days=1))):
        r = client.post("/api/tasks/t_a3/complete", headers=h("groom_a"),
                        json={"client_completion_id": f"cir-c65-025{n + 3}", "outcome": "done", "completed_at": when})
        assert r.status_code == 409, when


def test_a_second_urgent_change_keeps_the_hold_from_the_first_unread_one(client, on, db):
    task(db, "t_a", user="groom_a")
    urgent(client)
    first = db.care_instruction_changes.find_one({"version": 1})["created_at"]
    urgent(client, sections={"feeding": {"grain_feed_type": "Soaked beet"}})
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_a", "version": 2})["urgent_since"] == first


def test_an_overdue_task_done_late_keeps_its_worker_on_the_horse(client, on, db):
    task(db, "t_old", user="groom_a", due=at(days=-3), status="completed")
    db.tasks.update_one({"id": "t_old"}, {"$set": {"updated_at": at()}})   # recorded just now
    urgent(client)
    assert needs(db) == {("groom_a", 1): "open"}


def test_a_horse_that_comes_back_is_not_held_by_a_change_from_its_earlier_stay(client, on, db):
    task(db, "t_a", user="groom_a")
    urgent(client)
    db.barns.insert_one({"id": "barn_cir2", "name": "Other Barn", "status": "active"})
    db.horses.update_one({"id": "h_comet"}, {"$set": {"barn_id": "barn_cir2", "moved_from_barn_id": BARN,
                                                      "moved_at": at()}})
    db.horses.update_one({"id": "h_comet"}, {"$set": {"barn_id": BARN, "moved_from_barn_id": "barn_cir2",
                                                      "moved_at": at()}})
    # groom_a never opened their reviews while Comet was away, so the old need is still open.
    assert needs(db) == {("groom_a", 1): "open"}
    assert complete(client, "groom_a", "t_a", "cir-c65-0261").status_code == 200
    assert needs(db) == {("groom_a", 1): "unassigned"}

    async def steps(as_, mdb):
        assert (await as_("groom_a", "get", "/api/care/instruction-reviews/mine")).json()["items"] == []
        r = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 1})
        assert r.status_code == 404 and r.json()["detail"]["code"] == "instruction_review_not_needed"
    run(db, steps)
    # This stay's first change starts clean: routine, and not carried from the earlier stay's urgent one.
    client.patch(PROFILE, headers=h("mgr_cir"), json={"turnout": {"buddies": "Juno"}})
    row = db.care_instruction_reviews.find_one({"worker_id": "groom_a", "version": 2})
    assert row["status"] == "open" and row["urgent"] is False


def test_off_nothing_holds_done(client, monkeypatch, db):
    monkeypatch.setenv(cir.ENV, "1")
    task(db, "t_a", user="groom_a")
    urgent(client)
    monkeypatch.delenv(cir.ENV)
    assert complete(client, "groom_a", "t_a", "cir-c65-0301").status_code == 200


def test_a_replayed_completion_is_answered_even_after_an_urgent_change(client, on, db):
    task(db, "t_a", user="groom_a")
    assert complete(client, "groom_a", "t_a", "cir-c65-0401").status_code == 200
    urgent(client)
    again = complete(client, "groom_a", "t_a", "cir-c65-0401")
    assert again.status_code == 200 and again.json()["deduped"] is True


# ---------------- scope: removed custodians, horse moves, gaps ----------------

def test_a_removed_custodian_is_never_asked_told_or_shown(client, on, db):
    task(db, "t_t", user="trainer_cir")
    task(db, "t_a", user="groom_a")
    db.horses.update_one({"id": "h_comet"}, {"$set": {"removed_custodian_user_ids": ["trainer_cir"]}})
    urgent(client)
    assert ("trainer_cir", 1) not in needs(db)
    assert not db.notifications.find_one({"user_id": "trainer_cir", "category": cir.NOTICE_CATEGORY})

    async def steps(as_, mdb):
        assert (await as_("trainer_cir", "get", "/api/care/instruction-reviews/horses/h_comet")).status_code == 404
        assert (await as_("trainer_cir", "get", "/api/care/instruction-reviews/mine")).json()["items"] == []
        r = await as_("trainer_cir", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 1})
        assert r.status_code == 404
    run(db, steps)


def test_a_listed_owner_on_the_removed_list_is_still_asked_and_told(client, on, db):
    task(db, "t_t", user="trainer_cir")
    task(db, "t_a", user="groom_a")
    db.horses.update_one({"id": "h_comet"}, {"$set": {"removed_custodian_user_ids": ["trainer_cir", "groom_a", "admin_cir"],
                                                      "secondary_owner_ids": ["trainer_cir"], "owner_user_ids": ["admin_cir"]}})
    urgent(client)
    assert ("trainer_cir", 1) in needs(db) and ("groom_a", 1) not in needs(db)
    assert db.notifications.find_one({"user_id": "admin_cir", "category": cir.NOTICE_CATEGORY})   # the urgent escalation
    assert not db.notifications.find_one({"user_id": "groom_a", "category": cir.NOTICE_CATEGORY})

    async def steps(as_, mdb):   # the review routes read the horse through their own projection
        items = (await as_("trainer_cir", "get", "/api/care/instruction-reviews/mine")).json()["items"]
        assert [i["horse_id"] for i in items] == ["h_comet"]
    run(db, steps)


def test_a_moved_horse_carries_no_history_and_its_old_needs_close(client, on, db):
    task(db, "t_a", user="groom_a")
    urgent(client)
    db.barns.insert_one({"id": "barn_cir2", "name": "Other Barn", "status": "active"})
    db.horses.update_one({"id": "h_comet"}, {"$set": {"barn_id": "barn_cir2"}})

    async def steps(as_, mdb):
        assert (await as_("groom_a", "get", "/api/care/instruction-reviews/mine")).json()["items"] == []
        assert (await as_("mgr_cir", "get", "/api/care/instruction-reviews/horses/h_comet")).status_code == 404
    run(db, steps)
    assert needs(db)[("groom_a", 1)] == "unassigned"
    assert cir.REVIEWS and db.care_instruction_changes.count_documents({"barn_id": "barn_cir2"}) == 0


def test_a_version_taken_without_a_recorded_change_does_not_strand_the_horse(client, on, db):
    task(db, "t_a", user="groom_a")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    db.care_instruction_heads.update_one({"horse_id": "h_comet"}, {"$inc": {"version": 1}})   # a writer died here
    review_now(db, "groom_a", 1)   # version 1 is still the newest recorded change
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "4 qt"}})
    assert needs(db)[("groom_a", 3)] == "open"


def test_an_open_need_left_on_an_old_version_is_superseded_when_next_read(client, on, db):
    task(db, "t_a", user="groom_a")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "4 qt"}})
    # A reader that opened version 1 while version 2 was landing leaves this behind.
    db.care_instruction_reviews.insert_one({"id": "ghost", "horse_id": "h_comet", "barn_id": BARN, "worker_id": "groom_b",
                                            "version": 1, "change_id": "x", "status": "open", "urgent": False,
                                            "opened_at": at(), "closed_at": None})

    async def steps(as_, mdb):
        assert (await as_("groom_a", "get", "/api/care/instruction-reviews/mine")).status_code == 200
    run(db, steps)
    assert db.care_instruction_reviews.find_one({"id": "ghost"})["status"] == "superseded"


def test_a_worker_moved_off_the_horse_cannot_mark_it_reviewed(client, on, db):
    task(db, "t_a", user="groom_a")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_b"}})   # nobody has read since

    async def steps(as_, mdb):
        r = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 1})
        assert r.status_code == 404
    run(db, steps)
    assert needs(db) == {("groom_a", 1): "unassigned", ("groom_b", 1): "open"}


def test_urgent_escalation_reaches_current_management_including_the_barn_owner(client, on, db):
    db.users.insert_one({"id": "bo_cir", "email": "bo@example.test", "full_name": "Bo", "role": "barn_owner",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.users.insert_one({"id": "mgr_gone", "email": "mg@example.test", "full_name": "Gone", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "suspended", "role_status": "active"})
    USERS["bo_cir"] = "barn_owner"
    try:
        review = urgent(client)
    finally:
        USERS.pop("bo_cir")
    urgent_to = sorted(n["user_id"] for n in db.notifications.find({"event_type": f"{cir.NOTICE_CATEGORY}.urgent_change"}))
    assert urgent_to == ["admin_cir", "bo_cir"] and review["escalated"] == 2


def test_the_router_mounts_only_behind_its_switch_and_the_matrix_lists_it():
    server = (BACKEND / "server.py").read_text()
    assert "if _care_instruction_reviews.enabled():" in server
    from core import care_capability_matrix as matrix
    row = next(a for a in matrix.ACTIONS if a.id == "instruction_review")
    assert row.requirements == ("FF-08-R005",) and row.switch == "core.care_instruction_reviews"
    routes = {f"{m} /api{r.path}" for r in build_router(db=None, get_current_user=lambda: None).routes
              for m in r.methods}
    assert routes == {f"{m} {p}" for m, p in row.switched_routes}
