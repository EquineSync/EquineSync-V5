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


SET_BY = {"user_id": "trainer_rl", "name": "Trainer_Rl", "at": "2026-11-03T00:00:00+00:00"}


def rehab_task(db, tid, *, own=None, horse="h_rest", category="rehab", authored=True, horses=None):
    """A task as the engine stores it; ``own`` limits carry their author unless ``authored`` is False."""
    due = at(minutes=-10)
    payload = {"limits": own, **({"limits_set_by": SET_BY} if authored else {})} if own else {}
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": category,
                         "title": f"Walk {tid}", "linked_horse_ids": horses or [horse], "scheduled_at": due,
                         "window_start": at(minutes=-40), "window_end": at(minutes=110), "status": "scheduled",
                         "priority": "standard", "payload": payload,
                         "created_at": due, "updated_at": due})


def complete(client, tid, observed=None, version=None, outcome="done", user="groom_rl", key="0001", notes=None):
    actual = {}
    if observed is not None:
        actual["observed"] = observed
    if version is not None:
        actual["limits_version"] = version
    return client.post(f"/api/tasks/{tid}/complete", headers=h(user),
                       json={"client_completion_id": f"rl-{tid}-{key}", "outcome": outcome, "payload_actual": actual,
                             "notes": notes})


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
    # ...but never with an author stamp, which only the lane writes, on: these limits are never trusted later.
    forged = client.post("/api/tasks", headers=h("groom_rl"), json={
        "category": "rehab", "title": "Forged", "linked_horse_ids": ["h_rest"], "scheduled_at": at(hours=5),
        "payload": {"limits": {"minutes": 999}, "limits_set_by": {"user_id": "mgr_rl"}}})
    assert forged.status_code == 200 and forged.json()["task"]["payload"] == {"limits": {"minutes": 999}}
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
    by = task["payload"].pop("limits_set_by")
    assert by["user_id"] == "trainer_rl" and by["name"] == "Trainer_Rl" and by["at"]
    assert task["payload"] == {"activity": "walk", "limits": {"minutes": 10, "surface": "Arena"}}
    assert make("groom_rl", {"activity": "walk"}).status_code == 200   # no limits: anyone on staff, as before
    tid = task["id"]
    # A groom's edit that leaves the limits out keeps them; one that changes them is refused.
    kept = client.patch(f"/api/tasks/{tid}", headers=h("groom_rl"), json={"payload": {"activity": "hand walk"}})
    assert kept.status_code == 200, kept.text
    assert kept.json()["task"]["payload"] == {"activity": "hand walk", "limits": {"minutes": 10, "surface": "Arena"},
                                              "limits_set_by": by}   # the limits and who set them stay
    assert client.patch(f"/api/tasks/{tid}", headers=h("groom_rl"),
                        json={"payload": {"limits": {"minutes": 30}}}).status_code == 403
    assert client.patch(f"/api/tasks/{tid}", headers=h("groom_rl"),
                        json={"payload": {"limits": None}}).status_code == 403
    assert db.tasks.find_one({"id": tid})["payload"]["limits"] == {"minutes": 10, "surface": "Arena"}
    # A groom can't pass limits off as a manager's by sending an author either.
    assert client.patch(f"/api/tasks/{tid}", headers=h("groom_rl"), json={"payload": {
        "limits": {"minutes": 30}, "limits_set_by": {"user_id": "mgr_rl"}}}).status_code == 403
    changed = client.patch(f"/api/tasks/{tid}", headers=h("mgr_rl"), json={"payload": {"limits": {"minutes": 20}}})
    assert changed.status_code == 200 and changed.json()["task"]["payload"]["limits"] == {"minutes": 20}
    assert changed.json()["task"]["payload"]["limits_set_by"]["user_id"] == "mgr_rl"
    cleared = client.patch(f"/api/tasks/{tid}", headers=h("mgr_rl"), json={"payload": {"limits": None}})
    assert cleared.status_code == 200 and cleared.json()["task"]["payload"] == {}


