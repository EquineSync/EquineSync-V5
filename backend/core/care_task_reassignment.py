"""Reasoned, atomic reassignment of a care task (FF-21-R003).

The task board's ``POST /api/tasks/{task_id}/reassign`` already lets barn
management or a trainer move a task to another person or role. With
``CARE_REASSIGNMENT_ENABLED`` on, that move is governed:

- a reason is required, and the move is recorded (before, after, reason, who,
  when) in ``task_reassignments``;
- the new assignee must be a current staff member of this barn, and a role
  must be a staff role; a closed task (completed, skipped, cancelled) cannot
  be moved;
- the move is a compare-and-set on the assignment that was read, so two leads
  moving the same task at once cannot both land, and the previous assignee's
  responsibility is released only by the move that replaced it;
- ``client_reassign_id`` makes a resend a replay; the same id reused for a
  different move is refused.

Only direct assignment is governed here. Shared pools that staff claim from
are out of scope (G9); nothing here grants the assignee any authority over
the horse's care plan.

Off, the route keeps its earlier behaviour and nothing is written here.
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

ENV = "CARE_REASSIGNMENT_ENABLED"
COLLECTION = "task_reassignments"
_FIELDS = ("assignee_user_id", "assignee_role")


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def _reason(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise _refuse(422, "care_reassign_reason_required", "Say why this task is moving.")
    if len(text) > 500:
        raise _refuse(422, "care_reassign_reason_too_long", "The reason must be at most 500 characters.")
    return text


def _assignment(row: Dict[str, Any]) -> Dict[str, Optional[str]]:
    return {f: row.get(f) or None for f in _FIELDS}


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user.get("id"), "name": user.get("full_name") or user.get("email"), "role": user.get("role")}


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "task_id", "state", "before", "after", "reason", "released_user_id", "reassigned_by",
            "reassigned_at")
    return {k: row.get(k) for k in keep}


def _matches_assignment(before: Dict[str, Optional[str]]) -> Dict[str, Any]:
    """The stored assignment as read; an empty value may be stored as None, "" or not at all."""
    return {f: ({"$in": [None, ""]} if v is None else v) for f, v in before.items()}


async def _eligible(db, barn_id: str, after: Dict[str, Optional[str]]) -> None:
    from core.facility_maintenance import barn_principal
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    role = after["assignee_role"]
    if role is not None and role not in STAFF_ASSIGNMENT_TARGET_ROLES:
        raise _refuse(422, "care_reassign_not_eligible", "Choose a staff role of this barn.")
    person_id = after["assignee_user_id"]
    if person_id is not None:
        person = await barn_principal(db, barn_id, person_id)
        if not person or person["role"] not in STAFF_ASSIGNMENT_TARGET_ROLES:
            raise _refuse(422, "care_reassign_not_eligible", "Choose a current staff member of this barn.")


async def reassign(db, engine, *, user: Dict[str, Any], barn_id: str, scope: Dict[str, Any],
                   body, terminal_statuses, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Move one task to another person or role, with a reason, or refuse.

    The move is written ahead: a pending record holds its id, and the task's
    compare-and-set stamps the whole move (id, before, after, reason, who) on
    the task. A move replaces a stamp only after recording the move that stamp
    describes, and its compare-and-set requires that same stamp, so a landed
    move is always committed before anything replaces it. The committed record and the event are written from what landed,
    never from the caller's own copy, so a concurrent resend or a lost pending
    record cannot lose or misdescribe a move. A resend after a failure finds,
    from the task, whether its move landed."""
    data = body.model_dump(exclude_unset=True)
    task = await db.tasks.find_one(scope, {"_id": 0})
    if not task:  # another barn's task is simply not found, before anything about the request
        raise HTTPException(404, "Task not found")
    reason = _reason(data.get("reason"))
    changes = {f: (data[f] or None) for f in _FIELDS if f in data}
    if not changes:
        raise _refuse(422, "care_reassign_no_change", "Name the person or role this task moves to.")
    client_id = data.get("client_reassign_id")
    if client_id is not None and (not isinstance(client_id, str) or not 0 < len(client_id) <= 128):
        raise _refuse(422, "care_reassign_bad_id", "client_reassign_id must be 1 to 128 characters.")
    if client_id:
        raw = json.dumps(["task_reassign", barn_id, scope["id"], client_id])
        key = "trs_" + hashlib.sha256(raw.encode()).hexdigest()[:32]
    else:
        key = "trs_" + uuid.uuid4().hex
    fingerprint = hashlib.sha256(json.dumps([changes, reason], sort_keys=True).encode()).hexdigest()

    async def finish(landed):
        """The move ``landed`` (as stamped on the task): record its event, then commit its record, each once.
        The event goes first, so a record is committed only once its event exists."""
        updated = await db.tasks.find_one(scope, {"_id": 0})
        try:
            await engine.emit_event(
                tenant_id=scope.get("tenant_id"), event_type="task.reassigned", task=updated,
                actor_user_id=landed["reassigned_by"]["user_id"], event_id="ev_" + landed["id"],
                extra={"previous_assignee_user_id": landed["before"]["assignee_user_id"],
                       "previous_assignee_role": landed["before"]["assignee_role"], "reason": landed["reason"],
                       "reassignment_id": landed["id"]})
        except DuplicateKeyError:
            pass  # a resend already recorded it
        row = {**landed, "state": "committed"}
        await db[COLLECTION].update_one({"_id": landed["id"]}, {"$set": {k: v for k, v in row.items() if k != "_id"}},
                                        upsert=True)
        return {"task": updated, "reassignment": view(row)}

    def landed_here(current):
        stamp = (current or {}).get("last_reassignment") or {}
        return stamp if stamp.get("id") == key else None

    for _ in range(3):
        prior = await db[COLLECTION].find_one({"_id": key}) if client_id else None
        task = await db.tasks.find_one(scope, {"_id": 0}) or task
        stamped = landed_here(task) if client_id else None
        if stamped is not None and (prior is None or prior.get("state") != "committed"):
            if stamped.get("fingerprint") != fingerprint:
                raise _refuse(409, "care_reassign_id_reused",
                              "That reassignment id was already used for a different move.")
            return {**await finish(stamped), "replayed": True}  # it landed; its record may be pending or lost
        if prior is not None:
            if prior.get("fingerprint") != fingerprint:
                raise _refuse(409, "care_reassign_id_reused",
                              "That reassignment id was already used for a different move.")
            if prior.get("state") == "committed":
                return {"task": await db.tasks.find_one(scope, {"_id": 0}), "reassignment": view(prior),
                        "replayed": True}
            task = await db.tasks.find_one(scope, {"_id": 0}) or task
        earlier = task.get("last_reassignment") or None
        if earlier and earlier.get("id") != key:
            done = await db[COLLECTION].find_one({"_id": earlier["id"]}, {"_id": 0, "state": 1})
            if not done or done.get("state") != "committed":
                await finish(earlier)  # an earlier move landed but was never finished: record it before replacing it
        if task.get("status") in terminal_statuses:
            raise _refuse(409, "care_task_closed", f"This task is {task.get('status')}; it can no longer be moved.")
        before = _assignment(task)
        if "expected_assignee_user_id" in data and (data["expected_assignee_user_id"] or None) != before["assignee_user_id"]:
            raise _refuse(409, "care_reassign_stale", "This task was moved since you opened it; reload it.",
                          current=before)
        after = {**before, **changes}
        if after == before:
            raise _refuse(422, "care_reassign_no_change", "This task is already assigned that way.")
        await _eligible(db, barn_id, after)

        stamp = (now or datetime.now(timezone.utc)).isoformat()
        row = {"id": key, "tenant_id": scope.get("tenant_id"), "barn_id": barn_id, "task_id": scope["id"],
               "state": "pending", "before": before, "after": after, "reason": reason, "fingerprint": fingerprint,
               "released_user_id": before["assignee_user_id"]
               if before["assignee_user_id"] != after["assignee_user_id"] else None,
               "reassigned_by": _actor(user), "reassigned_at": stamp}
        if prior is None:
            try:
                await db[COLLECTION].insert_one({"_id": key, **row})
            except DuplicateKeyError:
                continue  # the same resend raced in: judge again against its record
        elif not (await db[COLLECTION].update_one({"_id": key, "state": "pending"},
                                                  {"$set": {"reassigned_at": stamp}})).matched_count:
            continue  # a concurrent resend committed or dropped it: judge again
        moved = await db.tasks.update_one(
            {**scope, "status": {"$nin": sorted(terminal_statuses)}, **_matches_assignment(before),
             "last_reassignment.id": earlier["id"] if earlier else {"$exists": False}},
            {"$set": {**after, "updated_at": stamp, "last_reassignment": row}})
        if moved.matched_count:
            return {**await finish(row), "replayed": False}
        task = await db.tasks.find_one(scope, {"_id": 0}) or {}
        if landed_here(task):  # a concurrent resend of this move landed it
            return {**await finish(landed_here(task)), "replayed": True}
        await db[COLLECTION].delete_many({"_id": key, "state": "pending"})
        if task.get("status") in terminal_statuses:
            raise _refuse(409, "care_task_closed", f"This task is {task.get('status')}; it can no longer be moved.")
        raise _refuse(409, "care_reassign_conflict", "This task was just moved by someone else; reload it.",
                      current=_assignment(task))
    raise _refuse(409, "care_reassign_busy", "This task is changing; try again.")


