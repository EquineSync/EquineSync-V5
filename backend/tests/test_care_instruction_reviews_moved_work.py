"""Design B (the lead's ruling of 13 Nov 2026): an urgent hold follows work a merge moved off a profile.

With ``HLC_FEATURES=merge_moves_records`` on, a merge moves the duplicate's open tasks and its task templates to the kept
horse, journalled by core/horse_merge_run. A task moved off profile S, or an occurrence of a template moved off S, is
still S's work: its worker is asked to review S's current change (at any due date), and an urgent one holds "done" on
that work until they review it on S. The refusal names horse ids only, and only profiles this worker has a need on.
B has no switch of its own: with reviews off or moves off, nothing here is looked up and nothing changes.

The changes, merges and completions go through the real app over a local replica set; the review routes through
their router over the same database, as in test_care_instruction_reviews_merged. Dates are relative to now."""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_instruction_reviews as cir
from core import hlc_features
from core import horse_merge_run as journal
from core.auth import create_token
from routes.care_instruction_reviews import build_router

BARN = "barn_cirb"
USERS = {"admin_b": "admin", "mgr_b": "barn_manager", "groom_a": "groom", "groom_b": "groom"}
NAMES = re.compile(r"comet|bolt|third", re.IGNORECASE)   # no horse is named in a refusal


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
def moves(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.MERGE_MOVES_RECORDS)


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Moved Work Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                           "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in USERS.items()])
    db.horses.insert_many([{"id": "h_kept", "barn_id": BARN, "name": "Comet", "status": "active"},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active"}])
    db.horse_care_profiles.insert_one({"id": "hcp_dup", "horse_id": "h_dup", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Senior", "amount": "2 qt"}})
    return db


def kept_has_a_plan(db, horse="h_kept"):
    """The kept horse has its own care plan, so the duplicate's instruction stays on the duplicate (HLC #1440)."""
    db.horse_care_profiles.insert_one({"id": f"hcp_{horse}", "horse_id": horse, "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Timothy", "amount": "1 qt"}})


def task(db, tid, user, horse="h_dup", due_in=timedelta(days=1), **extra):
    due = (datetime.now(timezone.utc) + due_in).isoformat()
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": f"Task {tid}",
                         "linked_horse_ids": [horse], "assignee_user_id": user, "assignee_role": None,
                         "scheduled_at": due, "window_start": due, "window_end": due, "status": "scheduled",
                         "priority": "standard", "created_at": at(), "updated_at": at(), **extra})


def change(client, horse, *, urgent):
    r = client.post(f"/api/horse-ledger/{horse}/care-plan-changes", headers=h("mgr_b"),
                    json={"reason": "Vet: soak all feed", "urgent": urgent, "sections": {"feeding": {"soaking": urgent}}})
    assert r.status_code == 200, r.text
    return r.json()["instruction_review"]


def merge(client, source="h_dup", target="h_kept"):
    version = client.get(f"/api/horses/{target}/merge-preview?source_horse_id={source}", headers=h("admin_b")).json()["version"]
    r = client.post(f"/api/horses/{target}/merge", headers=h("admin_b"),
                    # The person merging has read the other profile's urgent change (#1469's tick); a tick where none
                    # is asked changes nothing.
                    json={"source_horse_id": source, "reason": "Entered twice", "preview_version": version,
                          "urgent_change_read": True})
    assert r.status_code == 200, r.text
    run_id = r.json()["run"]["id"]
    for _ in range(20):
        state = client.post(f"/api/horses/{target}/merge-runs/{run_id}/continue", headers=h("admin_b")).json()["state"]
        if state != "running":
            assert state == "completed", state
            return
    raise AssertionError("the run never finished")


def need(db, horse, worker):
    return db[cir.REVIEWS].find_one({"horse_id": horse, "worker_id": worker}, {"_id": 0})


def call(db, uid, method, path, **kw):
    """The review router as this person over the same real database."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {"id": uid, "role": USERS[uid], "barn_id": BARN, "full_name": uid.title()}
        app = FastAPI()
        app.include_router(build_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                r = await getattr(client, method)(path, **kw)
                return r.status_code, r.json()
        finally:
            mongo.close()
    return asyncio.run(go())


def mine(db, uid):
    status, body = call(db, uid, "get", "/api/care/instruction-reviews/mine")
    assert status == 200, body
    return {i["horse_id"]: i for i in body["items"]}


def review(db, uid, horse, version):
    return call(db, uid, "post", f"/api/care/instruction-reviews/horses/{horse}/review", json={"version": version})


_keys = iter(range(10**6))


def complete(client, user, tid):
    return client.post(f"/api/tasks/{tid}/complete", headers=h(user),
                       json={"client_completion_id": f"cirb-done-{next(_keys):06d}", "outcome": "done"})


def held_on(response):
    """The refusal's horse ids, after checking it carries ids only and names no horse."""
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "instruction_review_required" and set(detail) == {"code", "message", "horse_ids", "versions"}
    assert not NAMES.search(detail["message"]), detail["message"]
    assert detail["message"] == ("An urgent care change you have not reviewed yet covers this task. "
                                 "Review it before you mark the task done.")   # the lead's sentence, word for word
    assert set(detail["versions"]) == set(detail["horse_ids"])
    return detail["horse_ids"]


class Spy:
    """Counts the journal lookups; with ``refuse`` set, any call fails the test."""

    def __init__(self, monkeypatch, refuse=False):
        self.calls = []
        for name in ("moved_from", "moved_out_of"):
            real = getattr(journal, name)

            async def wrapped(*a, _real=real, _name=name, **kw):
                self.calls.append(_name)
                if refuse:
                    raise AssertionError(f"{_name} was called")
                return await _real(*a, **kw)
            monkeypatch.setattr(journal, name, wrapped)


# ---------------- the switches: B has none of its own ----------------

def test_reviews_off_nothing_is_looked_up(client, db, moves, monkeypatch):
    monkeypatch.delenv(cir.ENV, raising=False)
    task(db, "t_a", "groom_a")
    merge(client)
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_kept"]   # moved
    spy = Spy(monkeypatch, refuse=True)
    assert complete(client, "groom_a", "t_a").status_code == 200
    assert spy.calls == [] and db[cir.REVIEWS].count_documents({}) == 0


def test_moves_off_adds_no_lookup_result_and_holds_as_before(client, on, db, monkeypatch):
    """With moves off no merge writes the journal, so the lookups (which run whatever the merge switch says) find
    nothing, and the merged profile's own task is held there as before B."""
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    r = client.post("/api/horses/h_kept/merge", headers=h("admin_b"), json={"source_horse_id": "h_dup", "reason": "Twice"})
    assert r.status_code == 200 and not r.json().get("run"), r.text   # nothing moves, nothing is journalled
    assert db[journal.ITEMS].count_documents({}) == 0
    assert held_on(complete(client, "groom_a", "t_a")) == ["h_dup"]   # its own task, held there as before


def test_moves_off_a_merged_profile_holds_its_own_tasks_as_today(client, on, db, monkeypatch):
    """With moves off, the worker's item on the merged profile names where it went and no moved task; reviewing it
    there is its ending, as before B."""
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    client.post("/api/horses/h_kept/merge", headers=h("admin_b"), json={"source_horse_id": "h_dup", "reason": "Twice"})
    item = mine(db, "groom_a")["h_dup"]
    assert item["urgent"] is True and item["merged_into"] == {"id": "h_kept", "name": "Comet"} and item["task_ids"] == []
    status, body = review(db, "groom_a", "h_dup", 1)
    assert status == 200 and body["review"]["status"] == "reviewed", body
    assert complete(client, "groom_a", "t_a").status_code == 200


@pytest.mark.parametrize("reviews_on,moves_on", [(False, False), (True, False), (False, True), (True, True)])
def test_the_hold_follows_the_journal_not_the_merge_switch(client, db, monkeypatch, reviews_on, moves_on):
    """The lead, 14 Nov 2026: turning merge moves off after a merge ran never releases anyone held on work that already
    moved; with reviews off nothing is looked up. B has no switch of its own."""
    monkeypatch.setattr(cir, "_indexed", set())
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.MERGE_MOVES_RECORDS)   # the merge itself moves the task
    monkeypatch.setenv(cir.ENV, "1")
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client)
    for name, value in ((cir.ENV, reviews_on), (hlc_features.ENV_VAR, moves_on)):
        if value:
            monkeypatch.setenv(name, "1" if name == cir.ENV else hlc_features.MERGE_MOVES_RECORDS)
        else:
            monkeypatch.delenv(name, raising=False)
    spy = Spy(monkeypatch)
    response = complete(client, "groom_a", "t_a")
    if reviews_on:
        assert held_on(response) == ["h_dup"] and spy.calls
    else:
        assert response.status_code == 200 and spy.calls == [], response.text


