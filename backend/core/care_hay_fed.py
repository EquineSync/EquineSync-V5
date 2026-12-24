"""One feeding a day, when one a changed hay instruction took off the plan is recorded all the same (FF-08-R003).

At 6:50 a change moves this morning's hay from 7:00 to 8:00. Someone at the stall still has the page that says 7:00:
they feed the horse and record it. That is what happened, so the record stands. The 8:00 feeding that replaced it must
then stop being work, or the horse is fed twice, and the day must have its hay again if the record was a mistake.

``settle`` runs after anything that changes whether a feeding counts as given: ``TaskEngine.complete_task``,
``void_completion`` and an outcome correction (core/care_task_outcomes.py), of the feeding taken off the plan or of
another one that day. It goes by what is stored for the day and not by what its caller did, so running it again leaves
every feeding as it is, and a resend puts right a day the first try left. A record and its feeding's status are two
writes: where a server stopped between them, or another request came between them, the records say what that status is,
and it is written. ``finish_withdrawal`` tells a withdrawal sent again which record its first try took.

* **Given** is one off the plan that stands recorded as completed. One skipped or refused gave no hay. A partial leaves
  the day's own feeding as work, as a partial on the plan leaves its feeding open (CARE_TASK_OUTCOMES_ENABLED).
* **What stops being work** is the instruction's own feeding for that day, unless someone started or recorded it: then
  both records stand, and it still stops if its own record is withdrawn later. Being given to a person, or having a
  note, does not keep it: the horse has been fed, and both are still on it if it comes back.
* **When nothing off the plan stands as given**, the day has the feeding the instruction plans now, at that version's
  time and with its hay. That is the one stood down, unless the hay was changed again meanwhile: such a change plans
  nothing on a day that was already given, so its feeding is planned here. When that change's own time had gone by
  that day, the one stood down comes back at its time. An instruction that ended plans none, and one a person moved
  past its end does not come back.
* One that comes back has the hay of the version in force at the time it stands at.
* It goes to the horse its template is on, and stays with whoever had it while they can still be given it.
* **One recorded before a change, whose record is withdrawn after it**, is what that change would have made of it: it
  gives way to the feeding planned now, is off the plan with an instruction that ended, and otherwise gets the new
  hay. The change left it alone only because it was recorded. One whose window was already open when that change was
  saved stays as it was.
* A feeding a person moved onto that day from another, or off it, is where they put it: it is left alone. Beside one
  moved there nothing new is planned, as a change plans nothing beside it either.
* The day's own feeding, once a person recorded it as skipped or refused, stays that: nothing takes its place.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

from pymongo import WriteConcern
from pymongo.errors import DuplicateKeyError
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


def outlived(row: Mapping[str, Any], due: Optional[str], made: Optional[str], saves: List[tuple]) -> bool:
    """Whether this is work that a change would have rewritten or taken off, had it not been recorded then: its window
    had not opened when the first change to take its time was saved. Never one a person moved.
    ``due``: when a feeding with this id is planned; ``made``: when its version was saved; ``saves``: every change and
    end since, as (when it was saved, its first day), oldest first."""
    at = w1.utc(row["scheduled_at"])
    if (row.get("status") not in WAITING or row.get("cancel_reason") or not row.get("window_start") or not made
            or not due or w1.utc(due) != at):
        return False
    first = next((w1.utc(saved) for saved, start in saves
                  if w1.utc(saved) > w1.utc(made) and w1.utc(start) <= at), None)
    return first is not None and w1.utc(row["window_start"]) > first


def recorded_status(row: Mapping[str, Any], records: List[Mapping[str, Any]]) -> str:
    """The status a feeding's records leave it with; ``records``: those of it that are not withdrawn. Its stored status
    is another write than its record, so a server that stopped between the two left them apart."""
    from core import care_task_outcomes as outcomes
    from task_engine import TaskEngine

    if row["status"] == "cancelled" and row.get("cancel_reason") not in change.OURS:
        return "cancelled"   # the barn's own cancellation, or a merge's
    closing = {TaskEngine._outcome_to_status(c.get("outcome")) for c in records if not c.get(outcomes.PROGRESS_FIELD)}
    if closing:
        return "completed" if "completed" in closing else "skipped"
    if records:
        return change.settled(row, outcomes.OPEN_STATUS)
    if row["status"] in {"completed", "skipped", outcomes.OPEN_STATUS}:   # only a record says so, and it was withdrawn
        return change.settled(row, TaskEngine._derive_status({**row, "status": "scheduled"}))
    return row["status"]


def decide(rows: List[Dict[str, Any]], own: set, planned: Optional[str], row: Optional[Dict[str, Any]], *,
           old: Optional[Dict[str, Any]] = None, over: frozenset = frozenset(), taken: bool = False) -> tuple:
    """(what was given off the plan or None, [(how, feeding)]): what has to change on that day, in order.
    ``rows``: every feeding standing on the day; ``own``: the ids any version planned for it; ``planned``: the id the
    instruction plans for it now, None for none; ``row``: that feeding, wherever it stands; ``old``: one of ``rows``
    that ``outlived`` its version; ``over``: the ids of those at a time the instruction no longer has, since it ended;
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
        elif any(r is row for r in rows) and change.off_the_plan(row) and row["_id"] not in over and (
                row["cancel_reason"] == change.FED_REASON or not standing):
            steps = [("back", row)]
    if old:
        return None, [("replace", old), *steps] if steps or standing or old["_id"] in over else [("renew", old)]
    if not steps and not standing and row is None:
        # Nothing can be planned: a change's time had gone by that day. The day still has the one stood down for it.
        last = next((r for r in reversed(rows) if r["_id"] in own - over and change.off_the_plan(r)
                     and r["cancel_reason"] == change.FED_REASON), None)
        steps = [("back", last)] if last else []
    return None, steps


