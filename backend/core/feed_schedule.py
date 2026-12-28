"""A horse on the barn's feed schedule (F-35-6, 7 Oct 2026).

The setup wizard's feed templates (`feed_templates`: a meal with its hay,
grain and instructions) were never connected to the task engine, which
builds the day's feed tasks from `task_templates`. So a barn could describe
its meals and no horse ever had a feed task. This module joins the two:
switching a meal on for a horse writes one daily task template, category
`feed`, linked to that horse, at the meal's clock time in the barn's zone;
switching it off deactivates that template. The engine does the rest.
"""
from __future__ import annotations

import math
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core.barn_clock import barn_zone
from core.helpers import iso, new_id, now_utc

# The wizard's MEAL select offers these three; the clock time is the barn's.
MEAL_TIMES: Dict[str, str] = {"morning": "07:00", "midday": "12:00", "evening": "17:00"}
DEFAULT_MEAL_TIME = "07:00"
DEFAULT_TENANT_ID = "default"


def build_w1_hay_records(plan, plan_digest, operation, *, staged_at):
    """Pure NEW-assignment postimages; no legacy defaults or storage effects."""
    from core.care_instruction_versions import MARKER, proof_projection, _id
    from task_engine import TaskEngine
    plan, operation = deepcopy(plan), deepcopy(operation)
    common = {"tenant_id": plan["tenant_id"], "barn_id": plan["barn_id"],
              "horse_id": plan["horse_id"], "feed_template_id": plan["meal_id"],
              MARKER: plan["binding_id"], "created_at": staged_at}
    version = {**common, "_id": plan["version_id"], "id": plan["version_id"],
               "effective_from": plan["effective_from"], "effective_until": plan["effective_until"],
               "zone": plan["zone"], "local_time": plan["local_time"],
               "window_minutes_before": plan["window_minutes_before"],
               "window_minutes_after": plan["window_minutes_after"],
               "source": plan["source"], "receipt_id": plan["receipt_id"], "plan_digest": plan_digest}
    binding = {**common, "_id": plan["binding_id"], "id": plan["binding_id"],
               "template_id": plan["template_id"], "state": "scheduled"}
    selector = {**common, "_id": _id("selection", plan["binding_id"]),
                "intervals": [{"from": plan["effective_from"], "until": plan["effective_until"],
                               "version_id": plan["version_id"]}]}
    template = {**common, "_id": plan["template_id"], "id": plan["template_id"],
                "category": "feed", "title": "Hay care", "linked_horse_ids": [plan["horse_id"]],
                "feed_horse_id": plan["horse_id"], "active": True,
                "instruction_version_id": plan["version_id"],
                "materialized_until": plan["horizon"], "care_rolling_state": "held",
                "updated_at": staged_at}
    tasks, events = TaskEngine.build_w1_hay_occurrences(plan, plan_digest, staged_at=staged_at)
    proof = {**common, "_id": plan["proof_id"], "id": plan["proof_id"],
             "operation": operation, "result": proof_projection(plan, plan_digest),
             "task_ids": [t["id"] for t in tasks], "event_ids": [e["id"] for e in events],
             "audit_id": plan["audit_id"], "authorization": None}
    return [("care_instruction_bindings", binding), ("care_instruction_versions", version),
            ("care_instruction_selections", selector), ("task_templates", template),
            *[("tasks", t) for t in tasks], *[("task_events", e) for e in events],
            ("care_assignment_proofs", proof)]


def _care_marked(template) -> bool:
    return bool(template) and "care_instruction_binding_id" in template


def _hold_care_template(template):
    # A clean 409 at every legacy writer: the record exists, it is just not
    # this path's to change until a participating revision writer is bound.
    if _care_marked(template):
        raise HTTPException(409, {"code": "care_assignment_held",
                                  "message": "A versioned care instruction manages this meal. "
                                             "It cannot be changed from here."})


async def require_meal_retirable(db, *, barn_id: str, feed_template_id: str) -> None:
    """Hold before the wizard deletes a meal that a care instruction still uses."""
    protected = await db.task_templates.find_one(
        {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed",
         "feed_template_id": feed_template_id, "active": True,
         "care_instruction_binding_id": {"$exists": True}},
        {"_id": 0, "care_instruction_binding_id": 1})
    _hold_care_template(protected)


def meal_time(meal: Optional[str]) -> str:
    return MEAL_TIMES.get((meal or "").strip().lower(), DEFAULT_MEAL_TIME)


def meal_label(meal: Optional[str]) -> str:
    m = (meal or "").strip()
    return (m[:1].upper() + m[1:]) if m else "Feed"