def test_a_rehab_templates_limits_are_checked_and_cleaned(client, db, on):
    made = client.post("/api/task-templates", headers=h("trainer_rl"), json={
        "category": "rehab", "title": "Daily walk", "linked_horse_ids": ["h_rest"],
        "payload_defaults": {"limits": {"minutes": 10, "activity": " walk "}}})
    assert made.status_code == 200, made.text
    template = made.json()["template"]
    assert template["payload_defaults"]["limits"] == {"minutes": 10, "activity": "walk"}
    assert template["payload_defaults"]["limits_set_by"]["user_id"] == "trainer_rl"
    # Moved off rehab, a template keeps no rehab limits (its tasks would not be checked against them).
    moved = client.patch(f"/api/task-templates/{template['id']}", headers=h("mgr_rl"), json={
        "category": "custom", "title": "Daily walk", "linked_horse_ids": ["h_rest"],
        "payload_defaults": template["payload_defaults"]})
    assert moved.status_code == 200, moved.text
    assert moved.json()["template"]["payload_defaults"] == {}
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


# ---------------- review findings ----------------

def test_limits_stored_without_an_author_are_not_trusted(client, db, on):
    start_order(client, minutes=60)
    rehab_task(db, "rl_untrusted", own={"minutes": 5}, authored=False)
    db.tasks.insert_one({**db.tasks.find_one({"id": "rl_untrusted"}, {"_id": 0}), "id": "rl_odd",
                         "payload": {"limits": {"surface": 7}, "limits_set_by": SET_BY},
                         "scheduled_at": at(minutes=-5)})
    shown = {t["id"]: t["current_limits"] for t in client.get("/api/tasks", headers=h("groom_rl")).json()["items"]}
    assert shown["rl_untrusted"]["task"] is None and shown["rl_odd"]["task"] is None   # the order's only
    r = complete(client, "rl_untrusted", observed={"minutes": 30}, version=1)
    assert r.json()["completion"]["limits_check"]["over"] == [] and r.json()["completion"]["limits_check"]["limits"] is None
    r = complete(client, "rl_odd", observed={"minutes": 30, "surface": "Field"}, version=1)
    assert r.json()["completion"]["limits_check"]["over"] == []   # a malformed stored value checks nothing, raises nothing


def test_a_listed_owner_on_the_removed_list_is_told_of_a_step_over_its_limits(client, db, on):
    db.horses.update_one({"id": "h_rest"}, {"$set": {"secondary_owner_ids": ["mgr_gone"]}})
    start_order(client)
    rehab_task(db, "rl_over", own={"minutes": 10, "surface": "arena"})
    r = complete(client, "rl_over", observed={"minutes": 25, "surface": "Field", "notes": "Fresh"}, version=1)
    assert r.status_code == 200, r.text
    flag = db.care_rehab_flags.find_one({"task_id": "rl_over"}, {"_id": 0})
    told = {n["user_id"] for n in db.notifications.find({"category": limits.NOTICE_CATEGORY, "event_id": flag["id"]})}
    assert told == {"mgr_rl", "admin_rl", "mgr_gone"}


def test_a_removed_custodian_reading_tasks_never_sees_the_horses_restrictions(client, db, on):
    start_order(client)
    rehab_task(db, "rl_fence", own={"minutes": 10})
    rehab_task(db, "rl_fence_free", own={"minutes": 5}, horse="h_free")
    for path in ("/api/tasks", "/api/tasks/today"):
        body = client.get(path, headers=h("mgr_gone")).json()
        items = body["items"] if "items" in body else [t for g in body["groups"].values() for t in g]
        shown = {t["id"]: t.get("current_limits") for t in items}
        assert shown.get("rl_fence") in (None, {"stall_rest": [], "task": {"minutes": 10}}), path
        assert "Tendon" not in str(body) and "hand_walk" not in str(body), path
        assert shown["rl_fence_free"]["task"] == {"minutes": 5}, path


