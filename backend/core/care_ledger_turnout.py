"""The Care Ledger's turnout and living-location fields under C72 (Facilities #992/#997, core/turnout_approvals).

Everything here runs only while turnout_approvals.enabled() (FACILITY_FEATURES=turnout_plans and trainer_authority).
Off, the ledger stores, shows and writes its turnout and stall fields exactly as before, and nothing here changes them.

On (lead rulings, 3 Nov 2026):

* One source of truth. The horse record holds the turnout group, the stall and the turnout time (day or night):
  the ledger's turnout.turnout_group, stall_bedding.stall_number and turnout.turnout_schedule show the horse record's
  values and a ledger save writes them to the horse record; the ledger keeps no copy. Where a ledger made before the
  switch still holds one, it is shown only when the horse record has none; where both hold different values the horse
  record wins and the ledger's old value is shown beside it ("Care Ledger had: ...", LEDGER_HAD) until a save of that
  field, which clears the ledger's copy.
* The ledger's own location facts stay on the ledger: turnout.pasture_paddock_assignment, and the paddock a
  turnout.schedule slot names. Slot times, labels and durations are the barn's operational detail and are not gated.
* Every governed change of a save, horse-record fields and ledger location together, goes through one
  turnout_approvals.gate call (location: the barn's or a trainer's decision, never the owner's; time: the owner's say,
  or the barn's under the owner's standing care authority, founder 11:33Z), so the owner side gets one notice per save
  listing them all (send_owner_notices, from the writing route after the write).
* A trainer asks for a paddock change with a turnout request on the "care_ledger" target (pasture_paddock_assignment,
  a location field); the horse-record fields are requested on the horse target, as on the horse page.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from fastapi import HTTPException

TARGET = "care_ledger"
# Ledger path -> the horse record's field (the one source of truth while C72 is on).
HORSE_FIELDS: Mapping[str, str] = {
    "turnout.turnout_group": "turnout_group",
    "stall_bedding.stall_number": "stall",
    "turnout.turnout_schedule": "turnout_schedule",
}
TIME_FIELDS = frozenset({"turnout_schedule"})
SCHEDULES = ("day", "night")
# The ledger's own location facts.
PADDOCK = "turnout.pasture_paddock_assignment"
SLOT_PADDOCKS = "turnout.schedule.paddock"
LABELS: Mapping[str, str] = {
    "turnout_group": "turnout group", "stall": "stall", "turnout_schedule": "turnout time",
    PADDOCK: "turnout location", SLOT_PADDOCKS: "turnout paddock",
}
LEDGER_HAD = "ledger_had"   # the read-only note on a field whose old ledger copy differs from the horse record
_registered = False


def enabled() -> bool:
    from core import turnout_approvals  # read when used: harnesses stub core modules
    return turnout_approvals.enabled()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _value_at(profile: Optional[Mapping[str, Any]], path: str) -> Any:
    section, _, key = path.partition(".")
    body = (profile or {}).get(section)
    return body.get(key) if isinstance(body, Mapping) else None


def _blank(value: Any) -> bool:
    return value in (None, "")


def _same_barn(horse: Mapping[str, Any], ledger_barn_id: Any) -> bool:
    """A ledger written at another barn says nothing about the horse here: a move clears the horse record's stall and
    turnout group on arrival, and the old barn's copies must not come back as this barn's (review A, 3 Nov)."""
    return ledger_barn_id in (None, "") or ledger_barn_id == horse.get("barn_id")


# --- writes ------------------------------------------------------------------------

def _clean_horse_value(field: str, value: Any) -> Any:
    if _blank(value):
        return None
    if field == "turnout_schedule":
        if value not in SCHEDULES:
            raise HTTPException(422, "turnout_schedule is day or night.")
        return value
    if not isinstance(value, str) or len(value) > 200:
        raise HTTPException(422, f"{LABELS[field]} is a short text.")
    return value.strip() or None


def split_horse_fields(updates: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """With C72 on, take the horse record's fields out of a ledger write: (the write without them, {horse field:
    value}). A section that held only those fields is dropped, so a section replace never clears the rest of it. Off,
    the write is returned whole and nothing is taken out."""
    if not enabled():
        if isinstance(updates.get("turnout"), dict) and "turnout_schedule" in updates["turnout"]:
            raise HTTPException(422, "Field turnout.turnout_schedule not editable.")   # the horse record's, with C72 on
        return updates, {}
    taken: Dict[str, Any] = {}
    out: Dict[str, Dict[str, Any]] = {}
    for section, body in updates.items():
        if not isinstance(body, dict):
            out[section] = body
            continue
        rest = {}
        for key, value in body.items():
            path = f"{section}.{key}"
            if path in HORSE_FIELDS:
                taken[HORSE_FIELDS[path]] = _clean_horse_value(HORSE_FIELDS[path], value)
            elif key != LEDGER_HAD:   # the read-only note never comes back as data
                rest[key] = value
        if rest or len(rest) == len(body):
            out[section] = rest
    return out, taken


def _moves(horse: Mapping[str, Any], taken: Mapping[str, Any], profile: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Fields the horse record has no value for, sent back as the ledger's own old copy (the value the ledger showed):
    the value moves to the horse record as it is. Nothing about the horse changed, so no gate, notice, review or
    audit row follows."""
    out = {}
    if not _same_barn(horse, (profile or {}).get("barn_id")):
        return out
    for path, field in HORSE_FIELDS.items():
        value, stored = taken.get(field), _value_at(profile, path)
        if field in taken and _blank(horse.get(field)) and not _blank(value) and isinstance(stored, str) \
                and stored.strip() == value:
            out[field] = value
    return out


