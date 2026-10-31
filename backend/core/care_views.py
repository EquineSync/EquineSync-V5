"""One day's care work in three views (FF-09-R001, FF-21-R010 views half; QR-062).

``GET /api/care/views?view=horse|location|assignee&date=YYYY-MM-DD`` shows the
barn's care occurrences for one barn-local day, grouped by horse, by where the
horse actually is, or by who is responsible. Every view is built from the same
single read, so all three name the same occurrence ids with the same status and
outcome; only the grouping differs.

Location follows the barn's location board (routes/backlog.py,
FF-18-R003): a stall assignment, or a turnout marked active, is where the horse
is. A planned or weather-held turnout is a plan: it is shown beside the horse,
never as its location. A horse with no recorded place is grouped under
"Location not recorded"; nothing here makes up a stall. A task names horses of
this barn only (the active barn's view), so a horse kept at another barn or
living out is grouped by its own board entry here or not at all.

Each person's last chosen view is remembered (``PUT /api/care/views/preference``)
for this barn. It is a display preference only: it never changes what anyone
may see or do.

Off unless ``CARE_VIEWS_ENABLED`` is true for the environment. The AI batch
capture half of FF-21-R010 belongs to the AI group and is not built here.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_VIEWS_ENABLED"
VIEWS = ("horse", "location", "assignee")
PREFERENCES = "care_view_preferences"
NO_HORSE = "No horse named"
NO_LOCATION = "Location not recorded"
UNASSIGNED = "Unassigned"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _day(value: Optional[str], tz) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        local = datetime.strptime(value, "%Y-%m-%d").replace(hour=12, tzinfo=tz)
    except ValueError:
        raise HTTPException(422, "date must be YYYY-MM-DD")
    return local.astimezone(timezone.utc)


def _occurrence(task: Dict[str, Any], completion: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    keep = ("id", "title", "category", "scheduled_at", "status", "priority", "linked_horse_ids",
            "linked_location_id", "assignee_user_id", "assignee_role", "template_id", "occurrence_slot")
    out = {k: task.get(k) for k in keep}
    out["outcome"] = (completion or {}).get("outcome")  # the latest outcome that stands (not voided)
    return out


async def _locations(db, barn_id: str, horses: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each horse's actual place from the barn's location board, and any planned turnout beside it."""
    from routes.backlog import _location_board_payload
    q = {"barn_id": barn_id, "archived_at": {"$exists": False}}
    stalls = await db.stall_assignments.find(q, {"_id": 0}).to_list(500)
    pastures = await db.pasture_schedules.find(q, {"_id": 0}).to_list(500)
    board = _location_board_payload(share={"enabled": True}, stalls=stalls, pastures=pastures, owner_view=False)
    by_name = {}
    for row in board.get("horse_locations") or []:
        key = str(row.get("horse_name") or "").strip().lower()
        if key:
            by_name[key] = row
    out: Dict[str, Dict[str, Any]] = {}
    for hid, horse in horses.items():
        names = {str(v).strip().lower() for v in (horse.get("name"), horse.get("barn_name")) if v and str(v).strip()}
        row = next((by_name[n] for n in names if n in by_name), None)
        if row is None:
            out[hid] = {"key": "none", "label": NO_LOCATION, "kind": "unknown", "planned": None}
            continue
        planned = row.get("planned_turnout")
        if row.get("location_type") == "pasture" and row.get("planned"):
            # Only a planned turnout and no stall: a plan, not a place.
            out[hid] = {"key": "none", "label": NO_LOCATION, "kind": "unknown",
                        "planned": {"pasture": row.get("pasture"), "status": row.get("status")}}
            continue
        if row.get("location_type") == "stall":
            label = row.get("stall_id") or row.get("barn_area") or NO_LOCATION
            out[hid] = {"key": f"stall:{label}", "label": label, "kind": "stall",
                        "planned": {"pasture": planned.get("pasture"), "status": planned.get("status")} if planned else None}
        else:
            label = row.get("pasture") or NO_LOCATION
            out[hid] = {"key": f"pasture:{label}", "label": label, "kind": "pasture", "planned": None}
    return out


