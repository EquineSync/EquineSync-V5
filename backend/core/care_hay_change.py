"""Changing or ending a horse's versioned hay instruction (FF-08-R003, FF-08-R004).

One action of the hay assignment's own command (``ACTION``), through the same claim, frozen plan, single transaction
and receipt as a new one (core/care_w1_activation.py). Nothing here grants anything: Identity's A1 policy decides.

* **What a change does** (``build_change_plan``). From its first day the new version is in force; the version before it
  is kept as it was, and only its interval in the selection is cut there. An end cuts and adds nothing. Every change
  needs a reason.
* **What happens to the feedings already planned** (``replan``). A feeding is identified by its template and its time,
  and one slot holds one task whatever its status (care_w1_occurrence_unique), so the new plan is laid over the
  feedings already there:

  - a feeding before the change starts, or whose window has opened, or that someone worked on, stays as it is;
  - a feeding still scheduled is updated in place when the new version plans the time it was planned at, and cancelled
    when it doesn't. One a person moved keeps the time they gave it, or is cancelled when that is past the new
    version's days or another feeding now has its own time. One that would be updated, but was moved and also has a
    note or was ever recorded, stays as it is, with the hay it had;
  - a feeding this writer cancelled earlier is reopened when its time comes back, unless it has a note, was ever
    recorded, or was moved to another day. Whoever it was given to keeps it while they can still be given it, and
    otherwise nobody has it;
  - a time whose feeding is there but can be neither updated nor reopened holds the change: its id is that time's;
  - a time with no feeding gets a new one, except on a day whose feeding stays, or that a person gave another day's:
    one instruction is one feeding a day, so a change made while today's is open or done starts the next day;
  - a change that would cancel a feeding on a day of its own and leave that day with none is refused. An end is not,
    nor is a day past the new last day: leaving those with none is what was asked for;
  - one it cancelled can still be recorded, from a page read before the change (core/care_hay_fed.py);
  - each feeding it writes goes to the horse its template is on: a merge moves the template, and leaves with the other
    profile the feedings that were cancelled or recorded by then.

* **What it is checked against.** The request says which version and days the person was shown, and what was to happen
  to each feeding (``feedings_digest``), so a feeding given, opened or cancelled since is a conflict and never a quiet
  difference. The plan names every row it will update with a digest of that row as it was read; it is built once before
  the transaction and again inside it, and the two must be equal, so anything that landed in between refuses this one
  too (``HayChanged``).
"""
from __future__ import annotations

from copy import deepcopy
from datetime import timedelta, timezone, datetime
import hashlib
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import BSON
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from core import care_instruction_versions as w1

ACTION = w1.CHANGE
CANCEL_REASON = "replaced by a changed hay instruction"
END_REASON = "the hay instruction ended"
FED_REASON = "that day's hay was already given"   # core/care_hay_fed.py
OURS = frozenset({CANCEL_REASON, END_REASON, FED_REASON})
RECORDED = frozenset({"completed", "skipped", "in_progress"})   # the statuses only a record gives a feeding


def off_the_plan(task: Mapping[str, Any]) -> bool:
    """Whether this writer took that feeding off the plan. One recorded as done all the same is completed, so it isn't;
    with CARE_TASK_OUTCOMES_ENABLED on, a partial record leaves it off, and is read where the horse's records are."""
    return task.get("status") == "cancelled" and task.get("cancel_reason") in OURS


def taken_off_between(since: str, until: str) -> Dict[str, Any]:
    """The query for the feedings ``off_the_plan`` that are due then."""
    return {w1.MARKER: {"$type": "string"}, "status": "cancelled", "cancel_reason": {"$in": sorted(OURS)},
            "scheduled_at": {"$gte": since, "$lte": until}}


def settled(task: Mapping[str, Any], status: str) -> str:
    """The status a task is left with when a record of it is withdrawn or corrected. A feeding this writer took off the
    plan, recorded from a page not read again since, is done, skipped or off the plan again: never work to do."""
    return "cancelled" if task.get("cancel_reason") in OURS and status not in {"completed", "skipped"} else status


def follows(task: Mapping[str, Any]) -> bool:
    """Whether a task is a feeding of a hay instruction."""
    return isinstance(task.get(w1.MARKER), str)


def as_read(task: Mapping[str, Any]) -> Dict[str, Any]:
    """For the filter of a status write worked out from a hay feeding read before it: only while it is still on, or
    off, the plan as it was read. Another request got there first otherwise, and care_hay_fed.settle, which every such
    writer calls next, goes by what is stored. Nothing for any other task."""
    return {"cancel_reason": task.get("cancel_reason")} if follows(task) else {}


# Ids only, and a category of its own: a screen that does not know the event says "Care update", where one filed under
# feed would read "completed" for a feeding nobody gave.
EVENT_TYPE, EVENT_CATEGORY = "task.instruction_changed", "care_instruction"
HAY_TYPE_MAX, REASON_MAX = 200, 500
NOTHING = "Nothing would change."