async def meal_dtstart(db, barn_id: Optional[str], meal: Optional[str], now: Optional[datetime] = None) -> str:
    """Today at the meal's time in the barn's zone, as a UTC instant. The
    engine keeps a template's clock time local across DST (ES-FEAT-TASKS-014)."""
    tz = await barn_zone(db, barn_id)
    current = (now or now_utc()).astimezone(tz)
    hh, mm = meal_time(meal).split(":")
    local = current.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    return iso(local.astimezone(timezone.utc))


def set_amount(value: Any) -> Optional[float]:
    """A feed amount in pounds that is set: a finite number above 0 (FF-05-R002-A). Blank is not set, and so is a 0
    or less, which setup stored for a blank amount before 27 Dec 2026: a feeder is never told to feed 0 lb."""
    return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def ration_text(tpl: Dict[str, Any]) -> str:
    parts: List[str] = []
    for kind in ("hay", "grain"):
        amount, name = set_amount(tpl.get(f"{kind}_lbs")), tpl.get(f"{kind}_type")
        if amount is not None:
            parts.append(f"{amount:g} lb {name or kind}".strip())
        elif name:
            parts.append(f"{name}, amount not set")
    if tpl.get("supplements"):
        parts.append(str(tpl["supplements"]))
    return ", ".join(parts)


def task_template_doc(*, horse: Dict[str, Any], feed_template: Dict[str, Any], barn_id: str,
                      actor_id: Optional[str], dtstart: str) -> Dict[str, Any]:
    """The engine template a meal becomes for one horse: daily, at the meal's
    time, linked to the horse, carrying the ration so the task reads it."""
    feed_template = carried_meal(feed_template)   # a horse switched on while Add Amount saves takes its amount
    stamp = iso(now_utc())
    return {
        "id": new_id(),
        "tenant_id": DEFAULT_TENANT_ID,
        "barn_id": barn_id,
        "category": "feed",
        "title": f"{meal_label(feed_template.get('meal'))} feed · {horse.get('name') or 'Horse'}",
        "description": ration_text(feed_template) or None,
        "linked_horse_ids": [horse["id"]],
        "linked_location_id": None,
        "default_assignee_role": None,
        "default_assignee_user_id": None,
        "rrule": "FREQ=DAILY",
        "dtstart": dtstart,
        "window_minutes_before": 30,
        "window_minutes_after": 120,
        "priority": "standard",
        "payload_schema": {},
        "payload_defaults": {
            "meal": feed_template.get("meal"),
            "hay_type": feed_template.get("hay_type"),
            "hay_lbs": feed_template.get("hay_lbs"),
            "grain_type": feed_template.get("grain_type"),
            "grain_lbs": feed_template.get("grain_lbs"),
            "supplements": feed_template.get("supplements"),
            "instructions": feed_template.get("instructions"),
        },
        "active": True,
        # The join back to the wizard's meal and the horse, so the switch can
        # find its template and a deleted meal can retire its templates.
        "feed_template_id": feed_template["id"],
        "feed_horse_id": horse["id"],
        "created_by": actor_id,
        "created_at": stamp,
        "updated_at": stamp,
    }


async def find_task_template(db, *, barn_id: str, horse_id: str, feed_template_id: str) -> Optional[Dict[str, Any]]:
    return await db.task_templates.find_one(
        {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed",
         "feed_horse_id": horse_id, "feed_template_id": feed_template_id},
        {"_id": 0},
    )


async def versioned_instructions(db, *, barn_id: str, links: List[Dict[str, Any]],
                                 now: datetime) -> Dict[str, Dict[str, Any]]:
    """What each held meal's versioned instruction says now, by binding id. One whose records are missing or
    unreadable is left out: the meal still shows as held, and no hay or time is guessed for it. Found by the binding
    on this horse's own template and not by horse: a merge moves the template to the kept horse, and the versions keep
    the horse they were set for."""
    from core import care_instruction_versions as w1
    marked = {l["care_instruction_binding_id"]: l for l in links
              if isinstance(l.get("care_instruction_binding_id"), str)}
    if not marked:
        return {}
    scope = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, w1.MARKER: {"$in": sorted(marked)}}
    selections = await db.care_instruction_selections.find(scope, {"_id": 0}).to_list(None)
    versions = {v.get("id"): v for v in await db.care_instruction_versions.find(scope, {"_id": 0}).to_list(None)}
    out = {}
    for selection in selections:
        binding = selection[w1.MARKER]
        state, interval = w1.instruction_in_force(selection.get("intervals"), now)
        if state == w1.UNREADABLE or interval is None:   # unreadable, or ended before it ever started: no hay to show
            continue
        try:
            says = w1.version_says(versions.get(interval["version_id"]), binding)
        except (w1.CareAssignmentHeld, KeyError, TypeError):
            continue
        # Tasks stop at the planned horizon even where the instruction itself runs on.
        planned = min(w1.utc(interval["until"]), _horizon(marked[binding]) or w1.utc(interval["until"]))
        out[binding] = {"says": says, "planned": now < planned, "shown": {
            "state": state, "version_id": interval["version_id"], "effective_from": interval["from"],
            "effective_until": interval["until"], "planned_until": w1.stamp(planned), "zone": says["zone"]}}
    return out


