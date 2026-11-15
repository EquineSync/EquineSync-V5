"""The Care Ledger's turnout and living-location fields under C72 (Facilities #992/#997, core/turnout_approvals).

Everything here runs only while turnout_approvals.enabled() (FACILITY_FEATURES=turnout_plans and trainer_authority).
Off, the ledger stores, shows and writes its turnout and stall fields exactly as before, and nothing here changes them.

On (lead rulings, 3 Nov 2026):

* One source of truth. The horse record holds the turnout group, the stall and the turnout time (day or night):
  the ledger's turnout.turnout_group, stall_bedding.stall_number and turnout.turnout_schedule show the horse record's
  values and a ledger save writes them to the horse record; the ledger keeps no copy. A ledger made before the switch
  is migrated once at switch-on (migrate_ledger_copies, scripts/migrate_c72_ledger_turnout.py; lead, 3 Nov): its copy
  goes to the horse record where that is blank, and is otherwise dropped, a differing old value kept as a note
  ("Care Ledger had: ...", LEDGER_HAD, barn management's to see) until a save of that field clears it. Nothing reads
  a ledger copy after that, so no save can bring an old value back over a horse record that was cleared.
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

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from fastapi import HTTPException

logger = logging.getLogger(__name__)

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
NOTE_BARN = "_barn_id"      # inside the note: the barn it was made at (a move never carries it to the next barn)
NOTE_HORSE = "_horse"       # inside the note: {key: the horse record's value when the note was made}; once any writer
                            # changes the field (here, the horse page, an approved request), the note is not shown
NOTE_MADE = "_made_at"      # inside the note: when it was made; a horse moved since never shows it (#1024 review)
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
    turnout group on arrival (core/horse_moves), and the old barn's values are neither taken nor noted."""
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


def horse_changes(horse: Mapping[str, Any], taken: Mapping[str, Any], plan_only: bool = False) -> Dict[str, Any]:
    """The horse-record fields this save really changes. A plan-only writer changes none of them (they are the barn's
    turnout facts, set as on the horse page)."""
    changed = {f: v for f, v in taken.items() if _norm(v) != _norm(horse.get(f))}   # blank is blank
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


async def write_horse_fields(db, horse: Mapping[str, Any], changes: Mapping[str, Any], taken: Mapping[str, Any]) -> None:
    """After the ledger write: the horse record's fields (as the horse page writes them, its version moving too); for
    every field the save sent, any ledger copy cleared, so the horse record is the only place they live; and for every
    field whose value changed, its "Care Ledger had" note cleared (lead, 3 Nov: a resent value keeps the note)."""
    if changes:
        from core import horse_profile_writes
        await horse_profile_writes.legacy_write(db, {"id": horse["id"], "barn_id": horse["barn_id"]},
                                                {**changes, "updated_at": _now()})
    paths = _copy_paths(taken)
    if paths:
        await db.horse_care_profiles.update_one({"horse_id": horse["id"]}, {"$unset": {p: "" for p in paths}})
    await _clear_notes(db, horse, _copy_paths(changes))


async def _clear_notes(db, horse: Mapping[str, Any], paths: Iterable[str]) -> bool:
    """Clear the "Care Ledger had" note of each path (section.key), with the horse value it was made against; a note
    left with only its stamps (whatever barn) goes too. Returns whether anything was cleared."""
    paths = list(paths)
    if not paths:
        return False
    notes = [f"{p.partition('.')[0]}.{LEDGER_HAD}.{p.partition('.')[2]}" for p in paths]
    stamps = [f"{p.partition('.')[0]}.{LEDGER_HAD}.{NOTE_HORSE}.{p.partition('.')[2]}" for p in paths]
    done = await db.horse_care_profiles.update_one(
        {"horse_id": horse["id"], "$or": [{n: {"$exists": True}} for n in notes]},
        {"$unset": {n: "" for n in notes + stamps}})
    profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0, **{
        f"{p.partition('.')[0]}.{LEDGER_HAD}": 1 for p in paths}}) or {}
    for section in {p.partition(".")[0] for p in paths}:
        note = (profile.get(section) or {}).get(LEDGER_HAD) if isinstance(profile.get(section), Mapping) else None
        if isinstance(note, Mapping) and not [k for k in note if not str(k).startswith("_")]:
            await db.horse_care_profiles.update_one({"horse_id": horse["id"], f"{section}.{LEDGER_HAD}": note},
                                                    {"$unset": {f"{section}.{LEDGER_HAD}": ""}})
    return bool(done.modified_count)


