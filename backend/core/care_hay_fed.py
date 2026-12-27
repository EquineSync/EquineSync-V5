"""One feeding a day, when one a changed hay instruction took off the plan is recorded all the same (FF-08-R003).

At 6:50 a change moves this morning's hay from 7:00 to 8:00. Someone at the stall still has the page that says 7:00:
they feed the horse and record it. That is what happened, so the record stands. The 8:00 feeding that replaced it must
then stop being work, or the horse is fed twice, and the day must have its hay again if the record was a mistake.

``settle`` runs after anything that changes whether a feeding counts as given: ``TaskEngine.complete_task``,
``void_completion`` and an outcome correction (core/care_task_outcomes.py), of the feeding taken off the plan or of
another one that day. It goes by what is stored for the day and not by what its caller did, so running it again leaves
every feeding as it is, and a resend puts right a day the first try left. A record and its feeding's status are two
writes: where a server stopped between them, or another request came between them, the records say what that status is,
and it is written.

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
* One that comes back has the hay of the version in force at the time it stands at, but for one a change took and left
  with the hay it had, since staff had written on it.
* It goes to the horse its template is on, and stays with whoever had it while they can still be given it.
* **One recorded before a change, whose record is withdrawn after it**, is what that change would have made of it: it
  gives way to the feeding planned now, is off the plan with an instruction that ended, and otherwise gets the new
  hay. The change left it alone only because it was recorded. One whose window was already open when that change was
  saved stays as it was.
* A feeding a person moved onto that day from another, or off it, is where they put it: it is left alone. Beside one
  moved there nothing new is planned, as a change plans nothing beside it either. Once a change has taken such a one as
  that day's own, it is that day's own here too, though it keeps the id of the day it was moved from.
* A day is one of the clock a change brought with it, from its first day on (``day_clock``), as it is for the change.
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
STOPPED_FOR = timedelta(days=7)   # how far back the sweep looks for what to finish (finish_stopped)


def _due(version: Mapping[str, Any], start: datetime, end: datetime) -> List[str]:
    """When this version's hay is due between two moments, by its own clock. It is asked a day at a time: on one where
    that clock time doesn't happen, or happens twice, none was ever planned, and the days beside it keep theirs."""
    clock = ZoneInfo(version["zone"])
    day, due = start.astimezone(clock).date(), []
    while (first := w1.stamp(datetime(day.year, day.month, day.day, tzinfo=clock))) < w1.stamp(end):
        day += timedelta(days=1)
        last = w1.stamp(datetime(day.year, day.month, day.day, tzinfo=clock))
        try:
            due += w1.due_instants(SimpleNamespace(effective_from=first, as_of=first, effective_until=last,
                                                   horizon=last, zone=version["zone"], local_time=version["local_time"]))
        except w1.CareAssignmentHeld:
            continue
    return [when for when in due if start <= w1.utc(when) < end]


def _planned_on(version: Mapping[str, Any], day: date, clock: ZoneInfo) -> List[str]:
    """When this version's hay is due on that day of a clock, which may be another version's."""
    midnight = datetime(day.year, day.month, day.day, tzinfo=clock)
    return _due(version, midnight, midnight + timedelta(days=1))


def day_clock(intervals: List[Mapping[str, Any]], versions: Mapping[str, Any], at: datetime) -> Optional[ZoneInfo]:
    """The clock that says which day a moment is on: that of the newest version whose first day had begun, since a
    change groups the whole of its first day by its own (care_hay_change.replan). Before any, the first one's."""
    found = None
    for interval in sorted((i for i in intervals if i["version_id"] in versions), key=lambda i: w1.utc(i["from"])):
        clock = ZoneInfo(versions[interval["version_id"]]["zone"])
        midnight = w1.utc(interval["from"]).astimezone(clock).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
        if found is None or midnight <= at:
            found = clock
    return found