async def _standing(db, barn_id: str, task_ids: List[str], session=None) -> List[Dict[str, Any]]:
    """The records of those feedings that are not withdrawn."""
    from core import care_task_outcomes as outcomes
    return await db.task_completions.find(
        {"barn_id": barn_id, "task_id": {"$in": task_ids}, "voided": {"$ne": True}},
        {"_id": 0, "task_id": 1, "outcome": 1, outcomes.PROGRESS_FIELD: 1}, session=session).to_list(None)


async def settle(db, task: Mapping[str, Any], *, actor_id: Optional[str]) -> bool:
    """Put that feeding's day right, and say whether anything had to change. Called by whoever wrote one of its records
    or its status, after both. Nothing for any task but a feeding of a hay instruction, nor for one on the plan whose
    status is what its records say: most of what is recorded."""
    if not change.follows(task):
        return False
    scope = {"tenant_id": w1.TENANT, "barn_id": task["barn_id"], w1.MARKER: task[w1.MARKER]}
    # Read again: a change, or another person's record or withdrawal, may have come between this one's writes, and a
    # first try may have stopped between them.
    row = await db.tasks.find_one({**scope, "id": task["id"]}, {"_id": 0})
    if not row or (row["status"] not in WAITING and row.get("cancel_reason") not in change.OURS
                   and recorded_status(row, await _standing(db, task["barn_id"], [task["id"]])) == row["status"]):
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


