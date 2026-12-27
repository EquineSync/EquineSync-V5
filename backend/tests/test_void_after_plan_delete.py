"""G-129: outside turnout, a withdrawn care record never reopens a task its plan's deletion has ended.

Deleting a plan (G-092) cancels its live tasks and stamps each with the moment, and the missed-care sweep still owes one
outside turnout whose window had closed by then. A task already closed was left closed and unstamped, so a later void of
its record set a live status from the clock: the task came back on a plan that no longer exists, and the sweep owed it
whenever its window had closed, even after the deletion. Outside turnout, a void that lands after the deletion now ends
the task as a void that landed before it does: cancelled, under the deletion's stamp, unless the plan has been brought
back since. A turnout task's void still reopens it, and a correction of another task's record to partial, where one is
allowed, can reopen that task too (G-130).
Runs on test_community_help's fake database, with no MongoDB.
"""
import asyncio
from datetime import timedelta

import pytest
from fastapi import HTTPException

import task_engine
from core import care_hay_fed
from core import care_instruction_reviews as reviews
from core import care_lifecycle
from core import feed_schedule
from core import horse_merge_same_work as same_work
from core.care_lifecycle import LIVE_TASK_STATUSES, PLAN_DELETED_FIELD
from task_engine import CompleteBody, TaskEngine, TaskTemplateIn, build_router, parse_iso
from tests import test_community_help as fake
from tests.test_care_resends_finish_once import _fails_once, honest, mongo_keys  # noqa: F401  (fixtures)
from tests.test_community_help import BARN, GROOM, MANAGER, _seeded_db, _task as _seed_task

PLAN, TASK = "tpl-feed", "task-plan"


@pytest.fixture(autouse=True)
def mongo_expr(monkeypatch):
    """The fake reads the sweep's one $expr as Mongo does: {"$lte": ["$a", "$b"]}, with a missing field below a
    string, so a cancelled task the sweep owes (care_lifecycle._owed) is found here too."""
    real = fake._matches

    def matches(doc, query):
        query = dict(query or {})
        expr = query.pop("$expr", None)
        if expr is not None:
            (op, (left, right)), = expr.items()
            assert op == "$lte", expr
            a, b = (fake._get(doc, v[1:]) if isinstance(v, str) and v.startswith("$") else v for v in (left, right))
            if b is None or (a is not None and not a <= b):
                return False
        return real(doc, query)

    monkeypatch.setattr(fake, "_matches", matches)


def _db(**task):
    db = _seeded_db()
    db.seed("task_templates", [{"id": PLAN, "tenant_id": "default", "barn_id": BARN, "category": "feed",
                                "title": "Feed Comet", "active": True}])
    db.seed("tasks", [_seed_task(TASK, "feed", ["horse-1"], template_id=PLAN, **task)])
    return db


def _row(db, task=TASK):
    return next(t for t in db.tasks.rows if t["id"] == task)


def _record(db, ccid, outcome="done", **body):
    return asyncio.run(TaskEngine(db).complete_task(
        TASK, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), GROOM))


async def _void_now(db, **ids):
    try:
        return await TaskEngine(db).void_completion(TASK, "Recorded on the wrong horse", GROOM, **ids)
    except HTTPException as error:
        return error


def _void(db, **ids):
    return asyncio.run(_void_now(db, **ids))


async def _delete_plan_now(db):
    """The plan's deletion as its route makes it, by a manager."""
    router = build_router(db=db, get_current_user=lambda: MANAGER)
    route = next(r for r in router.routes if r.path == "/task-templates/{tpl_id}" and "DELETE" in r.methods)
    return await route.endpoint(tpl_id=PLAN, user=MANAGER, _active=None)


def _delete_plan(db):
    return asyncio.run(_delete_plan_now(db))


async def _edit_plan_now(db, active=True):
    """An edit of the plan as its route makes it, by a manager. TaskTemplateIn's active defaults to True, so an edit
    brings a deleted plan back unless it says otherwise."""
    router = build_router(db=db, get_current_user=lambda: MANAGER)
    route = next(r for r in router.routes if r.path == "/task-templates/{tpl_id}" and "PATCH" in r.methods)
    body = TaskTemplateIn(category="feed", title="Feed Comet", active=active)
    return await route.endpoint(tpl_id=PLAN, body=body, user=MANAGER, _active=None)


