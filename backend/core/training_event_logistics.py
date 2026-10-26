"""Event transport, stabling and preparation (FF-17-R004), behind ``TRAINING_FEATURES=events``.

A **trip** is one vehicle run to the event or home: a label, the person
responsible (a current account in the barn), planned departure and arrival,
an ordered load of the event's horses and a packing checklist (tack, feed).
Several trips per event are normal.

**Planned is never actual.** Loading, departure and arrival are recorded as
observations, each with who recorded it and when it happened. A planned
arrival time never marks a horse as arrived. An observation is corrected by a
new observation that names the one it corrects and why; nothing is erased.

**Stabling** records each horse's stall, nights and responsible person.

The logistics view flags an entered horse with no trip to the event, and a
horse on two trips in the same direction. Staff (training:write) plan and
record; families see only the trips and stabling of their own riders' horses,
without other horses' details. Care tasks stay with Care: nothing here
writes a task, and nothing here moves a horse's home barn.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

TRIPS = "training_event_trips"
STABLING = "training_event_stabling"
KINDS = ("trailer", "rider_transport", "other")
DIRECTIONS = ("to_event", "return")
OBSERVATIONS = ("loaded", "departed", "arrived", "unloaded")
MAX_LOAD, MAX_CHECKLIST, MAX_OBSERVATIONS = 12, 40, 200
_LOCAL = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _te():
    from core import training_events as te
    return te


def _local_time(value: Any, field: str, *, required: bool = False) -> Optional[str]:
    if value is None:
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or not _LOCAL.match(value):
        raise HTTPException(422, f"{field} must be local time YYYY-MM-DDTHH:MM.")
    try:
        datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, f"{field} must be a real time.") from None
    return value


async def _responsible(db, user, user_id: Any) -> Optional[str]:
    """A current staff member of the barn, or none (role-limited assignment)."""
    if user_id is None:
        return None
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    from core.tenancy import resolve_barn_id
    if not isinstance(user_id, str):
        raise HTTPException(422, "Choose a person from this barn.")
    row = await db.users.find_one({"id": user_id, "barn_id": resolve_barn_id(user)}, {**PRINCIPAL_STATUS_PROJECTION, "role": 1})
    if not row or not principal_is_current(row) or row.get("role") not in STAFF_ASSIGNMENT_TARGET_ROLES:
        raise HTTPException(422, "Choose a current staff member of this barn.")
    return user_id


async def _event_horses(db, event) -> Set[str]:
    """Horses with an entered place: only they travel or are stabled."""
    te = _te()
    rows = await db[te.ENTRIES].find({"event_id": event["id"], "barn_id": event["barn_id"], "active": True, "state": te.ENTERED,
                                      "horse_id": {"$ne": None}}, {"_id": 0, "horse_id": 1}).to_list(5000)
    return {r["horse_id"] for r in rows}


def _checklist(value: Any, existing: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    if value is None:
        return existing or []
    if not isinstance(value, list) or len(value) > MAX_CHECKLIST:
        raise HTTPException(422, f"The checklist has at most {MAX_CHECKLIST} items.")
    known = {item["id"]: item for item in existing or []}
    out, seen = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"id", "label", "horse_id", "responsible_user_id"}:
            raise HTTPException(422, "Each checklist item has id, label, horse_id and responsible_user_id only.")
        if item.get("id") is not None and (not isinstance(item["id"], str) or item["id"] in seen):
            raise HTTPException(422, "Checklist item ids must be unique text.")
        if item.get("id") is not None:
            seen.add(item["id"])
        label = item.get("label")
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120:
            raise HTTPException(422, "Each checklist item needs a label of at most 120 characters.")
        previous = known.get(item.get("id")) if item.get("id") else None
        if item.get("id") and not previous:
            raise HTTPException(422, "Unknown checklist item id. Leave id empty to add an item.")
        out.append({"id": previous["id"] if previous else f"chk_{uuid.uuid4().hex[:12]}", "label": label.strip(),
                    "horse_id": item.get("horse_id"), "responsible_user_id": item.get("responsible_user_id"),
                    "done": (previous or {}).get("done", False), "done_by_user_id": (previous or {}).get("done_by_user_id"),
                    "done_at": (previous or {}).get("done_at")})
    return out


async def _clean_plan(db, user, event, body, existing=None) -> Dict[str, Any]:
    te = _te()
    base = dict(existing or {})
    merged = {**base, **{k: v for k, v in body.items() if k in ("kind", "direction", "label", "responsible_user_id",
                                                                "planned_departure_at", "planned_arrival_at", "load", "checklist", "notes")}}
    load = body["load"] if "load" in body else _load_ids(base)
    load = load or []
    if not isinstance(load, list) or len(load) > MAX_LOAD or any(not isinstance(h, str) for h in load) or len(set(load)) != len(load):
        raise HTTPException(422, f"A trip loads at most {MAX_LOAD} different horses, in loading order.")
    if "load" in body or existing is None:
        # Only a changed load is checked against today's entries; a horse whose
        # entry was withdrawn later is flagged, not a reason to freeze the trip.
        horses = await _event_horses(db, event)
        if any(h not in horses for h in load):
            raise HTTPException(422, "Load only horses entered in this event.")
        still_loaded = set(trip_status(base)["horses_loaded"]) if existing else set()
        if still_loaded - set(load):
            raise _te()._changed("horse_loaded", "A horse recorded as loaded cannot be dropped from the trip. Record it as unloaded first.")
    checklist = _checklist(merged.get("checklist") if "checklist" in body or existing is None else None, base.get("checklist"))
    before = {item["id"]: item.get("responsible_user_id") for item in base.get("checklist") or []}
    for item in checklist:
        if item["horse_id"] is not None and item["horse_id"] not in load:
            raise HTTPException(422, "A checklist item's horse must be on this trip.")
        if item["id"] not in before or before[item["id"]] != item["responsible_user_id"]:
            await _responsible(db, user, item["responsible_user_id"])
    plan = {
        "kind": te._choice(merged.get("kind"), "kind", KINDS, default="trailer"),
        "direction": te._choice(merged.get("direction"), "direction", DIRECTIONS, default="to_event"),
        "label": te._text(merged.get("label"), "label", 120, required=True),
        "responsible_user_id": (await _responsible(db, user, merged.get("responsible_user_id"))
                                if "responsible_user_id" in body or existing is None else base.get("responsible_user_id")),
        "planned_departure_at": _local_time(merged.get("planned_departure_at"), "planned_departure_at"),
        "planned_arrival_at": _local_time(merged.get("planned_arrival_at"), "planned_arrival_at"),
        "load": [{"horse_id": h, "order": i + 1} for i, h in enumerate(load)],
        "checklist": checklist,
        "notes": te._text(merged.get("notes"), "notes", 1000),
    }
    if plan["planned_departure_at"] and plan["planned_arrival_at"] and plan["planned_arrival_at"] < plan["planned_departure_at"]:
        raise HTTPException(422, "Planned arrival cannot be before planned departure.")
    return plan


def _load_ids(trip) -> List[str]:
    return [row["horse_id"] for row in trip.get("load") or []]


def trip_status(trip: Dict[str, Any]) -> Dict[str, Any]:
    """Derived only from observations; a planned time proves nothing."""
    # Corrected originals and retractions ("this did not happen") never count.
    current = [o for o in trip.get("observations") or [] if not o.get("corrected_by") and not o.get("retracted")]
    by_kind = {kind: [o for o in current if o["kind"] == kind] for kind in OBSERVATIONS}
    # Each horse's latest current load/unload observation decides.
    latest: Dict[str, Dict[str, Any]] = {}
    for index, o in enumerate(current):
        if o["kind"] in ("loaded", "unloaded") and o.get("horse_id"):
            key = (o.get("at") or "", index)
            if o["horse_id"] not in latest or key >= latest[o["horse_id"]]["key"]:
                latest[o["horse_id"]] = {"key": key, "kind": o["kind"]}
    loaded = sorted(h for h, v in latest.items() if v["kind"] == "loaded")
    return {"departed": bool(by_kind["departed"]), "arrived": bool(by_kind["arrived"]),
            "horses_loaded": loaded, "horses_not_loaded": [h for h in _load_ids(trip) if h not in loaded],
            "checklist_done": sum(1 for item in trip.get("checklist") or [] if item.get("done")),
            "checklist_total": len(trip.get("checklist") or [])}


def flags(trips: List[Dict[str, Any]], entered_horses: Set[str]) -> List[Dict[str, Any]]:
    out = []
    for trip in (t for t in trips if not t.get("cancelled")):
        for horse in _load_ids(trip):
            if horse not in entered_horses:
                out.append({"code": "load_horse_not_entered", "horse_id": horse, "trip_id": trip["id"]})
    to_event = [t for t in trips if t["direction"] == "to_event" and not t.get("cancelled")]
    carried = {h for t in to_event for h in _load_ids(t)}
    for horse in sorted(entered_horses - carried):
        out.append({"code": "horse_without_transport", "horse_id": horse})
    for direction in DIRECTIONS:
        seen: Dict[str, str] = {}
        for trip in (t for t in trips if t["direction"] == direction and not t.get("cancelled")):
            for horse in _load_ids(trip):
                if horse in seen:
                    out.append({"code": "horse_on_two_trips", "horse_id": horse, "direction": direction,
                                "trip_ids": sorted([seen[horse], trip["id"]])})
                seen[horse] = trip["id"]
    return out



# ------------------------------------------------------------------ service

def _view_trip(trip: Dict[str, Any], *, staff: bool, horses: Optional[Set[str]] = None) -> Dict[str, Any]:
    status = trip_status(trip)
    if staff:
        return {**{k: trip.get(k) for k in ("id", "version", "kind", "direction", "label", "responsible_user_id", "planned_departure_at",
                                            "planned_arrival_at", "load", "checklist", "notes", "observations", "cancelled")}, "status": status}
    mine = [row for row in trip.get("load") or [] if row["horse_id"] in (horses or set())]
    return {"id": trip["id"], "kind": trip["kind"], "direction": trip["direction"], "label": trip["label"],
            "planned_departure_at": trip.get("planned_departure_at"), "planned_arrival_at": trip.get("planned_arrival_at"),
            "my_horses": [{"horse_id": row["horse_id"], "order": row["order"],
                           "loaded": row["horse_id"] in status["horses_loaded"]} for row in mine],
            "departed": status["departed"], "arrived": status["arrived"], "cancelled": bool(trip.get("cancelled"))}


async def logistics_view(db, user, event_id: str) -> Dict[str, Any]:
    te = _te()
    te._require_participant_read(user)
    event = await te._event(db, user, te._id(event_id, "event_id"))
    staff = te.is_staff(user)
    if event["status"] == te.DRAFT and not staff:
        raise HTTPException(404, "Event not found")
    trips = await db[TRIPS].find({"event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0}).sort("created_at", 1).to_list(200)
    stabling = await db[STABLING].find({"event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0}).to_list(500)
    if staff:
        return {"event_id": event["id"], "trips": [_view_trip(t, staff=True) for t in trips],
                "stabling": [{k: row.get(k) for k in ("horse_id", "stall", "nights", "responsible_user_id", "version")} for row in stabling],
                "flags": flags(trips, await _event_horses(db, event))}
    own = await te._own_rider_ids(db, user)
    entries = await db[te.ENTRIES].find({"event_id": event["id"], "barn_id": event["barn_id"], "active": True,
                                         "rider_id": {"$in": sorted(own)}}, {"_id": 0, "horse_id": 1}).to_list(500)
    horses = {e["horse_id"] for e in entries if e.get("horse_id")}
    return {"event_id": event["id"],
            "trips": [_view_trip(t, staff=False, horses=horses) for t in trips if horses & set(_load_ids(t))],
            "stabling": [{k: row.get(k) for k in ("horse_id", "stall", "nights")} for row in stabling if row["horse_id"] in horses],
            "flags": []}


async def create_trip(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    from core.permissions import require_permission
    from core.tenancy import resolve_barn_id
    require_permission(user, "training:write")
    request_id = te.request_id_of(body.get("request_id"))
    event = await te._event(db, user, te._id(event_id, "event_id"))
    body_hash = te._digest(["trip_create", event["id"], body])
    prior = await db[TRIPS].find_one({"barn_id": resolve_barn_id(user), "create_request_id": request_id,
                                      "created_by_user_id": user.get("id")}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "That request id was already used for a different trip.")
        return await logistics_view(db, user, event["id"])
    if event["status"] == te.CANCELLED:
        raise te._changed("event_cancelled", "This event is cancelled.")
    plan = await _clean_plan(db, user, event, body)
    now = te._now()
    trip = {"id": f"trp_{uuid.uuid4().hex[:24]}", "barn_id": event["barn_id"], "event_id": event["id"], "version": 1, **plan,
            "observations": [], "cancelled": False, "created_at": now, "created_by_user_id": user.get("id"),
            "create_request_id": request_id, "create_body_hash": body_hash,
            "request_log": [te._log_entry(request_id, "create", user, body_hash)]}
    await db[TRIPS].create_index([("barn_id", 1), ("create_request_id", 1), ("created_by_user_id", 1)], unique=True,
                                 name="training_event_trips_create_request")
    from pymongo.errors import DuplicateKeyError
    try:
        await db[TRIPS].insert_one(dict(trip))
    except DuplicateKeyError:
        return await create_trip(db, user, event_id, body)
    return await logistics_view(db, user, event["id"])


async def _trip_step(db, user, event_id: str, trip_id: str, body: Dict[str, Any], op: str, decide) -> Dict[str, Any]:
    """Versioned, idempotent trip change (same rules as entry steps)."""
    te = _te()
    from core.permissions import require_permission
    from core.tenancy import barn_filter
    require_permission(user, "training:write")
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    event = await te._event(db, user, te._id(event_id, "event_id"))
    trip = await db[TRIPS].find_one(barn_filter(user, {"id": te._id(trip_id, "trip_id"), "event_id": event["id"]}), {"_id": 0})
    if not trip:
        raise HTTPException(404, "Trip not found")
    body_hash = te._digest([op, body])
    if te._logged(trip, request_id, body_hash):
        return await logistics_view(db, user, event["id"])
    if version != trip["version"]:
        raise te._changed("trip_changed", "This trip changed. Review it again.")
    changes = await decide(event, trip)
    result = await db[TRIPS].update_one(
        {"id": trip["id"], "barn_id": trip["barn_id"], "version": trip["version"]},
        {"$set": {**changes, "updated_at": te._now(), "updated_by_user_id": user.get("id")}, "$inc": {"version": 1},
         "$push": te._push_log(te._log_entry(request_id, op, user, body_hash))})
    if result.modified_count != 1:
        raise te._changed("trip_changed", "This trip changed. Review it again.")
    return await logistics_view(db, user, event["id"])


async def update_trip(db, user, event_id: str, trip_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    async def decide(event, trip):
        if trip.get("cancelled"):
            raise _te()._changed("trip_cancelled", "This trip is cancelled.")
        if event["status"] == _te().CANCELLED:
            raise _te()._changed("event_cancelled", "This event is cancelled.")
        if trip_status(trip)["departed"] and any(k in body for k in ("load", "planned_departure_at", "kind", "direction")):
            raise _te()._changed("trip_departed", "This trip has departed; record what happened as observations instead.")
        return await _clean_plan(db, user, event, body, existing=trip)
    return await _trip_step(db, user, event_id, trip_id, body, "update", decide)


async def cancel_trip(db, user, event_id: str, trip_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    reason = _te()._text(body.get("reason"), "reason", 500, required=True)

    async def decide(event, trip):
        if trip_status(trip)["departed"]:
            raise _te()._changed("trip_departed", "This trip has departed and cannot be cancelled.")
        return {"cancelled": True, "cancel_reason": reason}
    return await _trip_step(db, user, event_id, trip_id, body, "cancel", decide)


async def observe(db, user, event_id: str, trip_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Record what actually happened; a correction names the observation it replaces."""
    te = _te()
    kind = te._choice(body.get("kind"), "kind", OBSERVATIONS)
    at = _local_time(body.get("at"), "at", required=True)
    note = te._text(body.get("note"), "note", 500)

    async def decide(event, trip):
        if trip.get("cancelled"):
            raise te._changed("trip_cancelled", "This trip is cancelled.")
        observations = [dict(o) for o in trip.get("observations") or []]
        if len(observations) >= MAX_OBSERVATIONS:
            raise te._changed("too_many_observations", "This trip has too many observations.")
        horse_id = body.get("horse_id")
        if kind in ("loaded", "unloaded"):
            if horse_id not in _load_ids(trip):
                raise HTTPException(422, "Record loading for a horse on this trip.")
        elif horse_id is not None:
            raise HTTPException(422, "Departure and arrival are recorded for the whole trip.")
        retract = body.get("retract", False)
        if type(retract) is not bool or (retract and body.get("corrects_observation_id") is None):
            raise HTTPException(422, "A retraction names the observation that did not happen.")
        record = {"id": f"obs_{uuid.uuid4().hex[:12]}", "kind": kind, "horse_id": horse_id, "at": at, "note": note,
                  "recorded_by_user_id": user.get("id"), "recorded_at": te._now(), "corrects": None, "corrected_by": None,
                  "retracted": retract}
        corrects = body.get("corrects_observation_id")
        if corrects is not None:
            target = next((o for o in observations if o["id"] == corrects and not o.get("corrected_by")), None)
            if not target or target["kind"] != kind or target.get("horse_id") != horse_id:
                raise te._changed("observation_not_correctable", "Correct a current observation of the same kind and horse.")
            if not note:
                raise HTTPException(422, "Say why the observation is being corrected.")
            target["corrected_by"] = record["id"]
            record["corrects"] = corrects
        observations.append(record)
        return {"observations": observations}
    return await _trip_step(db, user, event_id, trip_id, body, "observe", decide)