async def still_planned(db, *, barn_id: str, binding_id: str, now: datetime, session=None) -> bool:
    """Whether a hay instruction has a time still to come: one that ending it now would take off the plan. It goes by
    the days the instruction is in force, not by its feedings: one stood down, given ahead or never made, as its day
    was already given, can be work again once a record is withdrawn."""
    scope = {"tenant_id": w1.TENANT, "barn_id": barn_id, w1.MARKER: binding_id}
    selection = await db.care_instruction_selections.find_one(scope, session=session) or {}
    versions = {v["id"]: v for v in await db.care_instruction_versions.find(scope, session=session).to_list(None)}
    return any(_due(versions[i["version_id"]], max(w1.utc(i["from"]), now), w1.utc(i["until"]))
               for i in selection.get("intervals") or [] if i["version_id"] in versions)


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
    had not opened when the first change to take its time was saved. Never one a person moved, but for one a change
    took since as that day's own.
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
    ``rows``: every feeding standing on the day; ``own``: the ids of its own, those any version planned for it or a
    change took as its own; ``planned``: the id the instruction plans for it now, or that of ``old`` when it stands at
    that time, None for none; ``row``: that feeding, wherever it stands, or else the one a change took off at that time;
    ``old``: one of ``rows`` that ``outlived`` its version; ``over``: the ids of those at a time the instruction no
    longer has, since it ended;
    ``taken``: whether any feeding, off the plan too, is at the planned time."""
    given = next((r for r in rows if r.get("status") == "completed" and r.get("cancel_reason") in change.OURS), None)
    if given:
        # Every one: a day can have two of its own, one already open when a change came and one that change took.
        return given, [("down", r) for r in rows if r["_id"] in own and r.get("status") in WAITING]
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
    if not steps and not standing and all(r is not row for r in rows):
        # Nothing can be planned: a change's time had gone by that day, or its feeding is where a person moved it, on
        # another day. The day still has the one stood down for it.
        last = next((r for r in reversed(rows) if r["_id"] in own - over and change.off_the_plan(r)
                     and r["cancel_reason"] == change.FED_REASON), None)
        steps = [("back", last)] if last else []
    return None, steps


def _scope(task: Mapping[str, Any]) -> Dict[str, Any]:
    return {"tenant_id": w1.TENANT, "barn_id": task["barn_id"], w1.MARKER: task[w1.MARKER]}


async def settle_day(db, task: Mapping[str, Any], session) -> None:
    """Put that feeding's day right in the caller's transaction, for a caller who recorded nothing: the missed-care
    sweep, which may come before the request that did has got that far, or after it stopped."""
    await _settle_once(db, _scope(task), task["id"], None, session)


async def settle(engine, task: Mapping[str, Any], *, actor_id: Optional[str]) -> Optional[str]:
    """Put that feeding's day right, then write the event of each withdrawal of its records that has none. Called once
    one of its records, or its status, is written, and by a request that may be a resend, whose first try stopped on the
    way. Nothing for any task but a feeding of a hay instruction. The day is left alone when the feeding is on the plan
    and recorded, and its status is what its records say: most of what is recorded.

    The event is the last thing a withdrawal writes, so one without it was never finished. The answer is the id of the
    record such a one took, or None."""
    if not change.follows(task):
        return None
    db, scope = engine.db, _scope(task)
    records = await db.task_completions.find(
        {"barn_id": task["barn_id"], "task_id": task["id"]}, {"_id": 0}).to_list(None)
    withdrawn = [r for r in records if r.get("voided_by_user_id")]   # one kept as a double was voided by nobody
    # By the record each names: an event written before this rule has a random id. And now, not once the day is right:
    # if another request finishes the same withdrawal meanwhile, this one was still about it, and says so.
    told = {e["payload_snapshot"]["voided_completion_id"] for e in await db.task_events.find(
        {"tenant_id": w1.TENANT, "event_type": "task.voided", "task_id": task["id"],
         "payload_snapshot.voided_completion_id": {"$in": [r["id"] for r in withdrawn]}},
        {"_id": 0, "payload_snapshot.voided_completion_id": 1}).to_list(None)} if withdrawn else set()
    # Read again: a change, or another person's record or withdrawal, may have come between this one's writes.
    row = await db.tasks.find_one({**scope, "id": task["id"]}, {"_id": 0})
    if not row:
        return None

    async def apply(session):
        return await _settle_once(db, scope, task["id"], actor_id, session)
    if (row["status"] in WAITING or row.get("cancel_reason") in change.OURS
            or recorded_status(row, [r for r in records if not r.get("voided")]) != row["status"]):
        try:
            async with await db.client.start_session() as session:
                await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                               write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except Exception:
            # What was written stands. It is still an error, because sending it again puts the day right.
            _log.exception("care_hay_fed: a day's feedings were not put right after task %s was recorded", task["id"])
            raise
    finished = None
    for record in withdrawn:
        if record["id"] not in told:
            await _tell_withdrawn(engine, row, record)
            finished = record["id"]
    return finished


async def finish_stopped(db, *, tenant_id: str, now: datetime, barn_id: Optional[str] = None) -> List[Exception]:
    """Put right every day left as it was by a record, a withdrawal or a correction that stopped on the way (G-142), and
    write the event of such a withdrawal. The missed-care sweep calls this before it looks for what is owed: a feeding
    brought back late may be missed by then. It goes over the hay feedings due in the last ``STOPPED_FOR`` and the next
    two days, since one can be recorded ahead. What a record or a correction writes last, its own event among it, waits for
    that request to be sent again.

    Returns what failed: left for the next sweep, and it stops no other."""
    from task_engine import TaskEngine

    barns: Dict[str, Dict[str, Any]] = {}
    for feeding in await db.tasks.find({
            "tenant_id": tenant_id, w1.MARKER: {"$type": "string"},   # as its index has it (care_w1_activation)
            "scheduled_at": {"$gte": w1.stamp(now - STOPPED_FOR), "$lt": w1.stamp(now + timedelta(days=2))},
            **({"barn_id": barn_id} if barn_id is not None else {})}, {"_id": 0, "payload": 0}).to_list(None):
        barns.setdefault(feeding["barn_id"], {})[feeding["id"]] = feeding
    failures: List[Exception] = []
    for barn, feedings in barns.items():
        try:
            stopped = await _may_have_stopped(db, tenant_id, barn, feedings)
        except Exception as error:
            _log.exception("care_hay_fed: what stopped in barn %s was not read", barn)
            failures.append(error)
            continue
        for task_id, person in stopped.items():
            feeding = feedings[task_id]
            try:
                # Only a withdrawal without its event is sure. Any other day is read first, so none is written again.
                if person or await _settle_once(db, _scope(feeding), task_id, None, None, True):
                    await settle(TaskEngine(db), feeding, actor_id=person)
            except Exception as error:   # logged where it failed
                failures.append(error)
    return failures


async def _may_have_stopped(db, tenant_id: str, barn_id: str, feedings: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The feedings of one barn whose day may not be right, by what is stored of them, each with who withdrew its record
    when that withdrawal has no event, which is the last thing it writes. The others are those

    * whose status is not what their records say;
    * recorded as given though a change had taken them off the plan: another may still be on it;
    * stood down for one that no longer counts as given."""
    from core import care_task_outcomes as outcomes
    from task_engine import TaskEngine

    here = {"tenant_id": tenant_id, "barn_id": barn_id}
    down = [i for i, f in feedings.items() if f["status"] == "cancelled" and f.get("cancel_reason") == change.FED_REASON]
    given = {e["task_id"]: e["payload_snapshot"]["given_task_id"] for e in await db.task_events.find(
        {**here, "event_type": change.EVENT_TYPE, "task_id": {"$in": down}, "payload_snapshot.status": "cancelled"},
        {"_id": 0, "task_id": 1, "occurred_at": 1, "payload_snapshot": 1}
    ).sort("occurred_at", 1).to_list(None)} if down else {}   # the last that stood it down
    records: Dict[str, List[Dict[str, Any]]] = {}
    for record in await db.task_completions.find(
            {**here, "task_id": {"$in": sorted({*feedings, *given.values()} - {None})}},
            {"_id": 0, "id": 1, "task_id": 1, "voided": 1, "voided_by_user_id": 1, "outcome": 1,
             outcomes.PROGRESS_FIELD: 1}).to_list(None):
        records.setdefault(record["task_id"], []).append(record)
    live = {i: [r for r in rows if not r.get("voided")] for i, rows in records.items()}
    fed = {i for i, rows in live.items() if any(
        not r.get(outcomes.PROGRESS_FIELD) and TaskEngine._outcome_to_status(r.get("outcome")) == "completed"
        for r in rows)}
    found: Dict[str, Optional[str]] = {i: None for i, f in feedings.items() if (
        i in fed and f.get("cancel_reason") in change.OURS or i in given and given[i] not in fed
        or recorded_status(f, live.get(i, [])) != f["status"])}
    # One kept as a double was voided by nobody, and has no event (settle).
    withdrawn = {r["id"]: r for i in feedings for r in records.get(i, ()) if r.get("voided_by_user_id")}
    told = {e["payload_snapshot"]["voided_completion_id"] for e in await db.task_events.find(
        {**here, "event_type": "task.voided", "task_id": {"$in": sorted({r["task_id"] for r in withdrawn.values()})},
         "payload_snapshot.voided_completion_id": {"$in": sorted(withdrawn)}},
        {"_id": 0, "payload_snapshot.voided_completion_id": 1}).to_list(None)} if withdrawn else set()
    found.update({r["task_id"]: r["voided_by_user_id"] for i, r in withdrawn.items() if i not in told})
    return found


