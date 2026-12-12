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
- a caller may say what the task had when it was read (``expected_assignee_user_id``,
  ``expected_assignee_role``, either or both); if the task's person or role is
  no longer that, the move is refused as stale;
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
# What the caller says the task had when it was read, and the field each is compared with.
_EXPECTED = (("expected_assignee_user_id", "assignee_user_id"), ("expected_assignee_role", "assignee_role"))


async def ensure_indexes(db) -> None:
    """The materializer looks for planned carries of each template on every pass."""
    await db[COLLECTION].create_index([("carry_pending.template_id", 1), ("barn_id", 1)],
                                      name="task_reassignment_carry_pending",
                                      partialFilterExpression={"carry_pending": {"$exists": True}})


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


async def finish_move(db, engine, task_scope: Dict[str, Any], landed: Dict[str, Any]) -> Dict[str, Any]:
    """The move ``landed`` (as stamped on a task): record its event, then commit its record, each once.
    The event goes first, so a record is committed only once its event exists."""
    updated = await db.tasks.find_one(task_scope, {"_id": 0}) or {**task_scope}
    try:
        await engine.emit_event(
            tenant_id=task_scope.get("tenant_id"), event_type="task.reassigned", task=updated,
            actor_user_id=landed["reassigned_by"]["user_id"], event_id="ev_" + landed["id"],
            extra={"previous_assignee_user_id": landed["before"]["assignee_user_id"],
                   "previous_assignee_role": landed["before"]["assignee_role"], "reason": landed["reason"],
                   "reassigned_at": landed.get("reassigned_at"),  # when the reason was typed (owner T4)
                   "reassignment_id": landed["id"]})
    except DuplicateKeyError:
        pass  # a resend already recorded it
    row = {**landed, "state": "committed"}
    await db[COLLECTION].update_one({"_id": landed["id"]}, {"$set": {k: v for k, v in row.items() if k != "_id"}},
                                    upsert=True)
    return {"task": updated, "reassignment": view(row)}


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
        return await finish_move(db, engine, scope, landed)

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
        # A task held by a role has no person, so the person alone cannot show that its role changed.
        if any(name in data and (data[name] or None) != before[field] for name, field in _EXPECTED):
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

async def replace_occurrences(db, engine, *, old_template: Dict[str, Any], template: Dict[str, Any],
                              replaced: Dict[str, Any], tz, user: Dict[str, Any]) -> int:
    """A template edit's delete and re-make of its future occurrences, keeping reassignments.

    A reassignment changes who does a task, not what it is: the re-made occurrence takes the edit's
    time and content and keeps the reassigned person when it is in the same place (barn-local date
    and place that day, on a day with the same number of occurrences); otherwise the record says
    the edit superseded it. Every stamped occurrence's move is recorded before its task goes, a
    stamped task is deleted only while it carries the stamp that was read, and a move that lands on
    the new task first is never overwritten; a task reassigned while this runs is taken on the next
    round, so nothing is lost without a transaction."""
    from core import care_recurrence
    from task_engine import parse_iso
    tenant_id = replaced.get("tenant_id")
    made = 0
    made_ids: set = set()  # every task this edit made or carried onto, in any round
    for round_ in range(3):
        stamped = [r for r in await db.tasks.find({**replaced, "last_reassignment": {"$exists": True}},
                                                  {"_id": 0}).to_list(2000) if r["id"] not in made_ids]
        if round_ and not stamped:
            break
        for r in stamped:  # record any move that landed but was never finished, before its task goes
            landed = r["last_reassignment"]
            done = await db[COLLECTION].find_one({"_id": landed["id"]}, {"_id": 0, "state": 1})
            if not done or done.get("state") != "committed":
                await finish_move(db, engine, {"tenant_id": tenant_id, "barn_id": r["barn_id"], "id": r["id"]},
                                  landed)
        slots = care_recurrence.slots_for(old_template, [parse_iso(r["scheduled_at"]) for r in stamped], tz)
        to_carry = []
        if not round_:
            await db.tasks.delete_many({**replaced, "last_reassignment": {"$exists": False}})
        for r, slot in zip(stamped, slots):
            # Only the move now stamped on this task may carry from it: an older plan for it is dropped.
            await db[COLLECTION].update_many({"carry_pending.from_task_id": r["id"],
                                              "_id": {"$ne": r["last_reassignment"]["id"]}},
                                             {"$unset": {"carry_pending": ""}})
            # The carry is written down before the task goes, so a failure after the delete loses nothing.
            await db[COLLECTION].update_one({"_id": r["last_reassignment"]["id"]}, {"$set": {"carry_pending": {
                "template_id": replaced.get("template_id"), "from_task_id": r["id"], "slot": list(slot),
                "assignment": _assignment(r)}}})
            gone = await db.tasks.delete_many({**replaced, "id": r["id"],
                                               "last_reassignment.id": r["last_reassignment"]["id"]})
            if gone.deleted_count:
                to_carry.append((slot, r))
            else:
                await db[COLLECTION].update_one({"_id": r["last_reassignment"]["id"]}, {"$unset": {"carry_pending": ""}})
        before = {t["id"] for t in await db.tasks.find(
            {"tenant_id": tenant_id, "barn_id": replaced.get("barn_id"), "template_id": replaced.get("template_id")},
            {"_id": 0, "id": 1}).to_list(5000)}
        made += await engine.materialize_template(template)
        everything = await db.tasks.find(
            {"tenant_id": tenant_id, "barn_id": replaced.get("barn_id"), "template_id": replaced.get("template_id")},
            {"_id": 0, "id": 1}).to_list(5000)
        made_ids.update(t["id"] for t in everything if t["id"] not in before)
        # After the delete every unstamped replaceable task of the template is new, whoever made it
        # (this edit or a materialization that ran meanwhile).
        fresh = await db.tasks.find({**replaced, "last_reassignment": {"$exists": False}}, {"_id": 0}).to_list(2000)
        new_slots = care_recurrence.slots_for(template, [parse_iso(t["scheduled_at"]) for t in fresh], tz)
        by_slot = {slot: (count, t) for t, (slot, count) in zip(fresh, new_slots)}
        for (slot, count), old in to_carry:
            onto = await _carry(db, engine, old=old, match=by_slot.get(slot), count=count, user=user)
            if onto:
                made_ids.add(onto)  # carried here: never taken as a leftover in a later round
    return made


