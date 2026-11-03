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

The turnout schedule (day or night) has one source of truth: the horse record's turnout_schedule (Facilities #992;
lead, 3 Nov 2026). The ledger never stores it. Its turnout section shows the horse's value, and a ledger write of
turnout.turnout_schedule is written to the horse record through turnout_plans.check_horse_record, which is the same
rule, gate and owner notice as the horse page. The ledger's turnout.schedule entries (times, labels, paddocks)
stay ledger detail.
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
# Each turnout.schedule slot may name a paddock: a location too (lead, 3 Nov 2026), so a write that adds, changes or
# removes a slot's paddock is gated like the location fields. Slot times, labels and durations are the barn's
# operational detail and are not.
SLOT_PADDOCKS = "turnout.schedule.paddock"
SLOT_LABEL = "turnout paddock"
_registered = False


def enabled() -> bool:
    from core import turnout_approvals  # read when used: harnesses stub core modules
    return turnout_approvals.enabled()


def _value_at(profile: Optional[Mapping[str, Any]], path: str) -> Any:
    section, _, key = path.partition(".")
    body = (profile or {}).get(section)
    return body.get(key) if isinstance(body, Mapping) else None


def _slot_paddocks(profile: Optional[Mapping[str, Any]]) -> List[str]:
    """The paddocks the turnout schedule's slots name, in a stable order (reordering slots is not a location change)."""
    slots = _value_at(profile, "turnout.schedule")
    if not isinstance(slots, list):
        return []
    return sorted(str(slot.get("paddock")).strip() for slot in slots
                  if isinstance(slot, Mapping) and slot.get("paddock") not in (None, ""))


def changed_paths(before: Optional[Mapping[str, Any]], after: Optional[Mapping[str, Any]]) -> List[str]:
    """The governed turnout paths a ledger write changes (a value resent unchanged is not a change), with
    SLOT_PADDOCKS when the paddocks the schedule's slots name change."""
    paths = [p for p in LABELS if _value_at(before, p) != _value_at(after, p)]
    if _slot_paddocks(before) != _slot_paddocks(after):
        paths.append(SLOT_PADDOCKS)
    return paths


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
                                     what=" and ".join(LABELS.get(p, SLOT_LABEL) for p in paths))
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


_SENSITIVITY = {"turnout": "operational", "stall_bedding": "staff_only"}


async def _apply(db, barn_id: str, horse: Mapping[str, Any], field: str, base: Any, value: Any) -> bool:
    """Write the value only if the ledger still holds what the request saw. A horse with no ledger yet gets one; a
    section stored as something other than an object (no field path can reach into it) is replaced by one."""
    import uuid
    from pymongo.errors import DuplicateKeyError
    path = FIELDS[field]
    section, _, key = path.partition(".")
    now = datetime.now(timezone.utc).isoformat()
    profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0, section: 1})
    if profile is None:
        if base is not None:
            return False
        try:
            await db.horse_care_profiles.insert_one({"id": f"hcp_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"],
                                                     "barn_id": barn_id, section: {key: value},
                                                     "created_at": now, "updated_at": now})
        except DuplicateKeyError:
            return False   # another writer made the ledger first: ask again
    elif section in profile and not isinstance(profile[section], Mapping):
        if base is not None:
            return False
        done = await db.horse_care_profiles.update_one(
            {"horse_id": horse["id"], section: profile[section]},
            {"$set": {section: {key: value}, "updated_at": now, "barn_id": barn_id}})
        if not done.matched_count:
            return False
    else:
        done = await db.horse_care_profiles.update_one(
            {"horse_id": horse["id"], path: base}, {"$set": {path: value, "updated_at": now, "barn_id": barn_id}})
        if not done.matched_count:
            return False
    # The ledger's own audit row (field path only, as horse_ledger._emit_audit writes): an approved request.
    await db.horse_ledger_audit.insert_one({
        "id": f"hla_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"], "barn_id": barn_id, "ts": now,
        "actor_user_id": None, "actor_role": "turnout_request", "section": section, "action": "turnout_request_applied",
        "field_paths": [path], "sensitivity": _SENSITIVITY.get(section, "staff_only"), "owner_visible_eligible": False})
    from core import care_instruction_reviews as cir   # FF-08-R005: a changed location is a material change
    await cir.after_write(db, horse=dict(horse), actor={}, source="turnout_request", source_id=None,
                          paths=[path], reason=f"Approved turnout request: {LABELS[path]}")
    return True


# --- the turnout schedule: the horse record's, never the ledger's ----------------------

SCHEDULE_KEY = "turnout_schedule"
SCHEDULES = ("day", "night")
_MISSING = object()


def clean_schedule(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    if value not in SCHEDULES:
        raise HTTPException(422, "turnout_schedule is day or night.")
    return value


def split_schedule(updates: Dict[str, Dict[str, Any]]):
    """Take turnout.turnout_schedule out of a ledger write: (the write without it, the value or _MISSING). A turnout
    section left empty is dropped, so a section replace never clears the rest of the turnout section."""
    turnout = updates.get("turnout")
    if not isinstance(turnout, dict) or SCHEDULE_KEY not in turnout:
        return updates, _MISSING
    rest = {k: v for k, v in turnout.items() if k != SCHEDULE_KEY}
    out = {s: b for s, b in updates.items() if s != "turnout"}
    if rest:
        out["turnout"] = rest
    return out, clean_schedule(turnout[SCHEDULE_KEY])


def schedule_given(value: Any) -> bool:
    return value is not _MISSING


async def check_schedule(db, user: Mapping[str, Any], horse: Mapping[str, Any], value: Any,
                         plan_only: bool = False) -> bool:
    """Before the write: refuse a schedule change this person may not make (the horse page's rule; a plan-only
    writer changes turnout group and location, not the schedule). True when the write will change the horse's
    schedule."""
    if not schedule_given(value) or value == horse.get(SCHEDULE_KEY):
        return False
    if plan_only:
        raise HTTPException(403, {"code": "plan_fields_only",
                                  "message": "Ask a barn manager to change this horse's turnout schedule."})
    from core import turnout_plans
    await turnout_plans.check_horse_record(db, dict(user), horse["barn_id"], dict(horse), {SCHEDULE_KEY: value})
    return True


async def write_schedule(db, horse: Mapping[str, Any], value: Any) -> None:
    """After the ledger write: set the horse record's schedule (the one source of truth), as the horse page does
    (its profile version moves too)."""
    from core import horse_profile_writes
    await horse_profile_writes.legacy_write(db, {"id": horse["id"], "barn_id": horse["barn_id"]},
                                            {SCHEDULE_KEY: value, "updated_at": datetime.now(timezone.utc).isoformat()})


def with_schedule(turnout: Optional[Mapping[str, Any]], horse: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The ledger's turnout section as read: its own fields plus the horse record's schedule."""
    value = horse.get(SCHEDULE_KEY)
    if value in (None, ""):
        return dict(turnout) if isinstance(turnout, Mapping) else turnout
    return {**(dict(turnout) if isinstance(turnout, Mapping) else {}), SCHEDULE_KEY: value}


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