def _norm(value: Any) -> Any:
    return None if _blank(value) else value


async def horse_record_written(db, horse_id: str, before: Mapping[str, Any], updates: Mapping[str, Any]) -> None:
    """After a write to the horse record outside the Care Ledger (the horse page, an approved turnout request): the
    "Care Ledger had" note of a stall or turnout group whose value changed is cleared for good, so the value coming
    back later never shows it again (lead, 3 Nov). A value written unchanged keeps its note, as in the ledger. On or
    off C72: a note is never shown off, and one cleared stays cleared."""
    changed = [f for f in ("turnout_group", "stall") if f in updates and _norm(updates[f]) != _norm(before.get(f))]
    if not changed:
        return
    try:   # the write it follows has happened: a failure here is logged, never the write's failure
        await _clear_notes(db, {"id": horse_id, "barn_id": before.get("barn_id")}, _copy_paths(changed))
    except Exception as ex:
        logger.warning("Care Ledger had note not cleared after a horse-record write (%s)", type(ex).__name__)


async def horse_moved(db, horse_id: str) -> None:
    """A horse that moves leaves its "Care Ledger had" notes behind: they describe the barn it left, and a move clears
    its stall and turnout group on arrival (lead, 3 Nov; a move back never brings them back)."""
    try:   # never the move's failure: a note made before the move is not shown anyway (NOTE_MADE)
        sections = sorted({p.partition(".")[0] for p in _copy_paths(HORSE_FIELDS.values())})
        profile = await db.horse_care_profiles.find_one({"horse_id": horse_id}, {"_id": 0, **{s: 1 for s in sections}}) or {}
        for section in sections:
            body = profile.get(section)
            if isinstance(body, Mapping) and LEDGER_HAD in body:   # guarded on the section as read: a save meanwhile stands
                await db.horse_care_profiles.update_one(
                    {"horse_id": horse_id, section: body},
                    {"$set": {section: {k: v for k, v in body.items() if k != LEDGER_HAD}}})
    except Exception as ex:
        logger.warning("Care Ledger had notes not cleared after a move (%s)", type(ex).__name__)


def _note_shown(note: Any, key: str, field: str, horse: Mapping[str, Any], ledger_barn_id: Any) -> bool:
    """A note on this field is shown (and so can be dismissed) only: at the barn it was made at, on a ledger written
    there, while the horse record still holds the value it held when the note was made, and while the note says
    something different from it."""
    if not isinstance(note, Mapping) or _blank(note.get(key)):
        return False
    made_against = note.get(NOTE_HORSE)
    moved_at = horse.get("moved_at")
    if moved_at and str(note.get(NOTE_MADE) or "") < str(moved_at):   # made before the horse's last move
        return False
    return (note.get(NOTE_BARN) == horse.get("barn_id") and _same_barn(horse, ledger_barn_id)
            and isinstance(made_against, Mapping) and key in made_against
            and _norm(horse.get(field)) == _norm(made_against[key]) and note[key] != horse.get(field))


async def dismiss_note(db, horse: Mapping[str, Any], section: str, key: str) -> bool:
    """Barn management dismisses a "Care Ledger had" note (lead, 3 Nov), with C72 on, at the horse's own barn: the
    note is shown nowhere else, so nowhere else is it dismissed. A note already gone is not an error. Returns whether
    a note was removed."""
    path = f"{section}.{key}"
    if path not in HORSE_FIELDS or path not in _copy_paths(HORSE_FIELDS.values()):
        raise HTTPException(422, "Only a turnout group or stall note can be dismissed.")
    profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0, "barn_id": 1, section: 1})
    note = ((profile or {}).get(section) or {}).get(LEDGER_HAD) if isinstance((profile or {}).get(section), Mapping) else None
    if not _note_shown(note, key, HORSE_FIELDS[path], horse, (profile or {}).get("barn_id")):
        return False
    return await _clear_notes(db, horse, [path])