def test_role_assigned_moved_work_asks_and_holds_each_holder_of_the_role(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_role", None, assignee_role="groom")
    change(client, "h_dup", urgent=True)
    merge(client)
    for groom in ("groom_a", "groom_b"):
        item = mine(db, groom)["h_dup"]
        assert item["urgent"] is True and item["task_ids"] == ["t_role"], (groom, item)
        assert held_on(complete(client, groom, "t_role")) == ["h_dup"]


def test_a_worker_taken_off_moved_work_and_put_back_is_reopened_and_held(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client)
    assert mine(db, "groom_a")["h_dup"]["urgent"] is True
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_b"}})
    off = mine(db, "groom_a")["h_dup"]   # off the work, still owed the unread urgent change (the whole-stay rule)
    assert (off["urgent"], off["task_ids"]) == (True, [])
    assert need(db, "h_dup", "groom_a")["status"] == "unassigned"
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_a"}})
    assert held_on(complete(client, "groom_a", "t_a")) == ["h_dup"]   # reopened through the moved work, then held
    assert need(db, "h_dup", "groom_a")["status"] == "open"


# ---------------- what the other generators produce after a move ----------------

def test_only_task_templates_among_the_generators_writes_tasks():
    """provider_care_schedules drive the owner's reminders and recurring_orders the owner's purchase orders: neither
    writes tasks or feed tasks, so neither can make work that needs holding. Every module that writes tasks or feed
    tasks by name, or writes any collection through a variable name (db[collection]: core/care_instruction_versions
    stages tasks that way), is a possible writer; one that reads either generator must name its variable collections,
    and none may be tasks or feed tasks. A later writer that reads either generator fails here."""
    import importlib
    backend = Path(cir.__file__).resolve().parents[1]
    direct = re.compile(r"""(?:\.|\[["'])(?:feed_)?tasks(?:["']\])?\.(?:insert_one|insert_many|bulk_write|replace_one)"""
                        r"""|(?:feed_)?tasks\b[^\n]*upsert=True""")
    generic = re.compile(r"""\[\s*([A-Za-z_][\w.]*)\s*\]\s*\.\s*(?:insert_one|insert_many|bulk_write|replace_one)\("""
                         r"""|\[\s*([A-Za-z_][\w.]*)\s*\]\s*\.\s*(?:update_one|update_many|find_one_and_update|"""
                         r"""find_one_and_replace)\((?:(?!\n\s*\n).){0,600}?upsert\s*=\s*True""", re.S)
    writers = {}
    for path in backend.rglob("*.py"):
        rel = path.relative_to(backend)
        if "tests" in rel.parts or "scripts" in rel.parts:
            continue
        text = path.read_text(errors="ignore")
        if direct.search(text) or generic.search(text):
            writers[rel.as_posix()] = text
    # It looks in the right places: the template engine by name, the staged hay writer through a variable.
    assert "task_engine.py" in writers and "core/care_instruction_versions.py" in writers
    for name, text in writers.items():
        if "provider_care_schedules" not in text and "recurring_orders" not in text:
            continue
        assert not direct.search(text), name
        module = importlib.import_module(name[:-3].replace("/", "."))
        for variable in {v for pair in generic.findall(text) for v in pair if v}:
            collection = eval(variable, vars(module))   # a module-level name, or the module fails here
            assert collection not in ("tasks", "feed_tasks"), (name, variable)


# ---------------- real runs, merge moves on ----------------

def test_a_moved_task_is_held_until_its_worker_reviews_on_the_old_profile(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    task(db, "t_b", "groom_b")                                       # another worker's moved task: never in groom_a's list
    change(client, "h_dup", urgent=True)
    merge(client)
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_kept"]
    assert held_on(complete(client, "groom_a", "t_a")) == ["h_dup"]   # the kept horse has no need for them
    item = mine(db, "groom_a")["h_dup"]
    assert (item["urgent"], item["version"], item["merged_into"], item["task_ids"]) == \
        (True, 1, {"id": "h_kept", "name": "Comet"}, ["t_a"])
    status, body = review(db, "groom_a", "h_dup", 1)   # a groom, through the route: no 403, no 404
    assert status == 200 and body["review"]["status"] == "reviewed", body
    assert complete(client, "groom_a", "t_a").status_code == 200


def test_a_groom_whose_only_link_is_a_moved_task_can_open_and_review_the_old_profile(client, on, moves, db):
    """The lead's condition 1: nothing else ties this groom to the old profile, and they never worked it before."""
    kept_has_a_plan(db)
    change(client, "h_dup", urgent=True)               # nobody works the duplicate yet
    task(db, "t_b", "groom_b", due_in=timedelta(days=3))
    merge(client)
    assert need(db, "h_dup", "groom_b") is None        # asked for the first time on their next read
    items = mine(db, "groom_b")
    assert list(items) == ["h_dup"] and items["h_dup"]["task_ids"] == ["t_b"]
    assert held_on(complete(client, "groom_b", "t_b")) == ["h_dup"]
    status, body = review(db, "groom_b", "h_dup", 1)
    assert status == 200 and body["review"]["status"] == "reviewed", body
    assert complete(client, "groom_b", "t_b").status_code == 200


def test_the_next_occurrence_of_a_moved_template_is_held(client, on, moves, db):
    kept_has_a_plan(db)
    db.task_templates.insert_one({"id": "tpl_a", "tenant_id": "default", "barn_id": BARN, "title": "Soak hay",
                                  "category": "custom", "linked_horse_ids": ["h_dup"], "active": False,
                                  "created_at": at(), "updated_at": at()})
    change(client, "h_dup", urgent=True)
    merge(client)
    assert db.task_templates.find_one({"id": "tpl_a"})["linked_horse_ids"] == ["h_kept"]   # the template moved
    task(db, "t_next", "groom_b", horse="h_kept", template_id="tpl_a")   # an occurrence made after the merge
    assert mine(db, "groom_b")["h_dup"]["task_ids"] == ["t_next"]
    assert held_on(complete(client, "groom_b", "t_next")) == ["h_dup"]
    task(db, "t_own", "groom_b", horse="h_kept")                       # the kept horse's own work is not held
    assert complete(client, "groom_b", "t_own").status_code == 200


def test_a_moved_task_due_in_ten_days_counts_now(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_far", "groom_a", due_in=timedelta(days=10))   # beyond the seven-day window
    change(client, "h_dup", urgent=True)
    assert need(db, "h_dup", "groom_a") is None                # not the duplicate's worker yet: due too far ahead
    merge(client)
    assert mine(db, "groom_a")["h_dup"]["urgent"] is True
    assert need(db, "h_dup", "groom_a")["status"] == "open"
    assert held_on(complete(client, "groom_a", "t_far")) == ["h_dup"]


def test_a_worker_reassigned_onto_a_moved_task_is_asked_and_held(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client)
    db.tasks.update_one({"id": "t_a"}, {"$set": {"assignee_user_id": "groom_b"}})
    assert mine(db, "groom_b")["h_dup"]["urgent"] is True
    assert held_on(complete(client, "groom_b", "t_a")) == ["h_dup"]
    off = mine(db, "groom_a")["h_dup"]   # off it now: no moved task, but still owed the unread urgent change
    assert (off["urgent"], off["task_ids"]) == (True, [])
    closed = need(db, "h_dup", "groom_a")
    assert (closed["status"], closed["closed_reason"]) == ("unassigned", "profile_merged")


def test_a_moved_task_assigned_to_nobody_asks_all_staff_about_the_old_profiles_hay(client, on, moves, db):
    """Also someone who was not there when the hay changed, nor when the profiles were merged."""
    async def hay_changed():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            horse = await mongo[db.name].horses.find_one({"id": "h_dup"}, {"_id": 0})
            await cir.record_once(mongo[db.name], horse=horse, actor={"id": "mgr_b"}, source="hay_instruction",
                                  source_id="save-1", paths=["hay.morning"], urgent=True)
        finally:
            mongo.close()
    kept_has_a_plan(db)
    task(db, "t_nobody", None)
    db.users.update_one({"id": "groom_b"}, {"$set": {"account_status": "suspended"}})
    asyncio.run(hay_changed())
    assert need(db, "h_dup", "groom_a")["status"] == "open" and need(db, "h_dup", "groom_b") is None
    merge(client)
    db.users.update_one({"id": "groom_b"}, {"$set": {"account_status": "active"}})
    assert held_on(complete(client, "groom_b", "t_nobody")) == ["h_dup"]
    assert mine(db, "groom_b")["h_dup"]["urgent"] is True
    assert review(db, "groom_b", "h_dup", 1)[0] == 200
    assert complete(client, "groom_b", "t_nobody").status_code == 200


def test_a_chain_holds_on_each_profile_it_came_from(client, on, moves, db):
    db.horses.insert_one({"id": "h_third", "barn_id": BARN, "name": "Comet", "status": "active"})
    kept_has_a_plan(db)
    kept_has_a_plan(db, "h_third")
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client)                                  # S into K
    change(client, "h_kept", urgent=True)          # an urgent change on K, its own
    merge(client, source="h_kept", target="h_third")   # K into L
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_third"]
    assert sorted(held_on(complete(client, "groom_a", "t_a"))) == ["h_dup", "h_kept"]
    items = mine(db, "groom_a")
    assert {k: v["task_ids"] for k, v in items.items()} == {"h_dup": ["t_a"], "h_kept": ["t_a"]}
    assert review(db, "groom_a", "h_dup", 1)[0] == 200
    assert held_on(complete(client, "groom_a", "t_a")) == ["h_kept"]   # only the profile still waiting
    assert review(db, "groom_a", "h_kept", 1)[0] == 200
    assert complete(client, "groom_a", "t_a").status_code == 200


def test_when_the_unit_moves_with_the_work_the_old_profile_adds_nothing(client, on, moves, db):
    """The kept horse had no plan: the duplicate's plan, changes and needs move to it, and the hold is the kept
    horse's own. The old profile has no current change, so it opens and holds nothing."""
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client)
    assert need(db, "h_kept", "groom_a")["status"] == "open" and need(db, "h_dup", "groom_a") is None
    assert held_on(complete(client, "groom_a", "t_a")) == ["h_kept"]
    assert "h_dup" not in mine(db, "groom_a")
    assert db[cir.REVIEWS].count_documents({"horse_id": "h_dup"}) == 0


def test_a_need_on_the_old_profile_closes_only_when_no_open_or_moved_task_is_left(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    task(db, "t_b", "groom_a")
    change(client, "h_dup", urgent=False)
    merge(client)
    db.tasks.update_one({"id": "t_a"}, {"$set": {"status": "cancelled"}})
    mine(db, "groom_a")
    assert need(db, "h_dup", "groom_a")["status"] == "open"           # t_b is still worked
    db.tasks.update_one({"id": "t_b"}, {"$set": {"status": "cancelled"}})
    mine(db, "groom_a")
    closed = need(db, "h_dup", "groom_a")
    assert (closed["status"], closed["closed_reason"]) == ("unassigned", "profile_merged")


def test_moved_work_recorded_more_than_a_day_ago_no_longer_keeps_its_worker(client, on, moves, db):
    """A moved task far in the future, skipped two days ago: the day's grace has passed, whatever its due date."""
    kept_has_a_plan(db)
    task(db, "t_far", "groom_a", due_in=timedelta(days=20))
    change(client, "h_dup", urgent=False)
    merge(client)
    assert mine(db, "groom_a")["h_dup"]["task_ids"] == ["t_far"]
    db.tasks.update_one({"id": "t_far"}, {"$set": {"status": "skipped", "updated_at": at(days=-2)}})
    assert "h_dup" not in mine(db, "groom_a")
    closed = need(db, "h_dup", "groom_a")
    assert (closed["status"], closed["closed_reason"]) == ("unassigned", "profile_merged")
    db.tasks.update_one({"id": "t_far"}, {"$set": {"updated_at": at(hours=-2)}})   # recorded within the day: kept
    assert "h_dup" in mine(db, "groom_a")


def test_a_routine_change_on_the_old_profile_asks_but_never_holds(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=False)
    merge(client)
    item = mine(db, "groom_a")["h_dup"]
    assert item["urgent"] is False and item["task_ids"] == ["t_a"]
    assert complete(client, "groom_a", "t_a").status_code == 200


def test_a_moved_feed_task_is_held_by_its_own_id(client, on, moves, db):
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")                     # the feed task carries no assignee: the need comes from a task
    db.feed_tasks.insert_one({"id": "f_a", "barn_id": BARN, "horse_id": "h_dup", "completed": False,
                              "date": at()[:10], "feed_type": "Senior", "created_at": at()})
    change(client, "h_dup", urgent=True)
    merge(client)
    assert db.feed_tasks.find_one({"id": "f_a"})["horse_id"] == "h_kept"
    assert held_on(client.post("/api/feed-tasks/f_a/complete", headers=h("groom_a"))) == ["h_dup"]
    assert review(db, "groom_a", "h_dup", 1)[0] == 200
    r = client.post("/api/feed-tasks/f_a/complete", headers=h("groom_a"))
    assert r.status_code == 200 and r.json()["completed"] is True and "_id" not in r.json(), r.text


def test_the_journal_lookup_index_exists(client, on, moves, db):
    task(db, "t_a", "groom_a")
    merge(client)
    items = [v["key"] for v in db[journal.ITEMS].index_information().values()]
    runs = [v["key"] for v in db[journal.COLLECTION].index_information().values()]
    assert [("collection", 1), ("row_id", 1), ("state", 1)] in items
    assert [("source_horse_id", 1)] in runs


def test_the_old_profile_is_never_cut_by_the_read_cap(client, on, moves, db, monkeypatch):
    """The worker's list reads at most MAX_HORSES_PER_READ horses; the profile a held task came from comes first, so
    the item the hold sends them to is always on their list."""
    kept_has_a_plan(db)
    db.horses.insert_one({"id": "h_other", "barn_id": BARN, "name": "Other", "status": "active"})
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client)
    task(db, "t_other", "groom_a", horse="h_other")
    monkeypatch.setattr(cir, "MAX_HORSES_PER_READ", 1)
    db[cir.REVIEWS].delete_many({"worker_id": "groom_a"})   # nothing already open to carry the profile in
    assert list(mine(db, "groom_a")) == ["h_dup"]


# ---------------- a change in flight across the merge (the lead's added condition, HLC's stand-in) ----------------
# A care request reads S before the merge commits (so S is not merged and the write is allowed), the merge commits and
# its run moves S's tasks to K, and only then does the request record its change. Its own reconcile holds the
# pre-merge horse, so it cannot see the moved work and asks nobody; management is told of an urgent one at once. The
# worker's next list read, or their completion of the moved task, is what asks and holds them (design B). Driven with
# no timing: the in-flight request is record_change called with the horse as it read it, after the run completed.

def _in_flight(db, horse, *, urgent):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await cir.record_change(mongo[db.name], horse=horse, actor={"id": "mgr_b", "full_name": "Mgr_B"},
                                           source="care_plan_change", source_id="in-flight", paths=["feeding.amount"],
                                           reason="Vet: halve the grain", urgent=urgent)
        finally:
            mongo.close()
    return asyncio.run(go())


def _urgent_notices(db):
    return sorted(n["user_id"] for n in db.notifications.find({"event_type": f"{cir.NOTICE_CATEGORY}.urgent_change",
                                                               "subject_horse_ids": "h_dup"}))


@pytest.mark.parametrize("urgent", [True, False], ids=["urgent", "routine"])
@pytest.mark.parametrize("kept", ["own_plan", "head_no_plan", "nothing"])
def test_a_change_in_flight_across_the_merge_asks_and_holds_the_moved_work_at_the_next_read(client, on, moves, db,
                                                                                         kept, urgent):
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    if kept == "own_plan":
        kept_has_a_plan(db)
    elif kept == "head_no_plan":   # an instruction recorded on K with no care plan (a stall-rest change, say)
        db[cir.HEADS].insert_one({"horse_id": "h_kept", "barn_id": BARN, "version": 1})
        db[cir.CHANGES].insert_one({"id": "cic_kept_1", "horse_id": "h_kept", "barn_id": BARN, "version": 1,
                                    "source": "stall_rest_started", "source_id": None, "paths": ["stall_rest"],
                                    "reason": None, "urgent": False, "created_by": "mgr_b",
                                    "created_by_name": "Mgr_B", "created_at": at(hours=-1)})
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=False)                  # S's own history: version 1, read by nobody yet
    stale = db.horses.find_one({"id": "h_dup"}, cir._HORSE_FIELDS)   # the request reads S, not merged
    assert stale.get("lifecycle_state") != "merged"
    merge(client)                                          # the merge commits and its run moves the task
    assert db.tasks.find_one({"id": "t_a"})["linked_horse_ids"] == ["h_kept"]
    head_moved = db[cir.HEADS].find_one({"horse_id": "h_dup"}) is None

    recorded = _in_flight(db, stale, urgent=urgent)        # ...and only now records its change, on S
    version = recorded["version"]
    assert version == (1 if head_moved else 2)             # S's next version; a fresh head when S's moved to K
    assert (kept == "nothing") == head_moved
    on_s = db[cir.CHANGES].find_one({"horse_id": "h_dup", "barn_id": BARN, "version": version})
    assert on_s and on_s["source_id"] == "in-flight" and on_s["urgent"] is urgent
    managers = sorted(u["id"] for u in db.users.find({"role": {"$in": sorted(BARN_MANAGEMENT_ROLES)}}) if u["id"] != "mgr_b")
    assert _urgent_notices(db) == (managers if urgent else [])   # management told at once, of an urgent one
    assert recorded["opened"] == 0                         # its own reconcile cannot see the moved work
    assert db[cir.REVIEWS].find_one({"horse_id": "h_dup", "worker_id": "groom_a", "version": version}) is None

    if kept == "nothing":   # the run completed before the change landed: continuing it again moves nothing more
        client.post(f"/api/horses/h_kept/merge-runs/{db.horse_merge_runs.find_one({})['id']}/continue", headers=h("admin_b"))
        assert db[cir.CHANGES].find_one({"source_id": "in-flight"})["horse_id"] == "h_dup"

    item = mine(db, "groom_a")["h_dup"]                    # the worker's next list read asks them, on S
    assert (item["version"], item["urgent"], item["task_ids"]) == (version, urgent, ["t_a"])
    assert need(db, "h_dup", "groom_a") is not None
    opened = db[cir.REVIEWS].find_one({"horse_id": "h_dup", "worker_id": "groom_a", "version": version})
    assert opened["status"] == "open" and opened["urgent"] is urgent
    response = complete(client, "groom_a", "t_a")
    if not urgent:
        assert response.status_code == 200, response.text   # a routine change asks but never holds
        return
    assert "h_dup" in held_on(response)
    status, body = review(db, "groom_a", "h_dup", version)
    assert status == 200 and body["review"]["status"] == "reviewed", body
    assert complete(client, "groom_a", "t_a").status_code == 200