def _carry_source(record: Dict[str, Any]) -> Dict[str, Any]:
    """An old occurrence as a pending carry describes it, for a carry finished by a later edit."""
    plan = record["carry_pending"]
    landed = {k: v for k, v in record.items() if k not in ("_id", "carry_pending")}
    return {"id": plan["from_task_id"], **plan["assignment"], "last_reassignment": landed}


async def _carry(db, engine, *, old, match, count, user) -> Optional[str]:
    """Carry one old occurrence's reassignment onto its re-made task, or record that it ended.
    Safe to repeat: a carry that already landed is only finished, and the plan (carry_pending)
    is cleared in the same write that finishes or supersedes it."""
    landed = old["last_reassignment"]
    rid = landed["id"]
    stamp = datetime.now(timezone.utc).isoformat()
    done = await db.tasks.find_one({"barn_id": landed.get("barn_id"), "last_reassignment.id": rid,
                                    "id": {"$ne": old["id"]}}, {"_id": 0})
    if done is None and match and match[0] == count:
        new = match[1]
        carried = {**landed, "task_id": new["id"], "state": "committed"}
        moved = await db.tasks.update_one(
            {"tenant_id": new.get("tenant_id"), "barn_id": new.get("barn_id"), "id": new["id"],
             "last_reassignment": {"$exists": False}},
            {"$set": {**_assignment(old), "last_reassignment": carried, "updated_at": stamp}})
        if moved.matched_count:
            done = new
    if done is not None:  # its event first (once), then the record, which also clears the plan
        task = await db.tasks.find_one({"id": done["id"], "barn_id": done.get("barn_id")}, {"_id": 0})
        try:
            await engine.emit_event(
                tenant_id=done.get("tenant_id"), event_type="task.reassignment_carried", task=task,
                actor_user_id=user.get("id"), event_id=f"evc_{rid}_{done['id']}",
                extra={"reassignment_id": rid, "from_task_id": old["id"], "reason": landed.get("reason")})
        except DuplicateKeyError:
            pass
        await db[COLLECTION].update_one({"_id": rid}, {
            "$set": {"task_id": done["id"], "carried_at": stamp, "carried_from_task_id": old["id"]},
            "$unset": {"carry_pending": ""}})
        return done["id"]
    note = ("The template edit re-made this occurrence, and another reassignment took it first."
            if match and match[0] == count else
            "The template edit changed this day's occurrences; the reassignment ended.")
    await db[COLLECTION].update_one({"_id": rid}, {
        "$set": {"superseded_at": stamp, "superseded_by": "template_edit", "superseded_note": note},
        "$unset": {"carry_pending": ""}})
    return None


async def resolve_pending_carries(db, engine, template: Dict[str, Any], tz) -> List[str]:
    """Finish every carry a template edit planned but never finished (it failed after deleting the
    old task), against the template's current re-made occurrences. Run by every materialization, so
    the background materializer completes it without waiting for another edit."""
    from core import care_recurrence
    from task_engine import iso, now_utc, parse_iso
    records = await db[COLLECTION].find({"carry_pending.template_id": template["id"],
                                         "barn_id": template.get("barn_id")}, {"_id": 0}).to_list(500)
    if not records:
        return []
    alive = {t["id"] for t in await db.tasks.find(
        {"id": {"$in": [r["carry_pending"]["from_task_id"] for r in records]}}, {"_id": 0, "id": 1}).to_list(500)}
    records = [r for r in records if r["carry_pending"]["from_task_id"] not in alive]  # carried from its own stamp
    if not records:
        return []
    fresh = await db.tasks.find({"tenant_id": template.get("tenant_id"), "barn_id": template.get("barn_id"),
                                 "template_id": template["id"], "status": "scheduled",
                                 "scheduled_at": {"$gt": iso(now_utc())}, **care_recurrence.replaceable_filter(),
                                 "last_reassignment": {"$exists": False}}, {"_id": 0}).to_list(2000)
    slots = care_recurrence.slots_for(template, [parse_iso(t["scheduled_at"]) for t in fresh], tz)
    by_slot = {slot: (count, t) for t, (slot, count) in zip(fresh, slots)}
    carried = []
    for rec in records:
        slot, count = rec["carry_pending"]["slot"]
        onto = await _carry(db, engine, old=_carry_source(rec), match=by_slot.get(slot), count=count,
                            user={"id": (rec.get("reassigned_by") or {}).get("user_id")})
        if onto:
            carried.append(onto)
            by_slot.pop(slot, None)
    return carried