def _edit_plan(db, active=True):
    return asyncio.run(_edit_plan_now(db, active))


def _sweep(monkeypatch, db, now):
    """The tasks the missed-care sweep would record as missed at `now`. Its claim is watched and writes nothing."""
    claimed = []

    async def claim(_db, task, _tenant, _stamp, _cutoff):
        claimed.append(task["id"])
        return None

    async def no_create(*_a, **_k):
        return None

    async def nothing_stopped(*_a, **_k):   # no task here is a hay feeding
        return []

    monkeypatch.setattr(care_lifecycle, "_claim", claim)
    monkeypatch.setattr(care_hay_fed, "finish_stopped", nothing_stopped)
    object.__setattr__(db, "create_collection", no_create)
    asyncio.run(care_lifecycle.sweep_missed_care(db, tenant_id="default", now=now))
    assert "task-water" in claimed   # a live task whose window closed: the sweep ran and found it
    return claimed


def _ended(db):
    row = _row(db)
    return row["status"], bool(row.get(PLAN_DELETED_FIELD))


@pytest.mark.parametrize("outcome", ["done", "skipped"])
def test_a_void_after_its_plans_deletion_cancels_the_closed_task_under_its_stamp(outcome):
    db = _db()
    _record(db, "groom-plan-0101", outcome)
    assert _delete_plan(db) == {"ok": True}

    answer = _void(db)

    assert not isinstance(answer, HTTPException), answer.detail
    assert _ended(db) == ("cancelled", True)


def test_a_void_read_before_the_plans_deletion_and_written_after_it_cancels_the_task(monkeypatch):
    db = _db()
    _record(db, "groom-plan-0102")
    tasks, real, deleted = db.tasks, db.tasks.update_one, []

    async def update_one(query, update, *args, **kwargs):
        status = (update.get("$set") or {}).get("status")
        if not deleted and query.get("id") == TASK and status in LIVE_TASK_STATUSES:
            deleted.append(await _delete_plan_now(db))   # the plan is deleted between the void's read and its write
        return await real(query, update, *args, **kwargs)

    monkeypatch.setattr(tasks, "update_one", update_one)

    _void(db)

    assert deleted == [{"ok": True}]
    assert _ended(db) == ("cancelled", True)


def test_a_void_landing_inside_the_plans_deletion_cancels_the_task(monkeypatch):
    db = _db()
    _record(db, "groom-plan-0103")
    tasks, real, voided = db.tasks, db.tasks.update_many, []

    async def update_many(query, update, *args, **kwargs):
        result = await real(query, update, *args, **kwargs)
        if not voided and query.get("template_id") == PLAN:
            voided.append(await _void_now(db))   # the void runs whole after the deletion's first write
        return result

    monkeypatch.setattr(tasks, "update_many", update_many)

    _delete_plan(db)

    assert len(voided) == 1 and not isinstance(voided[0], HTTPException), voided
    assert _ended(db) == ("cancelled", True)


def test_guard_a_void_before_the_plans_deletion_leaves_the_task_cancelled_under_its_stamp():
    """Passes on main (G-092). Catches a deletion that no longer cancels a task a void reopened first."""
    db = _db()
    _record(db, "groom-plan-0104")
    _void(db)

    _delete_plan(db)

    assert _ended(db) == ("cancelled", True)


def test_a_partial_voided_after_its_plans_deletion_leaves_the_task_cancelled(honest):  # noqa: F811
    db = _db()
    _record(db, "groom-plan-0105", "partial", payload_actual={"reason": "Ran out of hay", "fed_lbs": 4})
    _delete_plan(db)
    assert _ended(db) == ("cancelled", True)   # the partial left it live, so the deletion cancelled it

    answer = _void(db)

    assert not isinstance(answer, HTTPException), answer.detail
    assert _ended(db) == ("cancelled", True)


def test_a_void_resent_after_its_plans_deletion_cancels_the_task(monkeypatch):
    db = _db()
    _record(db, "groom-plan-0106")
    _fails_once(monkeypatch, db.tasks, "update_one",
                lambda query, update: (update.get("$set") or {}).get("status") in LIVE_TASK_STATUSES)
    try:
        _void(db, client_void_id="void-plan-0106")
    except RuntimeError:
        pass   # the record is withdrawn; the task's status write never landed, so it still reads completed
    _delete_plan(db)

    answer = _void(db, client_void_id="void-plan-0106")

    assert not isinstance(answer, HTTPException), answer.detail
    assert answer.get("deduped") is True
    assert _ended(db) == ("cancelled", True)