class HayChanged(w1.CareAssignmentHeld):
    """The instruction, the horse or a feeding is no longer what the person was shown. Nothing was saved."""


class HayChangeRefused(Exception):
    """A change its own form can put right: [{"field", "code", "message", ...}], each in words."""

    def __init__(self, problems: List[Dict[str, Any]]):
        super().__init__("; ".join(p["code"] for p in problems))
        self.problems = problems


def _refuse(field: str, code: str, message: str, **more):
    raise HayChangeRefused([{"field": field, "code": code, "message": message, **more}])


class HayChangeIn(BaseModel):
    """What the reviewed form sends. A change carries its own hay, typed and reviewed in the form: the meal in Setup,
    which other horses share, is not touched."""
    model_config = ConfigDict(extra="forbid", strict=True)
    horse_id: str = Field(min_length=1, max_length=256)
    meal_id: str = Field(min_length=1, max_length=256)
    horse_source_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    intervals_digest: str = Field(pattern=r"^[0-9a-f]{64}$")   # every version's days, as the person was shown them
    feedings_digest: str = Field(pattern=r"^[0-9a-f]{64}$")   # what the preview said would happen to each feeding
    ends: bool
    reason: str = Field(min_length=1, max_length=REASON_MAX)
    urgent: bool = False   # who feeds the horse must read it before they record a feeding as done (C65)
    effective_from: str
    zone: str
    as_of: str
    hay_type: Optional[str] = Field(default=None, min_length=1, max_length=HAY_TYPE_MAX)
    hay_lbs: Optional[FiniteFloat] = Field(default=None, gt=0)
    effective_until: Optional[str] = None
    local_time: Optional[str] = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    window_minutes_before: Optional[int] = Field(default=None, ge=0, le=1440)
    window_minutes_after: Optional[int] = Field(default=None, ge=0, le=1440)

    @property
    def horizon(self):   # a change plans to its own last day, which due_instants bounds
        return self.effective_until

    @model_validator(mode="after")
    def _whole(self):
        terms = (self.hay_type, self.hay_lbs, self.effective_until, self.local_time, self.window_minutes_before,
                 self.window_minutes_after)
        if any(t is not None for t in terms) if self.ends else any(t is None for t in terms):
            raise ValueError("An end carries no new hay, and a change carries all of it.")
        if not self.reason.strip() or not self.ends and not self.hay_type.strip():
            raise ValueError("A reason and a hay type are words, not spaces.")
        try:
            ZoneInfo(self.zone)
        except (ZoneInfoNotFoundError, ValueError, OSError) as error:
            raise ValueError("The zone is not one the clock knows.") from error
        return self


# ---------------------------------------------------------------- the feedings already planned

def touched(row: Mapping[str, Any], recorded: Set[str]) -> bool:
    """Whether anyone did more to this feeding than move it or give it to a person: a note, a report from community
    help waiting for staff, or any record at all, one withdrawn since included. One started is not "scheduled"."""
    return bool(row.get("notes") or row.get("community_review_state") == "pending" or row["_id"] in recorded)


def fed_nobody(row: Mapping[str, Any]) -> bool:
    """Off the plan, and not recorded as given: its day still needs its hay."""
    return row.get("status") == "cancelled" or row.get("status") == "skipped" and row.get("cancel_reason") in OURS


