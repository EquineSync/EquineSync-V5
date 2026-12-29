"""One day's care work in three views (FF-09-R001, FF-21-R010 views half; QR-062).

``GET /api/care/views?view=horse|location|assignee&date=YYYY-MM-DD`` shows the
barn's care occurrences for one barn-local day, grouped by horse, by where the
horse actually is, or by who is responsible. Every view is built from the same
single read, so all three name the same occurrence ids with the same status and
outcome; only the grouping differs.

Location follows the barn's location board (routes/backlog.py,
FF-18-R003): an occupied stall, or a turnout marked active, is where the horse
is. A planned or weather-held turnout is a plan, shown beside the horse; a
stall no longer occupied, or an active turnout whose end time has passed, is
shown as stale; neither is its location. A horse with no recorded place, or
whose only board name another horse of the barn shares, is grouped under
"Location not recorded"; nothing here makes up a stall. Stalls are told apart
by barn area. Locations are the board now: another day's view says so. The
reader sees only horses they may read (removed custodians excluded) and the
task board's own turnout filter. A task names horses of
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


def _minutes(value: Any) -> Optional[int]:
    try:
        hh, mm = str(value).split(":")[:2]
        return int(hh) * 60 + int(mm)
    except (ValueError, TypeError):
        return None


def _now() -> datetime:
    """The clock the views read (one place, so tests can pin it)."""
    return datetime.now(timezone.utc)


def _local_date(value: Any, tz):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(tz).date()
    except (ValueError, TypeError):
        return None


def _turnout_over(start: Any, end: Any, now_local: datetime, set_on=None) -> bool:
    """Whether an active turnout's window has ended as of now (barn-local). The window is a time
    of day; ``set_on`` is the barn-local day the row was last written. A window that ends before it
    starts runs overnight, into the day after it was set; any other window lives on the day it was
    set, so one left "active" from an earlier day is over."""
    stop = _minutes(end)
    if stop is None:
        return False
    now = now_local.hour * 60 + now_local.minute
    begin = _minutes(start)
    today = now_local.date()
    overnight = begin is not None and stop < begin
    if set_on is not None:
        age = (today - set_on).days
        if not overnight:
            return age >= 1 or now > stop
        if age >= 2 or (age == 1 and now > stop):
            return True
    if overnight:
        return stop < now < begin
    return now > stop


async def _locations(db, barn_id: str, horses: Dict[str, Dict[str, Any]], *, tz) -> Dict[str, Dict[str, Any]]:
    """Each horse's actual place, weighed from every stall and turnout row under its names (the
    rules of the barn's location board, FF-18-R003): a running active turnout, then an occupied
    stall; a plan is shown beside it and a place that no longer holds is shown as stale. A name
    another horse of the barn shares is never used: that horse is "not recorded" rather than put in
    someone else's stall. Judged against the board as it stands now, whatever day is viewed."""
    from core.facility_locations import OCCUPYING
    from routes.backlog import _split_horse_names
    q = {"barn_id": barn_id, "archived_at": {"$exists": False}}
    stalls = await db.stall_assignments.find(q, {"_id": 0}).to_list(500)
    pastures = await db.pasture_schedules.find(q, {"_id": 0}).to_list(500)

    def norm(v):
        return str(v or "").strip().lower()

    def keys(h):
        return {norm(v) for v in (h.get("name"), h.get("barn_name")) if norm(v)}

    everyone = await db.horses.find({"barn_id": barn_id, "archived_at": {"$exists": False}},
                                    {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(5000)
    seen: Dict[str, set] = {}
    for h in everyone:
        for k in keys(h):
            seen.setdefault(k, set()).add(h["id"])
    shared = {k for k, ids in seen.items() if len(ids) > 1}
    on_board = {norm((s.get("data") or {}).get("horse_name")) for s in stalls} | {
        norm(n) for p in pastures for n in _split_horse_names((p.get("data") or {}).get("horse_names"))}
    now_local = _now().astimezone(tz)

    out: Dict[str, Dict[str, Any]] = {}
    for hid, horse in horses.items():
        own = keys(horse)
        names = own - shared
        unknown = {"key": "none", "label": NO_LOCATION, "kind": "unknown", "planned": None, "stale": None}
        my_stalls = sorted((s.get("data") or {} for s in stalls if norm((s.get("data") or {}).get("horse_name")) in names),
                           key=lambda d: (str(d.get("barn_area") or ""), str(d.get("stall_id") or "")))
        my_turnouts = sorted(({**(p.get("data") or {}), "_set_on": _local_date(p.get("updated_at") or p.get("created_at"), tz)}
                              for p in pastures
                              if names & {norm(n) for n in _split_horse_names((p.get("data") or {}).get("horse_names"))}),
                             key=lambda d: (str(d.get("pasture") or ""), str(d.get("start_time") or "")))
        if not my_stalls and not my_turnouts:
            out[hid] = {**unknown, "ambiguous_name": bool(own & shared & on_board)}
            continue
        plans = [d for d in my_turnouts if (d.get("status") or "planned") in ("planned", "weather_hold")]
        planned = {"pasture": plans[0].get("pasture"), "status": plans[0].get("status") or "planned"} if plans else None
        stale = None
        running = None
        for d in my_turnouts:
            if d.get("status") != "active":
                continue
            if _turnout_over(d.get("start_time"), d.get("end_time"), now_local, d.get("_set_on")):
                stale = stale or {"pasture": d.get("pasture"), "reason": "turnout end time has passed"}
            else:
                running = running or d
        if running:
            label = running.get("pasture") or NO_LOCATION
            out[hid] = {"key": f"pasture:{label}", "label": label, "kind": "pasture", "planned": None, "stale": stale}
            continue
        occupying = [d for d in my_stalls if (d.get("status") or "occupied") in OCCUPYING]
        if occupying:
            d = occupying[0]
            area, stall = d.get("barn_area") or "", d.get("stall_id") or ""
            label = " · ".join(v for v in (area, stall) if v) or NO_LOCATION
            out[hid] = {"key": f"stall:{area}|{stall}", "label": label, "kind": "stall", "planned": planned,
                        "stale": stale}
            continue
        if my_stalls and stale is None:
            d = my_stalls[0]
            stale = {"stall": d.get("stall_id"), "status": d.get("status"), "reason": "stall is not occupied"}
        out[hid] = {**unknown, "planned": planned, "stale": stale}
    return out


async def build(db, engine, *, user: Dict[str, Any], barn_id: str, tenant_id: str, view: str,
                date: Optional[str]) -> Dict[str, Any]:
    from core.barn_clock import barn_zone, local_day_bounds
    from task_engine import iso
    if view not in VIEWS:
        raise HTTPException(422, f"view must be one of: {', '.join(VIEWS)}")
    tz = await barn_zone(db, barn_id)
    start, end = local_day_bounds(_day(date, tz), tz)
    tasks = await db.tasks.find({"tenant_id": tenant_id, "barn_id": barn_id,
                                 "scheduled_at": {"$gte": iso(start), "$lt": iso(end)}},
                                {"_id": 0}).sort("scheduled_at", 1).to_list(1000)
    from core.care_hay_change import off_the_plan   # FF-08-R003: no work; any that replaced it is listed itself
    tasks = [t for t in tasks if not off_the_plan(t)]
    now = _now()
    for t in tasks:
        t["status"] = engine._derive_status(t, now)
    from core import recovery_turnout  # the task board's own filter: no turnout for a horse the reader cannot read
    tasks = await recovery_turnout.decorate(db, {**user, "barn_id": barn_id}, tasks)
    from core import care_task_outcomes
    standing: Dict[str, Dict[str, Any]] = {}
    for c in await db.task_completions.find({"tenant_id": tenant_id, "barn_id": barn_id,
                                             "task_id": {"$in": [t["id"] for t in tasks]}, "voided": {"$ne": True}},
                                            {"_id": 0}).to_list(5000):
        # The completion that closed the task wins; otherwise the latest progress record, by server time.
        closes = care_task_outcomes.PROGRESS_FIELD not in c or not c.get(care_task_outcomes.PROGRESS_FIELD)
        rank = (closes, c.get("server_received_at") or "")
        prior = standing.get(c["task_id"])
        if prior is None or rank > prior[0]:
            standing[c["task_id"]] = (rank, c)
    occurrences = {t["id"]: _occurrence(t, (standing.get(t["id"]) or (None, None))[1]) for t in tasks}
    horse_ids = sorted({h for t in tasks for h in (t.get("linked_horse_ids") or [])})
    from core.horse_scope import horse_read_filter
    horses = {h["id"]: h for h in await db.horses.find(
        horse_read_filter({**user, "barn_id": barn_id}, {"id": {"$in": horse_ids}}),
        {"_id": 0, "id": 1, "name": 1, "barn_name": 1, "status": 1, "deleted_at": 1, "archived_at": 1}).to_list(1000)
        if not h.get("deleted_at") and not h.get("archived_at") and h.get("status") not in {"deleted", "inactive", "archived"}}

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
        places = await _locations(db, barn_id, horses, tz=tz)
        for t in tasks:
            mine = [h for h in (t.get("linked_horse_ids") or []) if h in horses]
            if not mine:
                add("location:none", NO_LOCATION, "unknown", t["id"])
            for hid in mine:
                p = places[hid]
                g_key = f"location:{p['key']}"
                add(g_key, p["label"], p["kind"], t["id"])
                if p.get("planned"):
                    groups[g_key].setdefault("planned_for_horse", {})[hid] = p["planned"]
                if p.get("stale"):
                    groups[g_key].setdefault("stale_for_horse", {})[hid] = p["stale"]
                if p.get("ambiguous_name"):
                    groups[g_key].setdefault("ambiguous_name_horse_ids", []).append(hid)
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

    extra = {}
    if view == "location":
        # Locations are the board as it stands now; another day's work is grouped by today's places.
        extra = {"location_basis": "current board" if start <= now < end else "current board, not this day's"}
    return {**extra, "view": view, "date": start.astimezone(tz).date().isoformat(), "timezone": str(getattr(tz, "key", tz)),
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