def horse_changes(horse: Mapping[str, Any], taken: Mapping[str, Any], plan_only: bool = False,
                  profile: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The horse-record fields this save really changes (the ledger's old copy resent as shown is a move, not a
    change). A plan-only writer changes none of them (they are the barn's turnout facts, set as on the horse page)."""
    moved = _moves(horse, taken, profile)
    changed = {f: v for f, v in taken.items() if v != horse.get(f) and f not in moved}
    if changed and plan_only:
        raise HTTPException(403, {"code": "plan_fields_only",
                                  "message": "Ask a barn manager to change this horse's turnout group, stall or time."})
    return changed


def _slot_paddocks(profile: Optional[Mapping[str, Any]]) -> List[str]:
    slots = _value_at(profile, "turnout.schedule")
    if not isinstance(slots, list):
        return []
    return sorted(str(s.get("paddock")).strip() for s in slots if isinstance(s, Mapping) and not _blank(s.get("paddock")))


def ledger_location_changes(before: Optional[Mapping[str, Any]], after: Optional[Mapping[str, Any]]) -> List[str]:
    paths = [PADDOCK] if _value_at(before, PADDOCK) != _value_at(after, PADDOCK) else []
    if _slot_paddocks(before) != _slot_paddocks(after):
        paths.append(SLOT_PADDOCKS)
    return paths


async def gate_save(db, user: Mapping[str, Any], horse: Mapping[str, Any], before: Optional[Mapping[str, Any]],
                    after: Optional[Mapping[str, Any]], changes: Mapping[str, Any]) -> List[str]:
    """One gate call for every governed change of this save (after the writer's own role check): refused, or allowed
    with one owner notice stashed for the route to send after the write. Returns the changed keys."""
    if not enabled():
        return []
    keys = sorted(changes) + ledger_location_changes(before, after)
    if keys:
        from core import turnout_approvals
        await turnout_approvals.gate(db, dict(user), horse["barn_id"], {horse["id"]}, names_given=True,
                                     time_change=any(k in TIME_FIELDS for k in keys),
                                     what=" and ".join(LABELS[k] for k in keys))
    return keys


def _copy_paths(fields: Iterable[str]) -> List[str]:
    return [p for p, f in HORSE_FIELDS.items() if f in set(fields) and p != "turnout.turnout_schedule"]


async def write_horse_fields(db, horse: Mapping[str, Any], changes: Mapping[str, Any], taken: Mapping[str, Any],
                             profile: Optional[Mapping[str, Any]] = None) -> None:
    """After the ledger write: the horse record's fields (as the horse page writes them, its version moving too), the
    values moved from the ledger's old copy (profile: the ledger as read before the write), and the ledger's old
    copies of every field the save sent cleared, so the horse record is the only place they live."""
    sets = {**_moves(horse, taken, profile), **changes}
    if sets:
        from core import horse_profile_writes
        await horse_profile_writes.legacy_write(db, {"id": horse["id"], "barn_id": horse["barn_id"]},
                                                {**sets, "updated_at": _now()})
    paths = _copy_paths(taken)
    if paths:
        await db.horse_care_profiles.update_one({"horse_id": horse["id"]}, {"$unset": {p: "" for p in paths}})


async def send_notices(db) -> None:
    if enabled():
        from core import turnout_approvals
        await turnout_approvals.send_owner_notices(db)


# --- reads -------------------------------------------------------------------------

def project(section: str, body: Any, horse: Mapping[str, Any], show_had: bool = False,
            ledger_barn_id: Any = None) -> Any:
    """The ledger section as read with C72 on: the horse record's fields in place of the ledger's, the ledger's own
    copy only where the horse record has none, and (show_had: barn management's reads only) the ledger's differing
    old value under LEDGER_HAD. Every other reader gets the section without the note. A ledger written at another
    barn (ledger_barn_id) gives no fallback."""
    if not enabled():
        return body
    mine = {p.partition(".")[2]: f for p, f in HORSE_FIELDS.items() if p.startswith(section + ".")}
    if not mine:
        return body
    out = dict(body) if isinstance(body, Mapping) else {}
    here = _same_barn(horse, ledger_barn_id)
    had = {}
    for key, field in mine.items():
        stored, canonical = out.get(key), horse.get(field)
        if not _blank(canonical):
            out[key] = canonical
            if not _blank(stored) and stored != canonical:
                had[key] = stored
        elif _blank(stored) or not here:
            out.pop(key, None)
    out.pop(LEDGER_HAD, None)
    if had and show_had:
        out[LEDGER_HAD] = had
    if out:
        return out
    return None if isinstance(body, Mapping) or body is None else body


# --- the request target (the ledger's own location: the paddock assignment) ----------

def _clean(field: str, value: Any) -> Any:
    if _blank(value):
        return None
    if not isinstance(value, str) or len(value) > 200:
        raise HTTPException(422, "turnout location is a short text.")
    return value.strip() or None


async def _read(db, barn_id: str, horse: Mapping[str, Any], field: str) -> Any:
    profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0})
    return _value_at(profile, PADDOCK)


