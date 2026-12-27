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
* **When nothing off the plan stands as given**, the day is as it would be had nothing off it ever been recorded. A
  change or an end plans nothing on a day that was already given, and leaves alone what is stood down or recorded
  there. So its proof names each feeding a record kept from it (``held``), and here each of those is asked again, in
  order, by its own rule and as it was then (``replayed``): the feeding gets the new hay, or is off for good, or another
  is planned. That is once for each, when no record of its own stands any more. The template says up to which change it
  is done (``PUT_RIGHT``), also where the feeding stays as it was, for a person may move it after that.
* One a person moved to another day since had also kept that change from the day it was on then. Both are put right.
* So it is for **one recorded before a change, whose record is withdrawn after it**: only that record kept it.
* One that was open when a change was saved, or that a person had moved and staff had written on, is as that change
  leaves any such feeding: it stays, with the hay it had.
* Where nothing can take the place of the one a change takes off, since that time had gone by that day or a person had
  moved its feeding to another day, the day keeps the last it had, with the new hay. An instruction that ended leaves
  none.
* It goes to the horse its template is on, and stays with whoever had it while they can still be given it.
* **What a person did stands.** A feeding they moved onto that day from another, or off it, is where they put it, and
  nothing new is planned beside one moved there. One recorded as skipped or refused stays that: nothing takes its
  place. Once a change has taken a moved one as that day's own, it is that day's own here too, though it keeps the id of
  the day it was moved from.
* A day is one of the clock a change brought with it, from its first day on (``day_clock``), as it is for the change.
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
WAITING = frozenset({"scheduled", "due", "overdue"})   # to do, and not started; the void routes store the last two
# On an instruction's template: {feeding, or day: when the last change it was put right for was saved}.
PUT_RIGHT = "hay_put_right"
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


def changes(proofs: List[Mapping[str, Any]], versions: Mapping[str, Any], clock: ZoneInfo, key) -> List[Dict[str, Any]]:
    """Every change and end of an instruction, oldest first: what ``care_hay_change.replan`` needs to be asked for it
    again, and each feeding a record kept from it. ``clock``: whose days an end goes by; ``key``: the id of a feeding
    planned at a time."""
    found = []
    for proof in sorted(proofs, key=lambda p: w1.utc(p["created_at"])):
        said = proof.get("result") or {}
        if not said.get("effective_from"):   # the first version's own: it changed nothing
            continue
        version, start = versions.get(said.get("version_id")), w1.utc(said["effective_from"])
        if said.get("version_id") and not version:   # its hay can't be read, and it is no end
            continue
        zone, wanted, passed = ZoneInfo(version["zone"]) if version else clock, [], []
        if version:
            midnight = start.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
            wanted, passed = _due(version, start, w1.utc(version["effective_until"])), _due(version, midnight, start)
        found.append({
            "saved": w1.stamp(w1.utc(proof["created_at"])), "version": version,
            "held": {h["task_id"]: h for h in proof.get("held") or ()}, "wanted": {when: key(when) for when in wanted},
            "asks": {"effective_from": said["effective_from"], "zone": zone.key, "passed": {w: key(w) for w in passed},
                     "until": version and version["effective_until"]}})
    return found