@pytest.mark.parametrize("kept", ["own_plan", "nothing"])
def test_completing_the_moved_task_first_is_held_without_any_list_read(client, on, moves, db, kept):
    """The worker never opens their list: completing the moved task itself settles S and holds them."""
    if kept == "own_plan":
        kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=False)
    stale = db.horses.find_one({"id": "h_dup"}, cir._HORSE_FIELDS)
    merge(client)
    version = _in_flight(db, stale, urgent=True)["version"]
    assert db[cir.REVIEWS].find_one({"horse_id": "h_dup", "worker_id": "groom_a", "version": version}) is None
    assert "h_dup" in held_on(complete(client, "groom_a", "t_a"))
    assert db[cir.REVIEWS].find_one({"horse_id": "h_dup", "worker_id": "groom_a", "version": version})["status"] == "open"


def _occurrences(db, count, user, *, template="tpl_many", start=None):
    """``count`` occurrences of a moved template, made after the merge (so the merge moves none of them)."""
    due = start or datetime.now(timezone.utc) + timedelta(days=1)
    db.tasks.insert_many([{"id": f"t_{template}_{user}_{i:04d}", "tenant_id": "default", "barn_id": BARN,
                           "category": "custom", "title": "Soak hay", "template_id": template,
                           "linked_horse_ids": ["h_kept"], "assignee_user_id": user, "assignee_role": None,
                           "scheduled_at": (due + timedelta(minutes=i)).isoformat(), "status": "scheduled",
                           "created_at": at(), "updated_at": at()} for i in range(count)])


