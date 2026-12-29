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
  is planned. That is when no record of its own stands any more. The template says up to which change it is done
  (``PUT_RIGHT``), also where the feeding stays as it was, for a person may move it after that. Once something is owed
  for a later one, each is asked again from the first on. A day that one with a record of its own has been moved off
  since waits on, as long as that record stands.
  So does a day on which one off the plan stands as given, also where it was put right before.
* One a person moved to another day since had also kept that change from the day it was on then. Both are put right.
* So it is for **one recorded before a change, whose record is withdrawn after it**: only that record kept it.
* One that was open when a change was saved, or that a person had moved and staff had written on, is as that change
  leaves any such feeding: it stays, with the hay it had. That change's proof says where it stood (``left``, or
  ``counted`` at one of that change's own times), for a person may move it after that.
* Where nothing can take the place of the one a change takes off, since that time had gone by that day, a person had
  moved its feeding to another day or that day is before the change's first, the day keeps the last it had, with the new
  hay. An instruction that ended leaves none.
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
NO_DAY = "2000-01-01T00:00:00.000000Z"   # for one that a change doesn't name: on no day that it could ask about
# On a record of a hay feeding: what it said (``says``) when the days it bears on were last put right.
SETTLED = "hay_day_settled_as"
STOPPED_FOR = timedelta(days=7)   # how far back ``finish_stopped`` and ``unfinished`` look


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
    again, each feeding a record kept from it (``held``), and those with each other one off the plan by then (``found``),
    all as it found them, where each other one stood that it left as it was (``left``), those it left at one of its own times
    (``counted``), and what it did to each one there that it altered ({id: how}, ``altered``). ``clock``: whose days an end
    goes by; ``key``: the id of a feeding planned at a time."""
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
        held = {h["task_id"]: h for h in proof.get("held") or ()}
        apart = {o["task_id"]: {**o, "recorded": False, "off": True} for o in proof.get("off_plan") or ()}
        found.append({
            "saved": w1.stamp(w1.utc(proof["created_at"])), "version": version, "held": held, "found": {**apart, **held},
            "left": {one["task_id"]: one["scheduled_at"] for one in proof.get("left") or ()},
            "counted": {one["task_id"] for one in proof.get("counted") or ()},
            "altered": {one["id"]: one["how"] for one in proof.get("updated") or () if one["collection"] == "tasks"},
            "wanted": {when: key(when) for when in wanted},
            "asks": {"effective_from": said["effective_from"], "zone": zone.key, "passed": {w: key(w) for w in passed},
                     "until": version and version["effective_until"]}})
    return found


def kept_back(rows: List[Mapping[str, Any]], saves: List[Mapping[str, Any]], put_right: Mapping[str, str], *,
              live: Mapping[str, str], made: Mapping[str, str], day: str, on_day) -> tuple:
    """When each change was saved that a record kept from a feeding, of those not ``put_right`` since: ({id: those}, for
    each that is on the plan or stood down; {id: those}, for each a change had taken off it, since the ``day`` was given
    by one of them, and each such change that found it there planned nothing that day. Not one that found it off the plan
    already: for that record alone, no change is asked again). ``rows``: every feeding on that day, or found there by one of
    ``saves``; ``live``: {id: the status its records give it}, of each with one that stands; ``made``: {id: since when it
    has had a record without a break}, of those."""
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
            # it, have had their say. Nor is it one that a record of its own still keeps from it, made before that change.
            until = max([put_right.get(row["id"], "")] + [
                s["saved"] for s in saves if (s["version"] or {}).get("id") == row["instruction_version_id"]])
            kept = {when for when, recorded in kept.items()
                    if when > until and not (recorded and row["_id"] in live and made[row["_id"]] < when)}
            if kept or row.get("cancel_reason") == change.FED_REASON:
                waited[row["_id"]] = kept
    return waited, passed


def replayed(rows: List[Dict[str, Any]], saves: List[Dict[str, Any]], waited: Mapping[str, set], *, first: Optional[str],
             live: Mapping[str, str], made: Mapping[str, str], versions: set, on_day,
             then_at: Mapping[tuple, str]) -> Dict[str, Dict[str, Any]]:
    """{id: feeding}, as each would stand had every one of ``saves`` found as work what a record had kept from it; as each
    is, where nothing is owed for any of them (``first``: the first that something is owed for, or None). It may name one
    there is none of yet, which that change would have planned. ``rows``: every feeding near that day, those of ``waited``
    as they are without the reason that stood them down; ``waited``, ``live`` and ``made``: as ``kept_back`` has them;
    ``on_day``: whether a time is on that day; ``then_at``: {(when a change was saved, id): where that change found it}, of
    each feeding it altered, or left as it was for one of its own times."""
    there, acting = {r["_id"]: r for r in rows}, set()   # ``acting``: those a save may do something to
    # ``settled``: on the plan or stood down, with nothing owed for it.
    settled = {r["_id"]: r for r in rows if not r.get("cancel_reason") and not waited.get(r["_id"])}
    by_version = {save["version"]["id"]: save for save in saves if save["version"]}

    def stood(save, name) -> Optional[str]:
        """Where that save found that feeding, as its lists or the feeding's own event say."""
        return (save["found"].get(name) or {}).get("scheduled_at") or save["left"].get(name) or then_at.get(
            (save["saved"], name))
    for save in saves if first else ():
        planned = {key: when for when, key in save["wanted"].items()}   # {id: its own time}, of each it plans, or would have
        for one, row in there.items():
            said = save["found"].get(row.get("id"))
            if save["saved"] in waited.get(one, ()):
                acting.add(one)
            elif one not in acting and said and said["recorded"] and not (one in live and made[one] < save["saved"]):
                # It had a record of its own then that is gone since, or is another day's by now. The saves find it without
                # that record from this one on, and off the plan only where it was off by then, or one before had taken it
                # off, so that its days have what each would have done with it.
                if not said["off"] and row.get("superseded_by_version_id") not in {
                        s["version"]["id"] for s in saves if s["version"] and s["saved"] < save["saved"]}:
                    there[one] = {**{k: v for k, v in row.items() if k != "cancel_reason"}, "status": "scheduled"}
                acting.add(one)
        asked, later = [], set()   # ``later``: those no record stood on yet
        zone = ZoneInfo(save["asks"]["zone"])
        for one, row in there.items():
            # Each is asked about where that save found it: a person may have moved it since, or written on it. One made
            # since is at its own time, where nobody had moved it yet, if that save plans it too, or if its day was put right
            # since. One that nothing names filled no day of that save's: it was on a day before its first, or was made for a
            # later one. (No save finds one whose withdrawal or correction has not put its day right yet: ``unfinished``.)
            name = row.get("id")   # one planned here has none yet
            its = by_version.get(row.get("instruction_version_id"))   # the change whose hay it has
            said, at = save["found"].get(name), stood(save, name)
            if not at and row.get("created_at", "") >= save["saved"]:
                at = planned.get(one) or row["created_at"] not in {s["saved"] for s in saves} and next((
                    when for s in saves for when, key in s["wanted"].items() if key == one), None)
            row = {**row, **({"scheduled_at": at or NO_DAY} if name else {}),
                   **({"window_start": said["window_start"]} if said else {})}
            # Whether it stands on another day now than it did then: whatever its record says since, that day got nothing.
            then, now_on = (w1.utc(r["scheduled_at"]).astimezone(zone).date() for r in (row, there[one]))
            if at and not on_day(at) and one in settled and on_day(there[one]["scheduled_at"]):
                # Nothing is owed for it, and that save found it on another day, from where a person has moved it since.
                # Here it stays as it is.
                there[one] = settled[one]
                row.update(status="due", cancel_reason=None)
            elif one in acting:
                # Whatever staff wrote on it since is nothing that save found.
                row.update(notes=said["noted"] if said else None, community_review_state=None)
                if said:
                    # One with other hay than it had then, given here by a change before this one or when a day was put
                    # right, opened as that hay says. One that a person moved in between has the window of that move.
                    if its and its["version"]["id"] != said["version_id"] and w1.utc(stood(its, name) or at) == w1.utc(at):
                        by = its["version"]
                        row["window_start"] = change.terms(by, by["id"], by["plan_digest"], at)["window_start"]
                elif name in save["altered"]:   # so it was not open yet, whatever window a move or its hay gave it since
                    row["window_start"] = at
                if said and said["recorded"] and one in live and made[one] < save["saved"]:
                    # Recorded again by then. Off the plan it fills its day only if it was given there.
                    off_it = row.get("cancel_reason") in change.OURS
                    row["status"] = "skipped" if off_it and (now_on != then or live[one] != "completed") else live[one]
                else:
                    later.add(one)
                    # One that save left as it was, since it was open or staff had written on it, it leaves here too.
                    row["status"] = "cancelled" if row.get("cancel_reason") in change.OURS else (
                        "due" if not said and (name in save["left"] or name in save["counted"]) else "scheduled")
            elif said and name not in save["held"]:
                # Off the plan by then, with no record on it, whatever became of it since.
                later.add(one)
                row.update(status="cancelled", cancel_reason=change.CANCEL_REASON, notes=said["noted"],
                           community_review_state=None)
            elif at and not said:
                # On the plan then. That save took it off, or else kept it or gave it its hay, and so it filled its day. The
                # same here, whatever became of it since.
                gone = save["altered"].get(name) == "cancel"
                row.update(status="cancelled" if gone else "due", cancel_reason=change.CANCEL_REASON if gone else None)
            elif row.get("cancel_reason") in change.OURS and one in live and now_on != then:
                row["status"] = "skipped"   # off the plan now, and what its record says is of the day it is on now
            elif row.get("status") == "scheduled":
                row["status"] = "due"   # where a person or that save itself put it, there it stays
            asked.append(row)
        found = {row["_id"]: row["scheduled_at"] for row in asked}
        by_then = {one: status for one, status in live.items() if one not in later}
        out = change.replan(asked, save["wanted"], now=save["saved"], versions=versions, live=set(by_then),
                            recorded=set(by_then), **save["asks"])
        version = save["version"]
        # One at that very time now came while this was off, and that save took this one.
        held = {w1.utc(r["scheduled_at"]) for one, r in there.items() if one not in acting and not change.fed_nobody(r)}
        on = [r["_id"] for r in out["update"] if w1.utc(there[r["_id"]]["scheduled_at"]) not in held]
        off = [r["_id"] for r in out["cancel"] + out["update"] if r["_id"] not in on]
        for one in off:
            there[one] = {**there[one], "cancel_reason": change.CANCEL_REASON if version else change.END_REASON,
                          "status": "cancelled",
                          "superseded_by_version_id": version and version["id"]}
        # A save asks for one off the plan that someone wrote on or recorded to be put right first: the one at that time,
        # or else this day's own that was planned for it, wherever a person had moved it. This one was saved.
        at_its = {**{when: one for when, one in save["wanted"].items() if on_day(when)},
                  **{w1.stamp(w1.utc(when)): one for one, when in found.items()}}
        asked_for = [at_its[when] for when in out["hold"] if at_its.get(when) in there]
        back = [r["_id"] for r in out["reopen"]] + [
            one for one in asked_for if there[one].get("cancel_reason") in change.OURS]
        # One that was off the plan, and is on another day where a person moved it since, is no feeding of this one.
        on += [one for one in back if on_day(there[one]["scheduled_at"])
               or not (save["held"].get(there[one].get("id")) or {}).get("off")]
        for when in filter(on_day, out["create"]):
            on.append(save["wanted"][when])
            there[on[-1]] = {"_id": on[-1], "scheduled_at": when, "status": "scheduled"}
        # One that was there then, and that this save did not take off, had filled the day, whatever became of it since.
        # One to be put right first is as it is now.
        bare = all(r["_id"] in off or change.fed_nobody(there[r["_id"]] if r["_id"] in asked_for else r)
                   for r in asked if on_day(r["scheduled_at"]))
        if version and bare and not any(on_day(found.get(one, there[one]["scheduled_at"])) for one in on):
            # Nothing can take its place: that time had gone by, its feeding is on another day, where a person moved it, or
            # this day is before that save's first. The day keeps the last it had, with the new hay: of those that save had
            # left there, whatever became of them since, or else of those that save itself had taken off and that are on
            # this day still. It goes by when each was then. One that a person brought here since counts only while
            # something is owed for it, and only if that save took it off where it was.
            here = {one: found[one] if on_day(found[one]) else r["scheduled_at"] for one, r in there.items()
                    if on_day(r["scheduled_at"]) and (on_day(found[one]) or one in off and waited.get(one))}

            def stayed(r) -> bool:
                """Whether that save had left it on this day: it has its hay, or that of a later one that found it here."""
                its = by_version.get(r["instruction_version_id"])
                then = its and its["saved"] >= save["saved"] and stood(its, r.get("id"))
                return bool(then) and on_day(then) and on_day(found[r["_id"]])
            had = [r["_id"] for r in rows if stayed(r)]
            here.update({one: found[one] for one in had})
            took = {name for name, how in save["altered"].items() if how == "cancel"}
            taken = had or [
                one for one, when in here.items()
                if one not in settled and w1.utc(when) < w1.utc(version["effective_until"])
                and (there[one].get("superseded_by_version_id") == version["id"] or there[one].get("id") in took)]
            on += sorted(taken, key=lambda one: w1.utc(here[one]))[-1:]
        for one in on:
            row = {k: v for k, v in there[one].items() if k != "cancel_reason"}
            terms = change.terms(version, version["id"], version["plan_digest"], row["scheduled_at"])
            if w1.utc(found.get(one, row["scheduled_at"])) != w1.utc(row["scheduled_at"]):
                # A person moved it since: it opens and closes as that move says.
                terms.update({k: row[k] for k in ("window_start", "window_end")})
            there[one] = {**row, **terms, "status": by_then.get(one, "scheduled")}
        acting.update(on)
    for one in acting & set(live):   # each with the record that stands on it now
        if not there[one].get("cancel_reason") or live[one] in {"completed", "skipped"}:
            there[one] = {**there[one], "status": live[one]}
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


