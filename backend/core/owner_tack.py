"""A person's own tack, kept with them, not with a barn (founder B7, 28 Oct, phase 1).

Behind ``FACILITY_FEATURES=owner_tack``; off by default.

Founder, 28 Oct 2026 (facilities-B7-slice-plan.md): the barn's custody "only
means that client is keeping their tack in the barn, management doesn't need to
acknowledge the tack the owner is keeping"; a client-owned record "moves with
the client" between barns.

* Anyone signed in keeps their own tack list. The owner adds, edits and archives
  it; nobody else changes it. It is stored by owner, not by barn, so it goes
  wherever they go.
* An item may say which barn it is kept at: a barn the owner currently belongs to.
  That barn's staff see it (name, category, condition, the owner's name; never the
  owner's notes), and only while the owner is still a current member there. After
  a move the old barn sees nothing, whatever the item still says.
* Writes are version-fenced and replay-safe by request id. Nothing here lends,
  charges or reserves anything.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.tenancy import resolve_barn_id

FEATURE = "owner_tack"
COLLECTION = "owner_tack_items"
CATEGORIES = ("saddle", "bridle", "bit", "girth", "pad", "boots", "blanket", "halter", "other")
CONDITIONS = ("excellent", "good", "fair", "needs_repair", "retired")
STAFF_VIEW_FIELDS = ("id", "name", "category", "condition", "kept_at_barn_id", "updated_at")
MAX_HISTORY = 50
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, field: str, limit: int, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


def _choice(value: Any, field: str, allowed, default=None) -> Optional[str]:
    if value is None:
        return default
    if value not in allowed:
        raise HTTPException(422, f"{field} must be one of: {', '.join(allowed)}.")
    return value


def _conflict(code: str, message: str, **extra) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message, **extra})


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[COLLECTION].create_index([("owner_user_id", 1), ("create_request_id", 1)], unique=True, name="owner_tack_request")
    await db[COLLECTION].create_index([("kept_at_barn_id", 1), ("archived_at", 1)], name="owner_tack_kept_at")
    _indexed.add(id(db))


async def _is_current_member(db, barn_id: str, user_id: str) -> bool:
    from core import tack_loans
    return user_id in await tack_loans.barn_members(db, barn_id)


async def _kept_at(db, user: Dict[str, Any], value: Any) -> Optional[str]:
    """Where the item is kept: none, or a barn the owner currently belongs to."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise HTTPException(422, "kept_at_barn_id is a barn id or null.")
    from core.barn_joining import private_workspace_id
    if value == private_workspace_id(user):
        raise HTTPException(422, "A private workspace is not a barn: keep the item with you (no barn).")
    if not await _is_current_member(db, value, user.get("id")):
        raise HTTPException(422, "Tack can be kept only at a barn you currently belong to.")
    return value


def owner_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "name", "category", "condition", "notes", "kept_at_barn_id", "version",
                                    "created_at", "updated_at")}


def _fingerprint(body: Dict[str, Any]) -> str:
    keep = {k: body.get(k) for k in ("name", "category", "condition", "notes", "kept_at_barn_id")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


async def list_mine(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"owner_user_id": user.get("id"), "archived_at": {"$exists": False}},
                                     {"_id": 0}).sort("name", 1).to_list(500)
    return [owner_view(r) for r in rows]


async def create(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    await _ensure_indexes(db)
    uid = user.get("id")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id is 6 to 128 letters, digits, '-' or '_'.")
    fingerprint = _fingerprint(body)
    prior = await db[COLLECTION].find_one({"owner_user_id": uid, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise _conflict("request_id_reused", "That request id was already used for a different item.")
        return {**owner_view(prior), "replayed": True}
    now = _now()
    doc = {"id": f"otk_{uuid.uuid4().hex}", "owner_user_id": uid,
           "owner_name": user.get("full_name") or "Owner",
           "name": _text(body.get("name"), "name", 120, required=True),
           "category": _choice(body.get("category"), "category", CATEGORIES, "other"),
           "condition": _choice(body.get("condition"), "condition", CONDITIONS),
           "notes": _text(body.get("notes"), "notes", 1000),
           "kept_at_barn_id": await _kept_at(db, user, body.get("kept_at_barn_id")),
           "version": 1, "created_at": now, "updated_at": now,
           "create_request_id": request_id, "create_fingerprint": fingerprint,
           "history": [{"at": now, "event": "created"}]}
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        return await create(db, user, body)  # a concurrent replay of the same request
    return {**owner_view(doc), "replayed": False}


async def _mine(db, user: Dict[str, Any], item_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": item_id, "owner_user_id": user.get("id"), "archived_at": {"$exists": False}},
                                        {"_id": 0})
    if not row:
        raise HTTPException(404, "Tack item not found")
    return row


async def update(db, user: Dict[str, Any], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    current = await _mine(db, user, item_id)
    version = body.get("version")
    if type(version) is not int or version != current["version"]:
        raise _conflict("version_changed", "This item changed. Review it first.", current=owner_view(current))
    changes: Dict[str, Any] = {}
    if "name" in body:
        changes["name"] = _text(body["name"], "name", 120, required=True)
    if "category" in body:
        changes["category"] = _choice(body["category"], "category", CATEGORIES, "other")
    if "condition" in body:
        changes["condition"] = _choice(body["condition"], "condition", CONDITIONS)
    if "notes" in body:
        changes["notes"] = _text(body["notes"], "notes", 1000)
    if "kept_at_barn_id" in body:
        changes["kept_at_barn_id"] = await _kept_at(db, user, body["kept_at_barn_id"])
    now = _now()
    entry = {"at": now, "event": "updated", "fields": sorted(changes)}
    saved = await db[COLLECTION].find_one_and_update(
        {"id": item_id, "owner_user_id": user.get("id"), "version": version, "archived_at": {"$exists": False}},
        {"$set": {**changes, "updated_at": now, "version": version + 1},
         "$push": {"history": {"$each": [entry], "$slice": -MAX_HISTORY}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("version_changed", "This item changed. Review it first.")
    return owner_view(saved)


async def archive(db, user: Dict[str, Any], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    current = await _mine(db, user, item_id)
    version = body.get("version")
    if type(version) is not int or version != current["version"]:
        raise _conflict("version_changed", "This item changed. Review it first.", current=owner_view(current))
    now = _now()
    saved = await db[COLLECTION].find_one_and_update(
        {"id": item_id, "owner_user_id": user.get("id"), "version": version, "archived_at": {"$exists": False}},
        {"$set": {"archived_at": now, "updated_at": now, "version": version + 1},
         "$push": {"history": {"$each": [{"at": now, "event": "archived"}], "$slice": -MAX_HISTORY}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("version_changed", "This item changed. Review it first.")
    return {"id": item_id, "archived": True}


async def kept_here(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Barn staff: client tack kept at this barn by people who still belong here. Never their notes."""
    from core import barn_scope, tack_loans
    barn_scope.require_barn_staff(user)
    barn_id = resolve_barn_id(user)
    members = await tack_loans.barn_members(db, barn_id)
    rows = await db[COLLECTION].find({"kept_at_barn_id": barn_id, "archived_at": {"$exists": False},
                                      "owner_user_id": {"$in": sorted(members)}},
                                     {"_id": 0}).sort("name", 1).to_list(1000)
    return [{**{k: r.get(k) for k in STAFF_VIEW_FIELDS}, "owner_name": members.get(r["owner_user_id"]) or r.get("owner_name")}
            for r in rows]
