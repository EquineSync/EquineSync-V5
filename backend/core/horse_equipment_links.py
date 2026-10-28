"""A horse's equipment row may point at the owner's own tack record (founder B7, 28 Oct, phase 3).

Behind ``FACILITY_FEATURES=horse_equipment_links`` (with ``owner_tack``); off by default.

Founder, 28 Oct 2026 (facilities-B7-slice-plan.md): horse equipment lists "add an
optional link" to an equipment record; no migration.

* The link lives here, beside the horse ledger: the ledger's equipment rows and
  their editors are unchanged, and no existing row is touched or copied.
* Who links: barn staff for a horse in their barn, or the horse's own owner.
* What they may link: a tack item of one of the horse's owners who still belong
  to this barn. Staff may link only items kept at this barn (what they can see
  already, core/owner_tack.kept_here); an owner may link their own items.
* Reading a link shows the item's current name, category and condition while it
  is still available here; otherwise it says so. Never the owner's notes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException


FEATURE = "horse_equipment_links"
COLLECTION = "horse_equipment_links"
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE) and facility_features.enabled("owner_tack")


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[COLLECTION].create_index([("barn_id", 1), ("horse_id", 1), ("equipment_id", 1)], unique=True, name="horse_equipment_link")
    _indexed.add(id(db))


async def _horse(db, user: Dict[str, Any], horse_id: Any) -> Dict[str, Any]:
    if not isinstance(horse_id, str) or not horse_id.strip():
        raise HTTPException(422, "horse_id is required.")
    from core.horse_scope import horse_read_filter
    # The same fence as the horse ledger: a removed custodian is told the horse does not exist (FD-2026-09-09-27).
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id, "archived_at": {"$exists": False}}), {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


def _is_owner(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    from core.horse_documents import owner_user_ids
    return user.get("id") in owner_user_ids(horse)


def _may_link(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    from core import barn_scope
    return barn_scope.is_barn_staff(user) or _is_owner(user, horse)


async def _visible_items(db, user: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The owners' tack this person may link or read for this horse: id -> item (no notes)."""
    from core import owner_tack, tack_loans
    from core.horse_documents import owner_user_ids
    barn_id = horse["barn_id"]
    members = await tack_loans.barn_members(db, barn_id)
    owners = [u for u in owner_user_ids(horse) if u in members]
    query: Dict[str, Any] = {"owner_user_id": {"$in": owners}, "archived_at": {"$exists": False}}
    from core import barn_scope
    if not barn_scope.is_barn_staff(user):
        query["owner_user_id"] = user.get("id") if user.get("id") in owners else "__none__"
    else:
        query["kept_at_barn_id"] = barn_id
    rows = await db[owner_tack.COLLECTION].find(query, {"_id": 0, "id": 1, "name": 1, "category": 1, "condition": 1,
                                                        "owner_user_id": 1}).to_list(500)
    return {r["id"]: r for r in rows}


async def linkable(db, user: Dict[str, Any], horse_id: str) -> List[Dict[str, Any]]:
    horse = await _horse(db, user, horse_id)
    if not _may_link(user, horse):
        raise HTTPException(403, "Only barn staff or the horse's owner link its equipment.")
    return sorted((await _visible_items(db, user, horse)).values(), key=lambda r: (str(r.get("name") or "").lower(), r["id"]))


async def links(db, user: Dict[str, Any], horse_id: str) -> List[Dict[str, Any]]:
    horse = await _horse(db, user, horse_id)
    if not _may_link(user, horse):
        raise HTTPException(403, "Only barn staff or the horse's owner see its equipment links.")
    rows = await db[COLLECTION].find({"barn_id": horse["barn_id"], "horse_id": horse_id}, {"_id": 0}).to_list(500)
    visible = await _visible_items(db, user, horse)
    out = []
    for row in rows:
        item = visible.get(row["owner_tack_item_id"])
        out.append({"equipment_id": row["equipment_id"], "owner_tack_item_id": row["owner_tack_item_id"],
                    "item": ({k: item.get(k) for k in ("name", "category", "condition")} if item else None),
                    "available": bool(item)})
    return out


async def set_link(db, user: Dict[str, Any], horse_id: str, equipment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    await _ensure_indexes(db)
    horse = await _horse(db, user, horse_id)
    if not _may_link(user, horse):
        raise HTTPException(403, "Only barn staff or the horse's owner link its equipment.")
    row = await db.horse_equipment.find_one({"id": equipment_id, "horse_id": horse_id, "barn_id": horse["barn_id"]}, {"_id": 0, "id": 1})
    if not row:
        raise HTTPException(404, "Equipment row not found")
    key = {"barn_id": horse["barn_id"], "horse_id": horse_id, "equipment_id": equipment_id}
    item_id = body.get("owner_tack_item_id")
    if item_id is None:
        await db[COLLECTION].delete_one(key)
        return {"equipment_id": equipment_id, "owner_tack_item_id": None, "item": None, "available": False}
    visible = await _visible_items(db, user, horse)
    if not isinstance(item_id, str) or item_id not in visible:
        raise HTTPException(422, "Link one of this horse's owners' tack items that you can see here.")
    now = datetime.now(timezone.utc).isoformat()
    # Only non-key fields in $set, so a racing first link is retried by the server instead of failing.
    await db[COLLECTION].update_one(key, {"$set": {"owner_tack_item_id": item_id, "linked_at": now,
                                                   "linked_by": {"id": user.get("id"), "name": user.get("full_name")}}},
                                    upsert=True)
    item = visible[item_id]
    return {"equipment_id": equipment_id, "owner_tack_item_id": item_id,
            "item": {k: item.get(k) for k in ("name", "category", "condition")}, "available": True}