def says(record: Mapping[str, Any]) -> str:
    """What a record says of its feeding, as the day goes by it."""
    return "withdrawn" if record.get("voided") else recorded_status({"status": "scheduled"}, [record])


def owes_its_day(row: Mapping[str, Any], records: List[Mapping[str, Any]]) -> bool:
    """Whether a day has still to be put right for that feeding's ``records``, withdrawn ones too: its status is not what
    they say, or one was made, withdrawn or corrected since that day was put right for it. It never goes by how the day
    stands, for a person may have put a feeding there since, and that stands. Not when the feeding is on the plan and
    recorded, which is most of what is recorded: that alters nothing else on its day."""
    if recorded_status(row, [r for r in records if not r.get("voided")]) != row["status"]:
        return True
    if row["status"] not in WAITING and row.get("cancel_reason") not in change.OURS:
        return False
    # One kept as a double was voided by nobody.
    return any(r.get(SETTLED) != says(r) for r in records if r.get("voided_by_user_id") or not r.get("voided"))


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
    """Put that feeding's day right in the caller's transaction, if a feeding that is or was on it still owes that
    (``owes_its_day``). For a caller who recorded nothing: the missed-care sweep, which may come before the request that
    did has got that far, or after it stopped."""
    scope = _scope(task)
    owing = await _owing(db, scope, w1.utc(task["scheduled_at"]), session)
    if owing:
        await _settle_once(db, scope, task["id"], None, session, owing)