async def tell_withdrawn(engine, task: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """Write the event of a feeding's withdrawn record, which the owners' counts leave it out by, and say whether that
    was still to do. Its id is the record's: one request can begin a withdrawal and another finish it, or both can."""
    try:
        await engine.emit_event(tenant_id=w1.TENANT, event_type="task.voided", task=task,
                                actor_user_id=record["voided_by_user_id"], event_id=f"evt_voided_{record['id']}",
                                extra={"reason": record["voided_reason"], "voided_completion_id": record["id"]})
        return True
    except DuplicateKeyError:
        return False


async def finish_withdrawal(engine, task: Mapping[str, Any], *, actor_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """For a withdrawal that finds nothing closing ``task``: the record a first try withdrew before it stopped, now that
    the feeding's day is put right and its event written. None when there was nothing to finish, or when something was
    recorded or corrected since the last one withdrawn: a part that still stands is what is asked for then."""
    if not change.follows(task):
        return None
    records = await engine.db.task_completions.find(
        {"barn_id": task["barn_id"], "task_id": task["id"]}, {"_id": 0}).to_list(None)
    changed = await settle(engine.db, task, actor_id=actor_id)
    # A second person's record, kept as a double, was never withdrawn: it has no such time.
    last = max((r for r in records if r.get("voided_at")), key=lambda r: w1.utc(r["voided_at"]), default=None)
    since = last and any(w1.utc(r.get("corrected_at") or r["server_received_at"]) > w1.utc(last["voided_at"])
                         for r in records if not r.get("voided"))
    if not last or since:
        return None
    whole = await engine.db.tasks.find_one({"barn_id": task["barn_id"], "id": task["id"]}, {"_id": 0})
    return last if await tell_withdrawn(engine, whole or task, last) or changed else None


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
    clock, at = ZoneInfo(mine["zone"]), w1.utc(row["scheduled_at"])
    day = at.astimezone(clock).date()
    times = {name: _planned_at(v, day) for name, v in versions.items()}
    ids = {name: w1._id("occurrence", [w1.TENANT, scope["barn_id"], template["id"], due])
           for name, due in times.items() if due}
    dues = {ids[name]: due for name, due in times.items() if due}
    near = {"$gte": w1.stamp(at - timedelta(days=2)), "$lt": w1.stamp(at + timedelta(days=2))}   # however it is written
    read = await db.tasks.find({**scope, "template_id": template["id"], "$or": [
        {"scheduled_at": near}, {"_id": {"$in": sorted(dues)}}]}, session=session).to_list(None)
    rows = sorted((r for r in read if w1.utc(r["scheduled_at"]).astimezone(clock).date() == day),
                  key=lambda r: w1.utc(r["scheduled_at"]))
    records = await _standing(db, scope["barn_id"], [r["id"] for r in rows], session)
    unsaid = 0
    for feeding in rows:
        status = recorded_status(feeding, [c for c in records if c["task_id"] == feeding["id"]])
        if status != feeding["status"]:   # written, so that the next change and every list go by it too
            feeding["status"], unsaid = status, unsaid + 1
            await db.tasks.update_one({"_id": feeding["_id"]}, {"$set": {"status": status, "updated_at": now}},
                                      session=session)
    selection = await db.care_instruction_selections.find_one(scope, session=session) or {}
    intervals = selection.get("intervals") or []

    def in_force(feeding) -> Optional[str]:
        """The version whose days hold the time that feeding stands at."""
        when = w1.utc(feeding["scheduled_at"])
        return next((i["version_id"] for i in intervals if w1.utc(i["from"]) <= when < w1.utc(i["until"])), None)
    proofs = await db.care_assignment_proofs.find(scope, {"_id": 0, "created_at": 1, "result.effective_from": 1},
                                                  session=session).to_list(None)
    saves = sorted((p["created_at"], p["result"]["effective_from"]) for p in proofs
                   if (p.get("result") or {}).get("effective_from"))
    old = next((r for r in rows if outlived(r, dues.get(r["_id"]), (versions.get(r.get("instruction_version_id")) or {})
                                            .get("created_at"), saves)), None)
    name = planned_now(intervals, times)
    planned = ids.get(name)
    given, steps = decide(
        rows, set(dues), planned, next((r for r in read if r["_id"] == planned), None), old=old,
        over=frozenset(r["_id"] for r in rows if not in_force(r)),
        taken=bool(name) and any(w1.utc(r["scheduled_at"]) == w1.utc(times[name]) for r in rows))
    horse_id = template["feed_horse_id"]
    for how, moved in steps:
        by = name if how in {"create", "replace"} and name else in_force(moved) or name
        version = versions.get(by)
        if how == "create":
            tasks, events = TaskEngine.build_w1_hay_occurrences(
                {**version, "horse_id": horse_id, "template_id": template["id"], "version_id": by,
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
            fields.update(status="cancelled", cancel_reason=change.CANCEL_REASON if by else change.END_REASON,
                          **({"superseded_by_version_id": by} if by else {}))
        else:
            fields["linked_horse_ids"] = [horse_id]
            if by != moved.get("instruction_version_id"):   # else it has that hay, and whatever staff wrote on it
                fields.update(change.terms(version, by, version["plan_digest"], moved["scheduled_at"]))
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
    return bool(steps or unsaid)