def test_guard_a_void_resent_after_its_plans_deletion_leaves_a_task_closed_again_since_closed(monkeypatch):
    """Passes on main. Catches a cancel that ignores the closing record standing on the task: a record that closed it
    after the first void stays the task's answer."""
    db = _db()
    _record(db, "groom-plan-0107")
    _fails_once(monkeypatch, db.task_events, "insert_one", lambda doc, *a, **k: doc.get("event_type") == "task.voided")
    try:
        _void(db, client_void_id="void-plan-0107")
    except RuntimeError:
        pass   # the record is withdrawn and the task reopened; the void's event was never written
    _record(db, "groom-plan-0108")
    _delete_plan(db)

    _void(db, client_void_id="void-plan-0107")

    assert _row(db)["status"] == "completed"


def test_the_missed_care_sweep_never_counts_a_task_voided_after_its_plans_deletion_inside_its_window(monkeypatch):
    db = _db(hours_ago=0.5)   # its window is still open when the plan is deleted
    _record(db, "groom-plan-0109")
    _delete_plan(db)
    _void(db)

    claimed = _sweep(monkeypatch, db, parse_iso(_row(db)["window_end"]) + timedelta(days=1))

    assert TASK not in claimed


def test_guard_the_missed_care_sweep_still_counts_a_task_voided_after_its_plans_deletion_past_its_window(monkeypatch):
    """Passes on main. Catches a task left closed when its only record is withdrawn after the deletion: its window had
    closed by the deletion, so the task is missed, as G-092 has it when the void comes first."""
    db = _db()   # its window closed before the plan is deleted
    _record(db, "groom-plan-0110")
    _delete_plan(db)
    _void(db)

    claimed = _sweep(monkeypatch, db, parse_iso(_row(db)["window_end"]) + timedelta(days=1))

    assert TASK in claimed


def test_guard_the_missed_care_sweep_never_counts_a_task_a_horse_merge_cancelled_before_its_plans_deletion(
        monkeypatch):
    """Passes on main. Catches a deletion that stamps a task cancelled otherwise: the sweep owes a stamped cancelled
    task outside turnout whose window had closed by the stamp's moment, so it would count one nobody owes."""
    db = _db(status="cancelled", cancel_reason=same_work.REASON, duplicate_of="tpl-kept")   # as a merge ends it

    _delete_plan(db)
    claimed = _sweep(monkeypatch, db, parse_iso(_row(db)["window_end"]) + timedelta(days=1))

    assert (_ended(db), TASK in claimed) == (("cancelled", False), False)


def test_guard_a_void_on_a_plan_still_running_reopens_the_task():
    """Passes on main. Catches a void that ends every task it withdraws a record from, on a plan that still runs."""
    db = _db()
    _record(db, "groom-plan-0111")

    _void(db)

    assert _row(db)["status"] in LIVE_TASK_STATUSES


def test_guard_a_plans_deletion_still_cancels_its_live_tasks_and_leaves_its_closed_ones_closed():
    """Passes on main. Catches a deletion that no longer cancels a live task, or one that cancels a closed one."""
    db = _db()
    db.seed("tasks", [_seed_task("task-plan-done", "feed", ["horse-1"], template_id=PLAN, status="completed")])

    _delete_plan(db)

    assert _ended(db) == ("cancelled", True)
    assert _row(db, "task-plan-done")["status"] == "completed"


def test_a_record_landing_between_the_deletions_writes_is_cancelled_by_a_later_void(monkeypatch):
    db = _db()
    tasks, real, recorded = db.tasks, db.tasks.update_many, []

    async def update_many(query, update, *args, **kwargs):
        cancels = (update.get("$set") or {}).get("status") == "cancelled"
        if not recorded and query.get("template_id") == PLAN and cancels:
            recorded.append(await TaskEngine(db).complete_task(   # a record lands just before the deletion cancels
                TASK, CompleteBody(client_completion_id="groom-plan-0113", outcome="done"), GROOM))
        return await real(query, update, *args, **kwargs)

    monkeypatch.setattr(tasks, "update_many", update_many)
    _delete_plan(db)
    assert len(recorded) == 1 and _row(db)["status"] == "completed"

    _void(db)

    assert _ended(db) == ("cancelled", True)