def kept_back(rows: List[Mapping[str, Any]], saves: List[Mapping[str, Any]], put_right: Mapping[str, str], *,
              live: Mapping[str, str], day: str, on_day) -> tuple:
    """When each change was saved that a record kept from a feeding, of those not ``put_right`` since: ({id: those}, for
    each that is on the plan or stood down; {id: those}, for each a change had taken off it, since the ``day`` was given
    by one of them, and each such change that found it there planned nothing that day). ``rows``: every feeding on that
    day, or found there by one of ``saves``; ``live``: {id: the status its records give it}, of each with one that
    stands."""
    waited: Dict[str, set] = {}
    passed: Dict[str, set] = {}
    for row in rows:
        kept = {s["saved"]: s["held"][row["id"]]["recorded"] for s in saves if row["id"] in s["held"]}
        if row.get("cancel_reason") in {change.CANCEL_REASON, change.END_REASON}:
            if kept := {s["saved"] for s in saves if s["saved"] in kept and s["saved"] > put_right.get(day, "")
                        and on_day(s["held"][row["id"]]["scheduled_at"]) and not s["held"][row["id"]]["off"]}:
                passed[row["_id"]] = kept
        elif row.get("cancel_reason") == change.FED_REASON or row["status"] in WAITING:
            # A change whose hay it has took it as work, once a withdrawal had stopped half-way: that one, and each before
            # it, have had their say. Nor is it one that a record of its own still keeps from it.
            until = max([put_right.get(row["id"], "")] + [
                s["saved"] for s in saves if (s["version"] or {}).get("id") == row["instruction_version_id"]])
            kept = {when for when, recorded in kept.items()
                    if when > until and not (recorded and row["_id"] in live)}
            if kept or row.get("cancel_reason") == change.FED_REASON:
                waited[row["_id"]] = kept
    return waited, passed


def replayed(rows: List[Dict[str, Any]], saves: List[Dict[str, Any]], waited: Mapping[str, set], *, first: Optional[str],
             live: Mapping[str, str], versions: set, on_day) -> Dict[str, Dict[str, Any]]:
    """{id: feeding}, as each would stand had every one of ``saves``, from the ``first`` such on, found as work what a
    record had kept from it. It may name one there is none of yet, which that change would have planned. ``rows``: every
    feeding near that day, those of ``waited`` as they are without the reason that stood them down; ``waited`` and
    ``live``: as ``kept_back`` has them; ``on_day``: whether a time is on that day."""
    there, acting = {r["_id"]: r for r in rows}, set()   # ``acting``: those a save may do something to
    by_version = {save["version"]["id"]: save for save in saves if save["version"]}
    for save in [s for s in saves if first and s["saved"] >= first]:
        acting |= {one for one, kept in waited.items() if save["saved"] in kept}
        asked, later = [], set()   # ``later``: those no record stood on yet
        for one, row in there.items():
            said = save["held"].get(row.get("id"))   # as it was then: a person may have moved it since, or written on it
            if one in acting and one in waited and not said:
                # It was on a day before that save's first, and that save left it there. Any such day will do. (No save
                # finds one whose withdrawal or correction has not put its day right yet: ``unfinished``.)
                before = w1.utc(save["asks"]["effective_from"]) - timedelta(days=2)
                row = {**row, "scheduled_at": w1.stamp(before)}
            if said:
                row = {**row, "scheduled_at": said["scheduled_at"], "window_start": said["window_start"]}
            if one in acting and said:
                row.update(notes=said["noted"], community_review_state=None)
                its = by_version.get(row["instruction_version_id"])
                if its and its["version"]["id"] != said["version_id"]:
                    # It has the hay of a change before this one, given here or when a day was put right: it opened as that
                    # hay says. One that a person moved in between has the window of that move.
                    by, at = its["version"], its["held"].get(row["id"], said)["scheduled_at"]
                    if w1.utc(at) == w1.utc(said["scheduled_at"]):
                        row["window_start"] = change.terms(by, by["id"], by["plan_digest"], at)["window_start"]
                if not said["recorded"]:
                    later.add(one)
                    row["status"] = "cancelled" if row.get("cancel_reason") in change.OURS else "scheduled"
            elif one not in acting and row.get("status") == "scheduled":
                row = {**row, "status": "due"}   # where a person or that change itself put it: there it stays
            asked.append(row)
        found = {row["_id"]: row["scheduled_at"] for row in asked}
        out = change.replan(asked, save["wanted"], now=save["saved"], versions=versions, live=set(live) - later,
                            recorded=set(live) - later, **save["asks"])
        version = save["version"]
        # One at that very time now came while this was off, and that save took this one.
        held = {w1.utc(r["scheduled_at"]) for one, r in there.items() if one not in acting and not change.fed_nobody(r)}
        on = [r["_id"] for r in out["update"] if w1.utc(there[r["_id"]]["scheduled_at"]) not in held]
        off = [r["_id"] for r in out["cancel"] + out["update"] if r["_id"] not in on]
        for one in off:
            there[one] = {**there[one], "cancel_reason": change.CANCEL_REASON if version else change.END_REASON,
                          "status": live[one] if live.get(one) in {"completed", "skipped"} else "cancelled",
                          "superseded_by_version_id": version and version["id"]}
        # A save asks for one off the plan that someone wrote on or recorded to be put right first. This one was saved.
        back = [r["_id"] for r in out["reopen"]] + [
            one for one, when in found.items()
            if w1.stamp(w1.utc(when)) in out["hold"] and there[one].get("cancel_reason") in change.OURS]
        here = {one for one, r in there.items() if on_day(found[one]) or on_day(r["scheduled_at"])}   # by then, or by now
        on += [one for one in back if one in here]
        for when in filter(on_day, out["create"]):
            on.append(save["wanted"][when])
            there[on[-1]] = {"_id": on[-1], "scheduled_at": when, "status": "scheduled"}
        if version and not on and all(change.fed_nobody(there[one]) for one in here):
            # Nothing can take its place: that time had gone by, or its feeding is on another day, where a person moved
            # it. The day keeps the last it had, with the new hay, also when that save itself had taken it off.
            taken = [r for r in there.values() if r.get("superseded_by_version_id") == version["id"]
                     and on_day(r["scheduled_at"]) and w1.utc(r["scheduled_at"]) < w1.utc(version["effective_until"])]
            on = [r["_id"] for r in sorted(taken, key=lambda r: w1.utc(r["scheduled_at"]))[-1:]]
        for one in on:
            row = {k: v for k, v in there[one].items() if k != "cancel_reason"}
            there[one] = {**row, **change.terms(version, version["id"], version["plan_digest"], row["scheduled_at"]),
                          "status": live.get(one, "scheduled")}
        acting.update(on)
    return there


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
    # Whether it is due is worked out as it is read. One stored as due would stay so where a person moves it.
    return change.settled(row, "scheduled")