def replan(tasks: Iterable[Dict[str, Any]], wanted: Mapping[str, str], *, effective_from: str, now: str,
           versions: Set[str], live: Set[str], recorded: Set[str], zone: str, given: Set[str] = frozenset(),
           until: Optional[str] = None, passed: Optional[Mapping[str, str]] = None) -> Dict[str, List[Any]]:
    """{"keep", "update", "cancel", "reopen"}: the existing feedings, each in one; {"create", "hold", "skip"}: the new
    version's times that need a new feeding, whose own feeding can be neither updated nor reopened, or whose day
    already has a feeding that stays or came from another day; {"bare"}: feedings among the cancelled whose first day
    would be left with none; {"counted"}: (feeding, where it stands) for each kept that stands for one of the new
    version's times; {"held"}: (feeding, whether a record of it stands, whether staff had written or once recorded
    anything on it, whether it was off the plan and had fed nobody) for each a record keeps as it is, its own or that
    of another given that day, from the first day on; {"off_plan"}: (feeding, whether staff had written or once recorded
    anything on it) for each other one off the plan by then, from the first day on; {"left"}: (feeding, where it stands)
    for each other one it leaves as it is, from the first day on. So one from the first day on is in one of those four,
    or this updates or cancels it, unless it was cancelled for a reason of the barn's own.

    ``wanted``: each of the new version's times, with the id a feeding planned there gets; ``passed``: the same for the
    first day's time when it has gone by, whose feeding a person may have moved to later that day. ``versions``: every
    one this instruction ever had. ``live``: feedings with an outcome that stands; ``given``: with one that completes
    the feeding, whatever their status says yet; ``recorded``: with any outcome at all, one withdrawn since included.
    ``until``: the end of the new version's days, None for an end."""
    start, moment, clock = w1.utc(effective_from), w1.utc(now), ZoneInfo(zone)
    end = w1.utc(until) if until else None
    slots = {w1.utc(instant): instant for instant in wanted}
    own = {feeding: w1.utc(instant) for instant, feeding in {**(passed or {}), **wanted}.items()}

    def day(when):
        return when.astimezone(clock).date()

    def within(when):
        return when >= start and (end is None or when < end)

    def unfed(row):
        return fed_nobody(row) and row["_id"] not in given

    rows = sorted(((w1.utc(row["scheduled_at"]), row) for row in tasks), key=lambda pair: pair[0])
    at_their_time = {when for when, _ in rows}
    out: Dict[str, List[Any]] = {k: [] for k in ("keep", "update", "cancel", "reopen", "create", "hold", "skip", "bare",
                                                 "counted", "held", "off_plan", "left")}
    cancelled, taken, fed = [], set(), set()
    for when, row in rows:
        by_its_own = row["_id"] in live or row.get("status") in RECORDED
        down = row.get("cancel_reason") == FED_REASON
        if day(when) >= day(start) and (down or by_its_own):
            out["held"].append((row, by_its_own, touched(row, recorded - live), unfed(row) and not down))
        elif day(when) >= day(start) and off_the_plan(row):
            out["off_plan"].append((row, touched(row, recorded)))
        # The new version's time this feeding stands for: its own, or the one it was planned at before a person moved
        # it, whose id it still has, unless another feeding is at that time.
        moved_from = own.get(row["_id"])
        slot = when if when in slots else moved_from if moved_from not in at_their_time else None
        if unfed(row):
            cancelled.append((when, slot, row))
            continue
        opened = w1.utc(row["window_start"]) <= moment if row.get("window_start") else True
        moved, stays = own.get(row["_id"]) != when, slot is not None and within(when)
        if (when < start or opened or row.get("status") != "scheduled" or row["_id"] in live
                or row.get("instruction_version_id") not in versions or moved and stays and touched(row, recorded)):
            out["keep"].append(row)
            fed.add(day(when))
            if stays:
                out["counted"].append((row, w1.stamp(when)))
            elif day(when) >= day(start) and not by_its_own:
                out["left"].append((row, w1.stamp(when)))
        elif stays:
            out["update"].append(row)
            if day(when) != day(slot):   # moved here from another day: this one is not given a second
                fed.add(day(when))
        else:   # its time is not the new version's, or a person moved it past the new version's days
            out["cancel"].append(row)
            slot = None
        if slot is not None:
            taken.add(slot)
    for when, slot, row in cancelled:   # by the time it was planned for, wherever a person had moved it since
        if slot is None or slot in taken or day(slot) in fed:
            out["keep"].append(row)
            continue
        taken.add(slot)
        if off_the_plan(row) and not touched(row, recorded) and within(when) and day(when) == day(slot):
            out["reopen"].append(row)
        else:
            out["keep"].append(row)
            if slot in slots:
                out["hold"].append(slots[slot])
    for when, instant in sorted(slots.items()):
        if when not in taken:
            # A feeding with this time's id that stands elsewhere: a second row can't have it.
            used = any(row["_id"] == wanted[instant] for _, row in rows)
            out["skip" if day(when) in fed else "hold" if used else "create"].append(instant)
    if end is not None:
        left = {day(w1.utc(row["scheduled_at"])) for how in ("keep", "update", "reopen") for row in out[how]
                if how == "reopen" or not unfed(row)} | {day(w1.utc(i)) for i in out["create"]}
        times = {day(when): instant for when, instant in slots.items()}
        for row in out["cancel"]:
            when = w1.utc(row["scheduled_at"])
            if day(when) in left or not within(when):
                continue
            if day(when) in times:   # its own feeding is there, on another day
                out["hold"].append(times[day(when)])
            elif day(when) == day(start):
                out["bare"].append(row)
        out["hold"] = sorted(set(out["hold"]), key=w1.utc)
    return out


# ---------------------------------------------------------------- what is there now

async def can_act(db, barn_id: str, horse: Optional[Mapping[str, Any]], tasks: Iterable[Mapping[str, Any]],
                  session=None) -> Set[str]:
    """The people these feedings were given to who can still be given one: a current account, held by someone who is
    staff at this barn now, whom the horse's owner has not removed. The first two are a reassignment's own rule."""
    from core.facility_maintenance import barn_principals
    from core.horse_ledger_grants import is_removed_custodian
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES

    people = {t["assignee_user_id"] for t in tasks if isinstance(t.get("assignee_user_id"), str)}
    if not people or not horse:
        return set()
    here = await barn_principals(db, barn_id, sorted(people), session=session)
    return {person for person, member in here.items() if member["role"] in STAFF_ASSIGNMENT_TARGET_ROLES
            and not is_removed_custodian({"id": person}, dict(horse))}


