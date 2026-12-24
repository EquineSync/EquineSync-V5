"""What a horse's versioned hay instructions say, and what a new one would do (FF-08-R001/R003/R010, FF-21-R001/R008).

Two reads for barn management and trainers, mounted with W1 (core/care_w1_activation.py). Neither claims or grants
anything, and Identity's A1 policy still decides every assignment. The instructions read writes one thing: an owner
notice a save still owes (core/care_hay_notices).

* ``instructions_view``: each meal's instruction now, the ones to come and the ones before, who set each, the feedings
  still open, and whether a new one can start, or the one reason it cannot.
* ``preview``: the exact feedings a start day, last day and time would plan, or each field to change and why. When a
  new one can start it also returns the command to send, already filled in, so what was previewed is what is sent.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from core import care_instruction_versions as w1
from core import care_w1_activation as activation

UNIT = "lb"   # W1 stores pounds only
MAX_PLAN = timedelta(days=14)   # the bound care_instruction_versions.due_instants refuses past
# Read with fullmatch: a $ would also take a time that ends in a line break, which the command's own model refuses.
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_MINUTES = re.compile(r"[0-9]{1,4}")

# Why a new instruction cannot start for a meal, in words a barn manager can act on.
BLOCKS = {
    "create_not_open": "Versioned hay instructions are not available to start yet.",
    "not_ready": "Versioned hay instructions are not set up here yet.",
    "horse_merged": "This profile was merged into another horse. Use that horse's profile.",
    "not_home_barn": "Only someone whose own barn this is can start a versioned instruction.",
    "already_versioned": "This meal already has a versioned instruction.",
    "already_scheduled": "This meal is on the feed schedule now, or was before, so it cannot start a versioned "
                         "instruction yet.",
    "not_hay_only": "A versioned instruction covers hay only. This meal has something else in it.",
    "hay_missing": "This meal has no hay type or no hay amount.",
    "meal_unconfirmed": "How this meal was saved cannot be confirmed. Barn management can add it again in Setup and "
                        "remove this one, then start here.",
}


def _block(code: str) -> Dict[str, str]:
    return {"code": code, "message": BLOCKS[code]}


def day_text(day: date) -> str:
    return f"{day.strftime('%A, %B')} {day.day}, {day.year}"


def time_text(value: str) -> str:
    hour, minute = map(int, value.split(":"))
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


# ---------------------------------------------------------------- can one start

def saved_input(meal: Mapping[str, Any], receipt: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """The exact input the setup wizard's command saved this hay-only meal with, proved by its fingerprint.

    The receipt keeps only a hash of that input, so each form the wizard can send is tried: a match is the input, and
    no match is None, never a guess. A whole amount is tried as a browser sends it (2, not 2.0): the two hash
    differently, and a browser could not send 2.0 back.
    """
    from core import onboarding_commands

    amount = meal.get("hay_lbs")
    if not receipt or type(amount) not in {int, float}:
        return None
    amount = int(amount) if float(amount).is_integer() else amount
    for extra in ({}, {"grain_lbs": 0}):   # a grain weight typed as 0 is sent; one left empty is not
        data = {"meal": meal.get("meal"), "hay_type": meal.get("hay_type"), "hay_lbs": amount, **extra}
        if onboarding_commands.version({"data": data, "base_version": "new"}) == receipt.get("fingerprint"):
            return data
    return None


def _content_block(meal: Mapping[str, Any]) -> Optional[str]:
    if (meal.get("grain_type") not in (None, "") or meal.get("grain_lbs") not in (None, 0)
            or any(meal.get(k) not in (None, "") for k in ("supplements", "med_timing", "instructions"))):
        return "not_hay_only"
    amount = meal.get("hay_lbs")
    if not (meal.get("hay_type") or "").strip() or type(amount) not in {int, float} or amount <= 0:
        return "hay_missing"
    return None


def _person_block(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> Optional[str]:
    """The reasons that hold for every meal. The command and Identity's A1 policy check them again, except that a
    merged horse is refused only here while new instructions are closed."""
    from core import recovery_care_editors as identity

    if not activation.CREATE_OPEN:
        return "create_not_open"
    if not activation.active(db):
        return "not_ready"
    if horse.get("lifecycle_state") == "merged":
        return "horse_merged"
    try:
        principal = identity.principal_context_from_authenticated_user(user)
    except identity.CareAuthorityUnavailable:
        return "not_home_barn"
    return None if principal.requested_barn_id is None and principal.membership_id is None else "not_home_barn"


async def _receipts(db, barn_id: str, meal_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Each meal's one completed save. A meal two receipts claim is left out: neither is picked."""
    found: Dict[str, List[Dict[str, Any]]] = {}
    rows = await db.onboarding_command_receipts.find(
        {"barn_id": barn_id, "action": "feed_templates", "state": "completed", "result.id": {"$in": meal_ids}},
        {"_id": 0, "actor_id": 1, "request_id": 1, "fingerprint": 1, "result": 1}).to_list(None) if meal_ids else []
    for row in rows:
        found.setdefault((row.get("result") or {}).get("id"), []).append(row)
    return {meal: rows[0] for meal, rows in found.items() if len(rows) == 1}