async def settle(engine, task: Mapping[str, Any], *, actor_id: Optional[str]) -> Optional[str]:
    """Put each day of that feeding right (``_settle_once``), then write the event of each withdrawal of its records that
    has none. Called once one of its records, or its status, is written, and by a request that may be a resend, whose
    first try stopped on the way. Nothing for any task but a feeding of a hay instruction, and no day is touched unless
    it is owed (``owes_its_day``).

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
    if owes_its_day(row, records):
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


async def _records_of(db, scope: Mapping[str, Any], feedings, session=None) -> Dict[str, List[Dict[str, Any]]]:
    """{feeding: its records}, withdrawn ones too, with what ``owes_its_day`` goes by."""
    from core import care_task_outcomes as outcomes

    records: Dict[str, List[Dict[str, Any]]] = {}
    for record in await db.task_completions.find(
            {"tenant_id": scope["tenant_id"], "barn_id": scope["barn_id"], "task_id": {"$in": sorted(feedings)}},
            {"_id": 0, "id": 1, "task_id": 1, "voided": 1, "voided_by_user_id": 1, "outcome": 1, SETTLED: 1,
             outcomes.PROGRESS_FIELD: 1}, session=session).to_list(None):
        records.setdefault(record["task_id"], []).append(record)
    return records


async def _owing(db, scope: Dict[str, Any], at: datetime, session) -> Dict[str, str]:
    """{feeding: its time} of one instruction, of those that still owe a day, from ``STOPPED_FOR`` before ``at`` on,
    however far ahead."""
    feedings = {f["id"]: f for f in await db.tasks.find(
        {**scope, "scheduled_at": {"$gte": w1.stamp(at - STOPPED_FOR)}}, {"_id": 0, "payload": 0},
        session=session).to_list(None)}
    records = await _records_of(db, scope, feedings, session)
    return {i: f["scheduled_at"] for i, f in feedings.items() if owes_its_day(f, records.get(i, []))}


async def unfinished(db, *, barn_id: str, binding_id: str, now: datetime, session) -> bool:
    """Whether a day of this instruction is still as a record, a withdrawal or a correction left it when it stopped on the
    way, as the caller's transaction reads it. A change saved then would be planned from that day, and could give it a
    second feeding once it is put right (G-142)."""
    return bool(await _owing(db, {"tenant_id": w1.TENANT, "barn_id": barn_id, w1.MARKER: binding_id}, now, session))


async def finish_stopped(db, *, tenant_id: str, now: datetime, barn_id: Optional[str] = None,
                         binding_id: Optional[str] = None) -> List[Exception]:
    """Put right every day left as it was by a record, a withdrawal or a correction that stopped on the way (G-142), and
    write the event of such a withdrawal. The missed-care sweep calls this before it looks for what is owed: a feeding
    brought back late may be missed by then. It looks two days ahead, since one can be recorded early. A change calls it
    for its own instruction, ``binding_id``, before it is planned, and has every day ahead looked at. What a record or a
    correction writes last, its own event among it, waits for that request to be sent again.

    Returns what failed: left for the next sweep, and it stops no other."""
    from task_engine import TaskEngine

    if not await db.care_instruction_selections.find_one({"tenant_id": tenant_id}, {"_id": 1}):
        return []   # no hay instruction was ever saved, and the index the next read needs may not be there
    barns: Dict[str, Dict[str, Any]] = {}
    for feeding in await db.tasks.find({
            "tenant_id": tenant_id, w1.MARKER: binding_id or {"$type": "string"},   # as its index has it
            **({"barn_id": barn_id} if barn_id is not None else {}),
            "scheduled_at": {"$gte": w1.stamp(now - STOPPED_FOR),
                             **({} if binding_id else {"$lt": w1.stamp(now + timedelta(days=2))})}},
            {"_id": 0, "payload": 0}).to_list(None):
        barns.setdefault(feeding["barn_id"], {})[feeding["id"]] = feeding
    failures: List[Exception] = []
    for barn, feedings in barns.items():
        try:
            stopped = await _stopped(db, {"tenant_id": tenant_id, "barn_id": barn}, feedings)
        except Exception as error:
            _log.exception("care_hay_fed: what stopped in barn %s was not read", barn)
            failures.append(error)
            continue
        for task_id, person in stopped.items():
            try:
                await settle(TaskEngine(db), feedings[task_id], actor_id=person)
            except Exception as error:   # logged where it failed
                failures.append(error)
    return failures


async def _stopped(db, here: Dict[str, Any], feedings: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The feedings of one barn that still owe a day (``owes_its_day``), or whose withdrawn record has no event, which is
    the last thing a withdrawal writes; each with who withdrew that record."""
    records = await _records_of(db, here, feedings)
    found: Dict[str, Optional[str]] = {i: None for i, f in feedings.items() if owes_its_day(f, records.get(i, []))}
    # One kept as a double was voided by nobody, and has no event (settle).
    withdrawn = {r["id"]: r for its in records.values() for r in its if r.get("voided_by_user_id")}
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