def off_with(given: Optional[Mapping[str, Any]], row: Mapping[str, Any], own: set) -> bool:
    """Whether this one is off, or is to be, for as long as the one ``given`` off the plan stands: as in ``decide``."""
    return bool(given) and (row["_id"] in own or row.get("cancel_reason") == change.FED_REASON)


def decide(rows: List[Dict[str, Any]], own: set, there: Mapping[str, Mapping[str, Any]]) -> tuple:
    """(what was given off the plan or None, [(how, feeding, as it is to be)]): what has to change on that day, in order.
    ``rows``: every feeding standing on the day; ``own``: the ids of its own, those any version planned for it or a
    change took as its own; ``there``: what ``replayed`` says each would be had nothing off the plan been given."""
    given = next((r for r in rows if r.get("status") == "completed" and r.get("cancel_reason") in change.OURS), None)
    steps: List[tuple] = []
    for row in rows:
        then = there[row["_id"]]
        was, reason = row.get("cancel_reason"), then.get("cancel_reason")
        if off_with(given, row, own):
            # Every one: a day can have two of its own, one already open when a change came and one that change took.
            if row.get("status") in WAITING:
                steps.append(("down", row, None))
        elif reason in change.OURS:
            if was not in {change.CANCEL_REASON, change.END_REASON}:
                steps.append(("replace", row, then))
        elif was in change.OURS:
            steps.append(("back", row, then))
        elif then.get("instruction_version_id") != row.get("instruction_version_id"):
            steps.append(("renew", row, then))
    if not given:
        steps += [("create", None, then) for then in there.values()
                  if "id" not in then and then.get("cancel_reason") not in change.OURS]
    return given, steps


def _scope(task: Mapping[str, Any]) -> Dict[str, Any]:
    return {"tenant_id": w1.TENANT, "barn_id": task["barn_id"], w1.MARKER: task[w1.MARKER]}


