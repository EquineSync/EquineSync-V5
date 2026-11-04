"""An owner's grant of health-records review to the barn owner (FF-10-R007 slice 3, founder C90, 4 Nov 2026).

Behind ``CARE_DOCUMENT_REVIEW_ENABLED`` with the review lane. One row per barn and horse in ``horse_health_review_grants``,
closed by default: no row means not granted. No existing grant fits: the turnout authority is open by default, the trainer
grants name one trainer, and a ledger grant shows the whole ledger and can be issued by staff.

* Those who act for the horse under ``leasee_grants.owner_standing`` give it and withdraw it, and a minor owner's verified
  guardian through a link that stands (founder C103, 4 Nov 2026: withdrawing is stated, giving is built on the lead's reading
  and awaits the founder's word). This is this grant's exception to C20's unnamed scope. Never a minor (founder C26, C103) and
  never a paying-account link (founder C27, "Owners only"). Every change keeps who and when in its history and is audited. It
  names no person: who it
  reaches is decided when it is read.
* A grant counts only while the horse is in the barn it was given in and has not moved or changed hands since it was
  given. Either ends it for good: a horse that comes back, or a sale that is undone, needs a new grant. It also stops
  counting when its granter could no longer give it, so a guardian's stops while their link does not stand, and a suspended
  owner's grant keeps running (founder, 25 Oct 2026, owner horse grants). When the granter's account ends the grant ends for good: that is recorded on the row, so reactivating the
  account does not bring it back.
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
MOVED, OWNER_CHANGED, GRANTER_ENDED, GRANTER_CANNOT_ACT = "moved", "owner_changed", "granter_ended", "granter_cannot_act"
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


async def _own_right(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> bool:
    """Named on the horse or on an owner record it names: never a guardian or a paying-account link."""
    from core import leasee_grants
    return leasee_grants.is_owner_of(dict(user), dict(horse)) or await leasee_grants._on_owner_record(db, user.get("id"), dict(horse))


async def _guardian_acts(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> bool:
    """A verified guardian of a known minor who owns the horse. ``guardian_of_minor_owner`` also counts someone of unknown
    age, who acts for themselves here, and a guardian who is a minor themselves does not act."""
    from core import care_item_instructions as ci
    from core import leasee_grants
    uid, barn_id = user.get("id"), horse.get("barn_id") or ""
    guarded, _records, _people = await ci._minor_owners(db, dict(horse), barn_id)
    for minor in guarded:
        if uid in (minor.get("guardian_user_ids") or []) and await ci.guardian_stands_for_minor(db, uid, minor) \
                and await leasee_grants._known_minor(db, minor.get("user_id"), barn_id):
            return not await leasee_grants._known_minor(db, uid, barn_id)
    return False


async def _acts(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> bool:
    """The rule for giving or withdrawing, and for a grant to go on counting. An adult whose age is not recorded acts."""
    from core import leasee_grants
    return (await leasee_grants.owner_standing(db, dict(user), dict(horse)))[0] or await _guardian_acts(db, user, horse)


async def _gives_here(db, user: Mapping[str, Any], horse: Mapping[str, Any], barn_id: str) -> bool:
    """A grant reaches the barn the horse is in, so it is given from there."""
    return horse.get("barn_id") == barn_id and await _acts(db, user, horse)


async def _record_end(db, row: Mapping[str, Any]) -> None:
    """Matched on the version read, so a grant given since keeps standing."""
    stamp = _now()
    await db[COLLECTION].update_one({"id": row.get("id"), "version": row.get("version"), "ended": {"$exists": False}},
                                    {"$set": {"ended": {"reason": GRANTER_ENDED, "at": stamp}},
                                     "$push": {"history": {"ended": GRANTER_ENDED, "at": stamp}}})


async def end_for_account(db, user_id: str) -> None:
    """The account is closing: its grants end now, whether or not anyone reads them first."""
    stamp = _now()
    await db[COLLECTION].update_many({"set_by_user_id": user_id, "granted": True, "ended": {"$exists": False}},
                                     {"$set": {"ended": {"reason": GRANTER_ENDED, "at": stamp}},
                                      "$push": {"history": {"ended": GRANTER_ENDED, "at": stamp}}})


async def _lapse(db, horse: Mapping[str, Any], row: Mapping[str, Any]) -> Optional[str]:
    """Why a standing grant no longer counts, or None."""
    from core.account_memberships import MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION, membership_status_for_user
    if row.get("ended"):
        return row["ended"].get("reason")
    set_at = _when(row.get("set_at"))
    # Stamped on the horse by every move and every ownership write, and still there after either is undone.
    for field, reason in (("moved_at", MOVED), ("ownership_transfer_last_at", OWNER_CHANGED)):
        changed = _when(horse.get(field))
        if changed and (set_at is None or changed >= set_at):
            return reason
    granter = await db.users.find_one({"id": row.get("set_by_user_id")}, PRINCIPAL_STATUS_PROJECTION)
    if not granter or membership_status_for_user(granter) == MEMBERSHIP_STATUS_ENDED:
        await _record_end(db, row)
        return GRANTER_ENDED
    if not await _acts(db, granter, horse):
        return GRANTER_CANNOT_ACT
    return None


async def in_force(db, horse: Mapping[str, Any]) -> bool:
    """Read on every use: a withdrawal, a move or a sale counts from the next request."""
    row = await _row(db, horse)
    return bool(row and row.get("granted") is True and await _lapse(db, horse, row) is None)


async def _horse(db, user: Mapping[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """In the reader's barn. Its owner reaches it from any barn, as they do its documents, and so does a guardian who acts."""
    horse = await db.horses.find_one({"id": horse_id, "archived_at": {"$exists": False}}, {"_id": 0})
    if not horse or (horse.get("barn_id") != barn_id
                     and not (await _own_right(db, user, horse) or await _acts(db, user, horse))):
        raise HTTPException(404, "Horse not found")
    return horse


