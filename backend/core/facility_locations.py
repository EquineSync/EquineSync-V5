"""Facility locations and stall assignments (FF-18-R001/R002/R006/R008/R010).

Behind ``FACILITY_FEATURES=locations``.

* **Dictionary (R001/R002).** Each place in the barn is a record with a
  stable id, a name, a kind, an optional parent (a stall inside a barn
  wing), an optional capacity and a lifecycle status kept apart from who is
  in it. The V3.1 barn lifecycle (adopted 16 Jul 2026, C0-015) says a
  facility "may remain open while a wing, arena, pasture, or service is
  restricted" and that projections "must distinguish confirmed, reserved,
  temporary, unavailable, quarantined, and restricted spaces"; those are the
  statuses here. It leaves the full place ontology to a Master Facility
  Domain Model that is not supplied, so the kinds are a short provisional
  list and capabilities say so.
* **Lifecycle notices (R008).** A status change needs a reason and sends one
  in-app notice to each current staff member of the barn. No SMS or email.
* **Assignment checks (R006).** A stall-map assignment that occupies or holds
  a place is refused when the place is retired or unavailable, held when it
  is restricted or quarantined (a stated reason passes it), refused when the
  place is full, and refused when the same horse is already housed
  elsewhere. V3.1: "Occupancy is temporal and must not overwrite prior
  assignments", so an occupying assignment is ended (with a reason) and a
  new one started, never edited into a different horse or stall.
* **Horse merges (R006).** With ``locations`` enabled, a merge shares the
  admission lock with stall writes and approved dated placements. Conflicting
  open stalls must be reconciled by ending an assignment before merging.
  With the switch off, the ordinary horse merge uses its existing ownership
  and identity checks and skips Facilities admission and its lock.
* **Versions (R010).** Stall-map and pasture writes name the version they
  read (routes/backlog.py ``_versions_required``).
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.permissions import require_permission
from core.tenancy import barn_filter, resolve_barn_id

FEATURE = "locations"
COLLECTION = "facility_locations"
FENCES = "facility_location_revisions"
ASSIGNMENTS = "stall_assignments"
KINDS = ("barn", "wing", "stall", "paddock", "pasture", "arena", "wash_rack", "area")
# FF-37-R003 PR 2 (FACILITY_FEATURES=drylot_kind): a dry lot, offered after pasture. Off, a place's kinds are KINDS.
DRYLOT = "drylot"
STATUSES = ("active", "restricted", "quarantined", "unavailable", "retired")
REFUSED = {"unavailable", "retired"}
HELD = {"restricted", "quarantined"}
OCCUPYING = {"occupied", "hold"}  # confirmed and reserved occupancy
MAX_DEPTH = 4
NOTICE_ROLES = {"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"}
logger = logging.getLogger(__name__)

# FF-18-R011: the V3.1 barn lifecycle (C0-015) stages (L23-31, "must support
# overlapping and partial states") and closure continuity areas (L120-131),
# each with what is supported here. Nothing listed as not built has a route.
LIFECYCLE_BOUNDARY = {
    "stages": [
        {"stage": "Concept, acquisition, lease, or operating-right formation", "supported": False},
        {"stage": "Planning, licensing, insurance, configuration, and infrastructure readiness", "supported": "configuration only (setup wizard, locations)"},
        {"stage": "Pre-opening testing, staffing, onboarding, emergency planning, and horse-intake preparation", "supported": "staffing and onboarding"},
        {"stage": "Active operations and daily care delivery", "supported": True},
        {"stage": "Expansion, renovation, service change, temporary closure, or operator transition", "supported": "per-place status (restricted, unavailable, retired)"},
        {"stage": "Incident, degraded operation, evacuation, quarantine, disaster, or recovery", "supported": "incidents, quarantined places, utility-failure escalation"},
        {"stage": "Suspension, closure, decommissioning, record transfer, and historical archive", "supported": False},
    ],
    "closure_continuity": {
        "supported": False,
        "message": "Closure and operator transition are not built (G9-deferred): horse and owner notice, care handoff, access "
                   "revocation, contracts and balances, records, open incidents and keys are not run as a closure here.",
    },
}
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def kinds() -> tuple:
    """The kinds a place may have now: KINDS, and with ``drylot_kind`` on a dry lot after pasture. Read when asked,
    so the switch is read at each request. A place already saved as a dry lot keeps its kind if the switch goes off;
    only a new kind is checked."""
    from core import facility_features
    if not facility_features.enabled(facility_features.DRYLOT_KIND):
        return KINDS
    at = KINDS.index("pasture") + 1
    return KINDS[:at] + (DRYLOT,) + KINDS[at:]


def name_key(name: Any) -> str:
    return " ".join(str(name or "").split()).lower()


def display_name(name: Any) -> str:
    return " ".join(str(name or "").split())


class _Duplicate(Exception):
    """A unique index refused the insert inside the fence."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "name", "kind", "parent_id", "capacity", "status", "status_reason",
                                    "status_changed_at", "version")}


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    # Only places still in use hold a name; a retired name can be used again.
    await db[COLLECTION].create_index([("barn_id", 1), ("name_key", 1)], unique=True, name="facility_location_live_name",
                                      partialFilterExpression={"live": True})
    await db[COLLECTION].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="facility_location_request")
    _indexed.add(id(db))