def test_a_revision_asks_the_horses_workers_to_review_it(client, db, on, monkeypatch):
    from core import care_instruction_reviews as cir
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())
    start_order(client)
    due = at(hours=2)
    db.tasks.insert_one({"id": "rl_work", "tenant_id": "default", "barn_id": BARN, "category": "custom",
                         "title": "Muck out", "linked_horse_ids": ["h_rest"], "assignee_user_id": "groom_rl",
                         "scheduled_at": due, "window_start": due, "window_end": due, "status": "scheduled",
                         "priority": "standard", "created_at": at(), "updated_at": at()})
    done = revise(db, "mgr_rl", {**WALK_15, "expected_version": 1})
    assert done.status_code == 200, done.text
    assert done.json()["instruction_review"]["recorded"] is True
    change = db.care_instruction_changes.find_one({"horse_id": "h_rest", "source": "stall_rest_restrictions"})
    assert change and "stall_rest.restrictions" in change["paths"]
    assert db.care_instruction_reviews.find_one({"horse_id": "h_rest", "worker_id": "groom_rl",
                                                 "version": change["version"], "status": "open"})


def test_a_revision_lost_between_read_and_write_is_refused(client, db, on, monkeypatch):
    from core import care_lifecycle as cl
    order_id = start_order(client)
    stale = db.stall_rest_orders.find_one({"id": order_id}, {"_id": 0})
    assert revise(db, "mgr_rl", {**WALK_15, "expected_version": 1}).status_code == 200

    async def read_before_the_other_write(_db, _horse_id):
        return dict(stale)   # this reviser read version 1 just before the other one wrote version 2
    monkeypatch.setattr(cl, "current_stall_rest", read_before_the_other_write)
    lost = revise(db, "trainer_rl", {**WALK_15, "hand_walk_minutes": 30, "expected_version": 1})
    assert lost.status_code == 409 and lost.json()["detail"]["code"] == "restrictions_changed"
    stored = db.stall_rest_orders.find_one({"id": order_id})
    assert stored["restrictions_version"] == 2 and stored["restrictions"]["hand_walk_minutes"] == 15
    assert len(stored["restrictions_history"]) == 1
    horse = db.horses.find_one({"id": "h_rest"})["stall_rest"]
    assert horse["restrictions_version"] == 2 and horse["restrictions"]["hand_walk_minutes"] == 15


def test_partial_records_are_checked_on_a_running_total(client, db, on, monkeypatch):
    from core import care_task_outcomes
    monkeypatch.setenv(care_task_outcomes.ENV, "1")
    start_order(client, minutes=60)
    rehab_task(db, "rl_parts", own={"minutes": 10})
    first = complete(client, "rl_parts", observed={"minutes": 8}, version=1, outcome="partial", key="0001",
                     notes="Pulled up; walk again later")
    assert first.status_code == 200, first.text
    check = first.json()["completion"]["limits_check"]
    assert check["over"] == [] and check["total_minutes"] == 8 and check["closing"] is False
    second = complete(client, "rl_parts", observed={"minutes": 8}, version=1, outcome="partial", key="0002",
                      notes="Second short walk")
    check = second.json()["completion"]["limits_check"]
    assert check["total_minutes"] == 16 and check["partial_records"] == 1 and check["over"] == ["minutes_over_task_limit"]
    closed = complete(client, "rl_parts", observed={"minutes": 0}, version=1, key="0003")
    assert closed.status_code == 200, closed.text
    check = closed.json()["completion"]["limits_check"]
    assert check["total_minutes"] == 16 and check["partial_records"] == 2 and check["closing"] is True
    # One open review item for the step, told once, carrying both over-limit records.
    flags = list(db.care_rehab_flags.find({"task_id": "rl_parts"}, {"_id": 0}))
    assert len(flags) == 1 and flags[0]["reasons"] == ["minutes_over_task_limit"]
    assert len(flags[0]["completion_ids"]) == 2
    assert db.notifications.count_documents({"category": limits.NOTICE_CATEGORY, "event_id": flags[0]["id"]}) == 2


