"""Arena resources, facility time and recurrence previews (FF-19-R001/R002/R007/R011).

Behind ``FACILITY_FEATURES=arena_resources``.

* **Resources.** Each arena is a record with its booking mode (exclusive, or
  shared during lessons) and an explicit capacity, or none. The arena's own
  record decides the mode and the limit used by the conflict check, so a
  booking can no longer declare its own limit. An arena without a record is
  reported as unconfigured rather than given a default.
* **Facility time.** Booking times are local times in the barn's timezone.
  A local time that does not exist (the hour skipped when clocks go
  forward) is refused; one that happens twice (the hour repeated when clocks
  go back) needs the booking to say which (``start_fold`` / ``end_fold``:
  ``earlier`` or ``later``).
* **Recurrence preview.** A weekly pattern is previewed occurrence by
  occurrence, each with its own conflict result. Nothing is written, and no
  recurrence limit is invented: the preview shows at most ``PREVIEW_LIMIT``
  occurrences and says so.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.permissions import require_permission
from core.tenancy import barn_filter, resolve_barn_id

FEATURE = "arena_resources"
COLLECTION = "arena_resources"
MODES = ("exclusive", "shared_arena")
FOLDS = {"earlier": 0, "later": 1}
PREVIEW_LIMIT = 60
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def name_key(name: Any) -> str:
    return " ".join(str(name or "").split()).lower()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "name", "booking_mode", "capacity_limit", "active", "version")}


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[COLLECTION].create_index([("barn_id", 1), ("name_key", 1)], unique=True, name="arena_resource_name")
    _indexed.add(id(db))


def _fields(body: Dict[str, Any], partial: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if "name" in body or not partial:
        name = body.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise HTTPException(422, "name is required (at most 80 characters).")
        out["name"] = " ".join(name.split())
        out["name_key"] = name_key(name)
    if "booking_mode" in body or not partial:
        if body.get("booking_mode") not in MODES:
            raise HTTPException(422, "booking_mode must be exclusive or shared_arena.")
        out["booking_mode"] = body["booking_mode"]
    if "capacity_limit" in body or not partial:
        cap = body.get("capacity_limit")
        if cap is not None and (type(cap) is not int or not 1 <= cap <= 200):
            raise HTTPException(422, "capacity_limit is a whole number from 1 to 200, or null when not set.")
        out["capacity_limit"] = cap
    if "active" in body:
        if type(body["active"]) is not bool:
            raise HTTPException(422, "active must be true or false.")
        out["active"] = body["active"]
    return out


async def list_resources(db, user) -> List[Dict[str, Any]]:
    require_permission(user, "operations:read")
    rows = await db[COLLECTION].find(barn_filter(user), {"_id": 0}).sort("name", 1).to_list(200)
    return [_view(r) for r in rows]


async def create_resource(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "barn:manage")
    await _ensure_indexes(db)
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id must be 6 to 128 letters, digits, '-' or '_'.")
    barn_id = resolve_barn_id(user)
    fields = _fields(body)
    existing = await db[COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if existing:
        if {k: existing.get(k) for k in fields} != fields:
            raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was used for a different arena."})
        return _view(existing)
    doc = {"id": "arena_" + uuid.uuid4().hex[:20], "barn_id": barn_id, **fields, "active": True, "version": 1,
           "create_request_id": request_id, "created_at": _now(), "created_by": user.get("id")}
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        raise HTTPException(409, {"code": "arena_exists", "message": "An arena with that name already exists."})
    return _view(doc)


async def update_resource(db, user, resource_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "barn:manage")
    if not isinstance(resource_id, str) or len(resource_id) > 100:
        raise HTTPException(404, "Arena not found")
    version = body.get("version")
    if type(version) is not int:
        raise HTTPException(422, "version must be the whole-number version you last read.")
    current = await db[COLLECTION].find_one(barn_filter(user, {"id": resource_id}), {"_id": 0})
    if not current:
        raise HTTPException(404, "Arena not found")
    fields = _fields(body, partial=True)
    try:
        updated = await db[COLLECTION].find_one_and_update(
            {"id": resource_id, "barn_id": current["barn_id"], "version": version},
            {"$set": {**fields, "updated_at": _now(), "updated_by": user.get("id")}, "$inc": {"version": 1}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        raise HTTPException(409, {"code": "arena_exists", "message": "An arena with that name already exists."})
    if updated is None:
        raise HTTPException(409, {"code": "arena_changed", "message": "This arena changed. Review it first.", "current": _view(current)})
    return _view(updated)


async def apply_resource(db, barn_id: str, data: Dict[str, Any], session=None) -> Dict[str, Any]:
    """The arena's own record decides its booking mode and capacity limit."""
    options = {"session": session} if session is not None else {}
    resource = await db[COLLECTION].find_one({"barn_id": barn_id, "name_key": name_key(data.get("arena_name")),
                                             "active": {"$ne": False}}, {"_id": 0}, **options)
    out = dict(data)
    for key in ("capacity_limit", "arena_capacity", "overlap_policy"):
        out.pop(key, None)
    if not resource:
        out["resource_configured"] = False
        return out
    out["resource_configured"] = True
    out["resource_id"] = resource["id"]
    out["booking_mode"] = resource["booking_mode"]
    if resource.get("capacity_limit"):
        out["capacity_limit"] = resource["capacity_limit"]
    return out


