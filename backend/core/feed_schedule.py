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
            tpl = {**existing, "active": True}
        else:
            tpl = task_template_doc(horse=horse, feed_template=feed_template, barn_id=barn_id,
                                    actor_id=user.get("id"),
                                    dtstart=await meal_dtstart(db, barn_id, feed_template.get("meal")))
            await db.task_templates.insert_one(dict(tpl))
        # The engine fills the horizon now, so today's task exists at once
        # rather than on the materializer's next pass.
        made = await engine.materialize_template(tpl)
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
