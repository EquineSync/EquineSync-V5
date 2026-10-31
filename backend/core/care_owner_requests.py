"""Typed owner care requests (FF-11-R002).

The horse's owner side (its owner, a linked owner record, or a minor owner's
verified guardian; core/care_item_instructions.speaks_for_horse) asks for
one of three things, each kept as its own kind:

- ``care_change``: a change to the horse's care. ``ongoing``, or
  ``temporary`` with a start date, an end date, the time zone those dates are
  in, and what should happen afterward (back to the current care, or a review).
- ``service``: an offered service from the barn's catalogue, shown at its
  listed price, or a custom service, shown as "not quoted".
- ``visibility``: a change to who sees the horse's information.

A request may name up to five of the horse's documents the requester uploaded
(today the horse documents module holds compliance documents only: Coggins,
CVI and vaccination certificates); the details text carries anything else.
An owner sees the barn's one-off offered services, name and listed price only,
to choose from; monthly or recurring items (board and the like) are not
requestable here (founder, 31 Oct 2026).

Submitting records the request and nothing else: it never changes a care
plan, books a service, creates a charge or sends anything. Review and its
decisions are the barn's (later slices). ``request_id`` makes a resend a
replay; the same id for different input is refused; the receipt route
answers "unknown" for an id it has not recorded, so an uncertain save can be
checked before retrying.

Off unless ``CARE_OWNER_REQUESTS_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_OWNER_REQUESTS_ENABLED"
COLLECTION = "care_owner_requests"
CATEGORIES = ("care_change", "service", "visibility")
AFTERWARD = ("return_to_current", "review")
MAX_ATTACHMENTS = 5
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{6,128}$")


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _bad(message: str, code: str = "care_request_invalid") -> HTTPException:
    return HTTPException(422, {"code": code, "message": message})


def _text(value: Any, field: str, limit: int, *, required: bool = True) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise _bad(f"{field} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise _bad(f"{field} must be at most {limit} characters.")
    return value


def _date(value: Any, field: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        raise _bad(f"{field} must be a date (YYYY-MM-DD).")


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "horse_id", "category", "details", "duration", "temporary", "service", "visibility",
            "price", "attachments", "status", "requested_by", "created_at")
    return {k: row.get(k) for k in keep}


async def _owner_side(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> None:
    from core.care_item_instructions import speaks_for_horse
    from core.minor_communication import resolve_minor_recipients
    if not await speaks_for_horse(db, user, horse, barn_id):
        raise HTTPException(403, "Only the horse's owner or guardian can make this request")
    if await resolve_minor_recipients(db, barn_id=barn_id, user_ids=[user["id"]]):
        raise HTTPException(403, "A minor's request is made by their guardian")


async def horse_for(db, user: Dict[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """The horse as this reader may see it: this barn, not archived, and never to a custodian the
    owner removed (FD-27: the same 404 as another barn's horse)."""
    from core.horse_scope import horse_read_filter
    horse = await db.horses.find_one(
        horse_read_filter({**user, "barn_id": barn_id}, {"id": horse_id, "archived_at": {"$exists": False}}),
        {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _clean(db, user, horse, barn_id, body: Dict[str, Any]) -> Dict[str, Any]:
    from core.barn_clock import valid_timezone
    allowed = {"request_id", "category", "details", "duration", "temporary", "service", "visibility",
               "attachment_document_ids"}
    extra = sorted(k for k in body if k not in allowed)
    if extra:
        raise _bad(f"Not a request field: {extra[0]}.")
    category = body.get("category")
    if category not in CATEGORIES:
        raise _bad(f"category must be one of: {', '.join(CATEGORIES)}.")
    out: Dict[str, Any] = {"category": category, "details": _text(body.get("details"), "details", 2000),
                           "duration": None, "temporary": None, "service": None, "visibility": None,
                           "price": None}
    present = {k for k in ("duration", "temporary", "service", "visibility") if body.get(k) is not None}
    expected = {"care_change": {"duration", "temporary"}, "service": {"service"}, "visibility": {"visibility"}}[category]
    if present - expected:
        raise _bad(f"A {category} request does not take {sorted(present - expected)[0]}.")
    if category == "care_change":
        duration = body.get("duration") or "ongoing"
        if duration not in ("ongoing", "temporary"):
            raise _bad("duration must be ongoing or temporary.")
        out["duration"] = duration
        if duration == "temporary":
            t = body.get("temporary")
            if not isinstance(t, dict):
                raise _bad("A temporary change needs its start, end, time zone and what happens afterward.")
            start, end = _date(t.get("start_date"), "temporary.start_date"), _date(t.get("end_date"), "temporary.end_date")
            if end < start:
                raise _bad("temporary.end_date must not be before temporary.start_date.")
            tz = t.get("timezone")
            if not isinstance(tz, str) or not valid_timezone(tz):
                raise _bad("temporary.timezone must be a time zone, such as America/New_York.")
            if t.get("afterward") not in AFTERWARD:
                raise _bad(f"temporary.afterward must be one of: {', '.join(AFTERWARD)}.")
            out["temporary"] = {"start_date": start, "end_date": end, "timezone": tz, "afterward": t["afterward"]}
        elif body.get("temporary") is not None:
            raise _bad("An ongoing change has no temporary terms.")
    elif category == "service":
        s = body.get("service")
        if not isinstance(s, dict) or bool(s.get("catalog_item_id")) == bool(s.get("custom")):
            raise _bad("A service request names one catalogue item or describes one custom service.")
        if s.get("catalog_item_id"):
            from routes.billing import CATALOG_COLLECTION, catalog_view
            row = await db[CATALOG_COLLECTION].find_one({"id": s["catalog_item_id"], "barn_id": barn_id}, {"_id": 0})
            item = catalog_view(row) if row else None
            if not item or not item.get("active") or not _one_off(item):
                raise _bad("That service is not offered here.", "care_request_unknown_service")
            out["service"] = {"kind": "offered", "catalog_item_id": item["id"], "description": item["description"]}
            out["price"] = {"state": "listed", "amount": item["unit_amount"],
                            "note": "The barn's listed price, not a quote or a charge."}
        else:
            out["service"] = {"kind": "custom", "description": _text(s.get("custom"), "service.custom", 300)}
            out["price"] = {"state": "not_quoted", "note": "Not quoted. The barn replies with any price."}
    else:
        v = body.get("visibility")
        if not isinstance(v, dict):
            raise _bad("A visibility request says what should be shared and with whom.")
        out["visibility"] = {"what": _text(v.get("what"), "visibility.what", 300),
                             "with_whom": _text(v.get("with_whom"), "visibility.with_whom", 300)}
    ids = body.get("attachment_document_ids") or []
    if not isinstance(ids, list) or len(ids) > MAX_ATTACHMENTS or not all(isinstance(i, str) and i for i in ids):
        raise _bad(f"attachment_document_ids is a list of at most {MAX_ATTACHMENTS} document ids.")
    out["attachments"] = []
    if ids:
        from core import horse_documents as docs
        rows = await db[docs.COLLECTION].find(
            {"id": {"$in": sorted(set(ids))}, "horse_id": horse["id"], "barn_id": barn_id,
             "uploaded_by_user_id": user["id"], "status": docs.STATUS_UPLOADED,
             "archived_at": {"$exists": False}}, {"_id": 0, "id": 1, "title": 1}).to_list(MAX_ATTACHMENTS)
        if len(rows) != len(set(ids)):
            raise _bad("Attach only this horse's documents that you uploaded.", "care_request_bad_attachment")
        out["attachments"] = sorted(({"document_id": r["id"], "title": r.get("title")} for r in rows),
                                    key=lambda a: a["document_id"])
    return out


def _key(barn_id: str, user_id: str, horse_id: str, request_id: str) -> str:
    raw = json.dumps(["care_owner_request", barn_id, user_id, horse_id, request_id])
    return "cor_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


async def submit(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, body: Dict[str, Any],
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    if not isinstance(body, dict):
        raise _bad("The request must be an object.")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise _bad("request_id must be 6 to 128 letters, digits or . _ : -")
    horse = await horse_for(db, user, barn_id, horse_id)
    await _owner_side(db, user, horse, barn_id)
    fingerprint = hashlib.sha256(json.dumps([horse_id, {k: v for k, v in body.items() if k != "request_id"}],
                                            sort_keys=True, default=str).encode()).hexdigest()
    key = _key(barn_id, user["id"], horse_id, request_id)
    prior = await db[COLLECTION].find_one({"_id": key})
    if prior is not None:  # answered before validating again: a recorded request stays recorded
        if prior.get("fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "care_request_id_reused",
                                      "message": "That request id was already used for a different request."})
        return {"request": view(prior), "replayed": True}
    clean = await _clean(db, user, horse, barn_id, body)
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    row = {"_id": key, "id": key, "barn_id": barn_id, "horse_id": horse_id, **clean, "status": "submitted",
           "requested_by": {"user_id": user["id"], "name": user.get("full_name") or user.get("email")},
           "request_id": request_id, "fingerprint": fingerprint, "created_at": stamp}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:  # the same resend raced in
        return await submit(db, user=user, barn_id=barn_id, horse_id=horse_id, body=body, now=now)
    return {"request": view(row), "replayed": False}


async def receipt(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, request_id: str) -> Dict[str, Any]:
    """Whether a request with this id was recorded: an uncertain save is checked before retrying."""
    horse = await horse_for(db, user, barn_id, horse_id)
    await _owner_side(db, user, horse, barn_id)
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise _bad("request_id must be 6 to 128 letters, digits or . _ : -")
    row = await db[COLLECTION].find_one({"_id": _key(barn_id, user["id"], horse_id, request_id)})
    return {"state": "recorded", "request": view(row)} if row else {"state": "unknown", "request": None}


async def list_for(db, *, user: Dict[str, Any], barn_id: str, horse_id: str) -> List[Dict[str, Any]]:
    from core import barn_scope
    horse = await horse_for(db, user, barn_id, horse_id)
    q: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse_id}
    if barn_scope.is_barn_lead(user) and user.get("barn_id") == barn_id:
        pass  # barn management and trainers see every request on the horse
    else:
        from core.care_item_instructions import speaks_for_horse
        if not await speaks_for_horse(db, user, horse, barn_id):
            raise HTTPException(404, "Horse not found")
        q["requested_by.user_id"] = user["id"]  # the owner side sees their own requests
    rows = await db[COLLECTION].find(q, {"_id": 0}).sort("created_at", -1).to_list(100)
    return [view(r) for r in rows]


def _one_off(item: Dict[str, Any]) -> bool:
    """Founder, 31 Oct 2026: owners ask for one-off services only. Monthly or recurring items (board
    and the like) change through barn management."""
    if item.get("category") == "board":  # a board level, however its billing kind is set
        return False
    return (item.get("billing_kind") or "per_occurrence") == "per_occurrence"


async def offered_services(db, *, user: Dict[str, Any], barn_id: str, horse_id: str) -> List[Dict[str, Any]]:
    """The barn's offered services an owner can ask for: name and listed price only (not a quote)."""
    from routes.billing import CATALOG_COLLECTION, catalog_view
    horse = await horse_for(db, user, barn_id, horse_id)
    await _owner_side(db, user, horse, barn_id)
    rows = await db[CATALOG_COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).to_list(500)
    items = [catalog_view(r) for r in rows]
    return sorted(({"catalog_item_id": i["id"], "description": i["description"], "listed_amount": i["unit_amount"]}
                   for i in items if i.get("active") and _one_off(i)), key=lambda i: str(i["description"] or "").lower())
