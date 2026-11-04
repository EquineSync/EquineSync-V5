"""A barn owner delegates health-records review to their managers and trainers (FF-10-R007 slice 3, founder C90, 4 Nov 2026).

The chain: a horse's owner grants the barn owner, and the barn owner delegates ("all of their access rights"). Behind
``CARE_DOCUMENT_REVIEW_ENABLED`` with the review lane. One row per barn and person in ``horse_health_review_delegations``.

* It is barn-wide and reaches a horse only while that horse's owner's grant is in force, so withdrawing a grant stops the
  barn owner and every delegate on that horse at the next read, and no delegate outlasts it.
* A barn owner or admin (who stands as the barn owner here, as in FD-27) gives it, to any current manager or trainer of the
  barn. Any of them may end it, and ending is never refused as out of date.
* It stops counting when the person who gave it is no longer a barn owner or admin here, or the delegate is no longer a
  manager or trainer here, so a suspension pauses it. The check is made on every read. When either person's account closes
  or their staff access here ends, it ends for good, on the row, so reactivating or re-inviting them does not bring it back.
  It adds no health:read or health:write: managers and trainers already read, and this adds accepting (C90 Option A).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Mapping

from fastapi import HTTPException

COLLECTION = "horse_health_review_delegations"
INDEX = "health_review_delegation_person"
DELEGATOR_ROLES = ("barn_owner", "admin")
DELEGATE_ROLES = ("barn_manager", "trainer")
DELEGATOR_LEFT, ENDED = "delegator_left", "person_left"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _members(db, barn_id: str, roles, only=None) -> Dict[str, str]:
    from core import barn_members
    return await barn_members.members(db, barn_id, roles, only=only)


async def _require_delegator(db, user: Mapping[str, Any], barn_id: str) -> None:
    if user.get("id") not in await _members(db, barn_id, DELEGATOR_ROLES, only=[user.get("id")]):
        raise HTTPException(403, "Only the barn owner can do this.")


async def end_for(db, user_id: str, *, barn_id: str = None) -> None:
    """This person's account closes, or their staff access in ``barn_id`` ends: what they gave or hold ends for good."""
    stamp = _now()
    scope = {"barn_id": barn_id} if barn_id else {}
    await db[COLLECTION].update_many({**scope, "delegated": True, "$or": [{"delegate_user_id": user_id}, {"set_by_user_id": user_id}]},
                                     {"$set": {"delegated": False, "ended": {"reason": ENDED, "at": stamp}},
                                      "$inc": {"version": 1}, "$push": {"history": {"delegated": False, "ended": ENDED, "at": stamp}}})


async def stands(db, barn_id: str, user_id: str) -> bool:
    """A delegation in force for this person. Read on every use."""
    row = await db[COLLECTION].find_one({"barn_id": barn_id, "delegate_user_id": user_id, "delegated": True}, {"_id": 0})
    if not row:
        return False
    return user_id in await _members(db, barn_id, DELEGATE_ROLES, only=[user_id]) \
        and row.get("set_by_user_id") in await _members(db, barn_id, DELEGATOR_ROLES, only=[row.get("set_by_user_id")])


async def view(db, user: Mapping[str, Any], barn_id: str) -> Dict[str, Any]:
    """The barn's managers and trainers, and who may review."""
    await _require_delegator(db, user, barn_id)
    people = await _members(db, barn_id, DELEGATE_ROLES)
    leads = await _members(db, barn_id, DELEGATOR_ROLES)
    rows = {r["delegate_user_id"]: r for r in await db[COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).to_list(None)}
    names = {u["id"]: u.get("full_name") for u in await db.users.find(
        {"id": {"$in": sorted(people)}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(None)}
    items = []
    for uid, role in people.items():
        row = rows.get(uid) or {}
        standing = row.get("delegated") is True
        lapsed = DELEGATOR_LEFT if standing and row.get("set_by_user_id") not in leads else None
        items.append({"user_id": uid, "name": names.get(uid), "role": role, "delegated": standing and lapsed is None,
                      "lapsed": lapsed, "version": row.get("version", 0), "set_at": row.get("set_at")})
    return {"people": sorted(items, key=lambda p: (str(p["name"] or ""), p["user_id"]))}


async def set_delegation(db, user: Mapping[str, Any], barn_id: str, delegate_id: str, body: Mapping[str, Any]) -> Dict[str, Any]:
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    await _require_delegator(db, user, barn_id)
    delegated = body.get("delegated")
    if not isinstance(delegated, bool):
        raise HTTPException(422, "delegated is true or false.")
    if delegated and delegate_id not in await _members(db, barn_id, DELEGATE_ROLES):
        raise HTTPException(422, "Choose a manager or trainer of this barn.")
    await db[COLLECTION].create_index([("barn_id", 1), ("delegate_user_id", 1)], unique=True, name=INDEX)
    key = {"barn_id": barn_id, "delegate_user_id": delegate_id}
    row = await db[COLLECTION].find_one(key, {"_id": 0}) or {}
    current = row.get("version", 0)
    if not delegated and not row:   # nothing to end: never a row for an id that was never named
        return {"user_id": delegate_id, "delegated": False, "version": 0, "set_at": None}
    changed = HTTPException(409, {"code": "delegation_changed", "message": "This changed since you opened it. Reload and try again."})
    # Giving it is checked against the version read. Ending it never is: it always applies, at once.
    if delegated and body.get("version") != current:
        raise changed
    stamp = _now()
    entry = {"delegated": delegated, "by_user_id": user.get("id"), "by_name": user.get("full_name"), "at": stamp}
    update = {"$set": {"delegated": delegated, "set_by_user_id": user.get("id"), "set_by_name": user.get("full_name"), "set_at": stamp},
              "$unset": {"ended": ""}, "$inc": {"version": 1}, "$push": {"history": entry},
              "$setOnInsert": {"id": f"hrd_{uuid.uuid4().hex}"}}
    # A first delegation only ever inserts, so a row written since it was read refuses it rather than being overwritten.
    query = key if not delegated else {**key, "version": current if row else {"$exists": False}}
    try:
        done = await db[COLLECTION].find_one_and_update(query, update, upsert=not (delegated and row), projection={"_id": 0},
                                                        return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        done = None
    if done is None:
        if not delegated:   # two writers at once: ending it still lands
            done = await db[COLLECTION].find_one_and_update(key, update, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        if done is None:
            raise changed
    return {"user_id": delegate_id, "delegated": delegated, "version": done["version"], "set_at": stamp}