def carry_notes(written: Dict[str, Any], existing: Optional[Mapping[str, Any]], changes: Mapping[str, Any]) -> Dict[str, Any]:
    """A section saved whole replaces the stored one; keep its "Care Ledger had" note, less the fields whose value
    this save changes (horse_changes, against the value before the save: the drawer resends every shown field, and a
    resent value keeps the note; lead, 3 Nov). On or off: with C72 off nothing changes here and the note waits,
    unseen, for C72."""
    out = dict(written)
    for section, body in written.items():
        note = ((existing or {}).get(section) or {}).get(LEDGER_HAD) if isinstance((existing or {}).get(section), Mapping) else None
        if not isinstance(body, Mapping) or not isinstance(note, Mapping):
            continue
        gone = {k for k in note if not str(k).startswith("_") and HORSE_FIELDS.get(f"{section}.{k}") in changes}
        keep = {k: v for k, v in note.items() if k not in gone}
        if isinstance(keep.get(NOTE_HORSE), Mapping):
            keep[NOTE_HORSE] = {k: v for k, v in keep[NOTE_HORSE].items() if k not in gone}
        if [k for k in keep if not str(k).startswith("_")]:
            out[section] = {**body, LEDGER_HAD: keep}
    return out


async def send_notices(db) -> None:
    if enabled():
        from core import turnout_approvals
        await turnout_approvals.send_owner_notices(db)


# --- reads -------------------------------------------------------------------------

def project(section: str, body: Any, horse: Mapping[str, Any], show_had: bool = False,
            ledger_barn_id: Any = None) -> Any:
    """The ledger section as read with C72 on: the horse record's fields in place of the ledger's (a ledger copy is
    never shown, the horse record having none or not), and (show_had: barn management's reads only) the migration's
    "Care Ledger had" note under LEDGER_HAD. Every other reader, and a ledger written at another barn
    (ledger_barn_id), gets the section without the note. Off, the section is as stored, the note never shown (the
    migration runs just before C72 is switched on, and C72 can be switched off again)."""
    if not enabled():
        if isinstance(body, Mapping) and LEDGER_HAD in body:
            rest = {k: v for k, v in body.items() if k != LEDGER_HAD}
            return rest or None
        return body
    mine = {p.partition(".")[2]: f for p, f in HORSE_FIELDS.items() if p.startswith(section + ".")}
    if not mine:
        return body
    out = dict(body) if isinstance(body, Mapping) else {}
    for key, field in mine.items():
        canonical = horse.get(field)
        if _blank(canonical):
            out.pop(key, None)
        else:
            out[key] = canonical
    note = out.pop(LEDGER_HAD, None)
    note = note if isinstance(note, Mapping) else {}
    had = {k: note[k] for k in mine if _note_shown(note, k, mine[k], horse, ledger_barn_id)}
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


class _NotApplied(Exception):
    """Inside _apply's transaction: the ledger moved on or the horse was merged, so nothing is committed."""


async def _read(db, barn_id: str, horse: Mapping[str, Any], field: str) -> Any:
    profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0})
    return _value_at(profile, PADDOCK)