def with_resource_limit(rows: List[Dict[str, Any]], data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Compare against the arena's current limit, not one an older booking stored."""
    out = []
    for row in rows:
        row_data = {k: v for k, v in (row.get("data") or {}).items() if k not in ("capacity_limit", "arena_capacity")}
        if data.get("capacity_limit"):
            row_data["capacity_limit"] = data["capacity_limit"]
        out.append({**row, "data": row_data})
    return out


def resolve_local(zone: ZoneInfo, day: str, hhmm: str, fold_choice: Optional[str]) -> Dict[str, Any]:
    """The instant a local wall time names, or why it cannot be saved."""
    if not isinstance(day, str) or not _DATE.match(day) or not isinstance(hhmm, str) or not _HHMM.match(hhmm):
        return {"state": "unreadable"}
    y, m, d = map(int, day.split("-"))
    hour, minute = map(int, hhmm.split(":"))
    naive = datetime(y, m, d, hour, minute)
    choices = {}
    for fold in (0, 1):
        candidate = naive.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if candidate.astimezone(zone).replace(tzinfo=None) == naive:
            choices[fold] = candidate
    if not choices:
        return {"state": "nonexistent"}
    if len(set(choices.values())) > 1:
        if fold_choice not in FOLDS:
            return {"state": "ambiguous"}
        return {"state": "ok", "instant": choices[FOLDS[fold_choice]].isoformat()}
    return {"state": "ok", "instant": next(iter(choices.values())).isoformat()}


async def check_local_times(db, barn_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """Refuse a booking time that does not exist or is ambiguous without a choice."""
    from core.barn_clock import barn_settings, zone_for
    tz_name = (await barn_settings(db, barn_id)).get("timezone")
    zone = zone_for(tz_name)
    out = dict(data)
    for edge in ("start", "end"):
        value = data.get(f"{edge}_time")
        if not value:
            continue
        resolved = resolve_local(zone, data.get("date"), value, data.get(f"{edge}_fold"))
        if resolved["state"] == "nonexistent":
            raise HTTPException(422, {"code": "local_time_nonexistent",
                                      "message": f"{value} does not exist on {data.get('date')} in {zone.key} (the clocks skip it)."})
        if resolved["state"] == "ambiguous":
            raise HTTPException(422, {"code": "local_time_ambiguous",
                                      "message": f"{value} happens twice on {data.get('date')} in {zone.key}. Say which: {edge}_fold earlier or later."})
        if resolved["state"] == "ok":
            out[f"{edge}_instant"] = resolved["instant"]
    out["timezone"] = zone.key
    out["timezone_configured"] = bool(tz_name)
    return out


async def recurrence_preview(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    from routes.backlog import _classify_arena_conflicts
    from core.barn_clock import barn_settings, zone_for
    # Conflict details name other bookings, so only people who book see them.
    require_permission(user, "operations:write")
    barn_id = resolve_barn_id(user)
    start, until = body.get("start_date"), body.get("until_date")
    weekdays = body.get("weekdays")
    if not all(isinstance(v, str) and _DATE.match(v) for v in (start, until)):
        raise HTTPException(422, "start_date and until_date are required (YYYY-MM-DD); there is no open-ended series.")
    if (not isinstance(weekdays, list) or not weekdays
            or any(type(w) is not int or not 0 <= w <= 6 for w in weekdays)):
        raise HTTPException(422, "weekdays lists 0 (Monday) to 6 (Sunday).")
    first, last = date.fromisoformat(start), date.fromisoformat(until)
    if last < first:
        raise HTTPException(422, "until_date is before start_date.")
    template = {k: body.get(k) for k in ("arena_name", "start_time", "end_time", "booking_mode", "capacity_count",
                                         "start_fold", "end_fold")}
    tz_name = (await barn_settings(db, barn_id)).get("timezone")
    zone = zone_for(tz_name)
    occurrences: List[Dict[str, Any]] = []
    truncated = False
    day = first
    while day <= last:
        if day.weekday() in weekdays:
            if len(occurrences) >= PREVIEW_LIMIT:
                truncated = True
                break
            data = {**template, "date": day.isoformat()}
            data = await apply_resource(db, barn_id, data)
            local = {edge: resolve_local(zone, data["date"], data.get(f"{edge}_time") or "", data.get(f"{edge}_fold"))["state"]
                     for edge in ("start", "end")}
            rows = await db.arena_schedule_blocks.find({"barn_id": barn_id, "archived_at": {"$exists": False},
                                                        "data.date": data["date"]}, {"_id": 0}).to_list(2000)
            conflict = _classify_arena_conflicts(data, with_resource_limit(rows, data))
            occurrences.append({"date": data["date"], "local_time": local, "conflict": conflict,
                                "would_save": all(v == "ok" for v in local.values()) and not conflict["requires_review"]})
        day += timedelta(days=1)
    return {"occurrences": occurrences, "count": len(occurrences), "truncated": truncated,
            "preview_limit": PREVIEW_LIMIT, "timezone": zone.key, "timezone_configured": bool(tz_name),
            "note": f"Preview only: nothing is saved. At most {PREVIEW_LIMIT} occurrences are shown; "
                    "no recurrence limit is configured, and saving a series is not available yet."}


async def schedule_context(db, barn_id: str, records: List[Dict[str, Any]]) -> Dict[str, Any]:
    from core.barn_clock import barn_settings, zone_for
    tz_name = (await barn_settings(db, barn_id)).get("timezone")
    rows = await db[COLLECTION].find({"barn_id": barn_id, "active": {"$ne": False}}, {"_id": 0}).sort("name", 1).to_list(200)
    known = {r["name_key"] for r in rows}
    unconfigured = sorted({" ".join(str((r.get("data") or {}).get("arena_name") or "").split())
                           for r in records if (r.get("data") or {}).get("arena_name")
                           and name_key((r.get("data") or {}).get("arena_name")) not in known})
    return {"resources": [{k: r.get(k) for k in ("name", "booking_mode", "capacity_limit")} for r in rows],
            "unconfigured_arenas": unconfigured,
            "timezone": zone_for(tz_name).key, "timezone_configured": bool(tz_name)}


async def capabilities(db, user) -> Dict[str, Any]:
    from core.barn_clock import barn_settings
    on = enabled()
    out: Dict[str, Any] = {"enabled": on}
    if not on:
        return out
    barn_id = resolve_barn_id(user)
    names = await db.arena_schedule_blocks.distinct("data.arena_name", {"barn_id": barn_id, "archived_at": {"$exists": False}})
    configured = {r["name_key"] for r in await db[COLLECTION].find({"barn_id": barn_id}, {"_id": 0, "name_key": 1}).to_list(200)}
    out["unconfigured_arenas"] = sorted({" ".join(str(n).split()) for n in names if n and name_key(n) not in configured})
    out["timezone_configured"] = bool((await barn_settings(db, barn_id)).get("timezone"))
    out["unavailable"] = {
        "recurring_save": "Saving a recurring series is not available yet; preview each occurrence instead.",
        "suitability": "Arena suitability checks (surface, footing, discipline) are not available: there is no rule.",
    }
    return out
