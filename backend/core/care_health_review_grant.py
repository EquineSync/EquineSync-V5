"""An owner's grant of health-records review to the barn owner (FF-10-R007 slice 3, founder C90, 4 Nov 2026).

Behind ``CARE_DOCUMENT_REVIEW_ENABLED`` with the review lane. One row per barn and horse in ``horse_health_review_grants``,
closed by default: no row means not granted. No existing grant fits: the turnout authority is open by default, the trainer
grants name one trainer, and a ledger grant shows the whole ledger and can be issued by staff.

* Only the horse's owner side sets it, never a minor's own account (their guardian acts). Every change keeps who and when
  in its history and is audited. It names no person: who it reaches is decided when it is read.
* A grant counts only while the horse is in the barn it was given in, has not moved since, and its granter still speaks
  for the horse. A move ends it for good (a horse that comes back needs a new grant), and so does a sale or a lapsed
  guardian link. The check is made on every read, so nothing has to be cleaned up.
* Withdrawing is never refused as out of date and takes effect at once. For someone with the barn_owner role it is the
  owner's only control: FD-27 removal does not reach that role.

A grant allows reviewing a document. It adds no write to a horse's records and no clinical authority.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from fastapi import HTTPException

COLLECTION = "horse_health_review_grants"
MOVED, OWNER_CHANGED = "moved", "owner_changed"
INDEX = "health_review_grant_horse"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _when(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def _row(db, horse: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"barn_id": horse.get("barn_id"), "horse_id": horse.get("id")}, {"_id": 0})


async def _lapse(db, horse: Mapping[str, Any], row: Mapping[str, Any]) -> Optional[str]:
    """Why a standing grant no longer counts, or None."""
    from core import care_item_instructions as ci
    moved, set_at = _when(horse.get("moved_at")), _when(row.get("set_at"))
    if moved and (set_at is None or moved >= set_at):
        return MOVED
    if not await ci.speaks_for_horse(db, {"id": row.get("set_by_user_id")}, dict(horse), horse.get("barn_id")):
        return OWNER_CHANGED
    return None


async def in_force(db, horse: Mapping[str, Any]) -> bool:
    """Read on every use: a withdrawal, a move or a sale counts from the next request."""
    row = await _row(db, horse)
    return bool(row and row.get("granted") is True and await _lapse(db, horse, row) is None)


async def _horse(db, barn_id: str, horse_id: str) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _may_set(db, user: Mapping[str, Any], horse: Mapping[str, Any], barn_id: str) -> bool:
    from core import trainer_authority
    try:
        await trainer_authority._acting_owner_side(db, dict(user), dict(horse), barn_id)
    except HTTPException:
        return False
    return True


async def view(db, user: Mapping[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """For the horse's owner side and barn management. Someone the owner removed reads this as any other horse."""
    from core import barn_scope
    from core import care_item_instructions as ci
    from core.horse_scope import REMOVED_FIELD
    horse = await _horse(db, barn_id, horse_id)
    owner_side = await ci.speaks_for_horse(db, dict(user), horse, barn_id)
    if not owner_side:
        if user.get("id") in (horse.get(REMOVED_FIELD) or []):
            raise HTTPException(404, "Horse not found")
        if not barn_scope.is_barn_management(dict(user)):
            raise HTTPException(403, "Only the horse's owner or barn management sees this.")
    row = await _row(db, horse) or {}
    standing = row.get("granted") is True
    lapsed = await _lapse(db, horse, row) if standing else None
    return {"horse_id": horse["id"], "granted": standing and lapsed is None, "lapsed": lapsed, "version": row.get("version", 0),
            "set_at": row.get("set_at"), "can_set": await _may_set(db, user, horse, barn_id)}


async def set_grant(db, user: Mapping[str, Any], barn_id: str, horse_id: str, body: Mapping[str, Any]) -> Dict[str, Any]:
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    from core import trainer_authority
    horse = await _horse(db, barn_id, horse_id)
    await trainer_authority._acting_owner_side(db, dict(user), horse, barn_id)
    granted = body.get("granted")
    if not isinstance(granted, bool):
        raise HTTPException(422, "granted is true or false.")
    await db[COLLECTION].create_index([("barn_id", 1), ("horse_id", 1)], unique=True, name=INDEX)
    stamp = _now()
    row = await _row(db, horse) or {}
    current = row.get("version", 0)
    # Giving a grant is checked against the version read. Withdrawing never is: it always applies, at once.
    if granted and body.get("version") != current:
        raise HTTPException(409, {"code": "grant_changed", "message": "This changed since you opened it. Reload and try again."})
    key = {"barn_id": barn_id, "horse_id": horse["id"]}
    entry = {"granted": granted, "by_user_id": user.get("id"), "by_name": user.get("full_name"), "at": stamp}
    update = {"$set": {"granted": granted, "set_by_user_id": user.get("id"), "set_by_name": user.get("full_name"), "set_at": stamp},
              "$inc": {"version": 1}, "$push": {"history": entry}, "$setOnInsert": {"id": f"hrg_{uuid.uuid4().hex}"}}
    # A first grant only ever inserts, so a row written since it was read refuses it rather than being overwritten.
    query = key if not granted else {**key, "version": current if row else {"$exists": False}}
    try:
        done = await db[COLLECTION].find_one_and_update(query, update, upsert=not (granted and row), projection={"_id": 0},
                                                        return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        done = None
    if done is None:
        if not granted:   # two writers at once: a withdrawal still lands
            done = await db[COLLECTION].find_one_and_update(key, update, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        if done is None:
            raise HTTPException(409, {"code": "grant_changed", "message": "This changed since you opened it. Reload and try again."})
    return {"horse_id": horse["id"], "granted": granted, "lapsed": None, "version": done["version"], "set_at": stamp, "can_set": True}
