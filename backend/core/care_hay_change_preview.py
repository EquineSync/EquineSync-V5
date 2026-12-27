"""What a change to a horse's hay instruction, or its end, would do to each feeding (FF-08-R003, FF-08-R004).

The read behind the change form, mounted with W1 (core/care_w1_activation.py). It runs the save's own planner
(``care_hay_change.plan_for``) on what is there now, so what it shows is what a save would do, and it says in words
what the save can only refuse. It writes nothing and grants nothing.

Each feeding from the first day on is ``new``, ``changed`` (same time, new hay), ``back`` (cancelled by an earlier
change, planned again), ``cancelled``, or ``kept`` (already open or recorded, so it stays as it is).

``command`` is the save, filled in except for the reason: the form asks for it and adds it to the data it sends.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from core import care_hay_change as change
from core import care_hay_change_paths as paths
from core import care_hay_view as view
from core import care_instruction_versions as w1
from core import care_w1_activation as activation

_POUNDS = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,4})?")
_WHAT = {"update": "changed", "cancel": "cancelled", "reopen": "back"}

BLOCKS = {
    "create_not_open": "Changing a hay instruction is not available yet.",
    "not_ready": view.BLOCKS["not_ready"],
    "horse_merged": view.BLOCKS["horse_merged"],
    "not_home_barn": "Only someone whose own barn this is can change a hay instruction.",
    "none_to_change": "This meal has no hay instruction to change.",
    "already_ended": "This instruction has already ended.",
    "unreadable": "This instruction cannot be read, so it cannot be changed.",
    "changed_just_now": "This horse, its instruction or one of its feedings changed just now. Check it again.",
    "owner_approval_needed": paths.REQUEST_REFUSAL,
}


def _block(code: str) -> Dict[str, str]:
    return {"code": code, "message": BLOCKS[code]}


def _hay_asked(hay_type: str, hay_lbs: str):
    """(type, pounds, problems), by the rule a new instruction's hay is held to: a type, and a number above 0."""
    kind, problems = hay_type.strip(), []
    if not kind:
        problems.append(view._problem("hay_type", "hay_type_missing", "Enter the hay type."))
    elif len(kind) > change.HAY_TYPE_MAX:
        problems.append(view._problem("hay_type", "hay_type_too_long",
                                      f"Keep the hay type to {change.HAY_TYPE_MAX} characters."))
    pounds = float(hay_lbs) if _POUNDS.fullmatch(hay_lbs.strip()) else 0.0
    if pounds <= 0:
        problems.append(view._problem("hay_lbs", "hay_lbs_missing", "Enter the hay in pounds, more than 0."))
    # A whole amount goes back as a browser sends it (2, not 2.0): the save's fingerprint covers what the form sends.
    return kind, int(pounds) if pounds.is_integer() else pounds, problems


def _shown(version: Mapping[str, Any], interval: Mapping[str, Any]) -> Dict[str, Any]:
    says = w1.version_says(version, version.get(w1.MARKER))
    return {"version_id": version["id"], **view._hay(says), "zone": says["zone"], "local_time": says["local_time"],
            "window_minutes_before": version.get("window_minutes_before"),
            "window_minutes_after": version.get("window_minutes_after"),
            "effective_from": interval["from"], "effective_until": interval["until"]}


def _feedings(plan: Mapping[str, Any], state: Mapping[str, Any], zone) -> List[Dict[str, Any]]:
    """Every feeding from the first day on, soonest first, each with what this would do to it."""
    def row(when, what, start, end):
        return {"scheduled_at": when, "local": w1.utc(when).astimezone(zone).isoformat(), "what": what,
                "window_start": start, "window_end": end}

    def planned(when, what):
        at = w1.utc(when)
        return row(when, what, w1.stamp(at - timedelta(minutes=plan["window_minutes_before"])),
                   w1.stamp(at + timedelta(minutes=plan["window_minutes_after"])))
    how = {u["id"]: u["how"] for u in plan["updates"] if u["collection"] == "tasks"}
    first = w1.utc(plan["effective_from"]).astimezone(zone).date()
    out = [planned(when, "new") for when in plan["occurrences"]]
    for task in state["tasks"]:
        when, done = task["scheduled_at"], how.get(task["_id"])
        if done in {"update", "reopen"}:
            out.append(planned(when, _WHAT[done]))
        elif done == "cancel" or ((task.get("status") != "cancelled" or task["id"] in state["given"])
                                  and w1.utc(when).astimezone(zone).date() >= first):
            out.append(row(when, _WHAT.get(done, "kept"), task.get("window_start"), task.get("window_end")))
    return sorted(out, key=lambda r: w1.utc(r["scheduled_at"]))