async def _tell_withdrawn(engine, feeding: Mapping[str, Any], record: Mapping[str, Any]) -> None:
    """Write the event of a withdrawn record, which the owners' counts leave it out by. The id is the record's, as any
    other task's is (G-102): one request can begin a withdrawal and another finish it, or two finish it at once."""
    from task_engine import void_event_id
    try:
        await engine.emit_event(tenant_id=w1.TENANT, event_type="task.voided", task=feeding,
                                actor_user_id=record["voided_by_user_id"], event_id=void_event_id(record["id"]),
                                extra={"reason": record["voided_reason"], "voided_completion_id": record["id"]})
    except DuplicateKeyError:
        pass   # the other one has written it


async def _settle_once(db, scope: Dict[str, Any], task_id: str, actor_id: Optional[str], session,
                       look: bool = False) -> Optional[bool]:
    """Put right the day that feeding is on. ``look``: write nothing, and say whether there is anything to write."""
    from core import care_task_outcomes as outcomes
    from task_engine import TaskEngine

    now = w1.stamp(datetime.now(timezone.utc))
    row = await db.tasks.find_one({**scope, "id": task_id}, session=session) or {}
    # Written, not only read: every change of this instruction writes its template too, so one saved at this moment
    # and this can't both go by the day as it was.
    its_template = {**scope, "id": row.get("template_id")}
    template = await (db.task_templates.find_one(its_template) if look else db.task_templates.find_one_and_update(
        its_template, {"$set": {"updated_at": now}}, session=session))
    versions = {v["id"]: v for v in await db.care_instruction_versions.find(scope, session=session).to_list(None)}
    mine = versions.get(row.get("instruction_version_id"))
    if not template or not mine:
        return None
    selection = await db.care_instruction_selections.find_one(scope, session=session) or {}
    intervals = selection.get("intervals") or []

    def key(due: str) -> str:
        """The id of a feeding planned at that time."""
        return w1._id("occurrence", [w1.TENANT, scope["barn_id"], template["id"], due])
    at = w1.utc(row["scheduled_at"])
    clock = day_clock(intervals, versions, at) or ZoneInfo(mine["zone"])   # one ended before it began has no days
    day = at.astimezone(clock).date()
    due = {name: _planned_on(v, day, clock) for name, v in versions.items()}
    dues = {key(when): when for times in due.values() for when in times}
    near = {"$gte": w1.stamp(at - timedelta(days=2)), "$lt": w1.stamp(at + timedelta(days=2))}   # however it is written
    read = await db.tasks.find({**scope, "template_id": template["id"], "$or": [
        {"scheduled_at": near}, {"_id": {"$in": sorted(dues)}}]}, session=session).to_list(None)
    rows = sorted((r for r in read if w1.utc(r["scheduled_at"]).astimezone(clock).date() == day),
                  key=lambda r: w1.utc(r["scheduled_at"]))
    records = await db.task_completions.find(
        {"barn_id": scope["barn_id"], "task_id": {"$in": [r["id"] for r in rows]}, "voided": {"$ne": True}},
        {"_id": 0, "task_id": 1, "outcome": 1, outcomes.PROGRESS_FIELD: 1}, session=session).to_list(None)
    for feeding in rows:
        status = recorded_status(feeding, [c for c in records if c["task_id"] == feeding["id"]])
        if status != feeding["status"]:   # written, so that the next change and every list go by it too
            if look:
                return True
            feeding["status"] = status
            await db.tasks.update_one({"_id": feeding["_id"]}, {"$set": {"status": status, "updated_at": now}},
                                      session=session)

    proofs = await db.care_assignment_proofs.find(
        scope, {"_id": 0, "created_at": 1, "result.effective_from": 1, "result.version_id": 1, "counted": 1},
        session=session).to_list(None)
    # One a person had moved here, and a change then took as this day's own: it stands at that change's own time that
    # day, where the change found it. The change says so in the feeding's event, or in its own proof when it left the
    # feeding as it was. One a person moves on stands at another time, and is again a feeding a person put where it is,
    # also once it is back here if a later change found it elsewhere. So is one at any time that change does not plan.
    ids = [r["id"] for r in rows]
    written = await db.task_events.find(
        {"tenant_id": w1.TENANT, "barn_id": scope["barn_id"], "event_type": change.EVENT_TYPE, "task_id": {"$in": ids}},
        {"_id": 0, "task_id": 1, "occurred_at": 1, "payload_snapshot": 1}, session=session).to_list(None)
    found = [(e["occurred_at"], e["task_id"], said.get("version_id"), said["scheduled_at"]) for e in written
             for said in [e["payload_snapshot"]] if said.get("scheduled_at")]
    found += [(p["created_at"], c["task_id"], p["result"]["version_id"], c["scheduled_at"]) for p in proofs
              for c in p.get("counted") or () if c["task_id"] in ids]
    stood: Dict[str, tuple] = {}   # each one's last: (the time it was found at, whether as the day's own there)
    for _, one, version_id, when in sorted(found, key=lambda f: w1.utc(f[0])):
        stood[one] = (when, when in due.get(version_id, ()) or stood.get(one) == (when, True))
    took = {r["_id"]: when for r in rows for when in [w1.stamp(w1.utc(r["scheduled_at"]))]
            if stood.get(r["id"]) == (when, True) and r["_id"] != key(when)}
    dues.update(took)

    def in_force(feeding) -> Optional[str]:
        """The version whose days hold the time that feeding stands at."""
        when = w1.utc(feeding["scheduled_at"])
        return next((i["version_id"] for i in intervals if w1.utc(i["from"]) <= when < w1.utc(i["until"])), None)
    saves = sorted((p["created_at"], p["result"]["effective_from"]) for p in proofs
                   if (p.get("result") or {}).get("effective_from"))
    times = {name: when[0] for name, when in due.items() if when}
    name = planned_now(intervals, times)
    planned = key(times[name]) if name else None
    there = [r for r in rows if name and w1.utc(r["scheduled_at"]) == w1.utc(times[name])]
    # One a person had moved here stands for the time planned now when it is at that time, or has its id. Once staff
    # wrote on it, a change leaves it with the hay it has, and so do the steps below.
    left = {r["_id"] for r in rows if r["_id"] in took and (r in there or r["_id"] == planned)
            and change.touched(r, set())}
    old = next((r for r in rows if r["_id"] not in left and outlived(
        r, dues.get(r["_id"]), (versions.get(r.get("instruction_version_id")) or {}).get("created_at"), saves)), None)
    if old and any(r is old for r in there):   # one a change took is the feeding planned there, whatever its id
        planned = old["_id"]
    its = [*(r for r in read if r["_id"] == planned), *filter(change.off_the_plan, there)]
    given, steps = decide(rows, set(dues), planned, its[0] if its else None, old=old,
                          over=frozenset(r["_id"] for r in rows if not in_force(r)), taken=bool(there))
    if look:
        return bool(steps)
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
            # One that has that hay keeps whatever staff wrote on it, and one a change left with its hay keeps both.
            if by != moved.get("instruction_version_id") and moved["_id"] not in left:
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
        event_id, stands = "ev_" + uuid.uuid4().hex, w1.stamp(w1.utc(moved["scheduled_at"]))
        await db.task_events.insert_one({
            "_id": event_id, "id": event_id, "tenant_id": w1.TENANT, "barn_id": scope["barn_id"],
            "event_type": change.EVENT_TYPE, "task_id": moved["id"], "category": change.EVENT_CATEGORY,
            "subject_horse_ids": [horse_id], "location_id": None, "actor_user_id": actor_id, "occurred_at": now,
            "payload_snapshot": {"status": fields.get("status", moved["status"]),
                                 "given_task_id": (given or {}).get("id"),
                                 # as a change's own event says it: at a time that version plans, the day's from now on
                                 **({"version_id": by, "scheduled_at": stands} if how == "back"
                                    and moved["_id"] != key(stands) else {})}}, session=session)
