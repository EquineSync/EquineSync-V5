"""The Care Ledger's turnout and living-location fields under C72 (Facilities #992, core/turnout_approvals).

Dormant: only while turnout_approvals.enabled() (FACILITY_FEATURES=turnout_plans and trainer_authority).

The ledger carries three of a horse's turnout and location facts: turnout.turnout_group,
turnout.pasture_paddock_assignment and stall_bedding.stall_number. With C72 on they follow the same rule as the
horse record's turnout fields (founder, Facilities session, 3 Nov 2026, 08:51Z and 08:58Z):

* Barn management (admin, barn_manager) changes them directly only for a horse whose owner has given the barn
  standing care authority, and the owner side is told after the write (turnout_approvals.gate, then
  send_owner_notices from the writing route). Without that authority the write is refused
  (403 owner_approval_required) and goes through a turnout request instead.
* Anyone else asks with a turnout request whose target is "care_ledger" (registered here). An approved request is
  applied with the value the request saw (no lost update), and the change asks the horse's workers to review the new
  instructions where reviews are on (FF-08-R005).

Off, nothing here runs and the ledger behaves as before.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from fastapi import HTTPException

TARGET = "care_ledger"
# Request field name -> ledger path. Bare names keep turnout_approvals' notices readable ("turnout group").
FIELDS: Mapping[str, str] = {
    "turnout_group": "turnout.turnout_group",
    "pasture_paddock_assignment": "turnout.pasture_paddock_assignment",
    "stall_number": "stall_bedding.stall_number",
}
LABELS: Mapping[str, str] = {
    "turnout.turnout_group": "turnout group",
    "turnout.pasture_paddock_assignment": "turnout location",
    "stall_bedding.stall_number": "stall",
}
_registered = False


def enabled() -> bool:
    from core import turnout_approvals  # read when used: harnesses stub core modules
    return turnout_approvals.enabled()


def _value_at(profile: Optional[Mapping[str, Any]], path: str) -> Any:
    section, _, key = path.partition(".")
    body = (profile or {}).get(section)
    return body.get(key) if isinstance(body, Mapping) else None


def changed_paths(before: Optional[Mapping[str, Any]], after: Optional[Mapping[str, Any]]) -> List[str]:
    """The governed turnout paths a ledger write changes (a value resent unchanged is not a change)."""
    return [p for p in LABELS if _value_at(before, p) != _value_at(after, p)]


async def gate_write(db, user: Mapping[str, Any], horse: Mapping[str, Any], before: Optional[Mapping[str, Any]],
                     after: Optional[Mapping[str, Any]]) -> List[str]:
    """Refuse a ledger write that changes a governed turnout field its writer may not change directly, or stash the
    owner notice for one they may (sent by the route after the write). Returns the governed paths changed."""
    if not enabled():
        return []
    paths = changed_paths(before, after)
    if paths:
        from core import turnout_approvals
        await turnout_approvals.gate(db, dict(user), horse["barn_id"], {horse["id"]}, names_given=True,
                                     what=" and ".join(LABELS[p] for p in paths))
    return paths


async def send_notices(db) -> None:
    if enabled():
        from core import turnout_approvals
        await turnout_approvals.send_owner_notices(db)


# --- the request target -----------------------------------------------------------

def _clean(field: str, value: Any) -> Any:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > 200:
        raise HTTPException(422, f"{field.replace('_', ' ')} is a short text.")
    return value.strip() or None


async def _read(db, barn_id: str, horse: Mapping[str, Any], field: str) -> Any:
    profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0})
    return _value_at(profile, FIELDS[field])


async def _apply(db, barn_id: str, horse: Mapping[str, Any], field: str, base: Any, value: Any) -> bool:
    """Write the value only if the ledger still holds what the request saw. A horse with no ledger yet gets one."""
    path = FIELDS[field]
    now = datetime.now(timezone.utc).isoformat()
    done = await db.horse_care_profiles.update_one(
        {"horse_id": horse["id"], path: base}, {"$set": {path: value, "updated_at": now, "barn_id": barn_id}})
    if not done.matched_count:
        if base is not None or await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 1}):
            return False
        import uuid
        from pymongo.errors import DuplicateKeyError
        section, _, key = path.partition(".")
        try:
            await db.horse_care_profiles.insert_one({"id": f"hcp_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"],
                                                     "barn_id": barn_id, section: {key: value},
                                                     "created_at": now, "updated_at": now})
        except DuplicateKeyError:
            return False   # another writer made the ledger first: ask again
    from core import care_instruction_reviews as cir   # FF-08-R005: a changed location is a material change
    await cir.after_write(db, horse=dict(horse), actor={}, source="turnout_request", source_id=None,
                          paths=[path], reason=f"Approved turnout request: {LABELS[path]}")
    return True


def register() -> None:
    """Add the ledger's fields to the turnout request store (idempotent)."""
    global _registered
    if _registered:
        return
    from core import turnout_approvals
    turnout_approvals.register_target(TARGET, fields=tuple(FIELDS), clean=_clean, read=_read, apply=_apply)
    _registered = True


def governed_fields() -> Iterable[str]:
    return tuple(LABELS)