async def build(db, engine, *, barn_id: str, tenant_id: str, view: str, date: Optional[str]) -> Dict[str, Any]:
    from core.barn_clock import barn_zone, local_day_bounds
    from task_engine import iso, now_utc
    if view not in VIEWS:
        raise HTTPException(422, f"view must be one of: {', '.join(VIEWS)}")
    tz = await barn_zone(db, barn_id)
    start, end = local_day_bounds(_day(date, tz), tz)
    tasks = await db.tasks.find({"tenant_id": tenant_id, "barn_id": barn_id,
                                 "scheduled_at": {"$gte": iso(start), "$lt": iso(end)}},
                                {"_id": 0}).sort("scheduled_at", 1).to_list(1000)
    now = now_utc()
    for t in tasks:
        t["status"] = engine._derive_status(t, now)
    latest: Dict[str, Dict[str, Any]] = {}
    for c in await db.task_completions.find({"tenant_id": tenant_id, "barn_id": barn_id,
                                             "task_id": {"$in": [t["id"] for t in tasks]}, "voided": {"$ne": True}},
                                            {"_id": 0, "task_id": 1, "outcome": 1, "completed_at": 1}).to_list(5000):
        if c["task_id"] not in latest or (c.get("completed_at") or "") > (latest[c["task_id"]].get("completed_at") or ""):
            latest[c["task_id"]] = c
    occurrences = {t["id"]: _occurrence(t, latest.get(t["id"])) for t in tasks}
    horse_ids = sorted({h for t in tasks for h in (t.get("linked_horse_ids") or [])})
    horses = {h["id"]: h for h in await db.horses.find(
        {"id": {"$in": horse_ids}, "barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(1000)}

    groups: Dict[str, Dict[str, Any]] = {}

    def add(key: str, label: str, kind: str, oid: str, **extra) -> None:
        g = groups.setdefault(key, {"key": key, "label": label, "kind": kind, "occurrence_ids": [], **extra})
        if oid not in g["occurrence_ids"]:
            g["occurrence_ids"].append(oid)

    if view == "horse":
        for t in tasks:
            mine = [h for h in (t.get("linked_horse_ids") or []) if h in horses]
            if not mine:
                add("horse:none", NO_HORSE, "none", t["id"])
            for hid in mine:
                h = horses[hid]
                add(f"horse:{hid}", h.get("barn_name") or h.get("name") or "Horse", "horse", t["id"], horse_id=hid)
    elif view == "location":
        places = await _locations(db, barn_id, horses)
        for t in tasks:
            mine = [h for h in (t.get("linked_horse_ids") or []) if h in horses]
            if not mine:
                add("location:none", NO_LOCATION, "unknown", t["id"])
            for hid in mine:
                p = places[hid]
                g_key = f"location:{p['key']}"
                add(g_key, p["label"], p["kind"], t["id"])
                planned = groups[g_key].setdefault("planned_for_horse", {})
                if p.get("planned"):
                    planned[hid] = p["planned"]
    else:
        user_ids = sorted({t["assignee_user_id"] for t in tasks if t.get("assignee_user_id")})
        names = {u["id"]: u.get("full_name") or "Staff member" for u in await db.users.find(
            {"id": {"$in": user_ids}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(500)}
        for t in tasks:
            if t.get("assignee_user_id"):
                uid = t["assignee_user_id"]
                add(f"user:{uid}", names.get(uid, "Staff member"), "person", t["id"], user_id=uid)
            elif t.get("assignee_role"):
                role = t["assignee_role"]
                add(f"role:{role}", f"Any {role.replace('_', ' ')}", "role", t["id"], role=role)
            else:
                add("unassigned", UNASSIGNED, "none", t["id"])

    return {"view": view, "date": start.astimezone(tz).date().isoformat(), "timezone": str(getattr(tz, "key", tz)),
            "occurrence_ids": sorted(occurrences), "occurrences": occurrences,
            "groups": sorted(groups.values(), key=lambda g: (g["kind"] in ("none", "unknown"), g["label"].lower()))}


async def preference(db, *, user_id: str, barn_id: str) -> Optional[str]:
    row = await db[PREFERENCES].find_one({"user_id": user_id, "barn_id": barn_id}, {"_id": 0, "view": 1})
    return (row or {}).get("view")


async def remember(db, *, user_id: str, barn_id: str, view: str) -> Dict[str, Any]:
    if view not in VIEWS:
        raise HTTPException(422, f"view must be one of: {', '.join(VIEWS)}")
    now = datetime.now(timezone.utc).isoformat()
    await db[PREFERENCES].update_one({"user_id": user_id, "barn_id": barn_id},
                                     {"$set": {"user_id": user_id, "barn_id": barn_id, "view": view, "updated_at": now}},
                                     upsert=True)
    return {"view": view}