async def _apply(db, barn_id: str, horse: Mapping[str, Any], field: str, base: Any, value: Any) -> bool:
    """Write the paddock only if the ledger still holds what the request saw. A horse with no ledger yet gets one; a
    turnout section stored as something other than an object is replaced by one."""
    import uuid
    from pymongo.errors import DuplicateKeyError
    section, _, key = PADDOCK.partition(".")
    now = _now()
    profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0, section: 1})
    if profile is None:
        if base is not None:
            return False
        try:
            await db.horse_care_profiles.insert_one({"id": f"hcp_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"],
                                                     "barn_id": barn_id, section: {key: value},
                                                     "created_at": now, "updated_at": now})
        except DuplicateKeyError:
            return False
    elif section in profile and not isinstance(profile[section], Mapping):
        if base is not None:
            return False
        done = await db.horse_care_profiles.update_one({"horse_id": horse["id"], section: profile[section]},
                                                       {"$set": {section: {key: value}, "updated_at": now, "barn_id": barn_id}})
        if not done.matched_count:
            return False
    else:
        done = await db.horse_care_profiles.update_one({"horse_id": horse["id"], PADDOCK: base},
                                                       {"$set": {PADDOCK: value, "updated_at": now, "barn_id": barn_id}})
        if not done.matched_count:
            return False
    await db.horse_ledger_audit.insert_one({
        "id": f"hla_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"], "barn_id": barn_id, "ts": now,
        "actor_user_id": None, "actor_role": "turnout_request", "section": section, "action": "turnout_request_applied",
        "field_paths": [PADDOCK], "sensitivity": "operational", "owner_visible_eligible": False})
    from core import care_instruction_reviews as cir   # FF-08-R005: a changed location is a material change
    await cir.after_write(db, horse=dict(horse), actor={}, source="turnout_request", source_id=None,
                          paths=[PADDOCK], reason="Approved turnout request: turnout location")
    return True


def register() -> None:
    """Add the ledger's own location field to the turnout request store (idempotent)."""
    global _registered
    if _registered:
        return
    from core import turnout_approvals
    turnout_approvals.register_target(TARGET, fields=("pasture_paddock_assignment",),
                                      location_fields=("pasture_paddock_assignment",),
                                      clean=_clean, read=_read, apply=_apply)
    turnout_approvals.FIELD_LABELS.setdefault("pasture_paddock_assignment", "Turnout location")
    _registered = True


def governed_paths() -> Iterable[str]:
    return tuple(HORSE_FIELDS) + (PADDOCK, SLOT_PADDOCKS)