async def _apply(db, barn_id: str, horse: Mapping[str, Any], field: str, base: Any, value: Any) -> bool:
    """Write the paddock only if the ledger still holds what the request saw, and never on a profile merged since
    decide() checked it (FF-06-R005). The ledger is a different document from the horse, so a condition on it can't see
    a merge: the profile write, its audit row and a conditional write on the horse (horse_scope.hold_unmerged) commit
    together, and a merge committing at any point leaves nothing written. A horse with no ledger yet gets one; a
    turnout section stored as something other than an object is replaced by one."""
    import uuid
    from pymongo.errors import DuplicateKeyError
    from core import horse_scope
    section, _, key = PADDOCK.partition(".")

    async def write(session):
        now = _now()
        profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0, section: 1}, session=session)
        if profile is None:
            if base is not None:
                raise _NotApplied()
            await db.horse_care_profiles.insert_one({"id": f"hcp_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"],
                                                     "barn_id": barn_id, section: {key: value},
                                                     "created_at": now, "updated_at": now}, session=session)
        elif section in profile and not isinstance(profile[section], Mapping):
            if base is not None:
                raise _NotApplied()
            done = await db.horse_care_profiles.update_one({"horse_id": horse["id"], section: profile[section]},
                                                           {"$set": {section: {key: value}, "updated_at": now, "barn_id": barn_id}},
                                                           session=session)
            if not done.matched_count:
                raise _NotApplied()
        else:
            done = await db.horse_care_profiles.update_one({"horse_id": horse["id"], PADDOCK: base},
                                                           {"$set": {PADDOCK: value, "updated_at": now, "barn_id": barn_id}},
                                                           session=session)
            if not done.matched_count:
                raise _NotApplied()
        await db.horse_ledger_audit.insert_one({
            "id": f"hla_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"], "barn_id": barn_id, "ts": now,
            "actor_user_id": None, "actor_role": "turnout_request", "section": section, "action": "turnout_request_applied",
            "field_paths": [PADDOCK], "sensitivity": "operational", "owner_visible_eligible": False}, session=session)
        if not await horse_scope.hold_unmerged(db, horse["id"], session=session):   # last: after every other write
            raise _NotApplied()
    try:
        await horse_scope.in_transaction(db, write)
    except (_NotApplied, DuplicateKeyError):   # decide() reopens the request and says why (merged, or changed)
        return False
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


# --- the one-off switch-on migration (lead, 3 Nov; run by scripts/migrate_c72_ledger_turnout.py) ----------------

JOURNAL = "care_ledger_c72_migration"   # one row per horse and ledger path the migration has dealt with
MIGRATION_COUNTS = ("rows", "taken", "same", "noted", "moved_noted", "other_barn", "dealt_with_before", "odd_value",
                    "no_horse", "no_barn", "changed_since_read", "copy_changed_after_take", "horses_with_a_take",
                    "horses_told", "notices_failed")


def _clean_copy(field: str, stored: Any) -> Any:
    """The copy as the horse page would store it, or None for one it would not (not a short text): left alone."""
    try:
        value = _clean_horse_value(field, stored)
    except HTTPException:
        return None
    return value


async def _record_take(db, horse: Mapping[str, Any], path: str) -> None:
    """The take's audit row (one per horse and field, so a re-run finishing a take never writes a second) and its
    journal row, marked taken for the owner notice sweep."""
    section = path.partition(".")[0]
    await db.horse_ledger_audit.update_one({"id": f"hla_c72_{horse['id']}_{HORSE_FIELDS[path]}"}, {"$setOnInsert": {
        "id": f"hla_c72_{horse['id']}_{HORSE_FIELDS[path]}", "horse_id": horse["id"], "barn_id": horse["barn_id"],
        "ts": _now(), "actor_user_id": None, "actor_role": "c72_migration", "section": section,
        "action": "c72_ledger_copy_taken", "field_paths": [path], "sensitivity": "operational",
        "owner_visible_eligible": False}}, upsert=True)
    await db[JOURNAL].update_one({"horse_id": horse["id"], "path": path},
                                 {"$set": {"state": "taken", "taken_at": _now()}})


async def _tell_owners(db) -> Tuple[int, int]:
    """One notice per horse for every take not yet told, from the journal, so a run that stopped part-way still tells
    the owner side on the next one; the notice id is per horse and set of fields told, so nobody is told the same
    take twice and a take on a later run is a new notice."""
    from core import turnout_approvals
    by_horse: Dict[str, List[str]] = {}
    async for row in db[JOURNAL].find({"state": "taken", "told": {"$ne": True}}, {"_id": 0, "horse_id": 1, "path": 1}):
        by_horse.setdefault(row["horse_id"], []).append(row["path"])
    told = failed = 0
    for horse_id, paths in sorted(by_horse.items()):
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if horse and horse.get("barn_id"):
            fields = sorted({HORSE_FIELDS[p] for p in paths})
            what = " and ".join(LABELS[f] for f in fields)
            try:
                people = await turnout_approvals.owner_side_recipients(db, horse["barn_id"], horse)
            except Exception:   # this horse is told on the next run; the others now
                failed += 1
                continue
            # The id names what is told: a take on a later run (the run just after the switch) is a new notice.
            reached = await turnout_approvals._notify(
                db, people, event_id=f"c72-ledger-migration:{horse_id}:{'+'.join(fields)}",
                event_type="turnout.changed_by_facility",
                link=f"/horses/{horse_id}",
                title=f"{horse.get('name') or 'Your horse'}'s turnout details are now on its horse record",
                summary=f"The {what} shown in its Care Ledger {'are' if len(fields) > 1 else 'is'} now kept on its "
                        f"horse record. Nothing about its care changed.")
            if len(reached) < len(people):
                failed += 1
                continue   # someone's notice not written: tried again next run
            told += 1 if reached else 0
        await db[JOURNAL].update_many({"horse_id": horse_id, "path": {"$in": paths}}, {"$set": {"told": True}})
    return told, failed