def _found_at(proofs: List[Mapping[str, Any]], feedings) -> List[str]:
    """Where each of these feedings stood when a change found it that a record kept from it."""
    return [said["scheduled_at"] for p in proofs for said in p.get("held") or () if said["task_id"] in feedings]


async def _settle_once(db, scope: Dict[str, Any], task_id: str, actor_id: Optional[str], session,
                       owing: Optional[Mapping[str, str]] = None) -> None:
    """Put right the day that feeding is on, and first each it was on when a change found it that a record kept from it. A
    person may have moved it since, and that change planned nothing in its place there either. Then say so on its records
    (``SETTLED``), so that none is gone over again. ``owing``: only a day that one of these feedings is or was on."""
    row = await db.tasks.find_one({**scope, "id": task_id}, session=session)
    if not row:
        return
    proofs = await db.care_assignment_proofs.find(scope, {"_id": 0, "held": 1}, session=session).to_list(None)
    stands = w1.utc(row["scheduled_at"])
    for at in [*sorted({w1.utc(when) for when in _found_at(proofs, [task_id])} - {stands}), stands]:
        await _settle_day_of(db, scope, row, at, actor_id, session, owing)
    await _mark_settled(db, scope, [task_id], session)


async def _mark_settled(db, scope: Dict[str, Any], feedings: List[str], session) -> None:
    for its in (await _records_of(db, scope, feedings, session)).values():
        for record in its:
            if record.get(SETTLED) != says(record):
                await db.task_completions.update_one({"id": record["id"], "barn_id": scope["barn_id"]},
                                                     {"$set": {SETTLED: says(record)}}, session=session)