async def refuse_patch_reassignment(task: Dict[str, Any], data: Dict[str, Any]) -> None:
    """With the switch on, a task's assignee changes only through /reassign."""
    for f in _FIELDS:
        if data.get(f) is not None and (data[f] or None) != (task.get(f) or None):
            raise _refuse(409, "care_reassign_use_route",
                          "Move a task with its reassign action, which asks for a reason.")


# --- template edits (FF-21-R003 with FF-21-R002) --------------------------------------------------

async def assignments_to_carry(db, *, template: Dict[str, Any], replaced_query: Dict[str, Any], tz):
    """Before a template edit replaces its future occurrences: each reassigned one by its place in
    the series (barn-local date and place that day) and that day's occurrence count, under the
    template as it was. A reassignment changes who does a task, not what it is, so the re-made
    occurrence takes the edit's time and content and keeps the person."""
    from core import care_recurrence
    from task_engine import parse_iso
    rows = await db.tasks.find({**replaced_query, "last_reassignment": {"$exists": True}}, {"_id": 0}).to_list(2000)
    if not rows:
        return {}
    slots = care_recurrence.slots_for(template, [parse_iso(r["scheduled_at"]) for r in rows], tz)
    return {slot: {"count": count, "row": r} for r, (slot, count) in zip(rows, slots)}