async def _finish_stopped_takes(db, *, apply: bool, seen: set) -> Tuple[int, set]:
    """A take whose horse write landed before its run stopped, finished even where the ledger copy has gone since (so
    the main pass did not meet it): the horse holds the journalled value and has been written since the take began.
    One whose horse has been written since with another value is settled ("left"), so a later write of the same value
    by the barn is never claimed as the migration's. Paths the main pass dealt with (seen) are skipped. Returns
    (takes finished, their horses' ids)."""
    from core import horse_profile_writes
    finished, horses = 0, set()
    async for row in db[JOURNAL].find({"state": "taking"}, {"_id": 0}):
        horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0})
        field = HORSE_FIELDS.get(row.get("path"))
        if (row["horse_id"], row.get("path")) in seen or not horse or not field or _blank(horse.get("barn_id")) \
                or _blank(row.get("value")):
            continue
        if (horse.get(horse_profile_writes.VERSION_FIELD) or 0) <= (row.get("version_before") or 0):
            continue   # the horse write never landed: the main pass takes it when it meets the copy
        if horse.get(field) == row["value"]:
            finished += 1
            horses.add(horse["id"])
            if apply:
                await _record_take(db, horse, row["path"])
        elif apply:
            await db[JOURNAL].update_one({"horse_id": row["horse_id"], "path": row["path"], "state": "taking"},
                                         {"$set": {"state": "left"}})
    return finished, horses