async def read_state(db, *, barn_id: str, horse_id: str, meal_id: str, since: str, wanted: Iterable[str],
                     session=None) -> Dict[str, Any]:
    """Every row a change reads, by the binding on this horse's own template and not by horse: a merge moves the
    template to the kept horse, and the instruction's records keep the horse they were set for."""
    from core.care_task_outcomes import PROGRESS_FIELD
    from task_engine import TaskEngine

    async def rows(collection, query, limit=None):
        return await db[collection].find(query, session=session).to_list(limit)

    templates = await rows("task_templates", {"tenant_id": w1.TENANT, "barn_id": barn_id, "category": "feed",
                                              "feed_horse_id": horse_id, "feed_template_id": meal_id}, 2)
    template = templates[0] if len(templates) == 1 else {}
    binding = template.get(w1.MARKER)
    if not isinstance(binding, str):
        return {"template": None}
    scope = {"tenant_id": w1.TENANT, "barn_id": barn_id, w1.MARKER: binding}
    selections = await rows("care_instruction_selections", scope, 2)
    versions = await rows("care_instruction_versions", scope)
    # From the day before, so a feeding on the first day itself is always read: a moved one is written with another
    # form of the same instant, and its text sorts beside it.
    early = w1.stamp(w1.utc(since) - timedelta(days=1))
    tasks = await rows("tasks", {**scope, "template_id": template["id"],
                                 "$or": [{"scheduled_at": {"$gte": early}}, {"_id": {"$in": list(wanted)}}]})
    outcomes = await rows("task_completions", {"tenant_id": w1.TENANT, "barn_id": barn_id,
                                               "task_id": {"$in": [t["id"] for t in tasks]}})
    meals = await rows("feed_templates", {"id": meal_id, "barn_id": barn_id}, 2)
    horses = await rows("horses", {"id": horse_id, "barn_id": barn_id}, 2)
    standing = [o for o in outcomes if o.get("voided") is not True]
    return {"template": template, "selection": selections[0] if len(selections) == 1 else None,
            "versions": {v["id"]: v for v in versions}, "tasks": tasks,
            "live": {o["task_id"] for o in standing},
            "given": {o["task_id"] for o in standing if not o.get(PROGRESS_FIELD)
                      and TaskEngine._outcome_to_status(o.get("outcome")) == "completed"},
            "recorded": {o["task_id"] for o in outcomes},
            "can_act": await can_act(db, barn_id, horses[0] if len(horses) == 1 else None,
                                     [t for t in tasks if off_the_plan(t)], session),
            "meal": meals[0] if len(meals) == 1 else None, "horse": horses[0] if len(horses) == 1 else None}


def digest_of(row: Mapping[str, Any]) -> str:
    """The whole stored row, types included: what a change must find again before it writes."""
    return hashlib.sha256(BSON.encode(dict(row))).hexdigest()


def intervals_digest(selection: Optional[Mapping[str, Any]]) -> str:
    return w1._digest([[i.get("from"), i.get("until"), i.get("version_id")]
                       for i in (selection or {}).get("intervals") or []])


def feedings_digest(plan: Mapping[str, Any], state: Mapping[str, Any]) -> str:
    """What a plan does to each feeding it changes, and when that feeding is: the part of it the person reads in the
    preview. One moved since is a difference, though it is still changed the same way. A note is one only when it
    makes the change leave a feeding a person had moved as it is.
    ``state``: the rows the plan was built from."""
    tasks = {t["_id"]: t for t in state["tasks"]}

    def when(task):
        return [task.get(k) and w1.stamp(w1.utc(task[k])) for k in ("scheduled_at", "window_start", "window_end")]
    return w1._digest([sorted([u["how"], u["id"], *when(tasks[u["id"]])] for u in plan["updates"]
                              if u["collection"] == "tasks"), plan["occurrences"], plan["skipped"]])


def in_force(state: Mapping[str, Any], now) -> Dict[str, Any]:
    """The interval in force now, else the next to start. Raises when there is none to change."""
    held, interval = w1.instruction_in_force((state.get("selection") or {}).get("intervals"), now)
    if held in {w1.UNREADABLE, w1.ENDED}:
        raise HayChanged("no_instruction_to_change")
    return interval


def taken_over(intervals: Iterable[Mapping[str, Any]], start: datetime) -> Mapping[str, Any]:
    """The interval a change from this moment takes over from: the one that covers it, else the last to end by then,
    else the first to start. It is not always the one in force today: a later one may be scheduled for that day."""
    rows = sorted(intervals, key=lambda i: w1.utc(i["from"]))
    begun = [i for i in rows if w1.utc(i["from"]) <= start]
    return begun[-1] if begun else rows[0]


