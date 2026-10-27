"""Saved horse tack setups and scoped sharing with riders (FF-25-R001/R003).

Behind ``FACILITY_FEATURES=tack_setups``. Equipment and tack are G9-deferred
(FD-2026-09-18-03), so this ships dormant.

QR-084 (accepted): "Provide saved horse-specific tack/equipment setups with as
many items as the horse needs, rather than fixed item slots. ... Record each
item's storage location ... with photos and adjustment notes as useful.
Trainers can share setups with authorized rider students. Owners also have
this option ... Link existing inventory records where available".

* A setup belongs to one horse and to the person who made it: the horse's
  owner (their own context, no trainer approval), a trainer whose roster has
  the horse, or barn management. It has a name and activity (a variant such
  as schooling or show jumping) and any number of item rows.
* An item row may link the barn's equipment record, so one physical item in
  several setups stays one item. Its storage reference stays unknown when
  not given; showing a setup proves nothing was moved, packed or fitted.
* Sharing (TE-R04): the maker shares with rider accounts of this barn. A
  rider sees only the item names, where to find them and the adjustment
  notes: no inventory, private notes, edit rights or borrowing.
* Photos are not built (no evidence rule); capabilities says so.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.tenancy import resolve_barn_id

FEATURE = "tack_setups"
COLLECTION = "tack_setups"
MAX_ITEMS = 60
MAX_SHARES = 50
MANAGERS = {"admin", "barn_owner", "barn_manager"}
UNAVAILABLE = {
    "photos": "Photos on a setup are not available yet.",
    "loans": "Lending an item from a setup is separate and not part of a setup.",
}
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def _text(value: Any, field: str, limit: int, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return " ".join(value.split()) if limit <= 120 else value.strip()


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 100:
        raise HTTPException(422, f"{field} must be an id.")
    return value


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[COLLECTION].create_index([("barn_id", 1), ("created_by", 1), ("create_request_id", 1)], unique=True,
                                      name="tack_setup_request")
    _indexed.add(id(db))


async def owned_horse_ids(db, user: Dict[str, Any], barn_id: str) -> Set[str]:
    """Horses this person owns (not rides or leases)."""
    from routes.backlog import _owner_link_ids_for_user
    owner_ids = await _owner_link_ids_for_user(db, user, barn_id)
    clauses: List[Dict[str, Any]] = [{"owner_user_id": user.get("id")}, {"owner_user_ids": user.get("id")}]
    if owner_ids:
        clauses += [{"owner_id": {"$in": owner_ids}}, {"primary_owner_id": {"$in": owner_ids}},
                    {"secondary_owner_ids": {"$in": owner_ids}}]
    rows = await db.horses.find({"barn_id": barn_id, "$or": clauses}, {"_id": 0, "id": 1}).to_list(500)
    return {r["id"] for r in rows}


async def may_manage_horse(db, user: Dict[str, Any], barn_id: str, horse_id: str) -> bool:
    role = _role(user)
    if role in MANAGERS:
        return True
    if role == "trainer":
        from core import community_help as ch
        return horse_id in await ch.trainer_roster_horse_ids(db, barn_id, user.get("id"))
    if role in ("horse_owner", "parent"):
        return horse_id in await owned_horse_ids(db, user, barn_id)
    return False


async def _horse(db, barn_id: str, horse_id: Any) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": _id(horse_id, "horse_id"), "barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _items(db, barn_id: str, raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_ITEMS:
        raise HTTPException(422, f"items is a list of 1 to {MAX_ITEMS} rows.")
    out = []
    for row in raw:
        if not isinstance(row, dict):
            raise HTTPException(422, "Each item is a row with a label.")
        item = {"id": row.get("id") if isinstance(row.get("id"), str) and len(row["id"]) <= 40 else "tsi_" + uuid.uuid4().hex[:12],
                "label": _text(row.get("label"), "item label", 80, required=True),
                "equipment_item_id": None,
                "quantity_text": _text(row.get("quantity_text"), "quantity", 40),
                "storage": _text(row.get("storage"), "storage", 120),
                "adjustment_notes": _text(row.get("adjustment_notes"), "adjustment notes", 1000)}
        if row.get("equipment_item_id") is not None:
            linked = await db.equipment_items.find_one({"id": _id(row["equipment_item_id"], "equipment_item_id"), "barn_id": barn_id,
                                                        "archived_at": {"$exists": False}}, {"_id": 0, "id": 1})
            if not linked:
                raise HTTPException(422, "A linked equipment item is not current in this barn.")
            item["equipment_item_id"] = linked["id"]
        out.append(item)
    return out


async def _riders(db, barn_id: str, raw: Any) -> List[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_SHARES:
        raise HTTPException(422, f"shared_with is a list of at most {MAX_SHARES} riders.")
    ids = sorted({_id(v, "shared_with") for v in raw})
    if not ids:
        return []
    home = {r["id"] for r in await db.users.find({"id": {"$in": ids}, "barn_id": barn_id, "role": "rider"}, {"_id": 0, "id": 1}).to_list(100)}
    linked = {r["user_id"] for r in await db.account_memberships.find(
        {"user_id": {"$in": ids}, "membership_status": "active", "account_type": "facility", "role": "rider",
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}, {"_id": 0, "user_id": 1}).to_list(100)}
    if set(ids) - home - linked:
        raise HTTPException(422, "Share only with rider accounts of this barn.")
    return ids


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "horse_id", "name", "activity", "items", "shared_with", "created_by",
                                    "created_by_name", "version", "updated_at")}


def _shared_view(row: Dict[str, Any], horse_name: Optional[str]) -> Dict[str, Any]:
    """TE-R04: only the item instructions and retrieval locations."""
    return {"id": row["id"], "horse_name": horse_name, "name": row.get("name"), "activity": row.get("activity"),
            "items": [{k: item.get(k) for k in ("label", "quantity_text", "storage", "adjustment_notes")} for item in row.get("items") or []]}


async def list_for_horse(db, user, horse_id: str) -> List[Dict[str, Any]]:
    barn_id = resolve_barn_id(user)
    await _horse(db, barn_id, horse_id)
    if not await may_manage_horse(db, user, barn_id, horse_id):
        raise HTTPException(403, "You cannot see this horse's setups.")
    query: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse_id, "archived_at": {"$exists": False}}
    if _role(user) not in MANAGERS:
        # An owner's personal setups and a trainer's setups are each their own.
        query["created_by"] = user.get("id")
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("name", 1).to_list(200)
    return [_view(r) for r in rows]


async def create(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    barn_id = resolve_barn_id(user)
    horse = await _horse(db, barn_id, body.get("horse_id"))
    if not await may_manage_horse(db, user, barn_id, horse["id"]):
        raise HTTPException(403, "Only the horse's owner, its trainer or barn management keep setups for it.")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not 6 <= len(request_id) <= 128:
        raise HTTPException(422, "request_id must be 6 to 128 characters.")
    await _ensure_indexes(db)
    fingerprint = hashlib.sha256(json.dumps({k: body.get(k) for k in ("horse_id", "name", "activity", "items", "shared_with")},
                                            sort_keys=True, default=str).encode()).hexdigest()
    prior = await db[COLLECTION].find_one({"barn_id": barn_id, "created_by": user.get("id"), "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was used for a different setup."})
        return {**_view(prior), "replayed": True}
    doc = {"id": "tsu_" + uuid.uuid4().hex[:20], "barn_id": barn_id, "horse_id": horse["id"],
           "name": _text(body.get("name"), "name", 80, required=True), "activity": _text(body.get("activity"), "activity", 80),
           "items": await _items(db, barn_id, body.get("items")), "shared_with": await _riders(db, barn_id, body.get("shared_with")),
           "created_by": user.get("id"), "created_by_name": user.get("full_name") or "Member", "created_by_role": _role(user),
           "version": 1, "create_request_id": request_id, "create_fingerprint": fingerprint, "created_at": _now(), "updated_at": _now()}
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        return await create(db, user, body)
    return {**_view(doc), "replayed": False}


async def update(db, user, setup_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    barn_id = resolve_barn_id(user)
    current = await db[COLLECTION].find_one({"id": _id(setup_id, "setup_id"), "barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0})
    if not current:
        raise HTTPException(404, "Setup not found")
    archive = body.get("archive") is True
    if current.get("created_by") != user.get("id") and not (archive and _role(user) in MANAGERS):
        raise HTTPException(403, "Only the person who made this setup changes it.")
    if not await may_manage_horse(db, user, barn_id, current["horse_id"]):
        raise HTTPException(403, "You no longer keep setups for this horse.")
    version = body.get("version")
    if type(version) is not int:
        raise HTTPException(422, "version must be the whole-number version you last read.")
    sets: Dict[str, Any] = {"updated_at": _now(), "updated_by": user.get("id")}
    if archive:
        sets["archived_at"] = sets["updated_at"]
    else:
        if "name" in body:
            sets["name"] = _text(body.get("name"), "name", 80, required=True)
        if "activity" in body:
            sets["activity"] = _text(body.get("activity"), "activity", 80)
        if "items" in body:
            sets["items"] = await _items(db, barn_id, body.get("items"))
        if "shared_with" in body:
            sets["shared_with"] = await _riders(db, barn_id, body.get("shared_with"))
    saved = await db[COLLECTION].find_one_and_update({"id": current["id"], "barn_id": barn_id, "version": version},
                                                     {"$set": sets, "$inc": {"version": 1}},
                                                     projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        latest = await db[COLLECTION].find_one({"id": current["id"], "barn_id": barn_id}, {"_id": 0}) or current
        raise HTTPException(409, {"code": "setup_changed", "message": "This setup changed. Review it first.", "current": _view(latest)})
    return _view(saved)


async def shared_with_me(db, user) -> List[Dict[str, Any]]:
    barn_id = resolve_barn_id(user)
    rows = await db[COLLECTION].find({"barn_id": barn_id, "shared_with": user.get("id"), "archived_at": {"$exists": False}},
                                     {"_id": 0}).to_list(200)
    names = {h["id"]: h.get("name") for h in await db.horses.find(
        {"barn_id": barn_id, "id": {"$in": sorted({r["horse_id"] for r in rows})}}, {"_id": 0, "id": 1, "name": 1}).to_list(200)} if rows else {}
    return [_shared_view(r, names.get(r["horse_id"])) for r in rows]