async def _refuse_the_removed(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> None:
    """Someone the owner removed gets the answer of any other horse (FD-27). A paying-account link is no exemption."""
    from core.horse_scope import REMOVED_FIELD
    if user.get("id") in (horse.get(REMOVED_FIELD) or []) and not await _own_right(db, user, horse):
        raise HTTPException(404, "Horse not found")


async def view(db, user: Mapping[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """For the horse's owner side and barn management."""
    from core import barn_scope
    from core import care_item_instructions as ci
    horse = await _horse(db, user, barn_id, horse_id)
    await _refuse_the_removed(db, user, horse)
    if not (await ci.speaks_for_horse(db, dict(user), horse, horse.get("barn_id")) or barn_scope.is_barn_management(dict(user))):
        raise HTTPException(403, "Only the horse's owner or barn management sees this.")
    row = await _row(db, horse) or {}
    standing = row.get("granted") is True
    lapsed = await _lapse(db, horse, row) if standing else None
    return {"horse_id": horse["id"], "granted": standing and lapsed is None, "lapsed": lapsed, "version": row.get("version", 0),
            "set_at": row.get("set_at"), "can_set": await _gives_here(db, user, horse, barn_id),
            "can_withdraw": await _acts(db, user, horse)}


async def set_grant(db, user: Mapping[str, Any], barn_id: str, horse_id: str, body: Mapping[str, Any]) -> Dict[str, Any]:
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    horse = await _horse(db, user, barn_id, horse_id)
    await _refuse_the_removed(db, user, horse)
    granted = body.get("granted")
    if not isinstance(granted, bool):
        raise HTTPException(422, "granted is true or false.")
    if not (await _gives_here(db, user, horse, barn_id) if granted else await _acts(db, user, horse)):
        raise HTTPException(403, "Only the horse's owner can do this.")
    await db[COLLECTION].create_index([("barn_id", 1), ("horse_id", 1)], unique=True, name=INDEX)
    stamp = _now()
    row = await _row(db, horse) or {}
    current = row.get("version", 0)
    # Giving a grant is checked against the version read. Withdrawing never is: it always applies, at once.
    if granted and body.get("version") != current:
        raise HTTPException(409, {"code": "grant_changed", "message": "This changed since you opened it. Reload and try again."})
    key = {"barn_id": horse.get("barn_id"), "horse_id": horse["id"]}
    entry = {"granted": granted, "by_user_id": user.get("id"), "by_name": user.get("full_name"), "at": stamp}
    update = {"$set": {"granted": granted, "set_by_user_id": user.get("id"), "set_by_name": user.get("full_name"), "set_at": stamp},
              "$unset": {"ended": ""}, "$inc": {"version": 1}, "$push": {"history": entry},
              "$setOnInsert": {"id": f"hrg_{uuid.uuid4().hex}"}}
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
    return {"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "granted": granted, "lapsed": None,
            "version": done["version"], "set_at": stamp, "can_set": await _gives_here(db, user, horse, barn_id), "can_withdraw": True}