def _meal_block(meal, *, person, link, receipt) -> Optional[str]:
    if person:
        return person
    if link:
        return "already_versioned" if w1.MARKER in link else "already_scheduled"
    return _content_block(meal) or (None if saved_input(meal, receipt) else "meal_unconfirmed")


# ---------------------------------------------------------------- what is there now

def _hay(content: Mapping[str, Any]) -> Dict[str, Any]:
    """The hay alone: a versioned instruction covers nothing else the meal holds."""
    from core.feed_schedule import ration_text
    hay_type, amount = content.get("hay_type"), content.get("hay_lbs")
    return {"hay_type": hay_type, "amount": amount, "unit": UNIT,
            "hay": ration_text({"hay_type": hay_type, "hay_lbs": amount})}


def _versions_shown(selection, versions, authors, now, owners_told=None) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    """Every version of one meal by state, or None when any part cannot be read: a partial history is not shown as
    the whole one."""
    shown = {w1.CURRENT: [], w1.SCHEDULED: [], w1.ENDED: []}
    try:
        for interval in selection["intervals"]:
            version = versions[interval["version_id"]]
            says = w1.version_says(version, selection[w1.MARKER])
            shown[w1.interval_state(interval, now)].append({
                "version_id": version["id"], **_hay(says),
                "effective_from": interval["from"], "effective_until": interval["until"],
                "zone": says["zone"], "local_time": says["local_time"],
                "window_minutes_before": version.get("window_minutes_before"),
                "window_minutes_after": version.get("window_minutes_after"),
                # Why it replaced the one before it, in the words of whoever changed it; None for a first one.
                "change_reason": version.get("reason"),
                "set_at": version["created_at"], "set_by": authors.get(version["id"]),
                "owner_side": (owners_told or {}).get(version["id"])})
    except (w1.CareAssignmentHeld, KeyError, TypeError):
        return None
    shown[w1.SCHEDULED].sort(key=lambda v: w1.utc(v["effective_from"]))
    shown[w1.ENDED].sort(key=lambda v: w1.utc(v["effective_until"]), reverse=True)
    return shown


async def _authors(db, scope) -> Dict[str, Dict[str, Any]]:
    """Who set each version, from the proof its save wrote: never the person who described the meal."""
    proofs = await db.care_assignment_proofs.find(
        scope, {"_id": 0, "result.version_id": 1, "operation.receipt_key.actor_id": 1}).to_list(None)
    actors = {(p.get("result") or {}).get("version_id"):
              ((p.get("operation") or {}).get("receipt_key") or {}).get("actor_id") for p in proofs}
    ids = sorted({a for a in actors.values() if isinstance(a, str)})
    names = {u["id"]: u.get("full_name") for u in await db.users.find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(None)} if ids else {}
    return {version: {"id": actor, "name": names.get(actor)} for version, actor in actors.items() if actor}