async def _settle_day_of(db, scope: Dict[str, Any], row: Mapping[str, Any], at: datetime, actor_id: Optional[str],
                         session, owing: Optional[Mapping[str, str]] = None) -> None:
    """Put right the day of ``at`` for the instruction of that feeding, which is or was on it then. With ``owing``, only
    if one of those feedings is or was on it too: a person may have put a feeding on a day that nothing owes."""
    from core import care_task_outcomes as outcomes
    from task_engine import TaskEngine

    now = w1.stamp(datetime.now(timezone.utc))
    # Written, not only read: every change of this instruction writes its template too, so one saved at this moment
    # and this can't both go by the day as it was.
    template = await db.task_templates.find_one_and_update(
        {**scope, "id": row.get("template_id")}, {"$set": {"updated_at": now}}, session=session)
    versions = {v["id"]: v for v in await db.care_instruction_versions.find(scope, session=session).to_list(None)}
    mine = versions.get(row.get("instruction_version_id"))
    if not template or not mine:
        return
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
        scope, {"_id": 0, "created_at": 1, "result.effective_from": 1, "result.version_id": 1, "counted": 1, "held": 1,
                "off_plan": 1, "left": 1, "updated": 1}, session=session).to_list(None)
    if owing is not None and not any(on_day(when) for when in [*owing.values(), *_found_at(proofs, owing)]):
        return
    saves, put_right = changes(proofs, versions, clock, key), template.get(PUT_RIGHT) or {}
    found_here = {one for save in saves for one, said in save["held"].items() if on_day(said["scheduled_at"])}
    # Also each that a change left as it was or altered, wherever a person has moved it since: it may have filled this day.
    known = found_here.union(*({*save["left"], *save["counted"], *save["altered"]} for save in saves))
    near = {"$gte": w1.stamp(at - timedelta(days=2)), "$lt": w1.stamp(at + timedelta(days=2))}   # however it is written
    read = await db.tasks.find({**scope, "template_id": template["id"], "$or": [
        {"scheduled_at": near}, {"_id": {"$in": sorted(own)}}, {"id": {"$in": sorted(known)}}]},
        session=session).to_list(None)
    rows = sorted((r for r in read if on_day(r["scheduled_at"])), key=lambda r: w1.utc(r["scheduled_at"]))
    here = [r for r in read if on_day(r["scheduled_at"]) or r["id"] in found_here]   # also each moved from it since
    records = await db.task_completions.find(
        {"barn_id": scope["barn_id"], "task_id": {"$in": [r["id"] for r in here]}},
        {"_id": 0, "id": 1, "task_id": 1, "outcome": 1, "server_received_at": 1, "voided": 1, "voided_by_user_id": 1,
         outcomes.PROGRESS_FIELD: 1}, session=session).to_list(None)
    withdrawn = [c for c in records if c.get("voided_by_user_id")]   # one kept as a double was voided by nobody
    records = [c for c in records if not c.get("voided")]
    for feeding in here:
        status = recorded_status(feeding, [c for c in records if c["task_id"] == feeding["id"]])
        if status != feeding["status"]:   # written, so that the next change and every list go by it too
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
        {"tenant_id": w1.TENANT, "barn_id": scope["barn_id"], "event_type": {"$in": [change.EVENT_TYPE, "task.voided"]},
         "task_id": {"$in": ids}},
        {"_id": 0, "event_type": 1, "task_id": 1, "occurred_at": 1, "payload_snapshot": 1}, session=session).to_list(None)
    ended = {e["payload_snapshot"].get("voided_completion_id"): w1.stamp(w1.utc(e["occurred_at"])) for e in written
             if e["event_type"] == "task.voided"}   # when each record was withdrawn, but for one being withdrawn now
    found = [(e["occurred_at"], e["task_id"], said.get("version_id"), said["scheduled_at"]) for e in written
             for said in [e["payload_snapshot"]] if e["event_type"] == change.EVENT_TYPE and said.get("scheduled_at")]
    found += [(p["created_at"], c["task_id"], p["result"].get("version_id"), c["scheduled_at"])
              for p in proofs for c in p.get("counted") or () if c["task_id"] in ids]
    then_at = {(w1.stamp(w1.utc(saved)), one): when for saved, one, _, when in found}
    found = [said for said in found if said[2] not in starts or w1.utc(starts[said[2]]) <= stands[said[1]]]
    stood: Dict[str, tuple] = {}   # each one's last: (the time it was found at, whether as the day's own there)
    for _, one, version_id, when in sorted(found, key=lambda f: w1.utc(f[0])):
        stood[one] = (when, when in due.get(version_id, ()) or stood.get(one) == (when, True))
    own |= {r["_id"] for r in rows if stood.get(r["id"]) == (w1.stamp(w1.utc(r["scheduled_at"])), True)}

    live = {r["_id"]: recorded_status({"status": "scheduled"}, its) for r in here
            if (its := [c for c in records if c["task_id"] == r["id"]])}
    # Since when each has had a record without a break: a change saved before that found it with a record that is gone, or
    # with none. A record made while an earlier one still stood counts from when that earlier one was made.
    made: Dict[str, str] = {}
    for one, name in ((r["_id"], r["id"]) for r in here if r["_id"] in live):
        made[one] = min(w1.stamp(w1.utc(c["server_received_at"])) for c in records if c["task_id"] == name)
        for when, record in sorted(((w1.stamp(w1.utc(c["server_received_at"])), c["id"]) for c in withdrawn
                                    if c["task_id"] == name), reverse=True):
            if when < made[one] < ended.get(record, now):
                made[one] = when
    waited, passed = kept_back(here, saves, put_right, live=live, made=made, day=day.isoformat(), on_day=on_day)
    first = min(set().union(*waited.values(), *passed.values()), default=None)
    there = replayed([
        {**{k: v for k, v in r.items() if k != "cancel_reason"}, "status": live.get(r["_id"], "scheduled")}
        if r["_id"] in waited else r for r in read], saves, waited, first=first, live=live, made=made,
        versions=set(versions), on_day=on_day, then_at=then_at)
    # Also one that comes back at a time the hay it gets is planned for: a change would have taken it as this day's own.
    own |= {r["_id"] for r in rows if r.get("cancel_reason") in change.OURS
            and w1.stamp(w1.utc(r["scheduled_at"])) in due.get(there[r["_id"]]["instruction_version_id"], ())
            and not there[r["_id"]].get("cancel_reason")}
    given, steps = decide(rows, own, there)
    if first:
        # Written also where that leaves a feeding as it is: a person may move it now, and nothing is owed for it. One that
        # a record of its own still keeps from a change waits on for that change.
        marks = dict(put_right)
        if given:   # while one off the plan stands as given, the day waits on, also where it was put right before
            marks.pop(day.isoformat(), None)
        else:
            # It waits on too while one a change found on it has a record and stands elsewhere: a person moved it since.
            leans = any(r["_id"] in live and not on_day(r["scheduled_at"]) for r in here)
            marks.update(dict.fromkeys([*(() if leans else (day.isoformat(),)),
                                        *(r["id"] for r in rows if r["_id"] in {*passed, *waited} and r["_id"] not in live)],
                                       saves[-1]["saved"]))
        await db.task_templates.update_one({**scope, "id": template["id"]}, {"$set": {PUT_RIGHT: marks}}, session=session)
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