async def ensure_fence(db, barn_id):
    try:
        await db[FENCES].update_one(
            {"_id": barn_id}, {"$setOnInsert": {"barn_id": barn_id, "revision": 0}}, upsert=True)
    except DuplicateKeyError:
        pass


async def lock_fence(db, barn_id, session):
    await db[FENCES].update_one({"_id": barn_id}, {"$inc": {"revision": 1}}, session=session)


async def transaction(db, barn_id: str, callback):
    """A per-barn fence, as in core/arena_admission.py: every assignment and
    lifecycle change moves it, so concurrent checks cannot both pass."""
    try:
        for name in (FENCES, COLLECTION, ASSIGNMENTS):
            try:
                await db.create_collection(name, check_exists=False)
            except CollectionInvalid:
                pass
            except OperationFailure as error:
                if error.code != 48:
                    raise
        await ensure_fence(db, barn_id)

        async def apply(session):
            await lock_fence(db, barn_id, session)
            return await callback(session)

        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, {"code": "location_admission_unavailable",
                                  "message": "The outcome needs confirmation. Review the current record before trying again."}) from None


# -- dictionary ---------------------------------------------------------------

def _fields(body: Dict[str, Any], partial: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if "name" in body or not partial:
        name = body.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
            raise HTTPException(422, "name is required (at most 80 characters).")
        out["name"], out["name_key"] = display_name(name), name_key(name)
    if "kind" in body or not partial:
        offered = kinds()
        if body.get("kind") not in offered:
            raise HTTPException(422, "kind must be one of: " + ", ".join(offered) + ".")
        out["kind"] = body["kind"]
    if "parent_id" in body or not partial:
        parent = body.get("parent_id")
        if parent is not None and (not isinstance(parent, str) or not parent or len(parent) > 100):
            raise HTTPException(422, "parent_id is a location id or null.")
        out["parent_id"] = parent
    if "capacity" in body or not partial:
        cap = body.get("capacity")
        if cap is not None and (type(cap) is not int or not 1 <= cap <= 500):
            raise HTTPException(422, "capacity is a whole number from 1 to 500, or null when not set.")
        out["capacity"] = cap
    return out


async def _subtree_height(db, barn_id: str, location_id: Optional[str], session=None) -> int:
    """Levels below this location, so a move cannot push its children past the limit."""
    if not location_id:
        return 0
    height, frontier = 0, [location_id]
    while frontier and height <= MAX_DEPTH:
        children = await db[COLLECTION].find({"barn_id": barn_id, "parent_id": {"$in": frontier}, "live": True},
                                             {"_id": 0, "id": 1}, session=session).to_list(1000)
        frontier = [c["id"] for c in children]
        if frontier:
            height += 1
    return height


async def _check_parent(db, barn_id: str, location_id: Optional[str], parent_id: Optional[str], session=None) -> None:
    seen = {location_id} if location_id else set()
    # Levels this place would span: itself, the levels below it, then one per parent (FF-18-R001: at most MAX_DEPTH).
    current, depth = parent_id, 1 + await _subtree_height(db, barn_id, location_id, session)
    while current:
        if current in seen:
            raise HTTPException(422, "A location cannot be inside itself.")
        seen.add(current)
        depth += 1
        if depth > MAX_DEPTH:
            raise HTTPException(422, f"Locations nest at most {MAX_DEPTH} levels deep.")
        row = await db[COLLECTION].find_one({"barn_id": barn_id, "id": current}, {"_id": 0, "parent_id": 1, "status": 1},
                                            session=session)
        if not row or row.get("status") == "retired":
            raise HTTPException(422, "The parent location is not a current location in this barn.")
        current = row.get("parent_id")


async def list_locations(db, user) -> List[Dict[str, Any]]:
    require_permission(user, "operations:write")
    rows = await db[COLLECTION].find(barn_filter(user), {"_id": 0}).sort("name_key", 1).to_list(1000)
    return [_view(r) for r in rows]


async def create_location(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "barn:manage")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not 6 <= len(request_id) <= 128:
        raise HTTPException(422, "request_id must be 6 to 128 characters.")
    await _ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    fields = _fields(body)
    fingerprint = _digest(fields)

    async def replay() -> Optional[Dict[str, Any]]:
        existing = await db[COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if existing is None:
            return None
        if existing.get("create_fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was used for a different location."})
        return {**_view(existing), "replayed": True}

    prior = await replay()
    if prior:
        return prior
    doc = {"id": "loc_" + uuid.uuid4().hex[:20], "barn_id": barn_id, **fields, "status": "active", "status_reason": None,
           "status_changed_at": None, "live": True, "version": 1, "create_request_id": request_id,
           "create_fingerprint": fingerprint, "created_at": _now(), "created_by": user.get("id")}
    async def apply(session):
        await _check_parent(db, barn_id, None, fields["parent_id"], session)
        try:
            await db[COLLECTION].insert_one(dict(doc), session=session)
        except DuplicateKeyError:
            raise _Duplicate() from None

    try:
        await transaction(db, barn_id, apply)
    except _Duplicate:
        prior = await replay()
        if prior:
            return prior
        raise HTTPException(409, {"code": "location_exists", "message": "A location with that name already exists."})
    return {**_view(doc), "replayed": False}


async def update_location(db, user, location_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Edit a location's name, kind, parent, capacity or status, by version.
    A status change needs a reason and notifies staff (returned in ``notify``)."""
    require_permission(user, "barn:manage")
    version = body.get("version")
    if type(version) is not int:
        raise HTTPException(422, "version must be the whole-number version you last read.")
    current = await db[COLLECTION].find_one(barn_filter(user, {"id": str(location_id)[:100]}), {"_id": 0})
    if not current:
        raise HTTPException(404, "Location not found")
    fields = _fields({k: v for k, v in body.items() if k in ("name", "kind", "parent_id", "capacity")}, partial=True)
    status = body.get("status", current.get("status"))
    if status not in STATUSES:
        raise HTTPException(422, "status must be one of: " + ", ".join(STATUSES) + ".")
    status_changed = status != current.get("status")
    if not status_changed and all(current.get(k) == v for k, v in fields.items()):
        return _view(current)  # nothing to change: no new version, no notice
    reason = str(body.get("reason") or "").strip()
    if status_changed:
        if not reason or len(reason) > 500:
            raise HTTPException(422, "Say why the location's status is changing (at most 500 characters).")
        fields.update(status=status, status_reason=reason, status_changed_at=_now(), status_changed_by=user.get("id"),
                      live=status != "retired")
    await _ensure_indexes(db)
    barn_id = current["barn_id"]

    async def apply(session):
        if "parent_id" in fields or current.get("status") == "retired" and status != "retired":
            await _check_parent(db, barn_id, current["id"], fields.get("parent_id", current.get("parent_id")), session)
        if fields.get("status") == "retired" and await db[COLLECTION].find_one(
                {"barn_id": barn_id, "parent_id": current["id"], "live": True}, {"_id": 1}, session=session):
            raise HTTPException(409, {"code": "location_has_children", "message": "Retire or move the places inside it first."})
        rows = await _live_assignments(db, barn_id, session)
        using = [r for r in rows if _on_location(r, current)]
        if "name_key" in fields and fields["name_key"] != current["name_key"] and using:
            # Assignments name their stall by text; a rename would split them from this place.
            raise HTTPException(409, {"code": "location_in_use", "message": "Assignments use this name. End them or add a new location."})
        retiring = fields.get("status") == "retired"
        proposed = {**current, **fields}
        renamed = proposed["name_key"] != current["name_key"]
        capacity = proposed.get("capacity")
        if retiring or (capacity is not None and (renamed or capacity != current.get("capacity"))):
            from core import facility_admission
            await facility_admission.check_location_edit(
                db, proposed, [row for row in rows if _occupying(row) and _on_location(row, proposed)], capacity, retiring, session)
        try:
            return await db[COLLECTION].find_one_and_update(
                {"id": current["id"], "barn_id": barn_id, "version": version},
                {"$set": {**fields, "updated_at": _now(), "updated_by": user.get("id")}, "$inc": {"version": 1}},
                projection={"_id": 0}, return_document=ReturnDocument.AFTER, session=session)
        except DuplicateKeyError:
            raise HTTPException(409, {"code": "location_exists", "message": "A location with that name already exists."})

    updated = await transaction(db, barn_id, apply)
    if updated is None:
        latest = await db[COLLECTION].find_one({"id": current["id"], "barn_id": barn_id}, {"_id": 0}) or current
        raise HTTPException(409, {"code": "location_changed", "message": "This location changed. Review it first.", "current": _view(latest)})
    out = _view(updated)
    if status_changed:
        out["notified"] = await notify_status(db, updated, user)
    return out


async def notify_status(db, location: Dict[str, Any], actor: Dict[str, Any]) -> int:
    """R008: one in-app notice per current staff member and status change."""
    from core.barn_members import member_ids  # home barn and second-barn memberships, current accounts
    try:
        staff = await member_ids(db, location["barn_id"], NOTICE_ROLES)
    except Exception:
        logger.exception("location notice recipients unavailable for %s", location.get("id"))
        return 0
    sent = 0
    ts = _now()
    from core import phone_notifications   # call time: harnesses stub core modules
    # Phone notifications PR 1: a location closed or quarantined is a same-day push; the title's words aren't the status.
    flagged = phone_notifications.flags(location_status=location["status"])
    for person_id in staff:
        if person_id == actor.get("id"):
            continue
        nid = "loc_" + _digest([location["id"], location["version"], person_id])[:32]
        try:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "_id": nid, "id": nid, "user_id": person_id, "event_id": location["id"], "barn_id": location["barn_id"],
                "event_type": "facility_location.status_changed", "category": "facility",
                "title": f"{location['name']} is now {location['status'].replace('_', ' ')}",
                "summary": (location.get("status_reason") or "")[:200],
                "link": "/stall-map", "link_label": "Open stall map",  # barn owners reach it too (FF-18-R009)
                "occurred_at": ts, "read_at": None, "created_at": ts, **flagged,
            })
            sent += 1
        except DuplicateKeyError:
            pass
        except Exception:  # the change stands; a failed notice is logged
            logger.exception("location notice failed for %s", location.get("id"))
    return sent


# -- assignments --------------------------------------------------------------

def _occupying(row: Dict[str, Any]) -> bool:
    return str((row.get("data") or {}).get("status") or "occupied").lower() in OCCUPYING


def _on_location(row: Dict[str, Any], location: Dict[str, Any]) -> bool:
    data = row.get("data") or {}
    return data.get("location_id") == location["id"] or name_key(data.get("stall_id")) == (location.get("name_key") or name_key(location.get("name")))


def _horse_key(data: Dict[str, Any]) -> Optional[str]:
    if data.get("horse_id"):
        return "id:" + str(data["horse_id"])
    key = name_key(data.get("horse_name"))
    return "name:" + key if key else None


def _same_horse(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Two records with ids compare by id; otherwise by name, so an id on one
    record does not hide the same horse named on another."""
    if a.get("horse_id") and b.get("horse_id"):
        return str(a["horse_id"]) == str(b["horse_id"])
    return bool(name_key(a.get("horse_name"))) and name_key(a.get("horse_name")) == name_key(b.get("horse_name"))


def _compared(row: Dict[str, Any], data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The data a horse check compares for a saved row, or for ``data`` about to replace it. With
    FACILITY_FEATURES=location_ids (FF-18-R003), a row's data without an id carries the horse id the
    server stored on the row, and so does replacing data that names the same horse by the same name;
    off, it is the data as before."""
    from core import location_ids
    before = row.get("data") or {}
    data = before if data is None else data
    if (not location_ids.enabled() or not row.get("horse_id") or data.get("horse_id")
            or name_key(data.get("horse_name")) != name_key(before.get("horse_name"))):
        return data
    return {**data, "horse_id": row["horse_id"]}


async def _live_assignments(db, barn_id: str, session=None) -> List[Dict[str, Any]]:
    rows = await db[ASSIGNMENTS].find({"barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0},
                                      session=session).to_list(5001)
    if len(rows) > 5000:
        raise HTTPException(409, "The stall assignments exceed the checked bound; review them before assigning.")
    return rows


async def check_assignment(db, barn_id: str, data: Dict[str, Any], *, existing: Optional[Dict[str, Any]] = None,
                           session=None, confirmed_horse_id=None) -> Dict[str, Any]:
    """R006: the checks before a stall-map assignment is saved. Returns the
    data with the location linked, or raises 409/422 with what is wrong."""
    out = dict(data)
    previous = (existing or {}).get("data") or {}
    occupying = str(data.get("status") or "occupied").lower() in OCCUPYING
    if existing is not None and _occupying(existing):
        if (name_key(previous.get("stall_id")) != name_key(data.get("stall_id"))
                or _horse_key(_compared(existing)) != _horse_key(_compared(existing, data))):
            raise HTTPException(409, {"code": "assignment_is_history",
                                      "message": "This assignment is a record of where the horse was. End it and start a new one."})
        if not occupying:
            # Leaving a place is an end with a reason, not a status edit.
            raise HTTPException(409, {"code": "assignment_end_required",
                                      "message": "End this assignment (with a reason) instead of changing its status."})
    location = await db[COLLECTION].find_one({"barn_id": barn_id, "name_key": name_key(data.get("stall_id")), "live": True},
                                             {"_id": 0}, session=session)
    if location is None:
        retired = await db[COLLECTION].find_one({"barn_id": barn_id, "name_key": name_key(data.get("stall_id")), "live": False},
                                                {"_id": 0}, session=session)
        if retired and occupying:
            raise HTTPException(409, {"code": "location_unavailable",
                                      "message": f"{retired['name']} is retired: {retired.get('status_reason') or 'no reason given'}."})
    out.pop("location_id", None)
    out["location_configured"] = bool(location)
    if location:
        out["location_id"] = location["id"]
    if not occupying:
        return out
    if existing is not None and _occupying(existing):
        # The same horse staying in the same place: notes and grid moves are
        # not a new admission, even if the place has since been restricted.
        return out
    if location:
        status = location.get("status")
        if status in REFUSED:
            raise HTTPException(409, {"code": "location_unavailable",
                                      "message": f"{location['name']} is {status}: {location.get('status_reason') or 'no reason given'}."})
        if status in HELD and not str(data.get("location_override_reason") or "").strip():
            raise HTTPException(409, {"code": "location_restricted", "requires_review": True,
                                      "message": f"{location['name']} is {status}: {location.get('status_reason') or 'no reason given'}. "
                                                 "Say why this assignment is still right (location override reason)."})
    rows = [r for r in await _live_assignments(db, barn_id, session) if not existing or r.get("id") != existing.get("id")]
    if location and location.get("capacity"):
        here = [r for r in rows if _occupying(r) and _on_location(r, location)]
        if len(here) + 1 > location["capacity"]:
            raise HTTPException(409, {"code": "location_full", "message": f"{location['name']} holds {location['capacity']}."})
    if _horse_key(data):
        elsewhere = next((r for r in rows if _occupying(r) and _same_horse(_compared(r), data)), None)
        if elsewhere:
            raise HTTPException(409, {"code": "horse_already_housed",
                                      "message": f"This horse is already in {(elsewhere.get('data') or {}).get('stall_id') or 'another place'}. "
                                                 "End that assignment first.", "assignment_id": elsewhere.get("id")})
    if session is not None:
        from core import facility_admission
        subject = dict(_compared(existing or {}, data))
        if confirmed_horse_id:
            subject["horse_id"] = confirmed_horse_id
        await facility_admission.check_undated(db, barn_id, subject, location, rows, session)
    return out


def end_reason(request) -> str:
    """R006: ending an assignment says why (``?reason=``)."""
    reason = str(request.query_params.get("reason") or "").strip()
    if not reason or len(reason) > 500:
        raise HTTPException(422, {"code": "end_reason_required", "message": "Say why this assignment is ending."})
    return reason


async def save_assignment(db, barn_id: str, collection, doc: Dict[str, Any]) -> Dict[str, Any]:
    """Create an assignment after its checks, inside the fence."""
    async def apply(session):
        doc["data"] = await check_assignment(db, barn_id, doc["data"], session=session,
                                             confirmed_horse_id=doc.get("horse_id"))
        if _occupying(doc):
            doc["occupying_since"] = doc["created_at"]
        await collection.insert_one(doc, session=session)
        return doc
    return await transaction(db, barn_id, apply)


async def update_assignment(db, barn_id: str, collection, existing: Dict[str, Any], fields: Dict[str, Any]) -> Dict[str, Any]:
    async def apply(session):
        latest = await collection.find_one({"id": existing["id"], "barn_id": barn_id}, {"_id": 0}, session=session)
        if latest != existing:
            raise HTTPException(409, "The record changed while this action was being submitted.")
        saved = dict(fields)
        if "data" in saved:
            saved["data"] = await check_assignment(db, barn_id, saved["data"], existing=existing, session=session,
                                                   confirmed_horse_id=saved.get("horse_id", existing.get("horse_id")))
        if "data" in saved and _occupying(saved) and not existing.get("occupying_since"):
            known_since = existing.get("updated_at") or existing.get("created_at") if _occupying(existing) else None
            saved["occupying_since"] = known_since or fields["updated_at"]
        changed = await collection.update_one({"id": existing["id"], "barn_id": barn_id, "updated_at": existing.get("updated_at")},
                                              {"$set": saved}, session=session)
        if changed.matched_count != 1:
            raise HTTPException(409, "The record changed while this action was being submitted.")
        return {**existing, **saved}
    return await transaction(db, barn_id, apply)


async def capabilities(db, user) -> Dict[str, Any]:
    from core.permissions import can
    on = enabled()
    out: Dict[str, Any] = {"enabled": on}
    if not on:
        return out
    out["kinds"] = list(kinds())
    out["statuses"] = list(STATUSES)
    out["unavailable"] = {
        "place_ontology": "Location kinds are a short provisional list until the Master Facility Domain Model is supplied.",
        "group_restrictions": "Turnout group and compatibility restrictions are not checked: there is no rule.",
        "resource_failure": "Utility and resource failure fallback is not built (FF-18-R007).",
    }
    out["lifecycle"] = LIFECYCLE_BOUNDARY  # FF-18-R011
    out["can_list"] = can(user, "operations:write")
    out["can_manage"] = can(user, "barn:manage")
    if out["can_list"]:
        barn_id = resolve_barn_id(user)
        known = {r["name_key"] for r in await db[COLLECTION].find({"barn_id": barn_id, "live": True},
                                                                  {"_id": 0, "name_key": 1}).to_list(1000)}
        stalls = {display_name((r.get("data") or {}).get("stall_id")) for r in await _live_assignments(db, barn_id)}
        out["unlinked_stalls"] = sorted(s for s in stalls if s and name_key(s) not in known)
    return out