def test_a_second_deletion_of_the_plan_keeps_the_first_stamp_so_the_sweep_owes_nothing_inside_its_window(
        monkeypatch):
    db = _db(hours_ago=0.5)   # its window is still open when the plan is deleted
    _record(db, "groom-plan-0114")
    _delete_plan(db)
    first, end = _row(db).get(PLAN_DELETED_FIELD), parse_iso(_row(db)["window_end"])
    monkeypatch.setattr(task_engine, "now_utc", lambda: end + timedelta(hours=1))
    _delete_plan(db)   # the same delete sent again, after the window closed
    _void(db)

    claimed = _sweep(monkeypatch, db, end + timedelta(days=1))

    assert (_row(db).get(PLAN_DELETED_FIELD), TASK in claimed) == (first, False)


def test_guard_a_plans_deletion_stamps_no_task_of_another_plan_or_barn():
    """Passes on main. Catches a stamp that reaches past the plan or the barn: a void of a closed task's record on a
    plan that still runs, or in another barn, would then cancel the task instead of reopening it."""
    db = _db()
    db.seed("tasks", [
        _seed_task("task-other-plan", "feed", ["horse-1"], template_id="tpl-other", status="completed"),
        _seed_task("task-other-barn", "feed", ["horse-3"], template_id=PLAN, status="completed", barn_id="barn-2"),
    ])

    _delete_plan(db)

    assert [t for t in ("task-other-plan", "task-other-barn") if PLAN_DELETED_FIELD in _row(db, t)] == []


def test_guard_a_plans_deletion_leaves_its_old_closed_tasks_out_of_the_horses_recent_work():
    """Passes on main. Catches a stamp write that also moves a closed task's updated_at: care instruction reviews read
    it as the day the task was recorded (core.care_instruction_reviews._worked), so everyone on the plan's old closed
    tasks would count as working the horse for a day, and be asked to review its care changes."""
    db = _db(status="completed", hours_ago=24 * 30, assignee_user_id="groom-old")
    before = _row(db)["updated_at"]

    _delete_plan(db)

    row = _row(db)
    assert (row["updated_at"], fake._matches(row, reviews._worked(task_engine.now_utc()))) == (before, False)


@pytest.mark.parametrize("outcome", ["done", "skipped"])
def test_guard_a_void_on_a_plan_an_edit_brought_back_after_its_deletion_reopens_the_task(outcome):
    """Passes on main. Catches a revival that leaves the deletion's stamp on a closed task: a void of its record would
    then cancel it on a plan that runs again."""
    db = _db()
    _record(db, "groom-plan-0115", outcome)
    _delete_plan(db)
    _edit_plan(db)

    _void(db)

    row = _row(db)
    assert (row["status"] in LIVE_TASK_STATUSES, PLAN_DELETED_FIELD in row) == (True, False)


def test_a_void_after_an_edit_that_keeps_a_deleted_plan_deleted_still_cancels_the_task():
    """Catches a clear of the stamp on every edit of a deleted plan: a void of a closed task's record would then reopen
    it on a plan that no longer runs."""
    db = _db()
    _record(db, "groom-plan-0116")
    _delete_plan(db)
    _edit_plan(db, active=False)

    _void(db)

    assert _ended(db) == ("cancelled", True)


def test_guard_an_edit_bringing_a_deleted_plan_back_leaves_its_cancelled_tasks_cancelled_under_the_stamp():
    """Passes on main. Catches a revival that clears the stamp on a task the deletion cancelled: the sweep would then
    never owe it, though its window had closed by the deletion."""
    db = _db()
    _delete_plan(db)
    stamp = _row(db)[PLAN_DELETED_FIELD]

    _edit_plan(db)

    assert (_row(db)["status"], _row(db).get(PLAN_DELETED_FIELD)) == ("cancelled", stamp)