def _horizon(link: Dict[str, Any]) -> Optional[datetime]:
    """When a versioned instruction's planned feedings stop, or None when its template does not say."""
    from core import care_instruction_versions as w1
    try:
        return w1.utc(link.get("materialized_until"))
    except w1.CareAssignmentHeld:
        return None


def meal_order(meal: Dict[str, Any]) -> Tuple[int, str]:
    """The order of the day, then the order the barn described them in."""
    return ({"morning": 0, "midday": 1, "evening": 2}.get((meal.get("meal") or "").lower(), 9),
            str(meal.get("created_at") or ""))


async def horse_feed_view(db, *, barn_id: str, horse: Dict[str, Any]) -> Dict[str, Any]:
    """Every meal the barn describes, with whether this horse is on it."""
    meals = await db.feed_templates.find({"barn_id": barn_id}, {"_id": 0}).to_list(200)
    meals.sort(key=meal_order)
    links = await db.task_templates.find(
        {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed", "feed_horse_id": horse["id"]},
        {"_id": 0, "id": 1, "feed_template_id": 1, "active": 1, "dtstart": 1,
         "care_instruction_binding_id": 1, "materialized_until": 1},
    ).to_list(200)
    by_meal = {l.get("feed_template_id"): l for l in links}
    now = now_utc()
    versioned = await versioned_instructions(db, barn_id=barn_id, links=links, now=now)
    out = []
    for m in meals:
        link = by_meal.get(m["id"])
        held = _care_marked(link)
        row = {
            "feed_template_id": m["id"],
            "meal": m.get("meal"),
            "time": meal_time(m.get("meal")),
            # A held meal's ration is its frozen instruction version, not the
            # wizard's current text, so this legacy view does not restate it.
            "ration": None if held else ration_text(m),
            "instructions": None if held else m.get("instructions"),
            "on_schedule": bool(link and link.get("active")),
            "task_template_id": link.get("id") if link else None,
        }
        if held:
            row["care_assignment_held"] = True
            found = versioned.get(link["care_instruction_binding_id"])
            # Feeding follows the version, never the meal's usual time: with no readable version, no time is shown.
            row["time"] = found["says"]["local_time"] if found else None
            stops = _horizon(link)
            row["on_schedule"] = row["on_schedule"] and (found["planned"] if found else not stops or now < stops)
            if found:
                # Before it starts or once it ends there is no ration to feed, and the state says which.
                row["care_instruction"] = found["shown"]
                if found["shown"]["state"] == "current":
                    row["ration"] = ration_text(found["says"])
        out.append(row)
    return {"horse_id": horse["id"], "feed_plan": horse.get("feed_plan"), "meals": out}


async def set_horse_meal(db, engine, *, user: Dict[str, Any], barn_id: str, horse: Dict[str, Any],
                         feed_template: Dict[str, Any], on: bool) -> Dict[str, Any]:
    """Switch one meal on or off for one horse. Returns what changed."""
    protected = await db.task_templates.find_one({"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id,
        "feed_horse_id": horse["id"], "feed_template_id": feed_template["id"],
        "care_instruction_binding_id": {"$exists": True}}, {"_id": 0, "care_instruction_binding_id": 1})
    _hold_care_template(protected)
    existing = await find_task_template(db, barn_id=barn_id, horse_id=horse["id"], feed_template_id=feed_template["id"])
    _hold_care_template(existing)
    stamp = iso(now_utc())
    if on:
        if existing and existing.get("active"):
            return {"changed": False, "task_template_id": existing["id"], "on_schedule": True, "materialized": 0}
        from core import horse_merge_same_work as same_work
        if same_work.ended_double(existing):   # a merge paused it as a double: switching it on would feed twice
            raise same_work.ended_double_refusal(existing.get("duplicate_of"))
        if existing:
            # Written as read, so a merge pausing it as a double since the read above still stands (as update_template).
            switched = await db.task_templates.update_one(
                {"id": existing["id"], "$or": [{"duplicate_of": {"$exists": False}}, {"active": {"$ne": False}}]},
                {"$set": {"active": True, "updated_at": stamp}})
            if switched.matched_count == 0:
                now_row = await db.task_templates.find_one({"id": existing["id"]}, {"_id": 0, "duplicate_of": 1})
                raise same_work.ended_double_refusal((now_row or {}).get("duplicate_of"))
            from core.care_lifecycle import clear_plan_deleted_stamp   # G-129: a deleted plan this brings back
            await clear_plan_deleted_stamp(db, tenant_id=DEFAULT_TENANT_ID, barn_id=barn_id, template_id=existing["id"])
            # Read again, so the feedings are made from the template as it is now: an amount Add Amount gave it since
            # the read above is in them (FF-05-R002-A2).
            tpl = await db.task_templates.find_one({"id": existing["id"]}, {"_id": 0}) or {**existing, "active": True}
        else:
            tpl = task_template_doc(horse=horse, feed_template=feed_template, barn_id=barn_id,
                                    actor_id=user.get("id"),
                                    dtstart=await meal_dtstart(db, barn_id, feed_template.get("meal")))
            await db.task_templates.insert_one(dict(tpl))
        # The engine fills the horizon now, so today's task exists at once
        # rather than on the materializer's next pass.
        made = await engine.materialize_template(tpl)
        await _take_amount_added_meanwhile(db, barn_id=barn_id, feed_template=feed_template, task_template_id=tpl["id"])
        return {"changed": True, "task_template_id": tpl["id"], "on_schedule": True, "materialized": made}
    if not existing or not existing.get("active"):
        return {"changed": False, "task_template_id": existing["id"] if existing else None, "on_schedule": False, "materialized": 0}
    await db.task_templates.update_one({"id": existing["id"]}, {"$set": {"active": False, "updated_at": stamp}})
    # Future scheduled occurrences go; anything started or completed stays.
    await db.tasks.delete_many({
        "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "template_id": existing["id"],
        "status": "scheduled", "scheduled_at": {"$gt": stamp},
    })
    return {"changed": True, "task_template_id": existing["id"], "on_schedule": False, "materialized": 0}


# FF-05-R002-A2, words approved 27 Dec 2026 (card Q29 A11).
AMOUNT_HELD = "A care instruction manages this meal for at least one horse, so its amount is changed there."


def _text_before_27_dec(tpl: Dict[str, Any]) -> str:
    """The ration text a feed template made before FF-05-R002-A carries: a named feed with no amount read as its
    name alone. Only used to tell a template's own description from one a person wrote."""
    parts: List[str] = []
    for kind in ("hay", "grain"):
        amount, name = tpl.get(f"{kind}_lbs"), tpl.get(f"{kind}_type")
        if amount and type(amount) in (int, float):
            parts.append(f"{amount:g} lb {name or kind}".strip())
        elif name:
            parts.append(str(name))
    if tpl.get("supplements"):
        parts.append(str(tpl["supplements"]))
    return ", ".join(parts)


# The amounts a save is carrying to a meal's horses. The meal takes them only once every horse's template and feeding
# has them, so a save that stops part way leaves the meal "amount not set" and Add Amount offered, with these amounts
# ready to save again.
AMOUNT_FILL = "amount_fill_pending"
# The amounts an earlier save that stopped part way gave some of the meal's horses, which the amount being saved now
# replaces (card Q56 decision 4).
AMOUNT_FILL_REPLACES = "amount_fill_replaces"
# G-174 (card Q56): a change a save is carrying to a meal's horses, for each amount its old value, its new one and every
# amount an earlier change that stopped part way gave some horses. The meal takes the new amount last, as Add Amount
# does, with one history entry per amount: who changed it, when, the old amount and the new one.
AMOUNT_CHANGE = "amount_change_pending"
AMOUNT_HISTORY = "amount_history"


def _type_of(field: str) -> str:
    return field.replace("_lbs", "_type")


def carried_meal(meal: Dict[str, Any]) -> Dict[str, Any]:
    """The meal as a horse switched on to it takes it: an amount a save is carrying counts, since it is the only
    amount that may be added to this meal until that save finishes (FF-05-R002-A2), and so does the new amount a
    change is carrying (G-174)."""
    pending = meal.get(AMOUNT_FILL) or {}
    carried = {f: v for f, v in pending.items() if meal.get(_type_of(f)) and set_amount(meal.get(f)) is None}
    carried.update({f: c["to"] for f, c in (meal.get(AMOUNT_CHANGE) or {}).items()
                    if meal.get(_type_of(f)) and set_amount(meal.get(f)) is not None and meal.get(f) == c.get("from")})
    return {**meal, **carried} if carried else meal


AMOUNT_FIELDS = ("hay_lbs", "grain_lbs")


async def _take_amount_added_meanwhile(db, *, barn_id: str, feed_template: Dict[str, Any],
                                       task_template_id: str) -> None:
    """FF-05-R002-A2: a horse switched on while Add Amount saves its meal. The switch read the meal and its template
    before it wrote them, and the save may have run in between. So the switch reads the meal again once it has
    written: an amount a save is carrying, or one the meal took since the switch read it, reaches this horse's
    template and feedings as the save gives it to the others. The save marks the meal before it reads the meal's
    horses, so whichever of the two writes second sees what the other wrote. A change works the same way (G-174): the
    new amount a change is carrying, or one the meal took since the switch read it, replaces the amount this horse
    was given."""
    meal = await db.feed_templates.find_one({"barn_id": barn_id, "id": feed_template["id"]}, {"_id": 0})
    if not meal:
        return
    pending, carried, gave = meal.get(AMOUNT_FILL) or {}, carried_meal(meal), carried_meal(feed_template)
    replaced, changing = meal.get(AMOUNT_FILL_REPLACES) or {}, meal.get(AMOUNT_CHANGE) or {}
    amounts: Dict[str, Any] = {}
    replaces: Dict[str, Tuple[Any, ...]] = {}
    for f in AMOUNT_FIELDS:
        amount, had = carried.get(f), gave.get(f)
        if not meal.get(_type_of(f)) or set_amount(amount) is None:
            continue
        if f in pending or (set_amount(had) is None and set_amount(meal.get(f)) is not None):
            # Added: a horse without it takes it, and so does one given an amount this save replaces (Q56 decision 4).
            amounts[f] = amount
            replaces[f] = (None, *replaced.get(f, ()), *(() if set_amount(had) is None else (had,)))
        elif f in changing:
            amounts[f], replaces[f] = amount, (changing[f]["from"], *changing[f]["replaces"])
        elif set_amount(had) is not None and had != amount:
            amounts[f], replaces[f] = amount, (had,)   # changed since the switch read the meal
    if not amounts:
        return
    row = await db.task_templates.find_one(
        {"id": task_template_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id}, {"_id": 0})
    if row:
        await _fill_horse_as_it_is(db, row, meal=meal, amounts=amounts, replaces=replaces, barn_id=barn_id,
                                   progress={"task_templates_updated": 0, "feedings_filled": 0})


async def _fill_horse_as_it_is(db, row: Dict[str, Any], *, barn_id: str, **fill: Any) -> None:
    """`_fill_horse`, reading the horse's template again when another write reached it after it was read, so the next
    try fills it as it is now: a person's change is kept, and one a care instruction took is left as it is. A third
    miss is refused as changed, and saving again finishes the rest."""
    from core.onboarding_commands import FieldConflict
    key = {"id": row["id"], "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id}
    for attempt in range(3):
        try:
            await _fill_horse(db, row, barn_id=barn_id, **fill)
            return
        except FieldConflict:
            if attempt == 2:
                raise
            row = await db.task_templates.find_one(key, {"_id": 0})
            if not row:
                return


async def _unmanaged_meal(db, *, barn_id: str, feed_template_id: str) -> Dict[str, Any]:
    """The meal, refused when it is not found, or when a care instruction manages it for one of its horses (card Q29
    A11): its amount is changed there."""
    meal = await db.feed_templates.find_one({"barn_id": barn_id, "id": feed_template_id}, {"_id": 0})
    if not meal:
        raise HTTPException(404, "Not found")
    managed = await db.task_templates.find_one(
        {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed", "feed_template_id": feed_template_id,
         "active": True, "care_instruction_binding_id": {"$exists": True}},
        {"_id": 0, "care_instruction_binding_id": 1})
    if managed:
        raise HTTPException(409, {"code": "care_assignment_held", "message": AMOUNT_HELD})
    return meal


async def add_meal_amounts(db, *, barn_id: str, feed_template_id: str, amounts: Dict[str, float],
                           progress: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """FF-05-R002-A2: a barn manager adds an amount a setup meal was saved without (card Q29 A8 to A11).

    Only a named feed whose amount is not set takes one; a set amount is never changed here. The amount reaches every
    horse's feed template of this meal that names the same feed, active or not, unless that template has its own
    amount; each feeding of an active one that is not yet due (its window not yet open) and has no amount of its own
    takes it where it is, so it shows from the next feeding (A10) and anything else in a feeding, a person's change
    included, is kept. A horse switched on to the meal while the save runs takes the amount it carries
    (`carried_meal`, `_take_amount_added_meanwhile`). A meal a care instruction manages is refused before anything is
    written (A11). The meal is marked first with the amounts this save carries, and takes them last, so
    saving again finishes a save that stopped part way, and changes nothing once it has finished. Since G-174 (card
    Q56 decision 4, E6) that save may be of another amount: the horses the stopped save gave its amount take this one,
    as do those still without one. `progress` counts what was written, for the audit row of a save that stops."""
    from core.onboarding_commands import FieldConflict
    progress = progress if progress is not None else {}
    progress.update({"claimed": False, "meal_updated": False, "task_templates_updated": 0, "feedings_filled": 0})
    scope = {"barn_id": barn_id, "id": feed_template_id}
    meal = await _unmanaged_meal(db, barn_id=barn_id, feed_template_id=feed_template_id)
    pending, replaced = meal.get(AMOUNT_FILL) or {}, meal.get(AMOUNT_FILL_REPLACES) or {}
    claim: Dict[str, Any] = {}
    replacing: Dict[str, List[Any]] = {}
    for field, amount in amounts.items():
        if not meal.get(_type_of(field)):
            raise HTTPException(422, "This editor cannot change those fields.")
        if set_amount(meal.get(field)) is not None:
            if meal[field] != amount:
                raise FieldConflict()           # someone set another amount: this one is not added over it
        else:
            claim[field] = amount
            if field in pending and pending[field] != amount:
                # Card Q56 decision 4: a save that stopped part way is finished with the amount saved now. The horses it
                # gave its amount take this one, as do those still without one.
                replacing[field] = sorted({*replaced.get(field, ()), pending[field]} - {amount})
    # Each claimed amount is written only while it is still as read: absent, None, or a 0 or less from before 27 Dec.
    as_read = {f: meal.get(f) for f in claim}
    carrying, replaces_now = {**pending, **claim}, {**replaced, **replacing}
    if claim and (carrying != pending or replaces_now != replaced):
        mark: Dict[str, Any] = {AMOUNT_FILL: carrying, "updated_at": iso(now_utc())}
        if replaces_now:
            mark[AMOUNT_FILL_REPLACES] = replaces_now
        written = await db.feed_templates.update_one(
            {**scope, **as_read, AMOUNT_FILL: meal.get(AMOUNT_FILL),
             AMOUNT_FILL_REPLACES: meal.get(AMOUNT_FILL_REPLACES)},
            {"$set": mark})
        if written.matched_count != 1:
            raise FieldConflict()
        progress["claimed"] = True
        if replacing:
            progress["replaced"] = replacing    # the amounts this save replaced, for its audit row
    replaces = {f: (None, *replaces_now.get(f, ())) for f in amounts}
    seen: set = set()
    for _ in range(3):   # read again for a horse switched on meanwhile, until a reading finds none
        rows = [r for r in await db.task_templates.find(
            {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed",
             "feed_template_id": feed_template_id}, {"_id": 0}).to_list(None) if r["id"] not in seen]
        if not rows:
            break
        for row in rows:
            seen.add(row["id"])
            await _fill_horse_as_it_is(db, row, meal=meal, amounts=amounts, replaces=replaces, barn_id=barn_id,
                                       progress=progress)
    if claim:
        # Last, the meal takes its amounts and the mark is cleared of them (another save's amounts stay marked).
        rest = {f: v for f, v in carrying.items() if f not in claim}
        rest_replaced = {f: v for f, v in replaces_now.items() if f not in claim}
        op: Dict[str, Any] = {"$set": {**claim, "updated_at": iso(now_utc())}}
        unset = {}
        if rest:
            op["$set"][AMOUNT_FILL] = rest
        else:
            unset[AMOUNT_FILL] = ""
        if rest_replaced:
            op["$set"][AMOUNT_FILL_REPLACES] = rest_replaced
        else:
            unset[AMOUNT_FILL_REPLACES] = ""
        if unset:   # MongoDB before 5.0 refuses an empty $unset
            op["$unset"] = unset
        written = await db.feed_templates.update_one(
            {**scope, **as_read, AMOUNT_FILL: carrying, AMOUNT_FILL_REPLACES: replaces_now or None}, op)
        if written.matched_count != 1:
            raise FieldConflict()
        progress["meal_updated"] = True
    meal = await db.feed_templates.find_one(scope, {"_id": 0}) or meal
    return {"id": feed_template_id, "feed_template": meal, "task_templates_updated": progress["task_templates_updated"],
            "feedings_filled": progress["feedings_filled"]}


def _replaced_here(value: Any, replaces: Tuple[Any, ...]) -> bool:
    """Whether an amount is one a save replaces: None in `replaces` stands for an amount not set."""
    if set_amount(value) is None:
        return None in replaces
    return any(value == old for old in replaces if set_amount(old) is not None)


def _replaced_filter(field: str, replaces: Tuple[Any, ...], amount: Any) -> List[Dict[str, Any]]:
    """The feedings' amounts `_replaced_here` replaces, as a query: not set (None, absent, or a 0 or less) and each old
    amount but the one being saved."""
    kind = [{f"payload.{field}": None}, {f"payload.{field}": {"$lte": 0}}] if None in replaces else []
    old = [v for v in replaces if set_amount(v) is not None and v != amount]
    return kind + ([{f"payload.{field}": {"$in": old}}] if old else [])


async def change_meal_amounts(db, *, barn_id: str, feed_template_id: str, amounts: Dict[str, float],
                              shown: Dict[str, float], actor_id: Optional[str],
                              progress: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """G-174 (words approved 28 Dec 2026, card Q56 E1 to E6): a barn manager changes a meal amount that is set.

    Each horse's feed template of this meal that names the same feed and still has the meal's old amount takes the new
    one, active or not; a horse with an amount of its own keeps it (decision 1). A horse whose own amount equals the
    old one changes too: the record cannot tell the two apart. Each feeding of an active one that is not yet due (its
    window not yet open) and still has the old amount takes the new one where it is, so it shows from the next feeding
    (decision 2); a feeding already due, or that a person gave another amount, keeps what it has, and the rest of every
    feeding is kept. Only a meal fully saved changes: a meal an Add Amount save left part way is refused (decision 5),
    and so is a meal a care instruction manages (A11), before anything is written. `shown` is each amount as the
    form showed it: a meal changed since then is refused, so a correction made meanwhile is not overwritten unseen.
    As Add Amount, the meal is marked
    first with the change and takes the new amount last, so saving again finishes a change that stopped part way, with
    the amount saved then; a horse switched on meanwhile takes the new amount. The meal's history gets one entry for
    each amount changed: who changed it, when, the old amount and the new one."""
    from core.onboarding_commands import FieldConflict
    progress = progress if progress is not None else {}
    progress.update({"claimed": False, "meal_updated": False, "task_templates_updated": 0, "feedings_filled": 0})
    scope = {"barn_id": barn_id, "id": feed_template_id}
    meal = await _unmanaged_meal(db, barn_id=barn_id, feed_template_id=feed_template_id)
    if meal.get(AMOUNT_FILL):
        raise FieldConflict()       # an Add Amount save stopped part way: it is finished there first (decision 5)
    pending = meal.get(AMOUNT_CHANGE) or {}
    change: Dict[str, Dict[str, Any]] = {}
    for field, amount in amounts.items():
        if not meal.get(_type_of(field)) or set_amount(meal.get(field)) is None:
            raise HTTPException(422, "This editor cannot change those fields.")
        old, before = meal[field], pending.get(field) or {}
        if shown.get(field) != old:
            raise FieldConflict()   # the meal changed since its form showed it: this change is not made over that one
        if before and before.get("from") != old:
            raise FieldConflict()
        if amount == old and not before:
            continue                # the amount as it is: nothing to change
        earlier = {*(before.get("replaces") or ()), *(() if "to" not in before else (before["to"],))}
        change[field] = {"from": old, "to": amount, "replaces": sorted(({old} | earlier) - {amount})}
    if change:
        carrying = {**pending, **change}
        # Each amount is changed only while it is still as read, and only on a meal no Add Amount save is filling.
        as_read = {f: meal[f] for f in change}
        written = await db.feed_templates.update_one(
            {**scope, **as_read, AMOUNT_FILL: None, AMOUNT_CHANGE: meal.get(AMOUNT_CHANGE)},
            {"$set": {AMOUNT_CHANGE: carrying, "updated_at": iso(now_utc())}})
        if written.matched_count != 1:
            raise FieldConflict()
        progress["claimed"] = True
        progress["changed"] = {f: {"from": c["from"], "to": c["to"]} for f, c in change.items()}   # for the audit row
        new = {f: c["to"] for f, c in change.items()}
        replaces = {f: tuple(c["replaces"]) for f, c in change.items()}
        seen: set = set()
        for _ in range(3):   # read again for a horse switched on meanwhile, until a reading finds none
            rows = [r for r in await db.task_templates.find(
                {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed",
                 "feed_template_id": feed_template_id}, {"_id": 0}).to_list(None) if r["id"] not in seen]
            if not rows:
                break
            for row in rows:
                seen.add(row["id"])
                await _fill_horse_as_it_is(db, row, meal=meal, amounts=new, replaces=replaces, barn_id=barn_id,
                                           progress=progress)
        # Last, the meal takes the new amounts, with their history, and the mark is cleared of them.
        stamp = iso(now_utc())
        rest = {f: c for f, c in carrying.items() if f not in change}
        op: Dict[str, Any] = {"$set": {**new, "updated_at": stamp},
                              "$push": {AMOUNT_HISTORY: {"$each": [
                                  {"field": f, "from": c["from"], "to": c["to"], "by": actor_id, "at": stamp}
                                  for f, c in change.items()]}}}
        if rest:
            op["$set"][AMOUNT_CHANGE] = rest
        else:
            op["$unset"] = {AMOUNT_CHANGE: ""}
        written = await db.feed_templates.update_one({**scope, **as_read, AMOUNT_CHANGE: carrying}, op)
        if written.matched_count != 1:
            raise FieldConflict()
        progress["meal_updated"] = True
    meal = await db.feed_templates.find_one(scope, {"_id": 0}) or meal
    return {"id": feed_template_id, "feed_template": meal, "task_templates_updated": progress["task_templates_updated"],
            "feedings_filled": progress["feedings_filled"]}


async def _fill_horse(db, row: Dict[str, Any], *, meal: Dict[str, Any], amounts: Dict[str, float], barn_id: str,
                      progress: Dict[str, Any], replaces: Optional[Dict[str, Tuple[Any, ...]]] = None) -> None:
    """One horse's template of the meal, and its feedings not yet due, take the amounts they lack. `replaces` gives, for
    each amount, the amounts a template or feeding may hold and still take it: by default only none (Add Amount), and
    for a change the meal's old amount (G-174, card Q56 decision 1)."""
    from core import care_recurrence
    from core.onboarding_commands import FieldConflict
    if _care_marked(row):
        return
    takes = {f: (replaces or {}).get(f, (None,)) for f in amounts}
    key = {"id": row["id"], "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id}
    payload = dict(row.get("payload_defaults") or {})
    # A template with its own amount keeps it; one that names another feed, or none (a horse taken off it), gets none.
    filled = {f: v for f, v in amounts.items()
              if payload.get(_type_of(f)) == meal.get(_type_of(f)) and _replaced_here(payload.get(f), takes[f])
              and payload.get(f) != v}
    revisions = care_recurrence.enabled()
    if filled:
        after = {**payload, **filled}
        changes: Dict[str, Any] = {"payload_defaults": after, "updated_at": iso(now_utc())}
        if row.get("description") in {ration_text(payload) or None, _text_before_27_dec(payload) or None}:
            changes["description"] = ration_text(after) or None   # a description a person wrote is kept
        op: Dict[str, Any] = {"$set": changes}
        if revisions:
            op["$inc"] = {"revision": 1}    # FF-21-R002: each edit is a new revision, as update_template
        written = await db.task_templates.update_one(
            {**key, "payload_defaults": row.get("payload_defaults"), "description": row.get("description"),
             "care_instruction_binding_id": {"$exists": False}}, op)
        if written.matched_count != 1:
            raise FieldConflict()           # changed since it was read: `_fill_horse_as_it_is` reads it again
        progress["task_templates_updated"] += 1
    # Read again just before the feedings, written or not, so they take the template as it is now.
    current = await db.task_templates.find_one(key, {"_id": 0})
    if not current or not current.get("active") or _care_marked(current):
        return    # switched off: no feedings, and switching it on makes them with the amount; or a care instruction's
    tpl, revision = current.get("payload_defaults") or {}, int(current.get("revision") or 0)
    now = iso(now_utc())
    # Not yet due as Today shows it: its window has not opened (task_engine `_derive_status`), or, a feeding with no
    # window, its time is still ahead.
    not_yet_due = {"$or": [{"window_start": {"$gt": now}}, {"window_start": None, "scheduled_at": {"$gt": now}}]}
    for field in amounts:
        kind = _type_of(field)
        if (not tpl.get(kind) or tpl.get(kind) != meal.get(kind) or set_amount(tpl.get(field)) is None
                or tpl.get(field) != amounts[field]):
            continue    # only this meal's feed and the amount this save carries: any other horse keeps its feedings
        # A feeding not yet due (still scheduled, its window not yet open) that names this feed and has no amount for
        # it, or still has an amount this save replaces (G-174), takes the amount where it is, moved or not. One with
        # another amount of its own, another feed, already due or done keeps what it has, and the rest of every
        # feeding, a person's change included, is left as it is.
        old = _replaced_filter(field, takes[field], amounts[field])
        if not old:
            continue
        lacking = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "template_id": row["id"], "status": "scheduled",
                   f"payload.{kind}": tpl[kind], "$and": [not_yet_due, {"$or": old}]}
        fill = {f"payload.{field}": tpl[field], "updated_at": now}
        if revisions:
            # Filled, it matches the template as it is now, as a feeding made again would say. One moved on its own
            # keeps the revision it was moved under.
            done = await db.tasks.update_many({**lacking, **care_recurrence.replaceable_filter()},
                                              {"$set": {**fill, care_recurrence.REVISION_FIELD: revision}})
            progress["feedings_filled"] += done.modified_count
        done = await db.tasks.update_many(lacking, {"$set": fill})
        progress["feedings_filled"] += done.modified_count


async def retire_meal(db, *, barn_id: str, feed_template_id: str) -> int:
    """When the wizard deletes a meal, every horse comes off it."""
    stamp = iso(now_utc())
    scope = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed",
             "feed_template_id": feed_template_id, "active": True}
    await require_meal_retirable(db, barn_id=barn_id, feed_template_id=feed_template_id)
    rows = await db.task_templates.find(scope, {"_id": 0, "id": 1, "care_instruction_binding_id": 1}).to_list(500)
    for row in rows:
        _hold_care_template(row)
    ids = [r["id"] for r in rows]
    if not ids:
        return 0
    await db.task_templates.update_many(scope, {"$set": {"active": False, "updated_at": stamp}})
    await db.tasks.delete_many({
        "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "template_id": {"$in": ids},
        "status": "scheduled", "scheduled_at": {"$gt": stamp},
    })
    return len(ids)