def _moved_template(db):
    db.task_templates.insert_one({"id": "tpl_many", "tenant_id": "default", "barn_id": BARN, "title": "Soak hay",
                                  "category": "custom", "linked_horse_ids": ["h_dup"], "active": False,
                                  "created_at": at(), "updated_at": at()})


def test_no_cap_leaves_out_a_worker_on_moved_work(client, on, moves, db):
    """Moved work has no due-date window, so a horse can carry many more matching tasks than a capped read returns;
    the one worker whose occurrence comes after all of them is still asked (CodeRabbit on #1468)."""
    kept_has_a_plan(db)
    _moved_template(db)
    change(client, "h_dup", urgent=True)
    merge(client)
    _occurrences(db, 520, "groom_a")
    _occurrences(db, 1, "groom_b", start=datetime.now(timezone.utc) + timedelta(days=30))
    assert mine(db, "groom_b")["h_dup"]["urgent"] is True
    assert need(db, "h_dup", "groom_a")["status"] == "open"


def test_the_workers_list_names_the_old_profile_past_a_thousand_of_their_own_tasks(client, on, moves, db):
    """The lead's fix 3: the worker's list finds the profile a moved task came from on the journal's side, so no number
    of the worker's other tasks (stale ones, sorted first) can push it out."""
    kept_has_a_plan(db)
    db.horses.insert_one({"id": "h_other", "barn_id": BARN, "name": "Other", "status": "active"})
    _moved_template(db)
    change(client, "h_dup", urgent=True)
    merge(client)
    db.tasks.insert_many([{"id": f"t_stale_{i:04d}", "tenant_id": "default", "barn_id": BARN, "category": "custom",
                           "title": "Old", "linked_horse_ids": ["h_other"], "assignee_user_id": "groom_a",
                           "assignee_role": None, "scheduled_at": at(days=-30, minutes=i), "status": "overdue",
                           "created_at": at(days=-31), "updated_at": at(days=-31)} for i in range(1100)])
    _occurrences(db, 1, "groom_a", start=datetime.now(timezone.utc) + timedelta(days=2))
    item = mine(db, "groom_a")["h_dup"]
    assert item["urgent"] is True and item["task_ids"] == ["t_tpl_many_groom_a_0000"]


