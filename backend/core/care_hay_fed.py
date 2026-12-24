"""One feeding a day, when one a changed hay instruction took off the plan is recorded all the same (FF-08-R003).

At 6:50 a change moves this morning's hay from 7:00 to 8:00. Someone at the stall still has the page that says 7:00:
they feed the horse and record it. That is what happened, so the record stands. The 8:00 feeding that replaced it must
then stop being work, or the horse is fed twice, and the day must have its hay again if the record was a mistake.

``settle`` runs after anything that changes whether a feeding counts as given: ``TaskEngine.complete_task``,
``void_completion`` and an outcome correction (core/care_task_outcomes.py), of the feeding taken off the plan or of
another one that day. It goes by what is stored for the day and not by what its caller did, so running it again changes
nothing, and a resend puts right a day the first try left. A feeding with a record that stands is what the record says,
even when the server stopped before its status did.

* **Given** is one off the plan that stands recorded as completed. One skipped or refused gave no hay. A partial leaves
  the day's own feeding as work, as a partial on the plan leaves its feeding open (CARE_TASK_OUTCOMES_ENABLED).
* **What stops being work** is the instruction's own feeding for that day, unless someone started or recorded it: then
  both records stand, and it still stops if its own record is withdrawn later. Being given to a person, or having a
  note, does not keep it: the horse has been fed, and both are still on it if it comes back.
* **When nothing off the plan stands as given**, the day has the feeding the instruction plans now, at that version's
  time and with its hay. That is the one stood down, unless the hay was changed again meanwhile: such a change plans
  nothing on a day that was already given, so its feeding is planned here. An instruction that ended plans none.
* It goes to the horse its template is on, and stays with whoever had it while they can still be given it.
* **One recorded before a change, whose record is withdrawn after it**, is what that change would have made of it: it
  gets the new hay, or gives way to the feeding planned now, or is off the plan with an instruction that ended. The
  change left it alone only because it was recorded. One that was already open then stays as it was, and so does one
  with nothing to take its place that day.
* A feeding a person moved onto that day from another, or off it, is where they put it: it is left alone. Beside one
  moved there nothing new is planned, as a change plans nothing beside it either.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

from pymongo import WriteConcern
from pymongo.read_concern import ReadConcern

from core import care_hay_change as change
from core import care_instruction_versions as w1

_log = logging.getLogger(__name__)
WAITING = frozenset({"scheduled", "due", "overdue"})   # to do, and not started; a withdrawn record stores the last two


def _planned_at(version: Mapping[str, Any], day: date) -> Optional[str]:
    """When this version's hay is due that day."""
    start = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(version["zone"]))
    first, last = w1.stamp(start), w1.stamp(start + timedelta(days=1))
    try:
        due = w1.due_instants(SimpleNamespace(effective_from=first, as_of=first, effective_until=last, horizon=last,
                                              zone=version["zone"], local_time=version["local_time"]))
    except w1.CareAssignmentHeld:   # that clock time doesn't happen, or happens twice, that day: it was never planned
        return None
    return due[0] if due else None


def planned_now(intervals: List[Mapping[str, Any]], times: Mapping[str, Optional[str]]) -> Optional[str]:
    """The version whose own time that day is on its own days: the newest one, if a change came between two times.
    ``times``: when each version's hay is due that day."""
    found = None
    for interval in sorted(intervals, key=lambda i: w1.utc(i["from"])):
        at = times.get(interval["version_id"])
        if at and w1.utc(interval["from"]) <= w1.utc(at) < w1.utc(interval["until"]):
            found = interval["version_id"]
    return found


def outlived(row: Mapping[str, Any], intervals: List[Mapping[str, Any]], times: Mapping[str, Optional[str]]) -> bool:
    """Whether this is work of a version that no longer had its time when it came, and whose window had not opened when
    that version was replaced: the change left it alone only because it was recorded then. Never one a person moved."""
    name, at = row.get("instruction_version_id"), w1.utc(row["scheduled_at"])
    if (row.get("status") not in WAITING or row.get("cancel_reason") or not row.get("window_start")
            or not times.get(name) or w1.utc(times[name]) != at):
        return False
    until = max((w1.utc(i["until"]) for i in intervals if i["version_id"] == name), default=None)
    return until is None or until <= at and w1.utc(row["window_start"]) > until