def test_an_over_limit_partial_is_flagged_however_the_step_ends(client, db, on, monkeypatch):
    from core import care_task_outcomes
    monkeypatch.setenv(care_task_outcomes.ENV, "1")
    start_order(client, minutes=60)
    rehab_task(db, "rl_left", own={"minutes": 20})        # a partial left open
    rehab_task(db, "rl_refused", own={"minutes": 20})     # a partial, then refused
    for tid in ("rl_left", "rl_refused"):
        r = complete(client, tid, observed={"minutes": 45}, version=1, outcome="partial", notes="Pulled up")
        assert r.status_code == 200, r.text
        assert r.json()["completion"]["limits_check"]["over"] == ["minutes_over_task_limit"]
    refused = complete(client, "rl_refused", outcome="refused", key="0002", notes="Would not walk on")
    assert refused.status_code == 200, refused.text
    assert refused.json()["completion"]["limits_check"]["total_minutes"] == 45
    assert {f["task_id"] for f in db.care_rehab_flags.find({})} == {"rl_left", "rl_refused"}
    assert db.care_rehab_flags.count_documents({"task_id": "rl_refused"}) == 1


def test_the_horses_copy_never_goes_back_a_version(client, db, on):
    start_order(client)
    # A later revision already wrote version 3 onto the horse's copy; this slower one writes version 2.
    db.horses.update_one({"id": "h_rest"}, {"$set": {"stall_rest.restrictions_version": 3,
                                                     "stall_rest.restrictions": {"turnout": "none"}}})
    assert revise(db, "mgr_rl", {**WALK_15, "expected_version": 1}).status_code == 200
    copy = db.horses.find_one({"id": "h_rest"})["stall_rest"]
    assert copy["restrictions_version"] == 3 and copy["restrictions"] == {"turnout": "none"}


def test_decorate_itself_leaves_out_a_fenced_horse(client, db, on):
    start_order(client)
    tasks = [{"id": "t1", "category": "rehab", "linked_horse_ids": ["h_rest"], "payload": {}},
             {"id": "t2", "category": "turnout_out", "linked_horse_ids": ["h_rest", "h_free"], "payload": {}}]

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            reader = {"id": "mgr_gone", "role": "barn_manager", "barn_id": BARN}
            return await limits.decorate(mongo[db.name], reader, BARN, [dict(t) for t in tasks])
        finally:
            mongo.close()
    out = asyncio.run(go())
    assert all("current_limits" not in t for t in out)   # Rest's order is never read for this reader


def test_a_multi_horse_step_is_judged_stale_per_order(client, db, on):
    first = start_order(client)
    second = client.post("/api/horses/h_free/stall-rest", headers=h("admin_rl"),
                         json={"reason": "Abscess", "turnout": "none"}).json()["id"]
    assert revise(db, "mgr_rl", {**WALK_15, "expected_version": 1}).status_code == 200   # Rest's order: v2
    rehab_task(db, "rl_pair", horses=["h_rest", "h_free"])
    rehab_task(db, "rl_pair_old", horses=["h_rest", "h_free"])
    current = complete(client, "rl_pair", observed={"minutes": 5}, version={first: 2, second: 1})
    assert current.json()["completion"]["limits_check"]["over"] == []
    old = complete(client, "rl_pair_old", observed={"minutes": 5}, version={first: 1, second: 1})
    assert old.json()["completion"]["limits_check"]["over"] == ["limits_changed_since_shown"]


def _notices(db):
    return db.notifications.count_documents({"category": limits.NOTICE_CATEGORY})


