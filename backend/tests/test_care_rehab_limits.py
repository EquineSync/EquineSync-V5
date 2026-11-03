"""FF-10-R007, slice 2, behind CARE_REHAB_LIMITS_ENABLED: stall-rest restrictions are versions, a rehab task's own
limits come from whoever manages stall rest, a task shows the limits in force when read, and a rehab step recorded
over them is recorded and flagged for barn management, never refused. The task engine and the horse edit run in the
real app; the switched routes run through their router over the same real MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_rehab_limits as limits
from core.auth import create_token
from routes.care_rehab_limits import build_router

BARN = "barn_rl"
USERS = {"mgr_rl": "barn_manager", "admin_rl": "admin", "trainer_rl": "trainer", "groom_rl": "groom",
         "mgr_gone": "barn_manager"}
RESTRICTIONS = "/api/horses/h_rest/stall-rest/restrictions"


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


def at(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(limits.ENV, "1")


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Limits Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    # mgr_gone is a custodian the owner removed from Rest (FD-27).
    db.horses.insert_one({"id": "h_rest", "barn_id": BARN, "name": "Rest", "status": "active",
                          "removed_custodian_user_ids": ["mgr_gone"]})
    db.horses.insert_one({"id": "h_free", "barn_id": BARN, "name": "Free", "status": "active"})
    return db


def start_order(client, minutes=10):
    r = client.post("/api/horses/h_rest/stall-rest", headers=h("admin_rl"),
                    json={"reason": "Tendon strain", "turnout": "hand_walk", "hand_walk_minutes": minutes})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def rehab_task(db, tid, *, own=None, horse="h_rest", category="rehab"):
    due = at(minutes=-10)
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": category,
                         "title": f"Walk {tid}", "linked_horse_ids": [horse], "scheduled_at": due,
                         "window_start": at(minutes=-40), "window_end": at(minutes=110), "status": "scheduled",
                         "priority": "standard", "payload": {"limits": own} if own else {},
                         "created_at": due, "updated_at": due})


def complete(client, tid, observed=None, version=None, outcome="done", user="groom_rl"):
    actual = {}
    if observed is not None:
        actual["observed"] = observed
    if version is not None:
        actual["limits_version"] = version
    return client.post(f"/api/tasks/{tid}/complete", headers=h(user),
                       json={"client_completion_id": f"rl-{tid}-0001", "outcome": outcome, "payload_actual": actual})


def run(db, steps):
    """Drive the switched router as several people over the same real database."""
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


def revise(db, uid, body):
    async def steps(as_, _db):
        return await as_(uid, "patch", RESTRICTIONS, json=body)
    return run(db, steps)


WALK_15 = {"turnout": "hand_walk", "hand_walk_minutes": 15, "notes": "Flat ground only", "reason": "Vet recheck"}


# ---------------- off ----------------

def test_off_nothing_changes(client, db):
    start_order(client)
    made = client.post("/api/tasks", headers=h("groom_rl"), json={
        "category": "custom", "title": "Groom-set limits", "linked_horse_ids": ["h_rest"], "scheduled_at": at(),
        "payload": {"limits": {"minutes": 999, "colour": "any"}}})
    assert made.status_code == 200, made.text
    assert made.json()["task"]["payload"] == {"limits": {"minutes": 999, "colour": "any"}}   # stored as sent
    rehab_task(db, "rl_off", own={"minutes": 10})
    listed = client.get("/api/tasks", headers=h("groom_rl"), params={"task_id": "rl_off"}).json()["items"]
    assert "current_limits" not in listed[0]
    r = complete(client, "rl_off", observed={"minutes": 40}, version=1)
    assert r.status_code == 200, r.text
    assert "limits_check" not in r.json()["completion"]
    assert db.care_rehab_flags.count_documents({}) == 0
    # The horse edit may still change a stall-rest horse's status (slice 1's known gap, closed only when on).
    assert client.patch("/api/horses/h_rest", headers=h("mgr_rl"), json={"status": "active"}).status_code == 200


# ---------------- the order's restrictions, versioned ----------------

def test_restrictions_are_revised_as_a_new_version_over_the_version_read(client, db, on):
    order_id = start_order(client)
    assert revise(db, "groom_rl", {**WALK_15, "expected_version": 1}).status_code == 403
    assert revise(db, "mgr_rl", {**WALK_15, "reason": " ", "expected_version": 1}).status_code == 422
    assert revise(db, "mgr_rl", {**WALK_15, "turnout": "field", "expected_version": 1}).status_code == 422
    assert revise(db, "mgr_rl", {**WALK_15, "hand_walk_minutes": 0, "expected_version": 1}).status_code == 422
    same = {"turnout": "hand_walk", "hand_walk_minutes": 10, "notes": "", "reason": "No change", "expected_version": 1}
    assert revise(db, "mgr_rl", same).status_code == 422
    stale = revise(db, "mgr_rl", {**WALK_15, "expected_version": 2})
    assert stale.status_code == 409 and stale.json()["detail"]["current_version"] == 1
    done = revise(db, "trainer_rl", {**WALK_15, "expected_version": 1})
    assert done.status_code == 200, done.text
    order = done.json()["order"]
    assert order["restrictions_version"] == 2
    assert order["restrictions"] == {"turnout": "hand_walk", "hand_walk_minutes": 15, "notes": "Flat ground only"}
    stored = db.stall_rest_orders.find_one({"id": order_id}, {"_id": 0})
    assert stored["restrictions_version"] == 2 and stored["ended_at"] is None
    assert stored["restrictions_history"] == [{
        "version": 1, "restrictions": {"turnout": "hand_walk", "hand_walk_minutes": 10, "notes": ""},
        "replaced_at": stored["restrictions_updated_at"], "replaced_by_user_id": "trainer_rl",
        "replaced_by_name": "Trainer_Rl", "reason": "Vet recheck"}]
    horse = db.horses.find_one({"id": "h_rest"}, {"_id": 0})
    assert horse["stall_rest"]["restrictions"] == order["restrictions"]
    assert horse["stall_rest"]["restrictions_version"] == 2 and horse["status"] == "stall_rest"
    # The version read is now old: a second writer who read version 1 is refused, not overwritten.
    again = revise(db, "mgr_rl", {**WALK_15, "hand_walk_minutes": 20, "expected_version": 1})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "restrictions_changed"
    assert db.stall_rest_orders.find_one({"id": order_id})["restrictions"]["hand_walk_minutes"] == 15
    assert db.audit_log.count_documents({"action": "stall_rest.restrictions_revised"}) == 1


def test_restrictions_need_an_open_order_and_an_unfenced_horse(client, db, on):
    assert revise(db, "mgr_rl", {**WALK_15, "expected_version": 1}).status_code == 409   # not on stall rest
    start_order(client)
    assert revise(db, "mgr_gone", {**WALK_15, "expected_version": 1}).status_code == 404
    assert db.stall_rest_orders.find_one({"horse_id": "h_rest"}).get("restrictions_version") is None


# ---------------- a rehab task's own limits ----------------

def test_a_rehab_tasks_limits_come_from_whoever_manages_stall_rest(client, db, on):
    slots = iter(range(1, 50))

    def make(user, payload, category="rehab"):   # each at its own hour: no schedule conflict
        return client.post("/api/tasks", headers=h(user), json={
            "category": category, "title": "Walk", "linked_horse_ids": ["h_rest"],
            "scheduled_at": at(hours=3 * next(slots)), "payload": payload})
    assert make("groom_rl", {"limits": {"minutes": 10}}).status_code == 403
    assert make("trainer_rl", {"limits": {"minutes": 10}}, category="custom").status_code == 422
    assert make("trainer_rl", {"limits": {"minutes": 10, "colour": "any"}}).status_code == 422
    assert make("trainer_rl", {"limits": {"minutes": 0}}).status_code == 422
    made = make("trainer_rl", {"activity": "walk", "limits": {"minutes": 10, "surface": " Arena ", "notes": ""}})
    assert made.status_code == 200, made.text
    task = made.json()["task"]
    assert task["payload"] == {"activity": "walk", "limits": {"minutes": 10, "surface": "Arena"}}
    assert make("groom_rl", {"activity": "walk"}).status_code == 200   # no limits: anyone on staff, as before
    tid = task["id"]
    # A groom's edit that leaves the limits out keeps them; one that changes them is refused.
    kept = client.patch(f"/api/tasks/{tid}", headers=h("groom_rl"), json={"payload": {"activity": "hand walk"}})
    assert kept.status_code == 200, kept.text
    assert kept.json()["task"]["payload"] == {"activity": "hand walk", "limits": {"minutes": 10, "surface": "Arena"}}
    assert client.patch(f"/api/tasks/{tid}", headers=h("groom_rl"),
                        json={"payload": {"limits": {"minutes": 30}}}).status_code == 403
    assert client.patch(f"/api/tasks/{tid}", headers=h("groom_rl"),
                        json={"payload": {"limits": None}}).status_code == 403
    assert db.tasks.find_one({"id": tid})["payload"]["limits"] == {"minutes": 10, "surface": "Arena"}
    changed = client.patch(f"/api/tasks/{tid}", headers=h("mgr_rl"), json={"payload": {"limits": {"minutes": 20}}})
    assert changed.status_code == 200 and changed.json()["task"]["payload"]["limits"] == {"minutes": 20}


def test_a_rehab_templates_limits_are_checked_and_cleaned(client, db, on):
    made = client.post("/api/task-templates", headers=h("trainer_rl"), json={
        "category": "rehab", "title": "Daily walk", "linked_horse_ids": ["h_rest"],
        "payload_defaults": {"limits": {"minutes": 10, "activity": " walk "}}})
    assert made.status_code == 200, made.text
    assert made.json()["template"]["payload_defaults"] == {"limits": {"minutes": 10, "activity": "walk"}}
    bad = client.post("/api/task-templates", headers=h("trainer_rl"), json={
        "category": "custom", "title": "Not rehab", "payload_defaults": {"limits": {"minutes": 10}}})
    assert bad.status_code == 422


# ---------------- what a task shows: the limits in force, read now ----------------

def test_a_task_shows_the_orders_current_restrictions_read_now(client, db, on):
    order_id = start_order(client)
    rehab_task(db, "rl_show", own={"minutes": 10})
    rehab_task(db, "rl_turnout", category="turnout_out")
    rehab_task(db, "rl_other", own={"minutes": 5}, horse="h_free")
    rehab_task(db, "rl_muck", category="stall_clean")

    def shown():
        items = client.get("/api/tasks", headers=h("groom_rl")).json()["items"]
        return {t["id"]: t.get("current_limits") for t in items}
    first = shown()
    assert first["rl_show"] == {"task": {"minutes": 10}, "stall_rest": [{
        "horse_id": "h_rest", "order_id": order_id, "version": 1,
        "restrictions": {"turnout": "hand_walk", "hand_walk_minutes": 10, "notes": ""}}]}
    assert first["rl_turnout"]["stall_rest"][0]["version"] == 1 and first["rl_turnout"]["task"] is None
    assert first["rl_other"] == {"task": {"minutes": 5}, "stall_rest": []}   # no order: its own limits only
    assert first["rl_muck"] is None
    assert revise(db, "mgr_rl", {**WALK_15, "expected_version": 1}).status_code == 200
    now = shown()["rl_show"]["stall_rest"][0]
    assert now["version"] == 2 and now["restrictions"]["hand_walk_minutes"] == 15
    assert "current_limits" not in db.tasks.find_one({"id": "rl_show"})   # never a copy kept on the task
    today = client.get("/api/tasks/today", headers=h("groom_rl")).json()["groups"]
    shown_today = {t["id"]: t.get("current_limits") for g in today.values() for t in g}
    assert shown_today["rl_show"]["stall_rest"][0]["version"] == 2


# ---------------- what a completion records ----------------

def test_a_step_over_its_limits_is_recorded_and_flagged_never_refused(client, db, on):
    order_id = start_order(client)
    horse_before = db.horses.find_one({"id": "h_rest"}, {"_id": 0})
    order_before = db.stall_rest_orders.find_one({"id": order_id}, {"_id": 0})
    rehab_task(db, "rl_over", own={"minutes": 10, "surface": "arena"})
    r = complete(client, "rl_over", observed={"minutes": 25, "surface": "Field", "notes": "Fresh"}, version=1)
    assert r.status_code == 200, r.text
    assert db.tasks.find_one({"id": "rl_over"})["status"] == "completed"
    check = r.json()["completion"]["limits_check"]
    assert check["over"] == ["minutes_over_stall_rest_limit", "minutes_over_task_limit", "surface_differs"]
    assert check["observed"] == {"minutes": 25, "surface": "Field", "notes": "Fresh"} and check["shown_version"] == 1
    assert db.task_completions.find_one({"task_id": "rl_over"})["limits_check"] == check
    flag = db.care_rehab_flags.find_one({"task_id": "rl_over"}, {"_id": 0})
    assert flag["status"] == "open" and flag["horse_ids"] == ["h_rest"] and flag["recorded_by_user_id"] == "groom_rl"
    told = {n["user_id"] for n in db.notifications.find({"category": limits.NOTICE_CATEGORY, "event_id": flag["id"]})}
    assert told == {"mgr_rl", "admin_rl"}   # management; not the recorder, not a removed custodian
    # Nothing was cleared or certified: the horse and the order are as they were.
    assert db.horses.find_one({"id": "h_rest"}, {"_id": 0}) == horse_before
    assert db.stall_rest_orders.find_one({"id": order_id}, {"_id": 0}) == order_before
    # A replay of the same completion raises nothing new.
    assert complete(client, "rl_over", observed={"minutes": 25}, version=1).json()["deduped"] is True
    assert db.care_rehab_flags.count_documents({}) == 1


def test_a_step_within_its_limits_is_checked_and_not_flagged(client, db, on):
    start_order(client, minutes=20)
    rehab_task(db, "rl_ok", own={"minutes": 15, "surface": "Arena"})
    r = complete(client, "rl_ok", observed={"minutes": 15, "surface": "arena"}, version=1)
    assert r.status_code == 200, r.text
    assert r.json()["completion"]["limits_check"]["over"] == []
    assert db.care_rehab_flags.count_documents({}) == 0 and db.notifications.count_documents(
        {"category": limits.NOTICE_CATEGORY}) == 0


def test_a_step_against_an_older_version_is_flagged(client, db, on):
    start_order(client)
    assert revise(db, "mgr_rl", {**WALK_15, "expected_version": 1}).status_code == 200
    rehab_task(db, "rl_stale")
    r = complete(client, "rl_stale", observed={"minutes": 12}, version=1)
    assert r.json()["completion"]["limits_check"]["over"] == ["limits_changed_since_shown"]
    assert db.care_rehab_flags.find_one({"task_id": "rl_stale"})["reasons"] == ["limits_changed_since_shown"]


def test_a_skipped_step_or_a_horse_with_no_limits_is_not_checked(client, db, on):
    start_order(client)
    rehab_task(db, "rl_skip", own={"minutes": 10})
    assert complete(client, "rl_skip", observed={"minutes": 40}, version=1, outcome="skipped").status_code == 200
    rehab_task(db, "rl_none", horse="h_free")
    r = complete(client, "rl_none", observed={"minutes": 40})
    assert r.status_code == 200 and "limits_check" not in r.json()["completion"]
    rehab_task(db, "rl_custom", category="custom")
    assert "limits_check" not in complete(client, "rl_custom", observed={"minutes": 40}).json()["completion"]
    assert db.care_rehab_flags.count_documents({}) == 0


# ---------------- the review items ----------------

def test_management_and_trainers_list_and_resolve_review_items_fenced(client, db, on):
    start_order(client)
    rehab_task(db, "rl_f1", own={"minutes": 10})
    rehab_task(db, "rl_f2", own={"minutes": 5}, horse="h_free")
    complete(client, "rl_f1", observed={"minutes": 30}, version=1)
    complete(client, "rl_f2", observed={"minutes": 30})
    ids = {f["task_id"]: f["id"] for f in db.care_rehab_flags.find({}, {"_id": 0})}

    async def steps(as_, _db):
        out = {"groom": (await as_("groom_rl", "get", "/api/care/rehab-flags")).status_code}
        out["mgr"] = [f["task_id"] for f in (await as_("mgr_rl", "get", "/api/care/rehab-flags")).json()["items"]]
        out["horse"] = [f["task_id"] for f in (await as_("trainer_rl", "get", "/api/care/rehab-flags",
                                                         params={"horse_id": "h_rest"})).json()["items"]]
        out["gone"] = [f["task_id"] for f in (await as_("mgr_gone", "get", "/api/care/rehab-flags")).json()["items"]]
        out["gone_horse"] = (await as_("mgr_gone", "get", "/api/care/rehab-flags",
                                       params={"horse_id": "h_rest"})).json()["items"]
        out["gone_resolve"] = (await as_("mgr_gone", "post", f"/api/care/rehab-flags/{ids['rl_f1']}/resolve",
                                         json={"note": "Seen"})).status_code
        out["no_note"] = (await as_("trainer_rl", "post", f"/api/care/rehab-flags/{ids['rl_f1']}/resolve",
                                    json={"note": " "})).status_code
        out["groom_resolve"] = (await as_("groom_rl", "post", f"/api/care/rehab-flags/{ids['rl_f1']}/resolve",
                                          json={"note": "Seen"})).status_code
        done = await as_("trainer_rl", "post", f"/api/care/rehab-flags/{ids['rl_f1']}/resolve",
                         json={"note": "Spoke to the groom; walk stays at 10"})
        out["done"] = (done.status_code, done.json().get("status"), done.json().get("resolved_by_user_id"))
        out["again"] = (await as_("mgr_rl", "post", f"/api/care/rehab-flags/{ids['rl_f1']}/resolve",
                                  json={"note": "Again"})).status_code
        out["missing"] = (await as_("mgr_rl", "post", "/api/care/rehab-flags/crf_nope/resolve",
                                    json={"note": "x"})).status_code
        out["open"] = [f["task_id"] for f in (await as_("mgr_rl", "get", "/api/care/rehab-flags")).json()["items"]]
        out["all"] = sorted(f["task_id"] for f in (await as_("mgr_rl", "get", "/api/care/rehab-flags",
                                                             params={"include_resolved": True})).json()["items"])
        return out
    out = run(db, steps)
    assert out["groom"] == 403 and out["groom_resolve"] == 403
    assert sorted(out["mgr"]) == ["rl_f1", "rl_f2"] and out["horse"] == ["rl_f1"]
    assert out["gone"] == ["rl_f2"] and out["gone_horse"] == [] and out["gone_resolve"] == 404
    assert out["no_note"] == 422
    assert out["done"] == (200, "resolved", "trainer_rl")
    assert out["again"] == 409 and out["missing"] == 404
    assert out["open"] == ["rl_f2"] and out["all"] == ["rl_f1", "rl_f2"]
    assert db.audit_log.count_documents({"action": "care.rehab_flag.resolved"}) == 1


# ---------------- the horse's status while an order is open ----------------

def test_the_horse_edit_keeps_a_stall_rest_horses_status_until_the_order_ends(client, db, on):
    start_order(client)
    refused = client.patch("/api/horses/h_rest", headers=h("mgr_rl"), json={"status": "active"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "stall_rest_active"
    assert refused.json()["detail"]["end_route"] == "/api/horses/h_rest/stall-rest/end"
    assert db.horses.find_one({"id": "h_rest"})["status"] == "stall_rest"
    # The same status, or any other field, still saves.
    assert client.patch("/api/horses/h_rest", headers=h("mgr_rl"),
                        json={"status": "stall_rest", "color": "Bay"}).status_code == 200
    assert client.patch("/api/horses/h_free", headers=h("mgr_rl"), json={"status": "retired"}).status_code == 200
    assert client.post("/api/horses/h_rest/stall-rest/end", headers=h("mgr_rl"),
                       json={"reason": "Sound", "outcome": "returned_to_work"}).status_code == 200
    assert client.patch("/api/horses/h_rest", headers=h("mgr_rl"), json={"status": "retired"}).status_code == 200