async def _open_feedings(db, barn_id: str, templates: List[str], bindings: List[str],
                         now) -> Dict[str, List[Dict[str, Any]]]:
    """Each meal's feedings with no outcome yet, soonest first, with the status Today shows."""
    from task_engine import TERMINAL_TASK_STATUSES, TaskEngine

    out: Dict[str, List[Dict[str, Any]]] = {}
    rows = await db.tasks.find(
        {"tenant_id": w1.TENANT, "barn_id": barn_id, "template_id": {"$in": templates},
         w1.MARKER: {"$in": bindings}, "status": {"$nin": sorted(TERMINAL_TASK_STATUSES)}},
        {"_id": 0, "id": 1, "scheduled_at": 1, "window_start": 1, "window_end": 1, "status": 1,
         "instruction_version_id": 1, w1.MARKER: 1}).to_list(None)
    for row in sorted(rows, key=lambda t: w1.utc(t["scheduled_at"])):
        out.setdefault(row[w1.MARKER], []).append({
            "task_id": row["id"], "scheduled_at": row["scheduled_at"], "window_start": row.get("window_start"),
            "window_end": row.get("window_end"), "status": TaskEngine._derive_status(row, now),
            "version_id": row.get("instruction_version_id")})
    return out


async def _barn_clock(db, barn_id: str):
    """(zone, whether the barn chose it). A barn that never did runs on the app's default, which an instruction would
    then keep, so a reader is told."""
    from core.barn_clock import barn_settings, valid_timezone, zone_for

    name = (await barn_settings(db, barn_id)).get("timezone")
    return zone_for(name), valid_timezone(name)


def _zone_shown(clock) -> Dict[str, Any]:
    zone, chosen = clock
    return {"zone": zone.key, "zone_chosen": chosen}


async def _links(db, barn_id: str, horse_id: str) -> Dict[str, Dict[str, Any]]:
    """The horse's feed task template for each meal, ordinary or versioned, switched on or off."""
    rows = await db.task_templates.find(
        {"tenant_id": w1.TENANT, "barn_id": barn_id, "category": "feed", "feed_horse_id": horse_id},
        {"_id": 0, "id": 1, "feed_template_id": 1, "active": 1, w1.MARKER: 1, "materialized_until": 1}).to_list(None)
    links: Dict[str, Dict[str, Any]] = {}
    for row in rows:   # a versioned one wins over a stray ordinary one, which W1's unique index refuses anyway
        if row.get("feed_template_id") not in links or w1.MARKER in row:
            links[row.get("feed_template_id")] = row
    return links


async def instructions_view(db, *, user: Mapping[str, Any], horse: Mapping[str, Any],
                            now: Optional[datetime] = None) -> Dict[str, Any]:
    from core.feed_schedule import meal_order
    from core.tenancy import resolve_barn_id

    now = now or datetime.now(timezone.utc)
    barn_id = resolve_barn_id(user)
    zone = await _barn_clock(db, barn_id)
    meals = sorted(await db.feed_templates.find({"barn_id": barn_id}, {"_id": 0}).to_list(None), key=meal_order)
    links = await _links(db, barn_id, horse["id"])
    marked = [l for l in links.values() if isinstance(l.get(w1.MARKER), str)]
    bindings = sorted(l[w1.MARKER] for l in marked)
    # By the binding on this horse's own template and not by horse: a merge moves the template to the kept horse, and
    # the versions keep the horse they were set for.
    scope = {"tenant_id": w1.TENANT, "barn_id": barn_id, w1.MARKER: {"$in": bindings}}
    selections, versions, authors, feedings, owners_told = {}, {}, {}, {}, {}
    if bindings:
        from core import care_hay_notices
        await care_hay_notices.settle_for_horse(db, barn_id=barn_id, horse_id=horse["id"])   # what saves still owe
        selections = {s[w1.MARKER]: s for s in
                      await db.care_instruction_selections.find(scope, {"_id": 0}).to_list(None)}
        versions = {v["id"]: v for v in await db.care_instruction_versions.find(scope, {"_id": 0}).to_list(None)}
        authors = await _authors(db, scope)
        owners_told = await care_hay_notices.told(db, barn_id=barn_id, version_ids=sorted(versions))
        feedings = await _open_feedings(db, barn_id, sorted(l["id"] for l in marked), bindings, now)
    person = _person_block(db, user, horse)
    # The saves are read only when their answer can matter.
    receipts = {} if person else await _receipts(db, barn_id, [m["id"] for m in meals if m["id"] not in links])

    def row(meal_id, meal, link):
        block = _meal_block(meal, person=person, link=link, receipt=receipts.get(meal_id))
        out = {"meal_id": meal_id, "meal": meal.get("meal"), "state": "none", "current": None, "scheduled": [],
               "history": [], "open_feedings": [], "planned_until": None,
               "can_start": block is None, "reason": _block(block) if block else None}
        if not link or w1.MARKER not in link:
            return out
        binding = link[w1.MARKER]
        selection = selections.get(binding)
        shown = _versions_shown(selection, versions, authors, now, owners_told) if selection else None
        state = w1.instruction_in_force(selection["intervals"], now)[0] if shown else w1.UNREADABLE
        out.update(state=state, open_feedings=feedings.get(binding, []), planned_until=link.get("materialized_until"))
        if state != w1.UNREADABLE:
            out.update(current=next(iter(shown[w1.CURRENT]), None), scheduled=shown[w1.SCHEDULED],
                       history=shown[w1.ENDED])
        return out

    known = {m["id"] for m in meals}
    rows = [row(m["id"], m, links.get(m["id"])) for m in meals]
    # An instruction whose meal is no longer described still stands, so it is still shown.
    rows += [row(meal_id, {}, link) for meal_id, link in links.items() if meal_id not in known and w1.MARKER in link]
    return {"horse_id": horse["id"], **_zone_shown(zone), "as_of": w1.stamp(now),
            "create_open": activation.CREATE_OPEN, "meals": rows}