def test_a_record_that_adds_nothing_never_reopens_a_resolved_item(client, db, on, monkeypatch):
    from core import care_task_outcomes
    monkeypatch.setenv(care_task_outcomes.ENV, "1")
    start_order(client, minutes=60)
    rehab_task(db, "rl_again", own={"minutes": 20})
    complete(client, "rl_again", observed={"minutes": 45}, version=1, outcome="partial", notes="Pulled up")
    item = db.care_rehab_flags.find_one({"task_id": "rl_again"})
    db.care_rehab_flags.update_one({"id": item["id"]}, {"$set": {"status": "resolved"}})
    told = _notices(db)
    db.users.insert_one({"id": "mgr_new", "email": "mgr_new@example.test", "full_name": "Mgr_New",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    refused = complete(client, "rl_again", outcome="refused", key="0002", notes="Would not walk on")
    assert refused.json()["completion"]["limits_check"]["over"] == ["minutes_over_task_limit"]   # still recorded
    assert db.care_rehab_flags.count_documents({"task_id": "rl_again"}) == 1 and _notices(db) == told


def test_a_later_record_joins_the_open_item_and_tells_nobody_again(client, db, on, monkeypatch):
    from core import care_task_outcomes
    monkeypatch.setenv(care_task_outcomes.ENV, "1")
    start_order(client, minutes=60)
    rehab_task(db, "rl_join", own={"minutes": 20})
    complete(client, "rl_join", observed={"minutes": 25}, version=1, outcome="partial", notes="Part one")
    told = _notices(db)
    db.users.insert_one({"id": "mgr_new", "email": "mgr_new@example.test", "full_name": "Mgr_New",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    complete(client, "rl_join", observed={"minutes": 10}, version=1, key="0002")
    assert db.care_rehab_flags.count_documents({"task_id": "rl_join"}) == 1
    assert _notices(db) == told and not db.notifications.find_one({"user_id": "mgr_new"})


def test_two_records_saved_at_once_open_one_item(db, on, monkeypatch):
    monkeypatch.setattr(limits, "_flag_indexed", set())
    db.stall_rest_orders.insert_one({"id": "sro_x", "barn_id": BARN, "horse_id": "h_rest", "ended_at": None,
                                     "restrictions": {"turnout": "none"}})
    rehab_task(db, "rl_race", own={"minutes": 10})
    task = db.tasks.find_one({"id": "rl_race"}, {"_id": 0})
    rows = [{"id": f"tc_{n}", "task_id": "rl_race", "barn_id": BARN, "outcome": "done", "client_completion_id": f"race-{n}",
             "payload_actual": {"observed": {"minutes": 30}, "limits_version": 1}} for n in (1, 2)]
    db.task_completions.insert_many([dict(r) for r in rows])

    class Flags:   # both records look for an open item before either opens one: the race, every time
        def __init__(self, real):
            self.real, self.looked, self.both = real, 0, asyncio.Event()

        async def find_one_and_update(self, *a, **k):
            self.looked += 1
            if self.looked <= 2:
                if self.looked == 2:
                    self.both.set()
                await self.both.wait()
            return await self.real.find_one_and_update(*a, **k)

        def __getattr__(self, name):
            return getattr(self.real, name)

    class Db:
        def __init__(self, real):
            self.real, self.name, self.flags = real, real.name, Flags(real[limits.FLAGS])

        def __getitem__(self, name):
            return self.flags if name == limits.FLAGS else self.real[name]

        def __getattr__(self, name):
            return getattr(self.real, name)

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            groom = {"id": "groom_rl", "role": "groom", "barn_id": BARN, "full_name": "Groom_Rl"}
            racing = Db(mongo[db.name])
            return await asyncio.wait_for(asyncio.gather(  # a regression fails here, never hangs the job
                *(limits.after_completion(racing, task, r, groom) for r in rows)), 20)
        finally:
            mongo.close()
    checks = asyncio.run(go())
    assert all(c["over"] == ["minutes_over_task_limit"] for c in checks)
    items = list(db.care_rehab_flags.find({"task_id": "rl_race"}))
    assert len(items) == 1 and sorted(items[0]["completion_ids"]) == ["tc_1", "tc_2"]   # the loser joined it
    assert _notices(db) == 2   # told once
    assert db.care_rehab_flags.count_documents({"task_id": "rl_race", "status": "open"}) == 1


def test_management_is_told_even_if_the_check_cannot_be_saved(db, on):
    db.stall_rest_orders.insert_one({"id": "sro_y", "barn_id": BARN, "horse_id": "h_rest", "ended_at": None,
                                     "restrictions": {"turnout": "none"}})
    rehab_task(db, "rl_lost", own={"minutes": 10})
    task = db.tasks.find_one({"id": "rl_lost"}, {"_id": 0})
    row = {"id": "tc_lost", "task_id": "rl_lost", "barn_id": BARN, "outcome": "done", "client_completion_id": "lost-1",
           "payload_actual": {"observed": {"minutes": 30}}}

    class Broken:
        def __init__(self, real):
            self.real = real

        async def update_one(self, *a, **k):
            raise RuntimeError("write lost")

        def __getattr__(self, name):
            return getattr(self.real, name)

    class Db:
        def __init__(self, real):
            self.real, self.name = real, real.name
            self.task_completions = Broken(real.task_completions)

        def __getitem__(self, name):
            return self.task_completions if name == "task_completions" else self.real[name]

        def __getattr__(self, name):
            return getattr(self.real, name)

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            groom = {"id": "groom_rl", "role": "groom", "barn_id": BARN, "full_name": "Groom_Rl"}
            return await limits.after_completion(Db(mongo[db.name]), task, row, groom)
        finally:
            mongo.close()
    assert asyncio.run(go()) is None   # the check is lost and logged...
    item = db.care_rehab_flags.find_one({"task_id": "rl_lost"})
    assert item and _notices(db) == 2   # ...but the review item stands and management was told


def test_limits_tightened_after_a_partial_never_flag_a_later_record_that_added_nothing(client, db, on, monkeypatch):
    from core import care_task_outcomes
    monkeypatch.setenv(care_task_outcomes.ENV, "1")
    start_order(client, minutes=60)
    rehab_task(db, "rl_tight", own={"minutes": 20})
    complete(client, "rl_tight", observed={"minutes": 15}, version=1, outcome="partial", notes="Part one")
    db.tasks.update_one({"id": "rl_tight"}, {"$set": {"payload.limits": {"minutes": 10}}})   # tightened since
    refused = complete(client, "rl_tight", outcome="refused", key="0002", notes="Would not walk on")
    assert refused.json()["completion"]["limits_check"]["over"] == ["minutes_over_task_limit"]   # recorded...
    assert db.care_rehab_flags.count_documents({}) == 0 and _notices(db) == 0   # ...but nobody is blamed


def test_a_record_that_adds_nothing_never_opens_an_item(client, db, on, monkeypatch):
    """Limits added after a partial, or a partial whose own check failed: a later skip or refusal still records the
    total against the limits now in force, but opens no item and tells nobody."""
    from core import care_task_outcomes
    monkeypatch.setenv(care_task_outcomes.ENV, "1")
    rehab_task(db, "rl_late", own=None)
    complete(client, "rl_late", observed={"minutes": 45}, outcome="partial", notes="Long walk")   # no limits yet
    start_order(client, minutes=30)
    refused = complete(client, "rl_late", outcome="refused", key="0002", user="mgr_rl", notes="Would not walk on")
    assert refused.json()["completion"]["limits_check"]["over"] == ["minutes_over_stall_rest_limit"]
    assert db.care_rehab_flags.count_documents({}) == 0 and _notices(db) == 0



def test_a_revision_names_the_order_it_read(client, db, on):
    first = start_order(client)
    assert client.post("/api/horses/h_rest/stall-rest/end", headers=h("mgr_rl"),
                       json={"reason": "Sound", "outcome": "returned_to_work"}).status_code == 200
    second = start_order(client)   # a new order, at the same version (1) as the one the form was opened on
    stale = revise(db, "mgr_rl", {**WALK_15, "expected_version": 1, "order_id": first})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "restrictions_changed"
    assert db.stall_rest_orders.find_one({"id": second}).get("restrictions_version") is None
    assert revise(db, "mgr_rl", {**WALK_15, "expected_version": 1, "order_id": second}).status_code == 200
