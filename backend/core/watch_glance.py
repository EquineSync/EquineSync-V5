"""Apple Watch glance and acknowledgement (FF-48-R004; founder decision A27, 27 Oct 2026).

Behind ``AI_FEATURES=watch``. The watch never holds a sign-in: it asks the
paired iPhone, which calls these routes with its own session
(frontend/ios/App/App/Voice/WatchBridge.swift).

- The glance is deliberately small and non-sensitive: counts of overdue and
  due-now tasks, the next task's title and time, and (for barn management, who
  read the manager pulse) a count of open horse alerts. No notes, no health
  detail, no people's names. Grooms see only tasks assigned to them, as the day
  plan does.
- An acknowledgement records "seen on the watch" by this person for one task or
  alert. It is never completion, approval, signing, consent or a message: the
  task and the alert are not changed, and the ledger's own "acknowledged"
  status is not set.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.barn_scope import BARN_MANAGEMENT_ROLES, BARN_STAFF_ROLES, role_of
from core.tenancy import resolve_barn_id

FEATURE = "watch"
COLLECTION = "watch_acknowledgements"
TERMINAL = ("completed", "skipped", "cancelled")
OPEN_ALERTS = ("open", "acknowledged")
MEANING = "seen_on_watch"
BOUNDARY = {"task_changed": False, "alert_changed": False, "completion": False, "message_sent": False}


def enabled() -> bool:
    from core import ai_features
    return ai_features.enabled(ai_features.WATCH)


def fail(message, status):
    raise HTTPException(status, {"code": "watch_unavailable", "message": message})


async def reader(db, user):
    from core.ai_workflows import current_actor
    if not enabled():
        fail("Not found", 404)
    actor = await current_actor(db, user)
    if role_of(actor) not in BARN_STAFF_ROLES:
        fail("The watch glance is for barn staff.", 403)
    return actor


def _task_scope(actor, barn_id):
    from task_engine import DEFAULT_TENANT_ID
    query = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "status": {"$nin": list(TERMINAL)}}
    if role_of(actor) not in BARN_MANAGEMENT_ROLES:
        query["assignee_user_id"] = actor["id"]  # grooms and other staff: their own tasks
    return query


# TaskEngine._derive_status reads a live task's state from its window: a set window_end before now is overdue; else a
# set window_start at or before now is due. Every writer stores both as UTC ISO strings (task_engine.iso,
# launch_migrations.iso, care_instruction_versions.stamp), which sort as the instants they name, so the queries below
# compare the stored strings with now's. The one exception is a tie: "...Z" sorts after "...+00:00" for the same
# microsecond, so a window_start stored as a stamp exactly at now counts as not yet started.
def _not_closed(now: str):
    return {"$or": [{"window_end": None}, {"window_end": ""}, {"window_end": {"$gte": now}}]}


def _not_started(now: str):
    return {"$or": [{"window_start": None}, {"window_start": ""}, {"window_start": {"$gt": now}}]}


async def glance(db, user):
    from core.barn_clock import barn_zone, local_day_bounds
    from core.helpers import iso
    actor = await reader(db, user)
    barn_id = resolve_barn_id(actor)
    now = datetime.now(timezone.utc)
    _start, end = local_day_bounds(now, await barn_zone(db, barn_id))
    from core.horse_scope import fence_clause   # FD-27: nothing for a horse whose owner removed the reader
    fence = await fence_clause(db, actor, "linked_horse_ids", barn_id)
    at, tonight = iso(now), iso(end)
    # Open work before the end of the barn's day. An informational task is its own group on the Today page: never
    # overdue, due or next. G-062: counted in the database, not from a capped list, so no number of open tasks drops
    # today's from the counts.
    work = {**_task_scope(actor, barn_id), "scheduled_at": {"$lt": tonight}, "priority": {"$ne": "informational"}}

    def fenced(query):   # beside each whole query, so no key a query sets ($or, $and) can replace the fence
        return {"$and": [query, fence]} if fence else query

    live = {"$nin": [*TERMINAL, "in_progress"]}   # a status read from the task's window, not the stored one
    windowed = {**work, "status": live}
    overdue = await db.tasks.count_documents(fenced({**windowed, "window_end": {"$gt": "", "$lt": at}}))
    due = await db.tasks.count_documents(fenced({**work, "$or": [
        {"status": "in_progress"},
        {"status": live, "window_start": {"$gt": "", "$lte": at}, **_not_closed(at)}]}))
    first = await db.tasks.find(
        fenced({**windowed, "scheduled_at": {"$gte": at, "$lt": tonight}, "$and": [_not_started(at), _not_closed(at)]}),
        {"_id": 0, "id": 1, "title": 1, "scheduled_at": 1}).sort([("scheduled_at", 1), ("id", 1)]).to_list(1)
    upcoming = first[0] if first else None
    result = {"overdue": overdue, "due_now": due, "as_of": iso(now),
              "next": {"id": upcoming["id"], "title": str(upcoming.get("title") or "Task")[:80],
                       "scheduled_at": upcoming.get("scheduled_at")} if upcoming else None,
              "view": "whole_barn" if role_of(actor) in BARN_MANAGEMENT_ROLES else "assigned_tasks"}
    if role_of(actor) in BARN_MANAGEMENT_ROLES:
        result["alerts_open"] = await db.horse_ledger_alerts.count_documents(
            {"barn_id": barn_id, "status": {"$in": list(OPEN_ALERTS)}, **await fence_clause(db, actor, "horse_id", barn_id)})
    return result


class AckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    target_kind: Literal["task", "alert"]
    target_id: str = Field(min_length=1, max_length=120)


async def acknowledge(db, user, body: AckIn):
    from core.helpers import iso, new_id
    actor = await reader(db, user)
    barn_id = resolve_barn_id(actor)
    # One record per person, barn and request id: the id itself makes a replay idempotent.
    record_id = "watch_ack_" + hashlib.sha256(json.dumps([barn_id, actor["id"], body.request_id], separators=(",", ":")).encode()).hexdigest()
    prior = await db[COLLECTION].find_one({"_id": record_id, "user_id": actor["id"], "barn_id": barn_id}, {"_id": 0})
    if prior:
        if (prior["target_kind"], prior["target_id"]) != (body.target_kind, body.target_id):
            fail("That request id belongs to a different acknowledgement.", 409)
        return {"acknowledgement": prior, "replayed": True, **BOUNDARY}
    if body.target_kind == "task":
        scope = _task_scope(actor, barn_id)
        scope.pop("status")  # any task this person can see, whatever its state
        from core.horse_scope import fence_clause   # FD-27: never a task of a horse whose owner removed them
        fence = await fence_clause(db, actor, "linked_horse_ids", barn_id)
        target = await db.tasks.find_one({"$and": [{**scope, "id": body.target_id}, fence]} if fence else
                                         {**scope, "id": body.target_id}, {"_id": 0, "id": 1})
    else:
        if role_of(actor) not in BARN_MANAGEMENT_ROLES:
            fail("Only barn management sees horse alerts on the watch.", 403)
        from core.horse_scope import fence_clause
        target = await db.horse_ledger_alerts.find_one({"id": body.target_id, "barn_id": barn_id,
                                                        **await fence_clause(db, actor, "horse_id", barn_id)},
                                                       {"_id": 0, "id": 1})
    if not target:
        fail("Not found", 404)
    record = {"id": new_id(), "user_id": actor["id"], "barn_id": barn_id, "request_id": body.request_id,
              "target_kind": body.target_kind, "target_id": body.target_id, "meaning": MEANING,
              "acknowledged_at": iso(datetime.now(timezone.utc))}
    try:
        await db[COLLECTION].insert_one({"_id": record_id, **record})
    except Exception as error:  # a racing replay of the same request id
        if "duplicate" not in str(error).lower():
            raise
        return await acknowledge(db, user, body)
    from core import audit
    await audit.record(action="watch.acknowledged", user=actor, resource_type=body.target_kind, resource_id=body.target_id,
                       metadata={"meaning": MEANING}, _db=db)
    return {"acknowledgement": record, "replayed": False, **BOUNDARY}