async def settle_day(db, task: Mapping[str, Any], session) -> None:
    """Put each day of that feeding right (``_settle_once``) in the caller's transaction, for a caller who recorded
    nothing: the missed-care sweep, which may come before the request that did has got that far, or after it stopped."""
    await _settle_once(db, _scope(task), task["id"], None, session)


async def settle(engine, task: Mapping[str, Any], *, actor_id: Optional[str]) -> Optional[str]:
    """Put each day of that feeding right (``_settle_once``), then write the event of each withdrawal of its records that
    has none. Called once one of its records, or its status, is written, and by a request that may be a resend, whose
    first try stopped on the way. Nothing for any task but a feeding of a hay instruction. No day is touched when the
    feeding is on the plan and recorded, and its status is what its records say: most of what is recorded.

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


def _lately(tenant_id: str, now: datetime) -> Dict[str, Any]:
    """The hay feedings due in the last ``STOPPED_FOR`` and the next two days, since one can be recorded ahead."""
    return {"tenant_id": tenant_id, w1.MARKER: {"$type": "string"},   # as its index has it (care_w1_activation)
            "scheduled_at": {"$gte": w1.stamp(now - STOPPED_FOR), "$lt": w1.stamp(now + timedelta(days=2))}}


async def unfinished(db, *, barn_id: str, binding_id: str, now: datetime, session) -> bool:
    """Whether a day of this instruction is still as a record, a withdrawal or a correction left it when it stopped on the
    way, as the caller's transaction reads it. A change saved then would be planned from that day, and could give it a
    second feeding once it is put right (G-142)."""
    scope = {"tenant_id": w1.TENANT, "barn_id": barn_id, w1.MARKER: binding_id}
    feedings = {f["id"]: f for f in await db.tasks.find(
        {**_lately(w1.TENANT, now), **scope}, {"_id": 0, "payload": 0}, session=session).to_list(None)}
    for task_id in await _may_have_stopped(db, w1.TENANT, barn_id, feedings, session):
        if await _settle_once(db, scope, task_id, None, session, True):
            return True
    return False


async def finish_stopped(db, *, tenant_id: str, now: datetime, barn_id: Optional[str] = None,
                         binding_id: Optional[str] = None) -> List[Exception]:
    """Put right every day left as it was by a record, a withdrawal or a correction that stopped on the way (G-142), and
    write the event of such a withdrawal. The missed-care sweep calls this before it looks for what is owed: a feeding
    brought back late may be missed by then. A change calls it for its own instruction, ``binding_id``, before it is
    planned. What a record or a correction writes last, its own event among it, waits for that request to be sent again.

    Returns what failed: left for the next sweep, and it stops no other."""
    from task_engine import TaskEngine

    barns: Dict[str, Dict[str, Any]] = {}
    for feeding in await db.tasks.find({
            **_lately(tenant_id, now), **({"barn_id": barn_id} if barn_id is not None else {}),
            **({w1.MARKER: binding_id} if binding_id is not None else {})}, {"_id": 0, "payload": 0}).to_list(None):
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


async def _may_have_stopped(db, tenant_id: str, barn_id: str, feedings: Dict[str, Any],
                            session=None) -> Dict[str, Optional[str]]:
    """The feedings of one barn whose day may not be right, by what is stored of them, each with who withdrew its record
    when that withdrawal has no event, which is the last thing it writes. The others are those

    * whose status is not what their records say;
    * recorded as given though a change had taken them off the plan: another may still be on it;
    * whose record was corrected: one may be stood down for what it said before, or a change have planned nothing."""
    from core import care_task_outcomes as outcomes
    from task_engine import TaskEngine

    here = {"tenant_id": tenant_id, "barn_id": barn_id}
    records: Dict[str, List[Dict[str, Any]]] = {}
    for record in await db.task_completions.find(
            {**here, "task_id": {"$in": sorted(feedings)}},
            {"_id": 0, "id": 1, "task_id": 1, "voided": 1, "voided_by_user_id": 1, "outcome": 1,
             "correction_ids": 1, outcomes.PROGRESS_FIELD: 1}, session=session).to_list(None):
        records.setdefault(record["task_id"], []).append(record)
    live = {i: [r for r in rows if not r.get("voided")] for i, rows in records.items()}
    fed = {i for i, rows in live.items() if any(
        not r.get(outcomes.PROGRESS_FIELD) and TaskEngine._outcome_to_status(r.get("outcome")) == "completed"
        for r in rows)}
    found: Dict[str, Optional[str]] = {i: None for i, f in feedings.items() if (
        i in fed and f.get("cancel_reason") in change.OURS
        or any(r.get("correction_ids") for r in live.get(i, ()))
        or recorded_status(f, live.get(i, [])) != f["status"])}
    # One kept as a double was voided by nobody, and has no event (settle).
    withdrawn = {r["id"]: r for i in feedings for r in records.get(i, ()) if r.get("voided_by_user_id")}
    told = {e["payload_snapshot"]["voided_completion_id"] for e in await db.task_events.find(
        {**here, "event_type": "task.voided", "task_id": {"$in": sorted({r["task_id"] for r in withdrawn.values()})},
         "payload_snapshot.voided_completion_id": {"$in": sorted(withdrawn)}},
        {"_id": 0, "payload_snapshot.voided_completion_id": 1}, session=session).to_list(None)} if withdrawn else set()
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
                       look: bool = False) -> bool:
    """Put right the day that feeding is on, and first each it was on when a change found it that a record kept from it. A
    person may have moved it since, and that change planned nothing in its place there either. ``look``: write nothing,
    and say whether there is anything to write."""
    row = await db.tasks.find_one({**scope, "id": task_id}, session=session)
    if not row:
        return False
    proofs = await db.care_assignment_proofs.find(scope, {"_id": 0, "held": 1}, session=session).to_list(None)
    found = [said["scheduled_at"] for p in proofs for said in p.get("held") or () if said["task_id"] == task_id]
    stands = w1.utc(row["scheduled_at"])
    for at in [*sorted({w1.utc(when) for when in found} - {stands}), stands]:
        if await _settle_day_of(db, scope, row, at, actor_id, session, look) and look:
            return True
    return False


async def _settle_day_of(db, scope: Dict[str, Any], row: Mapping[str, Any], at: datetime, actor_id: Optional[str],
                         session, look: bool = False) -> Optional[bool]:
    """Put right the day of ``at`` for the instruction of that feeding, which is or was on it then. ``look``: as above."""
    from core import care_task_outcomes as outcomes
    from task_engine import TaskEngine

    now = w1.stamp(datetime.now(timezone.utc))
    # Written, not only read: every change of this instruction writes its template too, so one saved at this moment
    # and this can't both go by the day as it was.
    its_template = {**scope, "id": row.get("template_id")}
    template = await (
        db.task_templates.find_one(its_template, session=session) if look else
        db.task_templates.find_one_and_update(its_template, {"$set": {"updated_at": now}}, session=session))
    versions = {v["id"]: v for v in await db.care_instruction_versions.find(scope, session=session).to_list(None)}
    mine = versions.get(row.get("instruction_version_id"))
    if not template or not mine:
        return None
    selection = await db.care_instruction_selections.find_one(scope, session=session) or {}
    intervals = selection.get("intervals") or []

    def key(due: str) -> str:
        """The id of a feeding planned at that time."""
        return w1._id("occurrence", [w1.TENANT, scope["barn_id"], template["id"], due])
    clock = day_clock(intervals, versions, at) or ZoneInfo(mine["zone"])   # one ended before it began has no days
    day = at.astimezone(clock).date()
    due = {name: _planned_on(v, day, clock) for name, v in versions.items()}
    own = {key(when) for times in due.values() for when in times}   # the day's own: those any version planned for it

    def on_day(when: str) -> bool:
        return w1.utc(when).astimezone(clock).date() == day
    proofs = await db.care_assignment_proofs.find(
        scope, {"_id": 0, "created_at": 1, "result.effective_from": 1, "result.version_id": 1, "counted": 1, "held": 1},
        session=session).to_list(None)
    saves, put_right = changes(proofs, versions, clock, key), template.get(PUT_RIGHT) or {}
    found_here = {one for save in saves for one, said in save["held"].items() if on_day(said["scheduled_at"])}
    near = {"$gte": w1.stamp(at - timedelta(days=2)), "$lt": w1.stamp(at + timedelta(days=2))}   # however it is written
    read = await db.tasks.find({**scope, "template_id": template["id"], "$or": [
        {"scheduled_at": near}, {"_id": {"$in": sorted(own)}}, {"id": {"$in": sorted(found_here)}}]},
        session=session).to_list(None)
    rows = sorted((r for r in read if on_day(r["scheduled_at"])), key=lambda r: w1.utc(r["scheduled_at"]))
    here = [r for r in read if on_day(r["scheduled_at"]) or r["id"] in found_here]   # also each moved from it since
    records = await db.task_completions.find(
        {"barn_id": scope["barn_id"], "task_id": {"$in": [r["id"] for r in here]}, "voided": {"$ne": True}},
        {"_id": 0, "task_id": 1, "outcome": 1, outcomes.PROGRESS_FIELD: 1}, session=session).to_list(None)
    for feeding in here:
        status = recorded_status(feeding, [c for c in records if c["task_id"] == feeding["id"]])
        if status != feeding["status"]:   # written, so that the next change and every list go by it too
            if look:
                return True
            feeding["status"] = status
            await db.tasks.update_one({"_id": feeding["_id"]}, {"$set": {"status": status, "updated_at": now}},
                                      session=session)

    starts = {p["result"]["version_id"]: p["result"]["effective_from"] for p in proofs
              if (p.get("result") or {}).get("effective_from")}
    # One a person had moved here, and a change then took as this day's own: it stands where that change found it, at the
    # change's own time that day. The change says so in the feeding's event, or in its own proof when it left the
    # feeding as it was. It is still the day's own while each later change finds it there too, whatever time that one
    # plans. One a person moves on is again a feeding a person put where it is, also once it is back here if a later
    # change found it elsewhere. Only a change whose days had begun by the time it stands at has a say in it.
    ids, stands = [r["id"] for r in read], {r["id"]: w1.utc(r["scheduled_at"]) for r in read}
    written = await db.task_events.find(
        {"tenant_id": w1.TENANT, "barn_id": scope["barn_id"], "event_type": change.EVENT_TYPE, "task_id": {"$in": ids}},
        {"_id": 0, "task_id": 1, "occurred_at": 1, "payload_snapshot": 1}, session=session).to_list(None)
    found = [(e["occurred_at"], e["task_id"], said.get("version_id"), said["scheduled_at"]) for e in written
             for said in [e["payload_snapshot"]] if said.get("scheduled_at")]
    found += [(p["created_at"], c["task_id"], p["result"].get("version_id"), c["scheduled_at"])
              for p in proofs for c in p.get("counted") or () if c["task_id"] in ids]
    found = [said for said in found if said[2] not in starts or w1.utc(starts[said[2]]) <= stands[said[1]]]
    stood: Dict[str, tuple] = {}   # each one's last: (the time it was found at, whether as the day's own there)
    for _, one, version_id, when in sorted(found, key=lambda f: w1.utc(f[0])):
        stood[one] = (when, when in due.get(version_id, ()) or stood.get(one) == (when, True))
    own |= {r["_id"] for r in rows if stood.get(r["id"]) == (w1.stamp(w1.utc(r["scheduled_at"])), True)}

    live = {r["_id"]: recorded_status({"status": "scheduled"}, its) for r in here
            if (its := [c for c in records if c["task_id"] == r["id"]])}
    waited, passed = kept_back(here, saves, put_right, live=live, day=day.isoformat(), on_day=on_day)
    first = min(set().union(*waited.values(), *passed.values()), default=None)
    there = replayed([
        {**{k: v for k, v in r.items() if k != "cancel_reason"}, "status": live.get(r["_id"], "scheduled")}
        if r["_id"] in waited else r for r in read], saves, waited, first=first, live=live, versions=set(versions),
        on_day=on_day)
    given, steps = decide(rows, own, there)
    done: Dict[str, str] = {}
    if first and not given:   # while one off the plan stands as given, the day waits on
        # Written also where that leaves a feeding as it is: a person may move it now, and no change has a second say in
        # it. One that a record of its own still keeps from a change waits on for that change.
        done = dict.fromkeys([day.isoformat(), *(r["id"] for r in rows if r["_id"] in {*passed, *waited}
                                                 and r["_id"] not in live)], saves[-1]["saved"])
    if look:
        return bool(steps) or not done.items() <= put_right.items()
    if done:
        await db.task_templates.update_one({**scope, "id": template["id"]}, {"$set": {
            PUT_RIGHT: {**put_right, **done}}}, session=session)
    horse_id = template["feed_horse_id"]
    for how, moved, then in steps:
        if how == "create":
            by = then["instruction_version_id"]
            tasks, events = TaskEngine.build_w1_hay_occurrences(
                {**versions[by], "horse_id": horse_id, "template_id": template["id"], "version_id": by,
                 "binding_id": scope[w1.MARKER], "occurrences": [then["scheduled_at"]], "occurrence_keys": [then["_id"]]},
                versions[by]["plan_digest"], staged_at=now)
            await db.tasks.insert_one(tasks[0], session=session)
            await db.task_events.insert_one({**events[0], "actor_user_id": actor_id}, session=session)
            continue
        fields: Dict[str, Any] = {"updated_at": now}
        gone: Dict[str, str] = {}
        if how == "down":
            fields.update(status="cancelled", cancel_reason=change.FED_REASON)
        elif how == "replace":
            fields.update(status=then["status"], cancel_reason=then["cancel_reason"])
            if then["superseded_by_version_id"]:
                fields["superseded_by_version_id"] = then["superseded_by_version_id"]
        else:
            fields["linked_horse_ids"] = [horse_id]
            # One whose hay no change would have altered keeps it, and whatever staff wrote on it.
            if then["instruction_version_id"] != moved["instruction_version_id"]:
                fields.update({k: then[k] for k in ("instruction_version_id", "window_start", "window_end", "payload")})
        if how == "back":
            horse = await db.horses.find_one({"id": horse_id, "barn_id": scope["barn_id"]}, session=session)
            fields["status"], gone = then["status"], {"cancel_reason": "", "superseded_by_version_id": ""}
            person = moved.get("assignee_user_id")
            if person and person not in await change.can_act(db, scope["barn_id"], horse, [moved], session):
                fields["assignee_user_id"] = None
        await db.tasks.update_one({"_id": moved["_id"]}, {"$set": fields, **({"$unset": gone} if gone else {})},
                                  session=session)
        event_id, when = "ev_" + uuid.uuid4().hex, w1.stamp(w1.utc(moved["scheduled_at"]))
        await db.task_events.insert_one({
            "_id": event_id, "id": event_id, "tenant_id": w1.TENANT, "barn_id": scope["barn_id"],
            "event_type": change.EVENT_TYPE, "task_id": moved["id"], "category": change.EVENT_CATEGORY,
            "subject_horse_ids": [horse_id], "location_id": None, "actor_user_id": actor_id, "occurred_at": now,
            "payload_snapshot": {"status": fields.get("status", moved["status"]),
                                 "given_task_id": (given or {}).get("id"),
                                 # as a change's own event says it: at a time that version plans, the day's from now on
                                 **({"version_id": then["instruction_version_id"], "scheduled_at": when}
                                    if how == "back" and moved["_id"] != key(when) else {})}}, session=session)