@pytest.mark.parametrize("first_urgent", [False, True], ids=["first_routine", "first_urgent"])
def test_a_need_moved_to_the_kept_horse_never_stands_in_for_the_old_profiles_own(client, on, moves, db, first_urgent):
    """The lead's six steps (14 Nov 2026). The kept horse had neither plan nor head, so the merge moved S's need to K;
    a change in flight then gave S a fresh version 1, and the worker's need there. Taken off both tasks and put back
    on one, the worker is reopened and held on S, never by reopening the need that moved to K."""
    task(db, "t_a", "groom_a")
    task(db, "t_far", "groom_a", due_in=timedelta(days=10))
    change(client, "h_dup", urgent=first_urgent)                        # (1) S's v1: need A
    stale = db.horses.find_one({"id": "h_dup"}, cir._HORSE_FIELDS)
    merge(client)                                                       # (2) A moves to K
    assert need(db, "h_kept", "groom_a") is not None and need(db, "h_dup", "groom_a") is None
    _in_flight(db, stale, urgent=True)                                  # S's fresh v1, urgent
    mine(db, "groom_a")                                                 # need B on S
    a, b = need(db, "h_kept", "groom_a"), need(db, "h_dup", "groom_a")
    assert b["status"] == "open" and b["urgent"] is True
    assert a["id"] != b["id"]                                           # no two needs share an id after a move
    db.tasks.update_many({"id": {"$in": ["t_a", "t_far"]}}, {"$set": {"assignee_user_id": "groom_b"}})   # (3)
    mine(db, "groom_a")
    assert need(db, "h_kept", "groom_a")["status"] == "unassigned"
    assert need(db, "h_dup", "groom_a")["status"] == "unassigned"
    db.tasks.update_one({"id": "t_far"}, {"$set": {"assignee_user_id": "groom_a"}})   # (4) back on one, no list read
    # (5)-(6): held on S. With S's first change urgent, that change moved to K with its need, which the groom never
    # read: an urgent change follows the worker for the whole stay (the lead, 15 Nov 2026), so K holds them too.
    assert held_on(complete(client, "groom_a", "t_far")) == (["h_dup", "h_kept"] if first_urgent else ["h_dup"])
    assert need(db, "h_dup", "groom_a")["status"] == "open"
    assert need(db, "h_kept", "groom_a")["status"] == "unassigned"      # not K's worker: t_far is beyond K's window
    if first_urgent:   # the screen can clear K's hold: K is listed with the urgent change, and reviewing it clears it
        item = mine(db, "groom_a")["h_kept"]
        assert item["urgent"] is True and 1 in [c["version"] for c in item["changes"]]
        status, body = review(db, "groom_a", "h_kept", item["version"])
        assert status == 200 and body["review"]["status"] == "reviewed", body
        assert held_on(complete(client, "groom_a", "t_far")) == ["h_dup"]   # S's own still holds