async def migrate_ledger_copies(db, *, apply: bool) -> Dict[str, int]:
    """Move every pre-switch ledger copy of a horse-record field to where C72 keeps it. For a ledger copy at the horse's
    own barn: a blank horse field takes the copy (guarded, its version moving, one audit row per field, one owner
    notice per horse per run that takes); an equal one is dropped; a differing one is dropped and kept as the "Care
    Ledger had" note. A moved horse's copy is never taken (the move cleared those details, and a save at the new barn
    re-sends whatever its drawer showed, so nothing tells this barn's value from the old barn's): a blank or differing
    one becomes the note, for barn management to decide. A ledger still stamped with another barn has its copy
    dropped, neither taken nor noted. A copy the horse page would not store (not a short text) is left and counted.
    Every write is guarded on the value read; a change made meanwhile is left and counted.

    Each horse and path dealt with is journalled (JOURNAL), so a run that stopped part-way is finished by the next (the
    audit row and the owner notice included), and a path dealt with once is never taken again: a copy that turns up
    later (a save before the switch) becomes the note, never a value in a horse field cleared since. A journal row is
    written before its copy is dropped, so a drop that missed (the copy changed meanwhile) is noted on the next run.
    Running it again finds nothing to do and tells nobody twice. A dry run (apply False) only counts. Returns counts
    only: no ids, names or values."""
    from core import horse_profile_writes
    counts = {k: 0 for k in MIGRATION_COUNTS}
    seen: set = set()   # (horse, path) the main pass dealt with
    taking_horses: set = set()
    paths = _copy_paths(HORSE_FIELDS.values())
    query = {"$or": [{p: {"$nin": [None, ""]}} for p in paths]}
    async for profile in db.horse_care_profiles.find(query, {"_id": 0, "horse_id": 1, "barn_id": 1,
                                                           **{p.partition(".")[0]: 1 for p in paths}}):
        counts["rows"] += 1
        horse = await db.horses.find_one({"id": profile.get("horse_id")}, {"_id": 0})
        if not horse:
            counts["no_horse"] += 1
            continue
        if _blank(horse.get("barn_id")):
            counts["no_barn"] += 1
            continue
        journal = {r["path"]: r async for r in db[JOURNAL].find({"horse_id": horse["id"]}, {"_id": 0})}
        took = False
        for path in paths:
            stored = _value_at(profile, path)
            if _blank(stored):
                continue
            field = HORSE_FIELDS[path]
            section, _, key = path.partition(".")
            value = _clean_copy(field, stored)
            if value is None:
                counts["odd_value"] += 1
                continue
            seen.add((horse["id"], path))
            canonical = horse.get(field)
            here = _same_barn(horse, profile.get("barn_id"))
            moved = bool(horse.get("moved_at"))
            row = journal.get(path) or {}
            state = row.get("state")
            # A run stopped after its horse write: the horse holds the value that run took. One stopped before it may
            # take again only while nothing has written the horse since (a clear made meanwhile stands).
            finishing = state == "taking" and not _blank(canonical) and canonical == row.get("value")
            untouched = state == "taking" and (horse.get(horse_profile_writes.VERSION_FIELD) or 0) <= \
                (row.get("version_before") or 0)
            kind = ("other_barn" if not here else
                    "taken" if finishing or (_blank(canonical) and not moved and (state is None or untouched)) else
                    "dealt_with_before" if _blank(canonical) and state is not None else
                    "moved_noted" if moved and (_blank(canonical) or canonical != value) else
                    "same" if canonical == value else "noted")
            if not apply:
                counts[kind] += 1
                took = took or kind == "taken"
                continue
            entry = {"horse_id": horse["id"], "path": path}
            if kind == "taken" and not finishing:
                await db[JOURNAL].update_one(entry, {"$setOnInsert": {
                    **entry, "barn_id": horse["barn_id"], "state": "taking", "created_at": _now(),
                    "version_before": horse.get(horse_profile_writes.VERSION_FIELD) or 0}, "$set": {"value": value}},
                    upsert=True)
                done = await db.horses.update_one(
                    {"id": horse["id"], "barn_id": horse["barn_id"], "$or": [{field: None}, {field: ""}]},
                    {"$set": {field: value, "updated_at": _now()}, "$inc": {horse_profile_writes.VERSION_FIELD: 1}})
                if not done.matched_count:
                    await db[JOURNAL].update_one(entry, {"$set": {"state": "left"}})
                    counts["changed_since_read"] += 1
                    continue
            if kind == "taken":
                await _record_take(db, horse, path)
                took = True
            elif state in (None, "taking"):   # a "taking" whose horse field changed since is settled too
                await db[JOURNAL].update_one(entry, {"$setOnInsert": {**entry, "barn_id": horse["barn_id"],
                                                                      "created_at": _now()},
                                                     "$set": {"state": kind}}, upsert=True)
            change: Dict[str, Any] = {"$unset": {path: ""}}
            # Finishing a stopped take over a copy saved since: the horse keeps what was taken, the newer copy is noted.
            if kind in ("noted", "moved_noted", "dealt_with_before") or (finishing and value != row.get("value")):
                change["$set"] = {f"{section}.{LEDGER_HAD}.{key}": value,   # as the horse page would store it
                                  f"{section}.{LEDGER_HAD}.{NOTE_BARN}": horse["barn_id"],
                                  f"{section}.{LEDGER_HAD}.{NOTE_HORSE}.{key}": _norm(canonical),
                                  f"{section}.{LEDGER_HAD}.{NOTE_MADE}": _now()}
            done = await db.horse_care_profiles.update_one({"horse_id": horse["id"], path: stored}, change)
            counts[kind if done.matched_count else
                   "copy_changed_after_take" if kind == "taken" else "changed_since_read"] += 1
            if kind == "taken" and not done.matched_count:
                counts["taken"] += 1   # the horse took it; the newer copy is left for a re-run, which notes or drops it
        if took:
            taking_horses.add(horse["id"])
    finished, horses = await _finish_stopped_takes(db, apply=apply, seen=seen)
    counts["taken"] += finished
    counts["horses_with_a_take"] = len(taking_horses | horses)
    if apply:
        counts["horses_told"], counts["notices_failed"] = await _tell_owners(db)
    return counts