async def checklist_item(db, user, event_id: str, trip_id: str, item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    done = body.get("done")
    if type(done) is not bool:
        raise HTTPException(422, "done must be true or false.")

    async def decide(event, trip):
        if event["status"] == te.CANCELLED:
            raise te._changed("event_cancelled", "This event is cancelled.")
        items = [dict(i) for i in trip.get("checklist") or []]
        item = next((i for i in items if i["id"] == item_id), None)
        if not item:
            raise HTTPException(404, "Checklist item not found")
        item.update(done=done, done_by_user_id=user.get("id") if done else None, done_at=te._now() if done else None)
        return {"checklist": items}
    return await _trip_step(db, user, event_id, trip_id, body, f"checklist:{item_id}", decide)


async def set_stabling(db, user, event_id: str, horse_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    from core.permissions import require_permission
    require_permission(user, "training:write")
    request_id = te.request_id_of(body.get("request_id"))
    event = await te._event(db, user, te._id(event_id, "event_id"))
    if event["status"] == te.CANCELLED:
        raise te._changed("event_cancelled", "This event is cancelled.")
    if horse_id not in await _event_horses(db, event):
        raise HTTPException(422, "Stable only horses entered in this event.")
    nights = body.get("nights") or []
    if not isinstance(nights, list) or len(nights) > 14 or any(not isinstance(n, str) or not _DATE.match(n) for n in nights):
        raise HTTPException(422, "nights must be up to 14 dates, YYYY-MM-DD.")
    fields = {"stall": te._text(body.get("stall"), "stall", 60), "nights": sorted(set(nights)),
              "responsible_user_id": await _responsible(db, user, body.get("responsible_user_id"))}
    body_hash = te._digest(["stabling", horse_id, body])
    current = await db[STABLING].find_one({"event_id": event["id"], "barn_id": event["barn_id"], "horse_id": horse_id}, {"_id": 0})
    if current and te._logged(current, request_id, body_hash):
        return await logistics_view(db, user, event["id"])
    expected = (current or {}).get("version", 0)
    if type(body.get("version", 0)) is not int or body.get("version", 0) != expected:
        raise te._changed("stabling_changed", "This horse's stabling changed. Review it again.")
    now = te._now()
    from pymongo.errors import DuplicateKeyError
    await db[STABLING].create_index([("event_id", 1), ("horse_id", 1)], unique=True, name="training_event_stabling_one_per_horse")
    try:
        result = await db[STABLING].update_one(
            {"event_id": event["id"], "barn_id": event["barn_id"], "horse_id": horse_id, **({"version": expected} if current else {})},
            {"$set": {**fields, "updated_at": now, "updated_by_user_id": user.get("id")},
             "$setOnInsert": {"event_id": event["id"], "barn_id": event["barn_id"], "horse_id": horse_id},
             "$inc": {"version": 1}, "$push": te._push_log(te._log_entry(request_id, "stabling", user, body_hash))},
            upsert=not current)
    except DuplicateKeyError:
        raise te._changed("stabling_changed", "This horse's stabling changed. Review it again.") from None
    if not current and not result.upserted_id or current and result.modified_count != 1:
        raise te._changed("stabling_changed", "This horse's stabling changed. Review it again.")
    return await logistics_view(db, user, event["id"])