def test_the_in_flight_change_tells_its_worker_and_management_even_when_its_version_number_was_used_before(client, on, moves, db):
    """S's own v1 (urgent) moved to K with its notices; the in-flight change is S's fresh v1, a different change, so
    its own notices are written, not dropped as repeats."""
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    stale = db.horses.find_one({"id": "h_dup"}, cir._HORSE_FIELDS)
    merge(client)
    before = db.notifications.count_documents({"event_type": f"{cir.NOTICE_CATEGORY}.urgent_change"})
    recorded = _in_flight(db, stale, urgent=True)
    assert recorded["escalated"] >= 1
    assert db.notifications.count_documents({"event_type": f"{cir.NOTICE_CATEGORY}.urgent_change"}) == before + recorded["escalated"]
    moved = db[cir.CHANGES].find_one({"horse_id": "h_kept", "version": 1})
    assert moved["id"] != recorded["change_id"]
    mine(db, "groom_a")
    told = db.notifications.count_documents({"user_id": "groom_a", "event_type": f"{cir.NOTICE_CATEGORY}.review_needed",
                                             "event_id": recorded["change_id"]})
    assert told == 1


def test_the_workers_list_reads_the_journal_once_however_many_profiles_were_merged(client, on, moves, db, monkeypatch):
    """The worker's list is read on every focus: finding their moved work costs the same few reads whether the barn
    has merged one profile or thirty, and never one journal lookup per merged profile."""
    kept_has_a_plan(db)
    task(db, "t_a", "groom_a")
    change(client, "h_dup", urgent=True)
    merge(client)
    db.horses.insert_many([{"id": f"h_old_{i:02d}", "barn_id": BARN, "name": f"Old {i}", "status": "active",
                            "lifecycle_state": "merged", "merged_into_horse_id": "h_kept"} for i in range(30)])
    spy = Spy(monkeypatch)
    db.command("profile", 0)
    db.system.profile.drop()
    db.command("profile", 2)                      # every operation on this database, to count the journal reads
    try:
        item = mine(db, "groom_a")["h_dup"]
    finally:
        db.command("profile", 0)
    # Only the reads by source: the merge sweep also reads the runs collection, by state.
    runs_reads = db.system.profile.count_documents({"ns": f"{db.name}.{journal.COLLECTION}", "op": "query",
                                                    "command.filter.source_horse_id": {"$exists": True}})
    db.system.profile.drop()
    assert item["task_ids"] == ["t_a"]
    # Exactly: the list's own one pass reads the runs once, and settling the one profile this worker works reads them
    # once more through moved_out_of. A loop over the thirty merged profiles, by moved_out_of or by direct reads,
    # would read them thirty times or more.
    assert spy.calls.count("moved_out_of") == 1
    assert runs_reads == 2, runs_reads


