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

    The move is written ahead: its record is saved as pending, the task's
    compare-and-set stamps that record's id on the task, and only then is the
    record committed (with its event). A resend after a failure in between
    finds the pending record and, from the task, whether its move landed."""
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

    async def finish(row):
        """The move landed: record its event (once) and commit the record."""
        updated = await db.tasks.find_one(scope, {"_id": 0})
        try:
            await engine.emit_event(
                tenant_id=scope.get("tenant_id"), event_type="task.reassigned", task=updated,
                actor_user_id=row["reassigned_by"]["user_id"], event_id="ev_" + row["id"],
                extra={"previous_assignee_user_id": row["before"]["assignee_user_id"],
                       "previous_assignee_role": row["before"]["assignee_role"], "reason": row["reason"],
                       "reassignment_id": row["id"]})
        except DuplicateKeyError:
            pass  # a resend already recorded it
        await db[COLLECTION].update_one({"_id": row["id"]}, {"$set": {"state": "committed"}})
        return {"task": updated, "reassignment": view({**row, "state": "committed"})}

    for _ in range(3):
        prior = await db[COLLECTION].find_one({"_id": key}) if client_id else None
        if prior is not None:
            if prior.get("fingerprint") != fingerprint:
                raise _refuse(409, "care_reassign_id_reused",
                              "That reassignment id was already used for a different move.")
            if prior.get("state") == "committed":
                return {"task": await db.tasks.find_one(scope, {"_id": 0}), "reassignment": view(prior),
                        "replayed": True}
            task = await db.tasks.find_one(scope, {"_id": 0}) or task
            if task.get("last_reassignment_id") == key:  # it landed before the failure: finish it
                return {**await finish(prior), "replayed": True}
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
        row = {"_id": key, "id": key, "tenant_id": scope.get("tenant_id"), "barn_id": barn_id, "task_id": scope["id"],
               "state": "pending", "before": before, "after": after, "reason": reason, "fingerprint": fingerprint,
               "released_user_id": before["assignee_user_id"]
               if before["assignee_user_id"] != after["assignee_user_id"] else None,
               "reassigned_by": _actor(user), "reassigned_at": stamp}
        if prior is None:
            try:
                await db[COLLECTION].insert_one(dict(row))
            except DuplicateKeyError:
                continue  # the same resend raced in: judge again against its record
        else:
            await db[COLLECTION].update_one({"_id": key, "state": "pending"},
                                            {"$set": {k: v for k, v in row.items() if k != "_id"}})
        moved = await db.tasks.update_one(
            {**scope, "status": {"$nin": sorted(terminal_statuses)}, **_matches_assignment(before)},
            {"$set": {**after, "updated_at": stamp, "last_reassignment_id": key}})
        if moved.matched_count:
            return {**await finish(row), "replayed": False}
        task = await db.tasks.find_one(scope, {"_id": 0}) or {}
        if task.get("last_reassignment_id") == key:  # a concurrent resend of this move landed it
            return {**await finish(row), "replayed": True}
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
