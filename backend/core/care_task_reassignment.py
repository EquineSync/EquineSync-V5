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
    keep = ("id", "task_id", "before", "after", "reason", "released_user_id", "reassigned_by", "reassigned_at")
    return {k: row.get(k) for k in keep}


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
    """Move one task to another person or role, with a reason, or refuse."""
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
    key = None
    if client_id:
        raw = json.dumps(["task_reassign", barn_id, scope["id"], client_id])
        key = "trs_" + hashlib.sha256(raw.encode()).hexdigest()[:32]
    fingerprint = hashlib.sha256(json.dumps([changes, reason], sort_keys=True).encode()).hexdigest()

    async def replay_or_none():
        if key is None:
            return None
        prior = await db[COLLECTION].find_one({"_id": key})
        if prior is None:
            return None
        if prior.get("fingerprint") != fingerprint:
            raise _refuse(409, "care_reassign_id_reused", "That reassignment id was already used for a different move.")
        return {"task": await db.tasks.find_one(scope, {"_id": 0}), "reassignment": view(prior), "replayed": True}

    replayed = await replay_or_none()
    if replayed:
        return replayed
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
    moved = await db.tasks.update_one(
        {**scope, "status": {"$nin": sorted(terminal_statuses)}, **before},
        {"$set": {**after, "updated_at": stamp}})
    if not moved.matched_count:
        replayed = await replay_or_none()  # a resend of this move that landed first
        if replayed:
            return replayed
        current = await db.tasks.find_one(scope, {"_id": 0}) or {}
        if current.get("status") in terminal_statuses:
            raise _refuse(409, "care_task_closed", f"This task is {current.get('status')}; it can no longer be moved.")
        raise _refuse(409, "care_reassign_conflict", "This task was just moved by someone else; reload it.",
                      current=_assignment(current))
    rid = key or "trs_" + uuid.uuid4().hex
    record = {"_id": rid, "id": rid, "tenant_id": scope.get("tenant_id"), "barn_id": barn_id, "task_id": scope["id"],
              "before": before, "after": after, "reason": reason, "fingerprint": fingerprint,
              "released_user_id": before["assignee_user_id"] if before["assignee_user_id"] != after["assignee_user_id"]
              else None, "reassigned_by": _actor(user), "reassigned_at": stamp}
    try:
        await db[COLLECTION].insert_one(dict(record))
    except DuplicateKeyError:  # the same resend raced in after the move; answer as its replay
        return await replay_or_none()
    updated = await db.tasks.find_one(scope, {"_id": 0})
    await engine.emit_event(
        tenant_id=scope.get("tenant_id"),
        event_type="task.reassigned",
        task=updated,
        actor_user_id=user["id"],
        extra={"previous_assignee_user_id": before["assignee_user_id"],
               "previous_assignee_role": before["assignee_role"], "reason": reason, "reassignment_id": rid},
    )
    return {"task": updated, "reassignment": view(record), "replayed": False}