async def preview(db, *, user: Mapping[str, Any], horse: Mapping[str, Any], meal_id: str, ends: bool, start: str,
                  end: str, local_time: str, before: str, after: str, hay_type: str, hay_lbs: str,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    from fastapi import HTTPException

    from core.care_editor_commands import hay_horse_source_version
    from core.tenancy import resolve_barn_id

    now = now or datetime.now(timezone.utc)
    barn_id = resolve_barn_id(user)
    meal = await db.feed_templates.find_one({"id": meal_id, "barn_id": barn_id}, {"_id": 0})
    if not meal:
        raise HTTPException(404, "Meal not found")
    clock = await view._barn_clock(db, barn_id)
    zone = clock[0]
    answer = {"horse_id": horse["id"], "meal_id": meal_id, "meal": meal.get("meal"), **view._zone_shown(clock),
              "as_of": w1.stamp(now), "valid_until": w1.stamp(now + activation.AS_OF_TOLERANCE), "ends": ends,
              "before": None, "after": None, "feedings": [], "problems": [], "can_change": False, "reason": None,
              "command": None}
    state = await change.read_state(db, barn_id=barn_id, horse_id=horse["id"], meal_id=meal_id, since=w1.stamp(now),
                                    wanted=[])
    if not state["template"]:
        return {**answer, "reason": _block("none_to_change")}
    held, interval = w1.instruction_in_force((state["selection"] or {}).get("intervals"), now)
    if held == w1.ENDED:
        return {**answer, "reason": _block("already_ended")}
    try:
        answer["before"] = _shown(state["versions"][interval["version_id"]], interval)
    except (w1.CareAssignmentHeld, KeyError, TypeError):   # an unreadable selection has no interval either
        return {**answer, "reason": _block("unreadable")}

    code = view._person_block(db, user, horse)
    if code is None and await paths.path_for(db, user, barn_id, horse) != paths.DIRECT:
        code = "owner_approval_needed"
    answer["reason"] = _block(code) if code else None

    first, last, early, late, problems = view._checked(zone, now, start=start, end=end, local_time=local_time,
                                                       before=before, after=after)
    hay, pounds = None, None
    if ends:
        problems = [p for p in problems if p["field"] == "start"]   # an end asks for nothing else
    else:
        hay, pounds, missing = _hay_asked(hay_type, hay_lbs)
        problems += missing
        if not problems:
            problems += view._clock_problems(zone, now, first, last, local_time)
    answer["problems"] = problems
    if problems:
        return answer
    # From today it is in force from now, never from an earlier hour nobody was told about.
    data = {"horse_id": horse["id"], "meal_id": meal_id, "horse_source_version": hay_horse_source_version(horse),
            "intervals_digest": change.intervals_digest(state["selection"]), "ends": ends,
            "effective_from": w1.stamp(max(view._day_start(first, zone), now)), "zone": zone.key,
            "as_of": w1.stamp(now)}
    if not ends:
        data.update(hay_type=hay, hay_lbs=pounds, local_time=local_time, window_minutes_before=early,
                    window_minutes_after=late,
                    effective_until=w1.stamp(view._day_start(last + timedelta(days=1), zone)))
    base = answer["before"]["version_id"]
    try:
        plan, planned_from = await change.plan_for(
            db, operation=change.unclaimed(barn_id, base),
            data=change.HayChangeIn.model_validate({**data, "reason": "Asked for in the form",
                                                    "feedings_digest": "0" * 64}), previewing=True)
    except change.HayChangeRefused as error:
        return {**answer, "problems": error.problems}
    except w1.CareAssignmentHeld as error:   # it changed between these two reads, or a record it needs is unreadable
        found = "changed_just_now" if isinstance(error, change.HayChanged) else "unreadable"
        return {**answer, "reason": answer["reason"] or _block(found)}
    answer["feedings"] = _feedings(plan, planned_from, zone)
    # What the chosen day would have had, which is not today's when a later version was already scheduled.
    replaced = change.taken_over(planned_from["selection"]["intervals"], w1.utc(plan["effective_from"]))
    answer["before"] = _shown(planned_from["versions"][replaced["version_id"]], replaced)
    if not ends:
        answer["after"] = {**view._hay({"hay_type": hay, "hay_lbs": pounds}), "first_day": first.isoformat(),
                           "last_day": last.isoformat(),
                           **{k: data[k] for k in ("effective_from", "effective_until", "local_time",
                                                   "window_minutes_before", "window_minutes_after")}}
    if answer["reason"] is None:
        data["feedings_digest"] = change.feedings_digest(plan, planned_from)
        answer.update(can_change=True, command={
            "adapter": w1.ADAPTER, "action": change.ACTION, "base_version": base,
            "context": {"subject_id": horse["id"], "record_id": meal_id,
                        "source_version": activation.SOURCE_VERSION}, "data": data})
    return answer