# ---------------------------------------------------------------- the plan

def wanted_ids(data: HayChangeIn, *, barn_id: str, template_id: str) -> Dict[str, str]:
    """The new version's times, each with the id a feeding planned there gets. None for an end."""
    return {} if data.ends else {
        instant: w1._id("occurrence", [w1.TENANT, barn_id, template_id, instant]) for instant in w1.due_instants(data)}


def passed_ids(data: HayChangeIn, *, barn_id: str, template_id: str) -> Dict[str, str]:
    """As ``wanted_ids``, for the first day's time when the change starts later that day: at most the one."""
    start = w1.utc(data.effective_from)
    midnight = start.astimezone(ZoneInfo(data.zone)).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    if data.ends or w1.utc(w1.stamp(midnight)) >= start:
        return {}
    day = {"effective_from": w1.stamp(midnight), "effective_until": w1.stamp(start), "horizon": w1.stamp(start),
           "as_of": w1.stamp(midnight)}
    return wanted_ids(data.model_copy(update=day), barn_id=barn_id, template_id=template_id)


def _terms(version: Mapping[str, Any]) -> tuple:
    says = w1.version_says(version, version.get(w1.MARKER))
    return (says["hay_type"], float(says["hay_lbs"]), says["zone"], says["local_time"],
            version.get("window_minutes_before"), version.get("window_minutes_after"))