async def carry_assignments(db, engine, *, template: Dict[str, Any], carried: Dict[str, Any], tz,
                            scope: Dict[str, Any], cutoff: str, user: Dict[str, Any]) -> None:
    """After the re-materialization: give each re-made occurrence in the same place, on a day with
    the same number of occurrences, its reassigned person; otherwise say on the record that the
    template edit superseded it."""
    if not carried:
        return
    from core import care_recurrence
    from task_engine import parse_iso
    fresh = await db.tasks.find({**scope, "status": "scheduled", "scheduled_at": {"$gt": cutoff},
                                 "last_reassignment": {"$exists": False}}, {"_id": 0}).to_list(2000)
    slots = care_recurrence.slots_for(template, [parse_iso(r["scheduled_at"]) for r in fresh], tz)
    by_slot = {slot: (count, r) for r, (slot, count) in zip(fresh, slots)}
    stamp = datetime.now(timezone.utc).isoformat()
    for slot, old in sorted(carried.items()):
        prior, landed = old["row"], old["row"]["last_reassignment"]
        match = by_slot.get(slot)
        rid = landed.get("id")
        if match and match[0] == old["count"]:
            new = match[1]
            await db.tasks.update_one({**scope, "id": new["id"], "last_reassignment": {"$exists": False}},
                                      {"$set": {**_assignment(prior), "last_reassignment": landed, "updated_at": stamp}})
            await db[COLLECTION].update_one({"_id": rid}, {"$set": {"task_id": new["id"], "carried_at": stamp,
                                                                     "carried_from_task_id": prior["id"]}})
            moved = await db.tasks.find_one({**scope, "id": new["id"]}, {"_id": 0})
            try:
                await engine.emit_event(
                    tenant_id=scope.get("tenant_id"), event_type="task.reassignment_carried", task=moved,
                    actor_user_id=user.get("id"), event_id=f"evc_{rid}_{new['id']}",
                    extra={"reassignment_id": rid, "from_task_id": prior["id"], "reason": landed.get("reason")})
            except DuplicateKeyError:
                pass
        else:
            await db[COLLECTION].update_one({"_id": rid}, {"$set": {
                "superseded_at": stamp, "superseded_by": "template_edit",
                "superseded_note": "The template edit changed this day's occurrences; the reassignment ended."}})