def test_guard_an_edit_bringing_a_deleted_plan_back_leaves_its_old_closed_tasks_out_of_the_horses_recent_work():
    """Passes on main. Catches a revival whose write moves a closed task's updated_at, which care instruction reviews
    read as the day it was recorded (as the deletion's own guard above)."""
    db = _db(status="completed", hours_ago=24 * 30, assignee_user_id="groom-old")
    before = _row(db)["updated_at"]
    _delete_plan(db)

    _edit_plan(db)

    row = _row(db)
    assert (row["updated_at"], fake._matches(row, reviews._worked(task_engine.now_utc()))) == (before, False)


def test_guard_an_edit_bringing_a_deleted_plan_back_clears_no_stamp_of_another_plan_or_barn():
    """Passes on main. Catches a revival's clear that reaches past the plan or the barn: a void of a closed task's
    record on a plan still deleted would then reopen it."""
    db = _db()
    stamped = {PLAN_DELETED_FIELD: task_engine.iso(task_engine.now_utc())}
    db.seed("tasks", [
        _seed_task("task-other-plan", "feed", ["horse-1"], template_id="tpl-other", status="completed", **stamped),
        _seed_task("task-other-barn", "feed", ["horse-3"], template_id=PLAN, status="completed", barn_id="barn-2",
                   **stamped),
    ])
    _delete_plan(db)

    _edit_plan(db)

    assert [t for t in ("task-other-plan", "task-other-barn") if PLAN_DELETED_FIELD not in _row(db, t)] == []


def test_guard_a_void_whose_two_writes_straddle_an_edit_bringing_the_plan_back_reopens_the_task(monkeypatch):
    """Passes on main. Catches a void that tries its two writes once: an edit bringing the plan back clears the stamp
    after the first missed it and before the second looks for it, and the task stays closed with its record
    withdrawn."""
    db = _db()
    _record(db, "groom-plan-0117")
    _delete_plan(db)
    tasks, real, edited = db.tasks, db.tasks.update_one, []

    async def update_one(query, update, *args, **kwargs):
        if not edited and query.get(PLAN_DELETED_FIELD) == {"$exists": True}:
            edited.append(await _edit_plan_now(db))   # the plan comes back just before the void's second write
        return await real(query, update, *args, **kwargs)

    monkeypatch.setattr(tasks, "update_one", update_one)
    _void(db)

    row = _row(db)
    assert (row["status"] in LIVE_TASK_STATUSES, PLAN_DELETED_FIELD in row) == (True, False)


def test_guard_a_meal_switched_back_on_after_its_plan_was_deleted_lets_a_void_reopen_the_task():
    """Passes on main. Catches a feed plan a meal switched back on brings back with the deletion's stamp still on its
    closed tasks: a void of a record would then cancel the task on a plan that runs again."""
    db = _db()
    db.task_templates.rows[0].update({"feed_horse_id": "horse-1", "feed_template_id": "feed-am", "rrule": "FREQ=DAILY",
                                      "dtstart": task_engine.iso(task_engine.now_utc() - timedelta(days=1))})
    _record(db, "groom-plan-0118")
    _delete_plan(db)
    asyncio.run(feed_schedule.set_horse_meal(db, TaskEngine(db), user=MANAGER, barn_id=BARN, horse={"id": "horse-1"},
                                             feed_template={"id": "feed-am", "meal": "am"}, on=True))

    _void(db)

    row = _row(db)
    assert (row["status"] in LIVE_TASK_STATUSES, PLAN_DELETED_FIELD in row) == (True, False)


def test_guard_an_edit_read_before_the_plans_deletion_and_written_after_it_lets_a_void_reopen_the_task(monkeypatch):
    """Passes on main. Catches an edit that decides from its earlier read whether it brings the plan back: a deletion
    landing between that read and the edit's write leaves the plan running with its closed task stamped, and a void of
    the task's record would then cancel it."""
    db = _db()
    _record(db, "groom-plan-0119")
    templates, real, deleted = db.task_templates, db.task_templates.update_one, []

    async def update_one(query, update, *args, **kwargs):
        if not deleted:
            deleted.append(True)
            await _delete_plan_now(db)   # the whole deletion lands after the edit read the plan running
        return await real(query, update, *args, **kwargs)

    monkeypatch.setattr(templates, "update_one", update_one)
    _edit_plan(db)
    monkeypatch.setattr(templates, "update_one", real)
    _void(db)

    row = _row(db)
    assert (templates.rows[0]["active"], row["status"] in LIVE_TASK_STATUSES, PLAN_DELETED_FIELD in row) == (
        True, True, False)
