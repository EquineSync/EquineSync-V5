"""Training events, reusable templates and entries (FF-17-R001, FF-17-R002).

Behind ``TRAINING_FEATURES=events`` (see core/training_features.py).

**Events** (``training_events``) have one stable id and an integer
``version``. Every edit names the version it read, so a stale edit is refused
rather than overwriting someone else's change. An event starts as a draft;
staff open it for entries and close it again.

**Templates** (``training_event_templates``) are copies of an event's
*structure*: discipline, kind, sections and divisions with their caps. A
template never carries entries, names, approvals, notes or dates, so starting
an event from one cannot reuse anybody's personal data. An event records the
template id and version it was copied from; editing the template later does
not change events already made from it.

**Entries** (``training_event_entries``) are one rider (and optional horse)
in one division of one event, stored by stable ids, never free-text names.
Each entry is independent: a pair in two divisions has two entries, each with
its own state and its own show-office confirmation.

* ``interested``: season interest; holds no place.
* ``entered``: holds a place, decided by the one admission operation.
* ``waitlisted``: in order, by ``waitlist_position``.
* ``withdrawn``: holds nothing; nothing else changes automatically.

Admission is one operation. Inside a MongoDB transaction it bumps the event's
``admission_revision``, so two concurrent admissions to the same event
conflict and one is retried against the new count (the arena-admission fence
pattern). The final place therefore goes to exactly one entry. A freed place
is never filled automatically; staff admit the head of the waitlist.

Who sees what: staff with ``training:write`` see names and every entry, except
the name of a horse whose owner removed them (FD-27).
Everyone else with ``training:read`` sees non-draft events, the entered and
waitlist counts, their own riders' entries (``rider_access.riders_visible_to``)
and other names only when staff release the roster. So does any other login
that is a rider's guardian with event-signup authority now, for those riders
only (``require_family_read``).

AI-guided itinerary creation is not built: it needs the existing AI
proposal owner's adapter. Capabilities say so.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from copy import deepcopy
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.permissions import can, require_permission
from core.tenancy import barn_filter, resolve_barn_id

EVENTS = "training_events"
TEMPLATES = "training_event_templates"
ENTRIES = "training_event_entries"

DRAFT, OPEN, CLOSED, CANCELLED = "draft", "open", "closed", "cancelled"
EVENT_STATUSES = (DRAFT, OPEN, CLOSED, CANCELLED)
STATUS_MOVES = {DRAFT: {OPEN}, OPEN: {CLOSED}, CLOSED: {OPEN}}
KINDS = ("show", "clinic", "schooling", "other")
COUNT_ONLY, NAMES_RELEASED = "count_only", "names_released"
ROSTER_VISIBILITY = (COUNT_ONLY, NAMES_RELEASED)

INTERESTED, ENTERED, WAITLISTED, WITHDRAWN = "interested", "entered", "waitlisted", "withdrawn"
# FF-17-R005: a participant's request waits for a guardian, then the trainer.
REQUESTED, AWAITING_TRAINER = "requested", "awaiting_trainer"
ACTIVE = (INTERESTED, ENTERED, WAITLISTED, REQUESTED, AWAITING_TRAINER)
ADMITTABLE = (INTERESTED, WAITLISTED, AWAITING_TRAINER)
NOT_RECORDED, CONFIRMED, DECLINED = "not_recorded", "confirmed", "declined"
CONFIRMATIONS = (NOT_RECORDED, CONFIRMED, DECLINED)

# Structure a template may carry. Anything else (dates, notes, location,
# entries, approvals, people, and whether names are released) is never copied.
TEMPLATE_FIELDS = ("discipline", "kind", "sections", "divisions", "capacity", "document_requirements")
EVENT_EDITABLE = ("title", "discipline", "kind", "start_date", "end_date", "location", "notes", "document_requirements",
                  "sections", "divisions", "capacity", "roster_visibility")

MAX_SECTIONS, MAX_DIVISIONS, MAX_SELECTIONS = 30, 50, 20
MAX_DIVISION_CAP, MAX_EVENT_CAP = 500, 2000
REQUEST_LOG = 50
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_KEY = re.compile(r"^[a-z0-9_]{1,40}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

UNAVAILABLE_PATHS = {
    "ai_guided": "AI-guided itineraries are not available yet. Start blank or from a template.",
}

# FF-17-R012: event lanes held for later (G9) or waiting on a provider. Shown
# so nothing in EquineSync implies it already does them.
HELD_LANES = {
    "show_office_submission": "EquineSync does not send entries to a show office or receive its decisions.",
    "ai_result_extraction": "Results are never read from documents by AI; staff record them from a named source.",
    "event_catalogue": "There is no shared catalogue of outside shows yet.",
    "notices": "Event changes and published results send no notices yet.",
}


# ---------------------------------------------------------------- helpers

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _bad(message: str, status: int = 422) -> HTTPException:
    return HTTPException(status, message)


def _changed(code: str, message: str, current: Any = None) -> HTTPException:
    detail = {"code": code, "message": message}
    if current is not None:
        detail["current"] = current
    return HTTPException(409, detail)


def request_id_of(value: Any) -> str:
    if not isinstance(value, str) or not _REQUEST_ID.match(value):
        raise _bad("request_id must be 6 to 128 letters, digits, '-' or '_'.")
    return value


def _id(value: Any, field: str) -> str:
    # Ids reach Mongo filters; a dict here would be a query operator.
    if not isinstance(value, str) or not value or len(value) > 100:
        raise _bad(f"{field} is required.")
    return value


def _version(body: Dict[str, Any]) -> int:
    value = body.get("version")
    if type(value) is not int:
        raise _bad("version must be the whole-number version you last read.")
    return value


def _require_participant_read(user: Dict[str, Any]) -> None:
    """training:read, or a rider's own login (role ``rider``, as issued to
    students), which may read events and request entries for itself only."""
    if (user or {}).get("role") == "rider":
        return
    require_permission(user, "training:read")


def _reads_by_role(user: Dict[str, Any]) -> bool:
    return (user or {}).get("role") == "rider" or can(user, "training:read")


async def require_family_read(db, user: Dict[str, Any]) -> None:
    """Who may open an event's family pages: ``_require_participant_read``, and any other login that is now the
    guardian of a rider at this barn with event-signup authority (``riders_acted_for``). Those see that rider as a
    parent login does."""
    if not _reads_by_role(user) and await riders_acted_for(db, user):
        return
    _require_participant_read(user)


async def riders_acted_for(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The riders whose event pages the signed-in person opens as their guardian (``event_signup_riders``).

    A guardian's link never opens the staff view, so a login that manages training by delegation and has no right to
    read these pages has none: it keeps the answer ``_require_participant_read`` gives it."""
    from core import training_event_guardians as guardians
    if is_staff(user) and not _reads_by_role(user):
        return []
    return await guardians.event_signup_riders(db, user)


def is_staff(user: Dict[str, Any]) -> bool:
    return can(user, "training:write")