# ---------------------------------------------------------------- what a new one would do

def _parsed_day(value: str) -> Optional[date]:
    try:
        return date.fromisoformat(value) if _DAY.fullmatch(value) else None
    except ValueError:
        return None


def _day_start(day: date, zone) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(timezone.utc)


def _clock_change(zone, day: date, hhmm: str, state: str) -> Dict[str, Any]:
    """The refused time on that day, and the nearest times either side of it that happen exactly once."""
    from core.arena_resources import resolve_local

    start, near = int(hhmm[:2]) * 60 + int(hhmm[3:]), []
    for minutes in (range(start - 1, -1, -1), range(start + 1, 24 * 60)):
        near.append(next((t for t in (f"{m // 60:02d}:{m % 60:02d}" for m in minutes)
                          if resolve_local(zone, day.isoformat(), t, None)["state"] == "ok"), None))
    what, why = (("does not happen", "go forward") if state == "nonexistent" else ("happens twice", "go back"))
    offers = [text for text in (near[0] and f"{time_text(near[0])} or earlier",
                                near[1] and f"{time_text(near[1])} or later") if text]
    return {"field": "time", "code": "time_skipped" if state == "nonexistent" else "time_repeats",
            "date": day.isoformat(), "times": [t for t in near if t],
            "message": f"{time_text(hhmm)} {what} on {day_text(day)}, because the clocks {why}. "
                       + (f"Choose {', or '.join(offers)}." if offers else "Choose another time or other days.")}


def _problem(field: str, code: str, message: str) -> Dict[str, Any]:
    return {"field": field, "code": code, "message": message}


def _checked(zone, now: datetime, *, start: str, end: str, local_time: str, before: str, after: str):
    """(first day, last day, minutes before, minutes after, problems): every field answered, not only the first."""
    today, problems = now.astimezone(zone).date(), []
    # The last day whose end is still inside the 14 days one instruction can plan.
    limit = (now + MAX_PLAN).astimezone(zone).date() - timedelta(days=1)
    first, last = _parsed_day(start), _parsed_day(end)
    if first is None:
        problems.append(_problem("start", "start_missing", "Choose the first day."))
    elif first < today:
        problems.append(_problem("start", "start_past", "Choose today or a later day."))
    elif first > limit:
        problems.append(_problem("start", "start_too_late", f"Choose {day_text(limit)} or earlier. An instruction "
                                                            "can be planned 14 days ahead for now."))
    if last is None:
        problems.append(_problem("end", "end_missing", "Choose the last day."))
    elif first and last < first:
        problems.append(_problem("end", "end_before_start", "The last day cannot be before the first day."))
    elif last < today:
        problems.append(_problem("end", "end_past", "Choose today or a later day."))
    elif last > limit:
        problems.append(_problem("end", "end_too_late", f"Choose {day_text(limit)} or earlier. An instruction can be "
                                                        "planned 14 days ahead for now."))
    if not _TIME.fullmatch(local_time):
        problems.append(_problem("time", "time_missing", "Choose the feeding time."))
    window = []
    for field, value in (("before", before), ("after", after)):
        minutes = int(value) if _MINUTES.fullmatch(value) else None
        if minutes is None or minutes > 1440:
            problems.append(_problem(field, f"{field}_unreadable", "Enter whole minutes, from 0 to 1440."))
        window.append(minutes)
    return first, last, window[0], window[1], problems