def test_a_worker_who_cannot_read_the_kept_horse_is_told_neither_its_name_nor_its_id(client, on, moves, db):
    """The lead, 15 Nov 2026: where the reader may not read the kept horse, both are withheld."""
    kept_has_a_plan(db)
    task(db, "t_b", "groom_b")
    change(client, "h_dup", urgent=True)
    merge(client)
    db.horses.update_one({"id": "h_kept"}, {"$set": {"removed_custodian_user_ids": ["groom_b"]}})
    assert mine(db, "groom_b")["h_dup"]["merged_into"] == {"id": None, "name": None}
    assert mine(db, "groom_a") == {}   # (nothing of groom_b's reaches anyone else)


@pytest.mark.parametrize("step", ["reconcile", "_supersede_stale", "_close_earlier_stay"])
def test_managements_urgent_notice_is_sent_even_when_asking_the_workers_fails(client, on, moves, db, monkeypatch, step):
    """The lead, 15 Nov 2026: the change stands once it is recorded (after_write never fails the writer), so
    management is told of an urgent one whether or not any step after the record raises."""
    task(db, "t_a", "groom_a")

    async def broken(*_a, **_k):
        raise RuntimeError(f"{step} failed")
    monkeypatch.setattr(cir, step, broken)
    r = client.post("/api/horse-ledger/h_dup/care-plan-changes", headers=h("mgr_b"),
                    json={"reason": "Vet: no grain", "urgent": True, "sections": {"feeding": {"soaking": True}}})
    assert r.status_code == 200 and r.json()["instruction_review"] == {"recorded": False}, r.text
    told = sorted(n["user_id"] for n in db.notifications.find({"event_type": f"{cir.NOTICE_CATEGORY}.urgent_change"}))
    assert told == ["admin_b"]   # management, not the author