def _text(value: Any, field: str, limit: int, *, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise _bad(f"{field} must be text of at most {limit} characters.")
    return value.strip()


def _date(value: Any, field: str) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _DATE.match(value):
        raise _bad(f"{field} must be YYYY-MM-DD.")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise _bad(f"{field} must be a real date.") from None
    return value


def _cap(value: Any, field: str, limit: int) -> Optional[int]:
    if value is None:
        return None
    if type(value) is not int or not 1 <= value <= limit:
        raise _bad(f"{field} must be a whole number from 1 to {limit}, or empty for no cap.")
    return value


def _sections(value: Any) -> List[Dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_SECTIONS:
        raise _bad(f"sections must be a list of at most {MAX_SECTIONS}.")
    out, keys = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"key", "title", "optional"}:
            raise _bad("Each section has key, title and optional only.")
        key = item.get("key")
        if not isinstance(key, str) or not _KEY.match(key) or key in keys:
            raise _bad("Each section key must be unique lowercase letters, digits or '_'.")
        keys.add(key)
        optional = item.get("optional", False)
        if type(optional) is not bool:
            raise _bad("section optional must be true or false.")
        out.append({"key": key, "title": _text(item.get("title"), "section title", 100, required=True),
                    "optional": optional})
    return out


def _divisions(value: Any, existing: Optional[List[Dict[str, Any]]] = None, *, fresh_ids: bool = False) -> List[Dict[str, Any]]:
    """Validate divisions. Ids are server-made; a given id must already exist."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_DIVISIONS:
        raise _bad(f"divisions must be a list of at most {MAX_DIVISIONS}.")
    known = {d["id"] for d in (existing or [])}
    out, names = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"id", "name", "capacity", "waitlist"}:
            raise _bad("Each division has id, name, capacity and waitlist only.")
        name = _text(item.get("name"), "division name", 100, required=True)
        if name.lower() in names:
            raise _bad("Division names must be unique.")
        names.add(name.lower())
        given = item.get("id")
        if fresh_ids and given is not None:
            raise _bad("Unknown division id. Division ids are made by the server; leave id empty.")
        if given is None:
            division_id = _new("div")
        elif isinstance(given, str) and given in known:
            division_id = given
        else:
            raise _bad("Unknown division id. Leave id empty to add a division.")
        waitlist = item.get("waitlist", False)
        if type(waitlist) is not bool:
            raise _bad("division waitlist must be true or false.")
        out.append({"id": division_id, "name": name,
                    "capacity": _cap(item.get("capacity"), "division capacity", MAX_DIVISION_CAP),
                    "waitlist": waitlist})
    return out


def _choice(value: Any, field: str, options: Iterable[str], default: Optional[str] = None) -> str:
    if value is None and default is not None:
        return default
    if value not in options:
        raise _bad(f"{field} must be one of: {', '.join(options)}.")
    return value


def _logged(doc: Dict[str, Any], request_id: str, body_hash: str) -> bool:
    """True when this request id already applied with this body; a reused id
    with a different body is refused rather than mistaken for a replay."""
    for row in doc.get("request_log") or []:
        if row.get("request_id") == request_id:
            if row.get("body_hash") != body_hash:
                raise _changed("request_id_reused", "That request id was already used for a different change.")
            return True
    return False


def _log_entry(request_id: str, op: str, user, body_hash: str) -> Dict[str, Any]:
    return {"request_id": request_id, "op": op, "by_user_id": user.get("id"), "at": _now(), "body_hash": body_hash}


def _push_log(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {"request_log": {"$each": [entry], "$slice": -REQUEST_LOG}}


async def ensure_indexes(db) -> None:
    await db[EVENTS].create_index([("barn_id", 1), ("create_request_id", 1), ("created_by_user_id", 1)],
                                  unique=True, name="training_events_create_request")
    await db[EVENTS].create_index([("barn_id", 1), ("start_date", 1)], name="training_events_by_barn")
    await db[TEMPLATES].create_index([("barn_id", 1), ("create_request_id", 1), ("created_by_user_id", 1)],
                                     unique=True, name="training_event_templates_create_request")
    await db[ENTRIES].create_index([("barn_id", 1), ("create_request_id", 1), ("created_by_user_id", 1)],
                                   unique=True, name="training_event_entries_create_request")
    await db[ENTRIES].create_index(
        [("event_id", 1), ("division_id", 1), ("rider_id", 1), ("horse_key", 1)], unique=True,
        partialFilterExpression={"active": True}, name="training_event_entries_one_active_pair")
    await db[ENTRIES].create_index([("event_id", 1), ("state", 1), ("waitlist_position", 1)],
                                   name="training_event_entries_by_event")


# -------------------------------------------------------------- templates

def _template_structure(source: Dict[str, Any]) -> Dict[str, Any]:
    """Only structure; division ids are not carried (each event makes its own)."""
    out = {key: deepcopy(source.get(key)) for key in TEMPLATE_FIELDS if key in source}
    out["divisions"] = [{k: d.get(k) for k in ("name", "capacity", "waitlist")} for d in source.get("divisions") or []]
    out["sections"] = [{k: s.get(k) for k in ("key", "title", "optional")} for s in source.get("sections") or []]
    return out


def _template_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: deepcopy(row.get(k)) for k in ("id", "name", "version", "discipline", "kind", "sections", "divisions",
                                               "capacity", "document_requirements", "source_event_id", "created_at", "updated_at")}


def _clean_template(body: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": _text(body.get("name"), "name", 100, required=True),
        "discipline": _text(body.get("discipline"), "discipline", 100),
        "kind": _choice(body.get("kind"), "kind", KINDS, default="show"),
        "sections": _sections(body.get("sections")),
        "divisions": [{k: d[k] for k in ("name", "capacity", "waitlist")} for d in _divisions(body.get("divisions"), fresh_ids=True)],
        "capacity": _cap(body.get("capacity"), "capacity", MAX_EVENT_CAP),
        "document_requirements": _requirements(body.get("document_requirements")),
    }


async def list_templates(db, user) -> List[Dict[str, Any]]:
    require_permission(user, "training:write")
    rows = await db[TEMPLATES].find(barn_filter(user, {"archived_at": None}), {"_id": 0}).sort("name", 1).to_list(200)
    return [_template_view(r) for r in rows]


async def _create_template_doc(db, user, request_id: str, fields: Dict[str, Any], body_hash: str,
                               source_event_id: Optional[str] = None) -> Dict[str, Any]:
    prior = await db[TEMPLATES].find_one(barn_filter(user, {"create_request_id": request_id, "created_by_user_id": user.get("id")}), {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise _changed("request_id_reused", "That request id was already used for a different template.")
        return _template_view(prior)
    now = _now()
    doc = {"id": _new("tet"), "barn_id": resolve_barn_id(user), "version": 1, **fields,
           "source_event_id": source_event_id, "created_at": now, "updated_at": now,
           "created_by_user_id": user.get("id"), "create_request_id": request_id, "create_body_hash": body_hash,
           "archived_at": None, "request_log": [_log_entry(request_id, "create", user, body_hash)]}
    await ensure_indexes(db)
    try:
        await db[TEMPLATES].insert_one(dict(doc))
    except DuplicateKeyError:
        return await _create_template_doc(db, user, request_id, fields, body_hash, source_event_id)
    return _template_view(doc)


async def create_template(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    fields = _clean_template(body)
    return await _create_template_doc(db, user, request_id, fields, _digest(fields))


async def template_from_event(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    event = await _event(db, user, event_id)
    fields = {"name": _text(body.get("name"), "name", 100, required=True), **_template_structure(event)}
    return await _create_template_doc(db, user, request_id, fields, _digest([event_id, fields]), source_event_id=event_id)


async def update_template(db, user, template_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    version = _version(body)
    current = await db[TEMPLATES].find_one(barn_filter(user, {"id": template_id, "archived_at": None}), {"_id": 0})
    if not current:
        raise HTTPException(404, "Template not found")
    if _logged(current, request_id, _digest(["update", body])):
        return _template_view(current)
    fields = _clean_template({**_template_view(current), **{k: v for k, v in body.items() if k not in {"request_id", "version"}}})
    body_hash = _digest(["update", body])
    if version != current.get("version"):
        raise _changed("template_changed", "This template changed. Review its current version.", _template_view(current))
    updated = await db[TEMPLATES].find_one_and_update(
        barn_filter(user, {"id": template_id, "version": version}),
        {"$set": {**fields, "updated_at": _now(), "updated_by_user_id": user.get("id")}, "$inc": {"version": 1},
         "$push": _push_log(_log_entry(request_id, "update", user, body_hash))},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if not updated:
        raise _changed("template_changed", "This template changed. Review its current version.")
    return _template_view(updated)


# ----------------------------------------------------------------- events

async def _event(db, user, event_id: str, session=None) -> Dict[str, Any]:
    event = await db[EVENTS].find_one(barn_filter(user, {"id": event_id, "archived_at": None}), {"_id": 0}, session=session)
    if not event:
        raise HTTPException(404, "Event not found")
    return event


def _requirements(value: Any) -> List[Dict[str, Any]]:
    from core.training_event_documents import clean_requirements
    return clean_requirements(value)


def _clean_event(body: Dict[str, Any], existing: Optional[Dict[str, Any]] = None, *, fresh_ids: bool = False) -> Dict[str, Any]:
    fields = {
        "document_requirements": _requirements(body.get("document_requirements")),
        "title": _text(body.get("title"), "title", 200, required=True),
        "discipline": _text(body.get("discipline"), "discipline", 100),
        "kind": _choice(body.get("kind"), "kind", KINDS, default="show"),
        "start_date": _date(body.get("start_date"), "start_date"),
        "end_date": _date(body.get("end_date"), "end_date"),
        "location": _text(body.get("location"), "location", 200),
        "notes": _text(body.get("notes"), "notes", 2000),
        "sections": _sections(body.get("sections")),
        "divisions": _divisions(body.get("divisions"), (existing or {}).get("divisions"), fresh_ids=fresh_ids),
        "capacity": _cap(body.get("capacity"), "capacity", MAX_EVENT_CAP),
        "roster_visibility": _choice(body.get("roster_visibility"), "roster_visibility", ROSTER_VISIBILITY, default=COUNT_ONLY),
    }
    if fields["start_date"] and fields["end_date"] and fields["end_date"] < fields["start_date"]:
        raise _bad("end_date cannot be before start_date.")
    return fields


async def create_event(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    if body.get("creation_path") == "ai_guided":
        raise _changed("creation_path_unavailable", UNAVAILABLE_PATHS["ai_guided"])
    body_hash = _digest(["create", body])
    # An exact retry returns the original event even if its template changed since.
    prior = await db[EVENTS].find_one(barn_filter(user, {"create_request_id": request_id, "created_by_user_id": user.get("id")}), {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise _changed("request_id_reused", "That request id was already used for a different event.")
        return await event_view(db, user, prior)
    origin = {"kind": "blank"}
    source = dict(body)
    if body.get("template_id") is not None:
        template_id = _id(body.get("template_id"), "template_id")
        template = await db[TEMPLATES].find_one(barn_filter(user, {"id": template_id, "archived_at": None}), {"_id": 0})
        if not template:
            raise HTTPException(404, "Template not found")
        if body.get("template_version") != template.get("version") or type(body.get("template_version")) is not int:
            raise _changed("template_changed", "This template changed. Review its current version.", _template_view(template))
        if any(key in body for key in ("sections", "divisions")):
            raise _bad("Start from the template's sections and divisions, then edit the event.")
        # The template supplies defaults; what the person typed for this event wins.
        source = {**_template_structure(template), **{k: v for k, v in body.items() if v is not None}}
        source["sections"], source["divisions"] = _template_structure(template)["sections"], _template_structure(template)["divisions"]
        origin = {"kind": "template", "template_id": template_id, "template_version": template["version"]}
    fields = _clean_event(source, fresh_ids=True)
    now = _now()
    doc = {"id": _new("tev"), "barn_id": resolve_barn_id(user), "version": 1, "status": DRAFT, **fields,
           "origin": origin, "admission_revision": 0, "created_at": now, "updated_at": now,
           "created_by_user_id": user.get("id"), "create_request_id": request_id, "create_body_hash": body_hash,
           "archived_at": None, "request_log": [_log_entry(request_id, "create", user, body_hash)]}
    await ensure_indexes(db)
    try:
        await db[EVENTS].insert_one(dict(doc))
    except DuplicateKeyError:
        return await create_event(db, user, body)
    return await event_view(db, user, doc)


async def _active_counts(db, event_id: str, session=None) -> Dict[str, Dict[str, int]]:
    pipeline = [{"$match": {"event_id": event_id, "active": True}},
                {"$group": {"_id": {"division_id": "$division_id", "state": "$state"}, "n": {"$sum": 1}}}]
    rows = await db[ENTRIES].aggregate(pipeline, session=session).to_list(None)
    counts: Dict[str, Dict[str, int]] = {}
    for row in rows:
        bucket = counts.setdefault(row["_id"]["division_id"], {INTERESTED: 0, ENTERED: 0, WAITLISTED: 0})
        bucket[row["_id"]["state"]] = bucket.get(row["_id"]["state"], 0) + row["n"]
    return counts


async def update_event(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    version = _version(body)
    current = await _event(db, user, event_id)
    body_hash = _digest(["update", body])
    if _logged(current, request_id, body_hash):
        return await event_view(db, user, current)
    if version != current.get("version"):
        raise _changed("event_changed", "This event changed. Review its current version.", await event_view(db, user, current))
    if current["status"] == CANCELLED:
        raise _changed("event_cancelled", "A cancelled event cannot be edited.")
    merged = {key: deepcopy(current.get(key)) for key in EVENT_EDITABLE}
    merged.update({k: v for k, v in body.items() if k in EVENT_EDITABLE})
    fields = _clean_event(merged, current)

    async def apply(session):
        # Same event document as admission, so a cap change and an admission
        # cannot interleave: one of them is retried against the other's result.
        result = await db[EVENTS].update_one(
            barn_filter(user, {"id": event_id, "version": current["version"]}),
            {"$set": {**fields, "updated_at": _now(), "updated_by_user_id": user.get("id")},
             "$inc": {"version": 1, "admission_revision": 1}, "$push": _push_log(_log_entry(request_id, "update", user, body_hash))},
            session=session)
        if result.modified_count != 1:
            raise _changed("event_changed", "This event changed. Review its current version.")
        counts = await _active_counts(db, event_id, session=session)
        kept = {d["id"] for d in fields["divisions"]}
        for division_id, bucket in counts.items():
            if division_id not in kept and sum(bucket.values()):
                raise _changed("division_in_use", "A division with active entries cannot be removed. Withdraw its entries first.")
        for division in fields["divisions"]:
            entered = counts.get(division["id"], {}).get(ENTERED, 0)
            if division["capacity"] is not None and division["capacity"] < entered:
                raise _changed("capacity_below_entered", f"{division['name']} already has {entered} entered; the cap cannot go below that.")
        total = sum(bucket.get(ENTERED, 0) for bucket in counts.values())
        if fields["capacity"] is not None and fields["capacity"] < total:
            raise _changed("capacity_below_entered", f"The event already has {total} entered; the cap cannot go below that.")

    await _transaction(db, apply)
    return await event_view(db, user, await _event(db, user, event_id))


async def set_event_status(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    target = _choice(body.get("status"), "status", EVENT_STATUSES)
    version = _version(body)
    current = await _event(db, user, event_id)
    body_hash = _digest(["status", body])
    if _logged(current, request_id, body_hash):
        return await event_view(db, user, current)
    if version != current.get("version"):
        raise _changed("event_changed", "This event changed. Review its current version.", await event_view(db, user, current))
    if target == CANCELLED:
        if current["status"] == CANCELLED:
            raise _changed("event_cancelled", "This event is already cancelled.")
    elif target not in STATUS_MOVES.get(current["status"], set()):
        raise _changed("status_move_refused", f"An event cannot move from {current['status']} to {target}.")

    async def apply(session):
        result = await db[EVENTS].update_one(
            barn_filter(user, {"id": event_id, "version": current["version"]}),
            {"$set": {"status": target, "updated_at": _now(), "updated_by_user_id": user.get("id")},
             "$inc": {"version": 1, "admission_revision": 1},
             "$push": _push_log(_log_entry(request_id, f"status:{target}", user, body_hash))}, session=session)
        if result.modified_count != 1:
            raise _changed("event_changed", "This event changed. Review its current version.")
        if target == CANCELLED:
            counts = await _active_counts(db, event_id, session=session)
            if any(sum(bucket.values()) for bucket in counts.values()):
                raise _changed("event_has_entries", "This event has active entries. Withdraw them first; "
                                                    "cancelling never withdraws, refunds or moves anything by itself.")

    await _transaction(db, apply)
    return await event_view(db, user, await _event(db, user, event_id))


# -------------------------------------------------------------- entries

async def _subject_names(db, user, entries: List[Dict[str, Any]], *, as_recorded: bool = False,
                         session=None) -> Dict[str, Dict[str, str]]:
    """The names this person may read. ``as_recorded`` skips the FD-27 fence, for a check that must see every entry and
    shows no name: it must never reach a response."""
    from core import training_event_documents as tdocs
    rider_ids = sorted({e["rider_id"] for e in entries})
    horse_ids = sorted({e["horse_id"] for e in entries if e.get("horse_id")})
    riders = await db.riders.find(barn_filter(user, {"id": {"$in": rider_ids}}),
                                  {"_id": 0, "id": 1, "full_name": 1}, session=session).to_list(len(rider_ids) or 1)
    horses = await db.horses.find(barn_filter(user, {"id": {"$in": horse_ids}}),
                                  {"_id": 0, "id": 1, "name": 1, **tdocs.FENCE_FIELDS}, session=session).to_list(len(horse_ids) or 1)
    return {"riders": {r["id"]: r.get("full_name") or "Rider" for r in riders},
            "horses": {h["id"]: h.get("name") or "Horse" for h in horses if as_recorded or not tdocs.removed_from(user, h)}}


def _entry_view(entry: Dict[str, Any], names: Dict[str, Dict[str, str]], *, full: bool, staff: bool = False) -> Dict[str, Any]:
    view = {"division_id": entry["division_id"],
            "rider_name": names["riders"].get(entry["rider_id"], "Rider no longer listed"),
            "horse_name": names["horses"].get(entry.get("horse_id"), "Horse no longer listed") if entry.get("horse_id") else None}
    if full:  # staff, or the participant's own entry
        view.update({k: deepcopy(entry.get(k)) for k in ("id", "event_id", "rider_id", "horse_id", "state", "version",
                                                          "waitlist_position", "ride_time", "created_at", "updated_at")})
        if not staff and isinstance(view.get("ride_time"), dict):
            view["ride_time"] = {k: view["ride_time"].get(k) for k in ("at", "ring", "source_version")}
        confirmation = entry.get("confirmation") or {}
        # The show-office note and who recorded it are staff working notes.
        view["confirmation"] = deepcopy(confirmation) if staff else {"state": confirmation.get("state")}
        if staff:
            view["withdrawn_reason"] = entry.get("withdrawn_reason")
    return view


async def as_now(db, user, event_id: str, entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """These entries as a page shows them: a request no guardian may review any longer is the adult rider's own, so it
    waits for the trainer (training_event_guardians.past_review). Nothing stored changes."""
    from core import training_event_guardians as guardians
    waiting = {e["rider_id"] for e in entries if e["state"] == REQUESTED}
    own = await guardians.riders_past_review(db, user, event_id, waiting) if waiting else set()
    return [{**e, "state": AWAITING_TRAINER} if e["state"] == REQUESTED and e["rider_id"] in own else e for e in entries]


async def _say_who_reviews(db, user, event_id: str, views: List[Dict[str, Any]]) -> None:
    """Tell the page which waiting requests the signed-in person may review. It gives no access: ``guardian_review``
    asks again."""
    from core import training_event_guardians as guardians
    waiting = {v["rider_id"] for v in views if v["state"] == REQUESTED}
    theirs = await guardians.riders_to_review(db, user, event_id, waiting) if waiting else set()
    for view in views:
        view["can_review"] = view["state"] == REQUESTED and view["rider_id"] in theirs


async def _adult_rider_ids(db, user, rider_ids: Set[str]) -> Set[str]:
    # The guard's own age band: a rider who is a minor by profile, birthdate
    # or age is never named on a released roster, whatever the rider row says.
    from core import training_event_guardians as guardians
    return await guardians.adult_rider_ids(db, user, rider_ids)


async def _own_rider_ids(db, user) -> Set[str]:
    """The riders this login sees as family. One admitted only by a guardian link sees the riders whose events it may
    decide, and no other rider it is linked to or billed for."""
    if not _reads_by_role(user):
        return {rider["id"] for rider in await riders_acted_for(db, user)}
    from core.rider_access import riders_visible_to
    return {r["id"] for r in await riders_visible_to(db, user) if r.get("id")}


async def event_view(db, user, event: Dict[str, Any]) -> Dict[str, Any]:
    staff = is_staff(user)
    base = {k: deepcopy(event.get(k)) for k in ("id", "version", "status", "title", "discipline", "kind", "start_date",
                                                 "end_date", "location", "sections", "capacity", "roster_visibility",
                                                 "document_requirements")}
    if staff:
        base.update({k: deepcopy(event.get(k)) for k in ("notes", "origin", "created_at", "updated_at")})
    entries = await db[ENTRIES].find({"event_id": event["id"], "barn_id": event["barn_id"], "active": True},
                                     {"_id": 0}).sort([("division_id", 1), ("waitlist_position", 1), ("created_at", 1)]).to_list(5000)
    counts = await _active_counts(db, event["id"])
    base["divisions"] = [{**deepcopy(d), "entered": counts.get(d["id"], {}).get(ENTERED, 0),
                          "waitlisted": counts.get(d["id"], {}).get(WAITLISTED, 0),
                          **({"interested": counts.get(d["id"], {}).get(INTERESTED, 0)} if staff else {})}
                         for d in event.get("divisions") or []]
    base["entered_total"] = sum(d["entered"] for d in base["divisions"])
    from core.training_event_withdrawals import confirmation_current
    if staff:
        from core import training_event_guardians as guardians
        entries = await as_now(db, user, event["id"], entries)
        names = await _subject_names(db, user, entries)
        base["entries"] = [_entry_view(e, names, full=True, staff=True) for e in entries]
        for view, entry in zip(base["entries"], entries):
            view["confirmation_current"] = confirmation_current(event, entry.get("confirmation"))
        holding = {e["rider_id"] for e in entries if e["state"] in (ENTERED, WAITLISTED)}
        adults = await guardians.adult_rider_ids(db, user, holding)
        minors = holding - adults
        current = await guardians.admissible_rider_ids(db, user, event["id"], minors) if minors else set()
        for view, entry in zip(base["entries"], entries):
            # A minor holding a place whose guardian authority or consent has
            # since been withdrawn is shown, not silently kept.
            if entry["state"] in (ENTERED, WAITLISTED) and entry["rider_id"] in minors:
                view["guardian_authority_current"] = entry["rider_id"] in current
        await _say_who_reviews(db, user, event["id"], base["entries"])
        base["can_manage"] = True
        return base
    own = await _own_rider_ids(db, user)
    mine = await as_now(db, user, event["id"], [e for e in entries if e["rider_id"] in own])
    released = event.get("roster_visibility") == NAMES_RELEASED
    shown = []
    if released:
        # A released roster names adult riders only; minors stay counted, not named.
        others = [e for e in entries if e["state"] == ENTERED and e["rider_id"] not in own]
        adults = await _adult_rider_ids(db, user, {e["rider_id"] for e in others})
        shown = [e for e in others if e["rider_id"] in adults]
    names = await _subject_names(db, user, mine + shown)
    base["my_entries"] = [_entry_view(e, names, full=True) for e in mine]
    for view, entry in zip(base["my_entries"], mine):
        view["confirmation_current"] = confirmation_current(event, entry.get("confirmation"))
    await _say_who_reviews(db, user, event["id"], base["my_entries"])
    base["roster"] = [_entry_view(e, names, full=False) for e in shown] if released else None
    base["can_manage"] = False
    return base


async def list_events(db, user) -> List[Dict[str, Any]]:
    await require_family_read(db, user)
    query = {"archived_at": None}
    if not is_staff(user):
        query["status"] = {"$in": [OPEN, CLOSED, CANCELLED]}
    rows = await db[EVENTS].find(barn_filter(user, query), {"_id": 0}).sort([("start_date", 1), ("created_at", 1)]).to_list(200)
    return [await event_view(db, user, row) for row in rows]


async def get_event(db, user, event_id: str) -> Dict[str, Any]:
    await require_family_read(db, user)
    event = await _event(db, user, event_id)
    if event["status"] == DRAFT and not is_staff(user):
        raise HTTPException(404, "Event not found")
    return await event_view(db, user, event)


async def _pair(db, user, rider_id: Any, horse_id: Any) -> None:
    from core import training_event_documents as tdocs
    if not isinstance(rider_id, str) or not await db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0, "id": 1}):
        raise _bad("Choose a rider from this barn.")
    if horse_id is None:
        return
    horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}), {"_id": 0, **tdocs.FENCE_FIELDS}) if isinstance(horse_id, str) else None
    if horse is None or tdocs.removed_from(user, horse):
        raise _bad("Choose a horse from this barn, or no horse.")


def _division(event: Dict[str, Any], division_id: Any) -> Dict[str, Any]:
    for division in event.get("divisions") or []:
        if division["id"] == division_id:
            return division
    raise _bad("Choose a division of this event.")


async def _transaction(db, callback):
    """Run ``callback(session)`` in a transaction; definite refusals pass through."""
    for name in (EVENTS, ENTRIES):
        try:
            await db.create_collection(name, check_exists=False)
        except CollectionInvalid:
            pass
        except OperationFailure as error:
            if error.code != 48:
                raise
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(callback, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except HTTPException:
        raise
    except DuplicateKeyError:
        raise
    except PyMongoError:
        raise HTTPException(503, {"code": "event_admission_unavailable",
                                  "message": "The entry outcome needs checking. Reload the event, then retry with the same request id."}) from None


async def _place(db, event: Dict[str, Any], division: Dict[str, Any], entry_id: Optional[str], session) -> Dict[str, Any]:
    """Decide entered / waitlisted / full for one entry. Caller holds the fence."""
    counts = await _active_counts(db, event["id"], session=session)
    entered_here = counts.get(division["id"], {}).get(ENTERED, 0)
    total = sum(b.get(ENTERED, 0) for b in counts.values())
    room = ((division.get("capacity") is None or entered_here < division["capacity"])
            and (event.get("capacity") is None or total < event["capacity"]))
    if room and not await _queue_ahead(db, event, division, entry_id, counts, session):
        return {"state": ENTERED, "waitlist_position": None, "waitlist_seq": None}
    if division.get("waitlist"):
        last = await db[ENTRIES].find_one({"event_id": event["id"], "division_id": division["id"], "active": True,
                                           "waitlist_position": {"$ne": None}},
                                          {"_id": 0, "waitlist_position": 1}, sort=[("waitlist_position", -1)], session=session)
        return {"state": WAITLISTED, "waitlist_position": ((last or {}).get("waitlist_position") or 0) + 1,
                "waitlist_seq": event["admission_revision"]}
    raise _changed("division_full", f"{division['name']} is full and has no waitlist.")


async def _queue_ahead(db, event, division, entry_id, counts, session) -> bool:
    """Whether someone already waiting must be admitted before this entry.

    In the same division, anyone earlier on its waitlist. When the event has
    an overall cap, also anyone in another division who waits only on that
    cap (their own division has room), in the order they started waiting.
    """
    waiting = await db[ENTRIES].find({"event_id": event["id"], "active": True, "state": WAITLISTED},
                                     {"_id": 0, "id": 1, "rider_id": 1, "division_id": 1, "waitlist_position": 1, "waitlist_seq": 1},
                                     session=session).to_list(None)
    me = next((w for w in waiting if w["id"] == entry_id), None)
    # A waiter who cannot be admitted (not recorded as an adult, or whose
    # rider record is gone) must not hold everyone else back.
    from core import training_event_guardians as guardians
    admissible = await guardians.admissible_rider_ids(db, {"barn_id": event["barn_id"]}, event["id"],
                                                      {w["rider_id"] for w in waiting if w.get("rider_id")})
    divisions = {d["id"]: d for d in event.get("divisions") or []}
    cap_waiters = 0
    for other in waiting:
        if other["id"] == entry_id or other.get("rider_id") not in admissible:
            continue
        if other["division_id"] == division["id"]:
            if me is None or (other.get("waitlist_position") or 0) < (me.get("waitlist_position") or 0):
                return True
            continue
        if event.get("capacity") is None:
            continue
        theirs = divisions.get(other["division_id"]) or {}
        their_room = theirs.get("capacity") is None or counts.get(other["division_id"], {}).get(ENTERED, 0) < theirs["capacity"]
        if their_room and (me is None or (other.get("waitlist_seq") or 0) < (me.get("waitlist_seq") or 0)):
            cap_waiters += 1
    if not cap_waiters:
        return False
    # Earlier waiters in other divisions wait only on the event cap; they come
    # first only while the event's free places are all needed by them.
    free = event["capacity"] - sum(b.get(ENTERED, 0) for b in counts.values())
    return free <= cap_waiters


async def _fence(db, user, event_id: str, session) -> Dict[str, Any]:
    event = await db[EVENTS].find_one_and_update(
        barn_filter(user, {"id": event_id, "archived_at": None}), {"$inc": {"admission_revision": 1}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER, session=session)
    if not event:
        raise HTTPException(404, "Event not found")
    return event


async def _estimate_entries_changed(db, event, session):
    # The first designation marks this event under the same entry fence.
    if event.get("estimate_review_revision"):
        from core.event_estimate_reviews import source_changed
        await source_changed(db, event, session)


async def _new_entry_doc(user, event, division, rider_id, horse_id, request_id, body_hash, state, position, seq=None) -> Dict[str, Any]:
    now = _now()
    return {"id": _new("tee"), "barn_id": event["barn_id"], "event_id": event["id"], "division_id": division["id"],
            **({"entered_at": now, "entered_revision": event["admission_revision"]} if state == ENTERED else {}),
            "rider_id": rider_id, "horse_id": horse_id, "horse_key": horse_id or "", "state": state, "active": True,
            "waitlist_position": position, "waitlist_seq": seq, "version": 1,
            "confirmation": {"state": NOT_RECORDED, "note": None, "by_user_id": None, "at": None},
            "created_at": now, "updated_at": now, "created_by_user_id": user.get("id"),
            "create_request_id": request_id, "create_body_hash": body_hash,
            "request_log": [_log_entry(request_id, "create", user, body_hash)]}


async def create_entry(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Staff record interest in, or enter, one pair in one division."""
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    intent = _choice(body.get("intent"), "intent", ("interest", "enter"))
    event_id = _id(event_id, "event_id")
    rider_id, horse_id, division_id = body.get("rider_id"), body.get("horse_id"), body.get("division_id")
    body_hash = _digest([event_id, rider_id, horse_id, division_id, intent])
    prior = await db[ENTRIES].find_one(barn_filter(user, {"create_request_id": request_id, "created_by_user_id": user.get("id")}), {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise _changed("request_id_reused", "That request id was already used for a different entry.")
        return await event_view(db, user, await _event(db, user, prior["event_id"]))
    await _pair(db, user, rider_id, horse_id)
    await ensure_indexes(db)

    async def apply(session):
        event = await _fence(db, user, event_id, session)
        if event["status"] != OPEN:
            raise _changed("event_not_open", "This event is not open for entries.")
        division = _division(event, division_id)
        if intent == "enter":
            # A minor holds a place only with current guardian authority and consent.
            from core import training_event_guardians as guardians
            await guardians.require_entry_authority(db, user, event_id, await _rider(db, user, rider_id))
        if intent == "interest":
            placed = {"state": INTERESTED, "waitlist_position": None, "waitlist_seq": None}
        else:
            placed = await _place(db, event, division, None, session)
        doc = await _new_entry_doc(user, event, division, rider_id, horse_id, request_id, body_hash,
                                   placed["state"], placed["waitlist_position"], placed["waitlist_seq"])
        await db[ENTRIES].insert_one(doc, session=session)
        if doc["state"] == ENTERED:
            await _estimate_entries_changed(db, event, session)
        return event

    try:
        await _transaction(db, apply)
    except DuplicateKeyError:
        again = await db[ENTRIES].find_one(barn_filter(user, {"create_request_id": request_id, "created_by_user_id": user.get("id")}), {"_id": 0})
        if again and again.get("create_body_hash") == body_hash:
            return await event_view(db, user, await _event(db, user, event_id))
        if again:
            raise _changed("request_id_reused", "That request id was already used for a different entry.") from None
        raise _changed("pair_already_active", "This rider and horse already have an active entry in that division.") from None
    return await event_view(db, user, await _event(db, user, event_id))


async def season_interest(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    """Interest in several events at once; each selection is its own entry."""
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    selections = body.get("selections")
    if not isinstance(selections, list) or not 1 <= len(selections) <= MAX_SELECTIONS:
        raise _bad(f"Choose 1 to {MAX_SELECTIONS} events.")
    results = []
    for index, selection in enumerate(selections):
        if not isinstance(selection, dict) or set(selection) - {"event_id", "division_id"}:
            raise _bad("Each selection has event_id and division_id only.")
        item_request = f"{request_id[:100]}-{index}"
        try:
            await create_entry(db, user, selection.get("event_id"), {
                "request_id": item_request, "intent": "interest", "rider_id": body.get("rider_id"),
                "horse_id": body.get("horse_id"), "division_id": selection.get("division_id")})
            results.append({"event_id": selection.get("event_id"), "outcome": "recorded"})
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
            results.append({"event_id": selection.get("event_id"), "outcome": "not_recorded",
                            "code": detail.get("code"), "message": detail.get("message")})
    return {"results": results}


async def _rider(db, user, rider_id: str) -> Dict[str, Any]:
    rider = await db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0})
    if not rider:
        raise _bad("Choose a rider from this barn.")
    return rider


async def _entry(db, user, event_id: str, entry_id: str, session=None) -> Dict[str, Any]:
    entry = await db[ENTRIES].find_one(barn_filter(user, {"id": entry_id, "event_id": event_id}), {"_id": 0}, session=session)
    if not entry:
        raise HTTPException(404, "Entry not found")
    return entry


async def _entry_step(db, user, event_id: str, entry_id: str, body: Dict[str, Any], op: str, decide,
                      authorize=None) -> Dict[str, Any]:
    """Shared versioned, idempotent entry change inside the event fence.

    Staff steps need training:write; ``authorize(entry)`` replaces that check
    for a participant step (the guardian review).
    """
    if authorize is None:
        require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    version = _version(body)
    body_hash = _digest([op, body])  # the whole operation, including any key carried in the URL
    current = await _entry(db, user, _id(event_id, "event_id"), _id(entry_id, "entry_id"))
    if authorize is not None:
        await authorize(current)
    if _logged(current, request_id, body_hash):
        return await event_view(db, user, await _event(db, user, event_id))
    if version != current.get("version"):
        raise _changed("entry_changed", "This entry changed. Review the current event.")

    async def apply(session):
        event = await _fence(db, user, event_id, session)
        entry = await _entry(db, user, event_id, entry_id, session=session)
        if entry.get("version") != body.get("version"):
            raise _changed("entry_changed", "This entry changed. Review the current event.")
        changes = await decide(event, entry, session)
        now = _now()
        # An entry holds a place in one continuous interval. Its request log is
        # bounded, so keep the actual admission and the order of a terminal exit.
        if changes.get("state") == ENTERED and entry["state"] != ENTERED:
            changes.update(entered_at=now, entered_revision=event["admission_revision"])
        if changes.get("state") == WITHDRAWN and entry["state"] == ENTERED:
            changes["withdrawn_revision"] = event["admission_revision"]
        result = await db[ENTRIES].update_one(
            {"barn_id": event["barn_id"], "event_id": event_id, "id": entry_id, "version": entry["version"]},
            {"$set": {**changes, "updated_at": now, "updated_by_user_id": user.get("id")}, "$inc": {"version": 1},
             "$push": _push_log(_log_entry(request_id, op, user, body_hash))}, session=session)
        if result.modified_count != 1:
            raise _changed("entry_changed", "This entry changed. Review the current event.")

        if (entry["state"] == ENTERED) != (changes.get("state", entry["state"]) == ENTERED):
            await _estimate_entries_changed(db, event, session)

    await _transaction(db, apply)
    return await event_view(db, user, await _event(db, user, event_id))


async def admit_entry(db, user, event_id: str, entry_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    async def decide(event, entry, session):
        if event["status"] != OPEN:
            raise _changed("event_not_open", "This event is not open for entries.")
        from core import training_event_guardians as guardians
        if entry["state"] == REQUESTED:
            student = await guardians.student_for_rider(db, user, await _rider(db, user, entry["rider_id"]))
            if not await guardians.past_review(db, user, event["id"], student):
                raise _changed("guardian_review_required", "This request is waiting for the rider's guardian to review it.")
        elif entry["state"] not in ADMITTABLE:
            raise _changed("entry_not_waiting", "Only an interested, waitlisted or guardian-approved entry can be admitted.")
        await guardians.require_entry_authority(db, user, event["id"], await _rider(db, user, entry["rider_id"]))
        division = _division(event, entry["division_id"])
        if entry["state"] == WAITLISTED:
            counts = await _active_counts(db, event["id"], session=session)
            if await _queue_ahead(db, event, division, entry["id"], counts, session):
                raise _changed("waitlist_order", "Admit the first entry on the waitlist before later ones.")
        placed = await _place(db, event, division, entry["id"], session)
        if entry["state"] == WAITLISTED and placed["state"] == WAITLISTED:
            raise _changed("division_full", f"{division['name']} is still full.")
        return placed
    return await _entry_step(db, user, event_id, entry_id, body, "admit", decide)


async def withdraw_entry(db, user, event_id: str, entry_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    reason = _text(body.get("reason"), "reason", 500, required=True)

    async def decide(event, entry, session):
        if entry["state"] not in ACTIVE:
            raise _changed("entry_not_active", "This entry is already withdrawn.")
        if body.get("preview_version") is not None:
            # Withdraw exactly as previewed (FF-17-R010): the impact must be unchanged.
            from core.training_event_withdrawals import scoped_preview
            if not entry.get("active"):
                raise HTTPException(404, "Entry not found")
            impact = await scoped_preview(db, user, event, entry=entry, session=session)
            if impact["preview_version"] != body["preview_version"]:
                raise _changed("preview_changed", "The entry or event changed since the impact was reviewed. Review it again.")
        # Withdrawing frees a place but fills nothing: staff admit the next entry.
        return {"state": WITHDRAWN, "active": False, "withdrawn_reason": reason,
                "withdrawn_from_state": entry["state"], "waitlist_position": None}
    return await _entry_step(db, user, event_id, entry_id, body, "withdraw", decide)


async def record_confirmation(db, user, event_id: str, entry_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """What the show office says about this one entry. It is a record, not a submission."""
    state = _choice(body.get("state"), "state", CONFIRMATIONS)
    note = _text(body.get("note"), "note", 500)

    async def decide(event, entry, session):
        if entry["state"] != ENTERED:
            raise _changed("entry_not_entered", "Record a show-office answer only for an entered pair.")
        from core.training_event_withdrawals import schedule_of
        # The dates and place the show office confirmed, so a later change shows.
        return {"confirmation": {"state": state, "note": note, "by_user_id": user.get("id"), "at": _now(),
                                 "schedule": schedule_of(event)}}
    return await _entry_step(db, user, event_id, entry_id, body, f"confirmation:{state}", decide)


async def request_entry(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A participant asks for an entry for a rider they may act for (FF-17-R005).

    A request holds no place. Where it starts is decided by the rider's age
    band and how the person relates to the rider (core/training_event_guardians).
    """
    from core import training_event_guardians as guardians
    await require_family_read(db, user)
    request_id = request_id_of(body.get("request_id"))
    event_id = _id(event_id, "event_id")
    rider_id, horse_id, division_id = body.get("rider_id"), body.get("horse_id"), body.get("division_id")
    body_hash = _digest(["request", event_id, rider_id, horse_id, division_id])
    prior = await db[ENTRIES].find_one(barn_filter(user, {"create_request_id": request_id, "created_by_user_id": user.get("id")}), {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise _changed("request_id_reused", "That request id was already used for a different entry.")
        return await event_view(db, user, await _event(db, user, prior["event_id"]))
    _id(rider_id, "rider_id")
    if rider_id not in await _own_rider_ids(db, user):
        raise HTTPException(404, "Rider not found")
    if horse_id is not None and not is_staff(user):
        # A family names only a horse it owns; staff pair any other horse. One
        # message for "no such horse" and "not yours", so ids cannot be probed.
        from core.horse_scope import horse_read_filter
        from core.leasee_grants import owner_clause
        if not isinstance(horse_id, str) or not await db.horses.find_one(
                horse_read_filter(user, {"id": horse_id, **owner_clause(user.get("id"))}), {"_id": 0, "id": 1}):
            raise _bad("Choose one of your own horses, or leave the horse for the trainer to choose.")
    await _pair(db, user, rider_id, horse_id)
    rider = await _rider(db, user, rider_id)
    student = await guardians.student_for_rider(db, user, rider)
    how = await guardians.relation(db, user, rider, student, event_id)
    if how is None:
        raise HTTPException(404, "Rider not found")
    state = guardians.request_state(guardians.band(student), how)
    await ensure_indexes(db)

    async def apply(session):
        event = await _fence(db, user, event_id, session)
        if event["status"] == DRAFT and not is_staff(user):
            raise HTTPException(404, "Event not found")
        if event["status"] != OPEN:
            raise _changed("event_not_open", "This event is not open for entries.")
        division = _division(event, division_id)
        doc = await _new_entry_doc(user, event, division, rider_id, horse_id, request_id, body_hash, state, None, None)
        doc["requested_by"] = {"user_id": user.get("id"), "as": how}
        if how == guardians.GUARDIAN:
            doc["guardian_review"] = {"decision": "approved", "by_user_id": user.get("id"), "at": _now(), "drafted": True}
        await db[ENTRIES].insert_one(doc, session=session)

    try:
        await _transaction(db, apply)
    except DuplicateKeyError:
        again = await db[ENTRIES].find_one(barn_filter(user, {"create_request_id": request_id, "created_by_user_id": user.get("id")}), {"_id": 0})
        if again and again.get("create_body_hash") == body_hash:
            return await event_view(db, user, await _event(db, user, event_id))
        if again:
            raise _changed("request_id_reused", "That request id was already used for a different entry.") from None
        raise _changed("pair_already_active", "This rider and horse already have an active entry in that division.") from None
    return await event_view(db, user, await _event(db, user, event_id))


async def guardian_review(db, user, event_id: str, entry_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The rider's guardian approves (optionally moving division) or declines a request."""
    from core import training_event_guardians as guardians
    await require_family_read(db, user)
    decision = _choice(body.get("decision"), "decision", ("approve", "decline"))

    async def authorize(entry):
        rider = await _rider(db, user, entry["rider_id"])
        student = await guardians.student_for_rider(db, user, rider)
        if not await guardians.may_review(db, user, rider, student, entry["event_id"]):
            raise HTTPException(404, "Entry not found")

    async def decide(event, entry, session):
        if entry["state"] != REQUESTED:
            raise _changed("entry_not_requested", "Only a request waiting for a guardian can be reviewed.")
        review = {"decision": "approved" if decision == "approve" else "declined", "by_user_id": user.get("id"), "at": _now()}
        if decision == "decline":
            return {"state": WITHDRAWN, "active": False, "withdrawn_reason": "Declined by the rider's guardian.",
                    "withdrawn_from_state": REQUESTED, "guardian_review": review}
        changes = {"state": AWAITING_TRAINER, "guardian_review": review}
        if body.get("division_id") is not None and body.get("division_id") != entry["division_id"]:
            target = _division(event, body.get("division_id"))["id"]
            clash = await db[ENTRIES].find_one({"event_id": event["id"], "division_id": target, "rider_id": entry["rider_id"],
                                                "horse_key": entry.get("horse_key", ""), "active": True}, {"_id": 0, "id": 1},
                                               session=session)
            if clash:
                raise _changed("pair_already_active", "This rider and horse already have an active entry in that division.")
            changes["division_id"] = target
            review["division_from"] = entry["division_id"]
        return changes

    return await _entry_step(db, user, event_id, entry_id, body, f"guardian_review:{decision}", decide, authorize=authorize)


async def withdrawal_preview(db, user, event_id: str, entry_id: Optional[str] = None) -> Dict[str, Any]:
    """FF-17-R010: what cancelling the event, or withdrawing one entry, touches."""
    from core.training_event_withdrawals import cancellation_entries, scoped_preview
    require_permission(user, "training:write")
    event_id = _id(event_id, "event_id")
    if entry_id is not None:
        entry_id = _id(entry_id, "entry_id")

    async with await db.client.start_session(snapshot=True) as session:
        event = await _event(db, user, event_id, session=session)
        if entry_id is not None:
            entry = await db[ENTRIES].find_one({"event_id": event["id"], "barn_id": event["barn_id"],
                                                "id": entry_id, "active": True}, {"_id": 0}, session=session)
            if not entry:
                raise HTTPException(404, "Entry not found")
            return await scoped_preview(db, user, event, entry=entry, session=session)
        entries = await cancellation_entries(db, event, session)
        return await scoped_preview(db, user, event, entries=entries, session=session)


async def cancel_with_withdrawals(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Withdraw every active entry and cancel the event, exactly as previewed.

    One transaction on the event fence: the preview version must still match
    and every entry must still be at its previewed version, or nothing changes.
    Nothing is refunded, reallocated or sent.
    """
    from core.training_event_withdrawals import CANCELLATION_LIMIT, cancellation_entries, scoped_preview
    require_permission(user, "training:write")
    request_id = request_id_of(body.get("request_id"))
    reason = _text(body.get("reason"), "reason", 500, required=True)
    preview_version = body.get("preview_version")
    if not isinstance(preview_version, str):
        raise _bad("preview_version is required: review the impact first.")
    body_hash = _digest(["cancel_with_withdrawals", body])
    current = await _event(db, user, _id(event_id, "event_id"))

    async def result_for(event_doc):
        # Readback: exactly which entries this request withdrew, on the first
        # answer and on any replay after an unknown result.
        rows = await db[ENTRIES].find({"event_id": current["id"], "barn_id": current["barn_id"],
                                       "request_log": {"$elemMatch": {"request_id": request_id, "op": "cancel_with_withdrawals"}}},
                                      {"_id": 0, "id": 1, "withdrawn_from_state": 1, "version": 1}).to_list(CANCELLATION_LIMIT)
        view = await event_view(db, user, event_doc)
        view["withdrawn"] = sorted(({"entry_id": r["id"], "from_state": r.get("withdrawn_from_state"), "version": r.get("version")}
                                    for r in rows), key=lambda r: r["entry_id"])
        return view

    if _logged(current, request_id, body_hash):
        return await result_for(current)
    if current["status"] == CANCELLED:
        raise _changed("event_cancelled", "This event is already cancelled.")

    async def apply(session):
        # The fence first: any admission or edit to this event conflicts with
        # this transaction, which then re-reads and finds the preview changed.
        event = await _fence(db, user, current["id"], session)
        entries = await cancellation_entries(db, event, session)
        now_preview = await scoped_preview(db, user, event, entries=entries, session=session)
        if now_preview["preview_version"] != preview_version:
            raise _changed("preview_changed", "The event or its entries changed since the impact was reviewed. Review it again.",
                           now_preview)
        now = _now()
        for entry in entries:
            result = await db[ENTRIES].update_one(
                {"barn_id": event["barn_id"], "event_id": event["id"], "id": entry["id"],
                 "version": entry["version"], "active": True},
                {"$set": {"state": WITHDRAWN, "active": False, "withdrawn_reason": f"Event cancelled: {reason}",
                          "withdrawn_from_state": entry["state"], "waitlist_position": None,
                          **({"withdrawn_revision": event["admission_revision"]} if entry["state"] == ENTERED else {}),
                          "updated_at": now, "updated_by_user_id": user.get("id")},
                 "$inc": {"version": 1}, "$push": _push_log(_log_entry(request_id, "cancel_with_withdrawals", user, body_hash))},
                session=session)
            if result.modified_count != 1:
                raise _changed("preview_changed", "An entry changed while cancelling. Review the impact again.")
        result = await db[EVENTS].update_one(
            {"barn_id": event["barn_id"], "id": event["id"], "version": event["version"], "status": {"$ne": CANCELLED}},
            {"$set": {"status": CANCELLED, "cancel_reason": reason, "updated_at": now, "updated_by_user_id": user.get("id")},
             "$inc": {"version": 1, "admission_revision": 1}, "$push": _push_log(_log_entry(request_id, "cancel_with_withdrawals", user, body_hash))},
            session=session)
        if result.modified_count != 1:
            raise _changed("preview_changed", "The event changed while cancelling. Review the impact again.")

        await _estimate_entries_changed(db, event, session)

    await _transaction(db, apply)
    return await result_for(await _event(db, user, event_id))


async def documents_view(db, user, event_id: str) -> Dict[str, Any]:
    """FF-17-R008: document readiness. Staff reviewers see every active entry
    with document details, except for a horse whose owner removed them;
    everyone else sees their own riders' states only."""
    from core import training_event_documents as tdocs
    await require_family_read(db, user)
    event = await _event(db, user, _id(event_id, "event_id"))
    if event["status"] == DRAFT and not is_staff(user):
        raise HTTPException(404, "Event not found")
    entries = await db[ENTRIES].find({"event_id": event["id"], "barn_id": event["barn_id"], "active": True}, {"_id": 0}).to_list(5000)
    reviewer = tdocs.can_see_documents(user)
    if not reviewer:
        own = await _own_rider_ids(db, user)
        entries = [e for e in entries if e["rider_id"] in own]
    return {"event_id": event["id"], "version": event["version"], "requirements": event.get("document_requirements") or [],
            "entries": await tdocs.readiness_view(db, event, entries, user, staff=reviewer), "can_review": reviewer}


async def accept_document(db, user, event_id: str, entry_id: str, requirement_key: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A reviewer accepts the horse's current, valid document for one requirement."""
    from core import training_event_documents as tdocs

    async def authorize(entry):
        tdocs.require_reviewer(user)

    async def decide(event, entry, session):
        if entry["state"] not in ACTIVE:
            raise _changed("entry_not_active", "This entry is withdrawn.")
        return await tdocs.acceptance_change(db, event, entry, requirement_key, body.get("document_id"), user)

    await _entry_step(db, user, event_id, entry_id, body, f"document_accept:{requirement_key}", decide, authorize=authorize)
    return await documents_view(db, user, event_id)


def capabilities(on: bool, results: bool = False, acts_for: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    return {"available": on,
            # The riders this login decides events for as their guardian (riders_acted_for). The app shows it these pages
            # for them, whatever its role, and offers them where it asks to enter.
            "acts_for": [{"id": rider["id"], "full_name": rider.get("full_name")} for rider in acts_for or []],
            "results": on and results,
            "held": dict(HELD_LANES),
            "reason": None if on else "Training events are not switched on in this environment.",
            "creation_paths": {"blank": on, "template": on, "ai_guided": False},
            "unavailable": dict(UNAVAILABLE_PATHS),
            "kinds": list(KINDS), "roster_visibility": list(ROSTER_VISIBILITY),
            "entry_states": [INTERESTED, REQUESTED, AWAITING_TRAINER, ENTERED, WAITLISTED, WITHDRAWN],
            "confirmations": list(CONFIRMATIONS),
            "guardian_routing": {"policy_version": "event-signup-v1", "scope_reference_prefix": "training_event:",
                                 "consent_recorded_by": "staff, on the rider's guardian page"},
            "statuses": list(EVENT_STATUSES)}