def decide(rows: List[Dict[str, Any]], own: set, planned: Optional[str], row: Optional[Dict[str, Any]], *,
           old: Optional[Dict[str, Any]] = None, ended: bool = False, taken: bool = False) -> tuple:
    """(what was given off the plan or None, [(how, feeding)]): what has to change on that day, in order.
    ``rows``: every feeding standing on the day; ``own``: the ids any version planned for it; ``planned``: the id the
    instruction plans for it now, None for none; ``row``: that feeding, wherever it stands; ``old``: one of ``rows``
    that ``outlived`` its version; ``ended``: whether the instruction no longer has that one's time at all;
    ``taken``: whether another feeding, off the plan too, is at the planned time."""
    given = next((r for r in rows if r.get("status") == "completed" and r.get("cancel_reason") in change.OURS), None)
    if given:
        down = next((r for r in rows if r["_id"] in own and r.get("status") in WAITING), None)
        return given, [("down", down)] if down else []
    if old and old["_id"] == planned:
        return None, [("renew", old)]
    standing = {r["_id"] for r in rows if r is not old and not change.fed_nobody(r)}
    steps: List[tuple] = []
    if planned is not None and not own & standing:
        if row is None:
            steps = [] if standing or taken else [("create", None)]
        # The one stood down was there beside whatever a person moved here. Any other was replaced or passed over by a
        # change, which plans nothing beside a feeding moved here.
        elif any(r is row for r in rows) and change.off_the_plan(row) and (
                row["cancel_reason"] == change.FED_REASON or not standing):
            steps = [("back", row)]
    if old and (steps or standing or ended):   # never leaves the day with none, unless the instruction ended
        steps.insert(0, ("replace", old))
    return None, steps


def _near(row: Mapping[str, Any]) -> Dict[str, str]:
    """Every feeding that could be on the same day, however its time is written."""
    at = w1.utc(row["scheduled_at"])
    return {"$gte": w1.stamp(at - timedelta(days=2)), "$lt": w1.stamp(at + timedelta(days=2))}


async def settle(db, task: Mapping[str, Any], *, actor_id: Optional[str]) -> bool:
    """Put that feeding's day right, and say whether anything had to change. Nothing for any task but a feeding of a hay
    instruction that a change took off the plan, that is work again, or that is near one given off the plan."""
    if not isinstance(task.get(w1.MARKER), str):
        return False
    scope = {"tenant_id": w1.TENANT, "barn_id": task["barn_id"], w1.MARKER: task[w1.MARKER]}
    # Read again: a change may have taken it off the plan while it was being recorded.
    row = await db.tasks.find_one({**scope, "id": task["id"]}, {"_id": 0, "status": 1, "cancel_reason": 1,
                                                                "template_id": 1, "scheduled_at": 1})
    if not row or not row.get("template_id"):
        return False
    if row.get("status") not in WAITING and row.get("cancel_reason") not in change.OURS and not await db.tasks.find_one(
            {**scope, "template_id": row["template_id"], "scheduled_at": _near(row), "status": "completed",
             "cancel_reason": {"$in": sorted(change.OURS)}}, {"_id": 1}):
        return False

    async def apply(session):
        return await _settle_once(db, scope, task["id"], actor_id, session)
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except Exception:
        # The record is stored and stands. It is still an error, because sending it again is what puts the day right.
        _log.exception("care_hay_fed: a day's feedings were not put right after task %s was recorded", task["id"])
        raise