def test_one_managers_failed_notice_never_costs_the_others_theirs(client, on, moves, db, monkeypatch):
    """The lead, 15 Nov 2026: a notice that fails for one recipient is logged and the rest are still told."""
    from core import in_app_notices
    db.users.insert_one({"id": "mgr_c", "email": "mgr_c@example.test", "full_name": "Mgr_C", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    real, failed = in_app_notices.insert_one, []

    async def first_fails(db_, doc, *a, **k):
        if doc.get("event_type", "").endswith(".urgent_change") and not failed:
            failed.append(doc["user_id"])
            raise RuntimeError("one insert failed")
        return await real(db_, doc, *a, **k)
    monkeypatch.setattr(in_app_notices, "insert_one", first_fails)
    review_ = change(client, "h_dup", urgent=True)
    told = sorted(n["user_id"] for n in db.notifications.find({"event_type": f"{cir.NOTICE_CATEGORY}.urgent_change"}))
    assert len(failed) == 1 and told == sorted({"admin_b", "mgr_c"} - set(failed)) and review_["escalated"] == 1


def test_the_server_and_the_screens_say_the_same_hold_sentence():
    """frontend/src/lib/instructionReviews.js HOLD_SENTENCE is the server's HOLD_MESSAGE, word for word."""
    source = (Path(cir.__file__).resolve().parents[2] / "frontend/src/lib/instructionReviews.js").read_text()
    found = re.findall(r'export const HOLD_SENTENCE = "([^"]+)";', source)
    assert found == [cir.HOLD_MESSAGE]
