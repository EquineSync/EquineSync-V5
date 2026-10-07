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

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.barn_clock import barn_zone
from core.helpers import iso, new_id, now_utc

# The wizard's MEAL select offers these three; the clock time is the barn's.
MEAL_TIMES: Dict[str, str] = {"morning": "07:00", "midday": "12:00", "evening": "17:00"}
DEFAULT_MEAL_TIME = "07:00"
DEFAULT_TENANT_ID = "default"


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


def ration_text(tpl: Dict[str, Any]) -> str:
    parts: List[str] = []
    if tpl.get("hay_lbs"):
        parts.append(f"{tpl['hay_lbs']:g} lb {tpl.get('hay_type') or 'hay'}".strip())
    elif tpl.get("hay_type"):
        parts.append(str(tpl["hay_type"]))
    if tpl.get("grain_lbs"):
        parts.append(f"{tpl['grain_lbs']:g} lb {tpl.get('grain_type') or 'grain'}".strip())
    elif tpl.get("grain_type"):
        parts.append(str(tpl["grain_type"]))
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


async def horse_feed_view(db, *, barn_id: str, horse: Dict[str, Any]) -> Dict[str, Any]:
    """Every meal the barn describes, with whether this horse is on it."""
    meals = await db.feed_templates.find({"barn_id": barn_id}, {"_id": 0}).to_list(200)
    order = {"morning": 0, "midday": 1, "evening": 2}
    meals.sort(key=lambda m: (order.get((m.get("meal") or "").lower(), 9), str(m.get("created_at") or "")))
    links = await db.task_templates.find(
        {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "category": "feed", "feed_horse_id": horse["id"]},
        {"_id": 0, "id": 1, "feed_template_id": 1, "active": 1, "dtstart": 1},
    ).to_list(200)
    by_meal = {l.get("feed_template_id"): l for l in links}
    out = []
    for m in meals:
        link = by_meal.get(m["id"])
        out.append({
            "feed_template_id": m["id"],
            "meal": m.get("meal"),
            "time": meal_time(m.get("meal")),
            "ration": ration_text(m),
            "instructions": m.get("instructions"),
            "on_schedule": bool(link and link.get("active")),
            "task_template_id": link.get("id") if link else None,
        })
    return {"horse_id": horse["id"], "feed_plan": horse.get("feed_plan"), "meals": out}


async def set_horse_meal(db, engine, *, user: Dict[str, Any], barn_id: str, horse: Dict[str, Any],
                         feed_template: Dict[str, Any], on: bool) -> Dict[str, Any]:
    """Switch one meal on or off for one horse. Returns what changed."""
    existing = await find_task_template(db, barn_id=barn_id, horse_id=horse["id"], feed_template_id=feed_template["id"])
    stamp = iso(now_utc())
    if on:
        if existing and existing.get("active"):
            return {"changed": False, "task_template_id": existing["id"], "on_schedule": True, "materialized": 0}
        if existing:
            await db.task_templates.update_one({"id": existing["id"]}, {"$set": {"active": True, "updated_at": stamp}})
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
    rows = await db.task_templates.find(scope, {"_id": 0, "id": 1}).to_list(500)
    ids = [r["id"] for r in rows]
    if not ids:
        return 0
    await db.task_templates.update_many(scope, {"$set": {"active": False, "updated_at": stamp}})
    await db.tasks.delete_many({
        "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "template_id": {"$in": ids},
        "status": "scheduled", "scheduled_at": {"$gt": stamp},
    })
    return len(ids)