def _cut(data: HayChangeIn, intervals: List[Dict[str, Any]], versions: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The intervals left once this change starts, or the refusal when it changes nothing or leaves a gap."""
    from core.care_hay_view import day_text

    start = w1.utc(data.effective_from)
    ends = max(w1.utc(i["until"]) for i in intervals)
    until = None if data.ends else w1.utc(data.effective_until)
    if data.ends and start >= ends:
        _refuse("start", "nothing_changes", NOTHING)
    if not data.ends:
        if start > ends:
            after = ends.astimezone(ZoneInfo(data.zone)).date()
            _refuse("start", "gap", f"Choose {day_text(after)} or earlier as the first day, so no day is left without "
                                    "a hay instruction.", date=after.isoformat())
        running = next((i for i in intervals if w1.utc(i["from"]) <= start < w1.utc(i["until"])), None)
        if (running and w1.utc(running["until"]) == until == ends
                and _terms(versions[running["version_id"]]) == (
                    data.hay_type.strip(), float(data.hay_lbs), data.zone, data.local_time, data.window_minutes_before,
                    data.window_minutes_after)):
            _refuse("start", "nothing_changes", NOTHING)
    left = []
    for interval in intervals:
        if w1.utc(interval["from"]) < start:
            left.append({**interval, "until": w1.stamp(start)} if w1.utc(interval["until"]) > start
                        else dict(interval))
    return left


def _hold_problems(held: List[str], data: HayChangeIn) -> List[Dict[str, Any]]:
    from core.care_hay_view import day_text, time_text

    out = []
    for instant in held:
        local = w1.utc(instant).astimezone(ZoneInfo(data.zone))
        out.append({"field": "time", "code": "time_used", "date": local.date().isoformat(),
                    "message": f"The {time_text(local.strftime('%H:%M'))} feeding on {day_text(local.date())} was "
                               "already planned once, then moved or cancelled, so a change can't plan it again. "
                               "Choose another time, or a first day after it."})
    return out


def _bare_problem(row: Mapping[str, Any], data: HayChangeIn) -> str:
    from core.care_hay_view import day_text, time_text

    local = w1.utc(row["scheduled_at"]).astimezone(ZoneInfo(data.zone))
    return (f"{time_text(data.local_time)} has already passed on {day_text(local.date())}, and that day's "
            f"{time_text(local.strftime('%H:%M'))} feeding would be cancelled. Choose a later time, or a first day "
            "after it.")


def build_change_plan(*, operation: Dict[str, Any], data: HayChangeIn, state: Mapping[str, Any]) -> Dict[str, Any]:
    """The whole plan, frozen before the transaction and built again inside it. Raises ``HayChanged`` when what the
    person was shown no longer stands, and ``HayChangeRefused`` when the form can be put right."""
    from core.care_editor_commands import hay_horse_source_version

    key = operation["receipt_key"]
    barn_id = key["barn_id"]
    template, selection = state.get("template"), state.get("selection")
    if not template or not selection or not state.get("meal") or not state.get("horse"):
        raise HayChanged("no_instruction_to_change")
    if hay_horse_source_version(state["horse"]) != data.horse_source_version:
        raise HayChanged("horse_source_changed")
    binding, as_of, start = template[w1.MARKER], w1.utc(data.as_of), w1.utc(data.effective_from)
    if start < as_of:
        _refuse("start", "start_past", "Choose today or a later day.")
    intervals = selection.get("intervals")
    base = in_force(state, as_of)
    if (intervals_digest(selection) != data.intervals_digest or base["version_id"] != operation["base_version"]
            or any(i["version_id"] not in state["versions"] for i in intervals)):
        raise HayChanged("instruction_changed")
    left = _cut(data, intervals, state["versions"])
    before = taken_over(intervals, start)["version_id"]
    wanted = wanted_ids(data, barn_id=barn_id, template_id=template["id"])
    out = replan(state["tasks"], wanted, effective_from=data.effective_from, now=data.as_of,
                 versions=set(state["versions"]), live=state["live"], given=state.get("given") or frozenset(),
                 recorded=state["recorded"], zone=data.zone,
                 until=data.effective_until, passed=passed_ids(data, barn_id=barn_id, template_id=template["id"]))
    if out["hold"]:
        raise HayChangeRefused(_hold_problems(out["hold"], data))
    if out["bare"]:   # before what a later last day would put right, since this would still be in the way
        _refuse("start", "day_left_without", _bare_problem(out["bare"][0], data))
    if not data.ends and not (out["create"] or out["update"] or out["reopen"]):
        if wanted:   # there are times to come, and every one is a feeding that stays, or its day has one
            _refuse("end", "feeding_stays", "The feeding on the days chosen is already open, recorded or noted, so "
                                            "it stays as it is. Choose a later last day.")
        _refuse("time", "time_passed", "That time has already passed on the days chosen. Choose a later time or a "
                                       "later last day.")
    version_id = None if data.ends else w1._id("version", [key["_id"], operation["fingerprint"]])
    content = None if data.ends else w1._ProducerMeal.model_validate(
        {"meal": state["meal"].get("meal") or "", "hay_type": data.hay_type.strip(), "hay_lbs": data.hay_lbs}
    ).model_dump()
    since = w1.stamp(start)
    until = None if data.ends else w1.stamp(w1.utc(data.effective_until))
    rows = [("care_instruction_selections", selection, "cut"), ("task_templates", template, "template"),
            *[("tasks", row, how) for how in ("update", "cancel", "reopen") for row in out[how]]]
    return {
        "schema_version": 1, "action": ACTION, "receipt_id": key["_id"], "proof_id": w1._id("proof", key["_id"]),
        "audit_id": w1._id("audit", key["_id"]), "binding_id": binding, "version_id": version_id,
        "before_version_id": before, "template_id": template["id"], "horse_id": data.horse_id,
        "meal_id": data.meal_id, "barn_id": barn_id, "tenant_id": w1.TENANT, "ends": data.ends,
        "reason": data.reason.strip(), "urgent": data.urgent, "horse_source_version": data.horse_source_version,
        "source": None if data.ends else {
            "barn_id": barn_id, "meal_id": data.meal_id, "content": content, "content_digest": w1._digest(content),
            "provenance": "reviewed_change", "replaces": before},
        "effective_from": since, "effective_until": until, "zone": data.zone, "local_time": data.local_time,
        "window_minutes_before": data.window_minutes_before, "window_minutes_after": data.window_minutes_after,
        "as_of": w1.stamp(as_of),
        # Where the feedings planned stop: the new version's last day, or an end's day, or now for an instruction ended
        # before it ever started.
        "horizon": until or min(since if left else w1.stamp(as_of), template.get("materialized_until") or since,
                                key=w1.utc),
        "occurrences": out["create"], "occurrence_keys": [wanted[i] for i in out["create"]], "skipped": out["skip"],
        # Reopened, and given back to nobody: whoever had it can no longer be given it.
        "unassigned": [row["_id"] for row in out["reopen"]
                       if row.get("assignee_user_id") and row["assignee_user_id"] not in state["can_act"]],
        "intervals": left + ([] if data.ends else [{"from": since, "until": until, "version_id": version_id}]),
        "updates": [{"collection": c, "id": row["_id"], "was": digest_of(row), "how": how} for c, row, how in rows],
        **{how: [{"task_id": row["id"], "scheduled_at": when} for row, when in out[how]] for how in ("counted", "left")},
        "held": [{"task_id": row["id"], "recorded": recorded, "noted": noted, "scheduled_at": row["scheduled_at"],
                  "window_start": row.get("window_start"), "version_id": row.get("instruction_version_id"),
                  "off": off} for row, recorded, noted, off in out["held"]],
        "off_plan": [{"task_id": row["id"], "noted": noted, "scheduled_at": row["scheduled_at"],
                      "window_start": row.get("window_start"), "version_id": row.get("instruction_version_id")}
                     for row, noted in out["off_plan"]]}


# ---------------------------------------------------------------- the records

def terms(version: Mapping[str, Any], version_id: str, digest: str, scheduled_at: str) -> Dict[str, Any]:
    """What a version puts on a feeding that is already there: its hay, and its window around the time it stands at.
    ``version`` is a stored version, or the plan of one."""
    at = w1.utc(scheduled_at)
    return {"instruction_version_id": version_id,
            "window_start": w1.stamp(at - timedelta(minutes=version["window_minutes_before"])),
            "window_end": w1.stamp(at + timedelta(minutes=version["window_minutes_after"])),
            "payload": {**version["source"]["content"], "instruction_version_id": version_id,
                        "instruction_plan_digest": digest}}


def _posts(plan: Dict[str, Any], digest: str, how: str, row: Dict[str, Any], staged_at: str) -> Dict[str, Any]:
    """One updated row as it will stand. Identity's A1 policy refuses a field outside its own list for each kind."""
    post = deepcopy(row)
    if how == "cut":
        return {**post, "intervals": deepcopy(plan["intervals"])}
    post["updated_at"] = staged_at
    if how == "template":
        post["materialized_until"] = plan["horizon"]
        if plan["version_id"]:
            post["instruction_version_id"] = plan["version_id"]
        return post
    post["linked_horse_ids"] = [plan["horse_id"]]
    if how == "cancel":
        post.update(status="cancelled", cancel_reason=END_REASON if plan["ends"] else CANCEL_REASON)
        if plan["version_id"]:
            post["superseded_by_version_id"] = plan["version_id"]
        return post
    if how == "reopen":
        post["status"] = "scheduled"
        post.pop("cancel_reason", None)
        post.pop("superseded_by_version_id", None)
        if row["_id"] in plan["unassigned"]:
            post["assignee_user_id"] = None
    post.update(terms(plan, plan["version_id"], digest, row["scheduled_at"]))
    return post


def change_records(plan: Dict[str, Any], digest: str, operation: Dict[str, Any], state: Mapping[str, Any], *,
                   actor_name: Optional[str], staged_at: str) -> List[tuple]:
    """("insert", collection, row) and ("update", collection, row as it was, row as it will be), in write order."""
    from core.audit import build_entry
    from task_engine import TaskEngine

    common = {"tenant_id": plan["tenant_id"], "barn_id": plan["barn_id"], "horse_id": plan["horse_id"],
              "feed_template_id": plan["meal_id"], w1.MARKER: plan["binding_id"], "created_at": staged_at}
    actor_id = operation["receipt_key"]["actor_id"]
    held = {(c, r["_id"]): r for c, rs in (("care_instruction_selections", [state["selection"]]),
                                           ("task_templates", [state["template"]]), ("tasks", state["tasks"]))
            for r in rs}
    records: List[tuple] = []
    if plan["version_id"]:
        records.append(("insert", "care_instruction_versions", {
            **common, "_id": plan["version_id"], "id": plan["version_id"], "effective_from": plan["effective_from"],
            "effective_until": plan["effective_until"], "zone": plan["zone"], "local_time": plan["local_time"],
            "window_minutes_before": plan["window_minutes_before"],
            "window_minutes_after": plan["window_minutes_after"], "source": plan["source"], "reason": plan["reason"],
            "replaces_version_id": plan["before_version_id"], "receipt_id": plan["receipt_id"],
            "plan_digest": digest}))
    events = []
    for update in plan["updates"]:
        row = held[(update["collection"], update["id"])]
        records.append(("update", update["collection"], row, _posts(plan, digest, update["how"], row, staged_at)))
        if update["collection"] == "tasks":
            event_id = w1._id("event", [row["_id"], EVENT_TYPE, plan["receipt_id"]])
            events.append(("insert", "task_events", {
                "_id": event_id, "id": event_id, "tenant_id": plan["tenant_id"], "barn_id": plan["barn_id"],
                "event_type": EVENT_TYPE, "task_id": row["id"], "category": EVENT_CATEGORY,
                "subject_horse_ids": [plan["horse_id"]], "location_id": None, "actor_user_id": actor_id,
                "occurred_at": staged_at, "payload_snapshot": {
                    "before_version_id": row.get("instruction_version_id"), "version_id": plan["version_id"],
                    # When it stood: nothing else says a change took one a person had moved here (care_hay_fed).
                    "scheduled_at": w1.stamp(w1.utc(row["scheduled_at"]))}}))
    tasks, created = TaskEngine.build_w1_hay_occurrences(plan, digest, staged_at=staged_at)
    records += [("insert", "tasks", t) for t in tasks]
    records += events + [("insert", "task_events", e) for e in created]
    records.append(("insert", "care_assignment_proofs", {
        **common, "_id": plan["proof_id"], "id": plan["proof_id"], "operation": deepcopy(operation),
        "result": w1.proof_projection(plan, digest), "task_ids": [t["id"] for t in tasks],
        "event_ids": [r[-1]["id"] for r in events] + [e["id"] for e in created], "audit_id": plan["audit_id"],
        # The feedings that it left as they are, for its own times (``counted``) or not (``left``), those a record kept from
        # it, and those off the plan by then: nothing else says how it found them (care_hay_fed).
        "updated": deepcopy(plan["updates"]), "counted": deepcopy(plan["counted"]), "held": deepcopy(plan["held"]),
        "off_plan": deepcopy(plan["off_plan"]), "left": deepcopy(plan["left"]),
        "authorization": None}))
    records.append(w1.owed_notice(plan, actor_id=actor_id, actor_name=actor_name, staged_at=staged_at))
    counts = {how: sum(u["how"] == how for u in plan["updates"]) for how in ("update", "cancel", "reopen")}
    entry = build_entry(action="care.hay_assignment.ended" if plan["ends"] else "care.hay_assignment.changed",
                        user={"id": actor_id}, barn_id=plan["barn_id"], resource_type="horse",
                        resource_id=plan["horse_id"], metadata={
                            "receipt_id": plan["receipt_id"], "before_version_id": plan["before_version_id"],
                            "version_id": plan["version_id"], "reason": plan["reason"], "urgent": plan["urgent"],
                            "planned_count": len(tasks),
                            "updated_count": counts["update"], "cancelled_count": counts["cancel"],
                            "reopened_count": counts["reopen"]})
    entry.update(_id=plan["audit_id"], id=plan["audit_id"])
    records.append(("insert", "audit_log", entry))
    return records


# ---------------------------------------------------------------- the save

def unclaimed(barn_id: str, base_version: str) -> Dict[str, Any]:
    """An operation for a plan nobody has claimed: the preview's and the preflight's, read and thrown away."""
    return {"receipt_key": {"_id": "unclaimed", "barn_id": barn_id}, "fingerprint": "unclaimed",
            "base_version": base_version}


async def plan_for(db, *, operation: Dict[str, Any], data: HayChangeIn, session=None, previewing: bool = False):
    """(plan, the rows it was built from), as the database stands in this read. Raises ``HayChanged`` when it would do
    something else to a feeding than the person was shown; the preview itself, ``previewing``, is what shows them."""
    key = operation["receipt_key"]
    first = await read_state(db, barn_id=key["barn_id"], horse_id=data.horse_id, meal_id=data.meal_id,
                             since=data.effective_from, wanted=[], session=session)
    if not first["template"]:
        raise HayChanged("no_instruction_to_change")
    wanted = wanted_ids(data, barn_id=key["barn_id"], template_id=first["template"]["id"])
    state = await read_state(db, barn_id=key["barn_id"], horse_id=data.horse_id, meal_id=data.meal_id,
                             since=data.effective_from, wanted=wanted.values(), session=session)
    plan = build_change_plan(operation=operation, data=data, state=state)
    if not previewing and feedings_digest(plan, state) != data.feedings_digest:
        raise HayChanged("feedings_changed")
    return plan, state


async def stage_hay_change(db, *, original, operation, raw_data, session, view):
    """Stage one change in the owner's active transaction; the counterpart of ``w1.stage_hay_assignment``."""
    from core import care_hay_fed
    from core import editor_commands as commands

    w1.require_w1_readiness(db)
    data = HayChangeIn.model_validate(raw_data)
    key = operation["receipt_key"]
    if ((key.get("adapter"), key.get("action")) != (w1.ADAPTER, ACTION)
            or operation["context"].get("subject_id") != data.horse_id
            or commands.version({"context": operation["context"], "data": raw_data,
                                 "base_version": operation["base_version"]}) != operation["fingerprint"]):
        raise w1.CareAssignmentHeld("original_operation_mismatch")
    principal, frozen = await w1.open_stage(db, original=original, operation=operation, session=session)
    try:
        plan, state = await plan_for(db, operation=operation, data=data, session=session)
    except HayChangeRefused as error:   # it could be planned a moment ago, so something moved
        raise HayChanged("feedings_changed") from error
    if w1._json(plan) != w1._json(frozen["plan"]):
        raise HayChanged("plan_changed")
    moment = datetime.now(timezone.utc)
    touched = {u["id"] for u in plan["updates"] if u["how"] in {"update", "cancel"}}
    if any(w1.utc(t["window_start"]) <= moment for t in state["tasks"] if t["_id"] in touched):
        raise HayChanged("a_feeding_opened")   # it stays as it is, so what the person was shown no longer holds
    if await care_hay_fed.unfinished(db, barn_id=key["barn_id"], binding_id=plan["binding_id"], now=moment, session=session):
        raise HayChanged("a_correction_is_unfinished")   # one that stopped since the change was planned
    actor = await db.users.find_one({"id": original.actor_id}, {"_id": 0, "full_name": 1}, session=session) or {}

    def records(staged_at):
        return change_records(frozen["plan"], frozen["digest"], operation, state, actor_name=actor.get("full_name"),
                              staged_at=staged_at)
    return await w1.finish_stage(db, original=original, operation=operation, principal=principal, frozen=frozen,
                                 source={"barn_id": original.barn_id, "meal_id": data.meal_id}, records=records,
                                 session=session, view=view)