def _clock_problems(zone, now, first: date, last: date, local_time: str) -> Iterable[Dict[str, Any]]:
    from core.arena_resources import resolve_local

    day = first
    while day <= last:
        state = resolve_local(zone, day.isoformat(), local_time, None)["state"]
        if state in {"nonexistent", "ambiguous"}:
            yield _clock_change(zone, day, local_time, state)
        day += timedelta(days=1)


async def preview(db, *, user: Mapping[str, Any], horse: Mapping[str, Any], meal_id: str, start: str, end: str,
                  local_time: str, before: str, after: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    from fastapi import HTTPException

    from core.care_editor_commands import hay_horse_source_version
    from core.tenancy import resolve_barn_id

    now = now or datetime.now(timezone.utc)
    barn_id = resolve_barn_id(user)
    meal = await db.feed_templates.find_one({"id": meal_id, "barn_id": barn_id}, {"_id": 0})
    if not meal:
        raise HTTPException(404, "Meal not found")
    clock = await _barn_clock(db, barn_id)
    zone = clock[0]
    link = (await _links(db, barn_id, horse["id"])).get(meal_id)
    person = _person_block(db, user, horse)
    receipt = None if person or link else (await _receipts(db, barn_id, [meal_id])).get(meal_id)
    block = _meal_block(meal, person=person, link=link, receipt=receipt)

    first, last, early, late, problems = _checked(zone, now, start=start, end=end, local_time=local_time,
                                                  before=before, after=after)
    if not problems:
        problems += _clock_problems(zone, now, first, last, local_time)
    answer = {"horse_id": horse["id"], "meal_id": meal_id, "meal": meal.get("meal"), **_zone_shown(clock),
              "as_of": w1.stamp(now), "valid_until": w1.stamp(now + activation.AS_OF_TOLERANCE),
              "problems": problems, "instruction": None, "feedings": [],
              "can_start": False, "reason": _block(block) if block else None, "command": None}
    if problems:
        return answer
    # Starting today it is in force from now, never from an earlier hour nobody was told about.
    begins = max(_day_start(first, zone), now)
    until = w1.stamp(_day_start(last + timedelta(days=1), zone))
    timing = {"effective_from": w1.stamp(begins), "effective_until": until, "zone": zone.key,
              "local_time": local_time, "window_minutes_before": early, "window_minutes_after": late,
              "as_of": w1.stamp(now), "horizon": until}
    source = saved_input(meal, receipt) if block is None else None
    data = {"on": True, "horse_id": horse["id"], "meal_id": meal_id,
            "horse_source_version": hay_horse_source_version(horse),
            "producer": {"actor_id": (receipt or {}).get("actor_id") or "unconfirmed",
                         "request_id": (receipt or {}).get("request_id") or "unconfirmed", "base_version": "new"},
            "producer_input": source or {}, **timing}
    # The writer's own planner, so the days shown are the days it would write.
    instants = w1.due_instants(w1.HayAssignmentIn.model_validate(data))
    if not instants:
        problems.append(_problem("time", "time_passed", f"{time_text(local_time)} has already passed on "
                                                        f"{day_text(first)}. Choose a later time or a later last "
                                                        "day."))
        return answer
    answer.update(
        instruction={**_hay(meal), "first_day": first.isoformat(), "last_day": last.isoformat(),
                     **{k: timing[k] for k in ("effective_from", "effective_until", "local_time",
                                               "window_minutes_before", "window_minutes_after")}},
        feedings=[{"scheduled_at": instant, "local": w1.utc(instant).astimezone(zone).isoformat(),
                   "window_start": w1.stamp(w1.utc(instant) - timedelta(minutes=early)),
                   "window_end": w1.stamp(w1.utc(instant) + timedelta(minutes=late))} for instant in instants],
        can_start=block is None)
    if block is None:
        answer["command"] = {"adapter": w1.ADAPTER, "action": w1.ACTION, "base_version": "new",
                             "context": {"subject_id": horse["id"], "record_id": meal_id,
                                         "source_version": activation.SOURCE_VERSION}, "data": data}
    return answer