async def _settle_once(db, scope: Dict[str, Any], task_id: str, actor_id: Optional[str], session) -> bool:
    from core import care_task_outcomes as outcomes
    from task_engine import TaskEngine

    now = w1.stamp(datetime.now(timezone.utc))
    row = await db.tasks.find_one({**scope, "id": task_id}, session=session) or {}
    # Written, not only read: every change of this instruction writes its template too, so one saved at this moment
    # and this can't both go by the day as it was.
    template = await db.task_templates.find_one_and_update(
        {**scope, "id": row.get("template_id")}, {"$set": {"updated_at": now}}, session=session)
    versions = {v["id"]: v for v in await db.care_instruction_versions.find(scope, session=session).to_list(None)}
    mine = versions.get(row.get("instruction_version_id"))
    if not template or not mine:
        return False
    clock = ZoneInfo(mine["zone"])
    day = w1.utc(row["scheduled_at"]).astimezone(clock).date()
    times = {name: _planned_at(v, day) for name, v in versions.items()}
    ids = {name: w1._id("occurrence", [w1.TENANT, scope["barn_id"], template["id"], at])
           for name, at in times.items() if at}
    read = await db.tasks.find({**scope, "template_id": template["id"], "$or": [
        {"scheduled_at": _near(row)}, {"_id": {"$in": sorted(set(ids.values()))}}]}, session=session).to_list(None)
    records = await db.task_completions.find(
        {"barn_id": scope["barn_id"], "task_id": {"$in": [r["id"] for r in read]}, "voided": {"$ne": True},
         **outcomes.canonical_filter()}, {"_id": 0, "task_id": 1, "outcome": 1}, session=session).to_list(None)
    says = {c["task_id"]: TaskEngine._outcome_to_status(c.get("outcome")) for c in records}
    read = [{**r, "status": says.get(r["id"], r.get("status"))} for r in read]
    rows = sorted((r for r in read if w1.utc(r["scheduled_at"]).astimezone(clock).date() == day),
                  key=lambda r: w1.utc(r["scheduled_at"]))
    selection = await db.care_instruction_selections.find_one(scope, session=session) or {}
    intervals = selection.get("intervals") or []
    name = planned_now(intervals, times)
    version, planned = versions.get(name), ids.get(name)
    old = next((r for r in rows if outlived(r, intervals, times)), None)
    given, steps = decide(
        rows, set(ids.values()), planned, next((r for r in read if r["_id"] == planned), None), old=old,
        ended=bool(old) and not any(w1.utc(i["from"]) <= w1.utc(old["scheduled_at"]) < w1.utc(i["until"])
                                    for i in intervals),
        taken=bool(name) and any(w1.utc(r["scheduled_at"]) == w1.utc(times[name]) for r in rows))
    horse_id = template["feed_horse_id"]
    for how, moved in steps:
        if how == "create":
            tasks, events = TaskEngine.build_w1_hay_occurrences(
                {**version, "horse_id": horse_id, "template_id": template["id"], "version_id": name,
                 "binding_id": scope[w1.MARKER], "occurrences": [times[name]], "occurrence_keys": [planned]},
                version["plan_digest"], staged_at=now)
            await db.tasks.insert_one(tasks[0], session=session)
            await db.task_events.insert_one({**events[0], "actor_user_id": actor_id}, session=session)
            continue
        fields: Dict[str, Any] = {"updated_at": now}
        gone: Dict[str, str] = {}
        if how == "down":
            fields.update(status="cancelled", cancel_reason=change.FED_REASON)
        elif how == "replace":
            fields.update(status="cancelled", cancel_reason=change.CANCEL_REASON if name else change.END_REASON,
                          **({"superseded_by_version_id": name} if name else {}))
        else:
            fields.update(change.terms(version, name, version["plan_digest"], moved["scheduled_at"]),
                          linked_horse_ids=[horse_id])
        if how == "back":
            started = await db.task_completions.find_one(
                {"task_id": moved["id"], "barn_id": scope["barn_id"], "voided": {"$ne": True},
                 outcomes.PROGRESS_FIELD: True}, {"_id": 1}, session=session)
            horse = await db.horses.find_one({"id": horse_id, "barn_id": scope["barn_id"]}, session=session)
            fields["status"] = outcomes.OPEN_STATUS if started else "scheduled"
            gone = {"cancel_reason": "", "superseded_by_version_id": ""}
            person = moved.get("assignee_user_id")
            if person and person not in await change.can_act(db, scope["barn_id"], horse, [moved], session):
                fields["assignee_user_id"] = None
        await db.tasks.update_one({"_id": moved["_id"]}, {"$set": fields, **({"$unset": gone} if gone else {})},
                                  session=session)
        event_id = "ev_" + uuid.uuid4().hex
        await db.task_events.insert_one({
            "_id": event_id, "id": event_id, "tenant_id": w1.TENANT, "barn_id": scope["barn_id"],
            "event_type": change.EVENT_TYPE, "task_id": moved["id"], "category": change.EVENT_CATEGORY,
            "subject_horse_ids": [horse_id], "location_id": None, "actor_user_id": actor_id, "occurred_at": now,
            "payload_snapshot": {"status": fields.get("status", moved["status"]),
                                 "given_task_id": (given or {}).get("id")}}, session=session)
    return bool(steps)
