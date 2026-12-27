"""Moving a horse to a new facility or a new trainer (FD-2026-10-05-49).

Horses move constantly. Until this module the only transfer was a change of
owner. Two moves are covered here, and the owner does not change in either:

**To a new facility.** Started by the horse's owner, or by the management or
a trainer of the barn it is leaving. The owner agrees if they did not start
it; the receiving barn accepts. On acceptance:

* the horse, its passport and its care profile go to the new barn, with
  barn-specific details (stall, turnout group, trainer, rider) cleared;
* its health history (medications, vet and farrier records, injuries,
  wellness checks) is *copied* to the new barn through a per-collection list
  of fields allowed to travel: staff names, costs and internal fields stay
  behind;
* the old barn keeps every record it wrote until its management deletes them;
* the owner's account follows the horse, unless they have another horse
  staying at the old barn or work there, in which case the account stays and
  the owner is told what that means;
* an owner left with no horse at the old barn, who does not work there, stops
  being a member of it (founder decision, 28 Oct 2026): their owner
  memberships there end, they are told, and the barn can invite them again.

**To a new trainer in the same barn.** Started by barn management, the owner,
the current trainer handing over, or the new trainer asking. The other side
agrees. Nothing is copied: the old trainer keeps their own session notes.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from core import transition_editor_commands as te

from core import barn_joining, barn_scope
from core import authorship
from core.account_memberships import (MEMBERSHIP_STATUS_ACTIVE, MEMBERSHIP_STATUS_ENDED, SOURCE_USERS_MIRROR,
                                      backfill_account_memberships_from_users, upsert_invite_membership)
from core.leasee_grants import may_write_as_owner, owner_guardians, refuse_a_minor
from core.retained_archive import not_archived

logger = logging.getLogger(__name__)
# Home roles whose account follows its last horse to the new barn.
ACCOUNT_FOLLOWS_ROLES = frozenset({"horse_owner", ""})
COLLECTION = "horse_move_requests"
KIND_FACILITY = "facility"
KIND_TRAINER = "trainer"
OPEN_STATUSES = ("awaiting_owner", "awaiting_destination", "awaiting_new_trainer", "awaiting_release")

# Barn-specific details that do not describe the horse and are cleared when it
# arrives somewhere new. An owner's removal of someone (FD-27) isn't one: it's about a person and goes with the horse.
_CLEARED_ON_ARRIVAL = ("stall", "turnout_group", "turnout_schedule", "trainer_id", "trainer_user_id", "trainer_name", "rider_id", "rider_name")
# What travels in each health record. Anything not named here stays behind.
CARRIED_FIELDS: Dict[str, tuple] = {
    "medications": ("name", "dosage", "route", "frequency", "start_date", "end_date", "prescribing_vet", "notes", "times"),
    "vet_records": ("type", "title", "date", "vet_name", "notes"),
    "farrier_history": ("date", "service", "service_type", "farrier_name", "notes", "next_visit_due"),
    "injuries": ("title", "description", "status", "severity", "start_date", "rehab_plan"),
    "wellness": ("appetite", "water_intake", "energy", "body_condition", "coat_quality", "notes", "status"),
}
# What the old barn's management may delete once the horse has gone: the
# records copied above, plus the barn's own working notes that never
# travelled. A trainer's session records are the trainer's, not the barn's:
# only that trainer removes them (`delete_own_training`), and a trainer never
# touches the barn's records.
RETAINED_COLLECTIONS = tuple(CARRIED_FIELDS) + ("horse_daily_check_logs", "horse_ledger_alerts", "feed_tasks")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _name(person: Optional[Dict[str, Any]]) -> Optional[str]:
    return (person or {}).get("full_name") or (person or {}).get("email")


def _owner_user_ids(horse: Dict[str, Any]) -> List[str]:
    ids = [horse.get("primary_owner_id") or horse.get("owner_id"), horse.get("owner_user_id")]
    ids += list(horse.get("secondary_owner_ids") or []) + list(horse.get("owner_user_ids") or [])
    out: List[str] = []
    for value in ids:
        if value and value not in out:
            out.append(value)
    return out


def _current_trainer_id(horse: Dict[str, Any]) -> Optional[str]:
    return horse.get("trainer_id") or horse.get("trainer_user_id")


async def _horse(db, horse_id: str) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


def _is_source_lead(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    return barn_scope.is_barn_lead(user) and user.get("barn_id") == horse.get("barn_id")


async def _owner_account(db, horse: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for uid in _owner_user_ids(horse):
        user = await db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0})
        if user:
            return user
    return None


async def require_schedule_releasable(db, horse_id: str, barn_id: Optional[str]) -> None:
    """Care W1: a meal template carrying a versioned care instruction is
    changed only by Care's revision writer, never released by a move. Until
    that writer exists, a move away from a barn holding one is refused
    before anything is written."""
    from core.care_instruction_versions import MARKER
    if barn_id and await db.task_templates.find_one(
            {"barn_id": barn_id, "active": True, "linked_horse_ids": horse_id, MARKER: {"$exists": True}},
            {"_id": 0, "id": 1}):
        raise HTTPException(409, {"code": "care_assignment_held",
                                  "message": "A versioned care instruction still schedules this horse's meals at "
                                             "this barn. It has to be changed before the horse can move."})


async def _no_open_move(db, horse_id: str) -> None:
    if await db[COLLECTION].find_one({"horse_id": horse_id, "status": {"$in": list(OPEN_STATUSES)}}, {"_id": 0, "id": 1}):
        raise HTTPException(409, "This horse already has a move waiting for an answer")


async def _guardians_of(db, horse: Dict[str, Any]) -> Dict[str, List[str]]:
    return {"owner_guardian_user_ids": await owner_guardians(db, _owner_user_ids(horse), horse.get("barn_id"))}


def _owner_side(row: Dict[str, Any]) -> List[str]:
    """The owners, and a minor owner's guardians, who act for them (founder C104). A write rechecks the link."""
    return [*(row.get("owner_user_ids") or []), *(row.get("owner_guardian_user_ids") or [])]


def _base(user, horse, kind: str, status: str, note: Optional[str]) -> Dict[str, Any]:
    now = _now()
    return {
        "id": f"hmv_{uuid.uuid4().hex[:24]}", "kind": kind, "status": status,
        "horse_id": horse["id"], "horse_name": horse.get("name"), "source_barn_id": horse.get("barn_id"),
        "owner_user_ids": _owner_user_ids(horse),
        "initiated_by_user_id": user.get("id"), "initiated_by_name": _name(user), "initiated_by_role": barn_scope.role_of(user),
        "note": (note or "").strip()[:500] or None, "created_at": now, "updated_at": now, "history": [
            {"at": now, "by_user_id": user.get("id"), "action": "started", "status": status}],
    }


# ---- starting a move -------------------------------------------------------

async def start_facility_move(db, user, *, horse_id: str, destination_barn_id: str, note: Optional[str],
                              transfer_id: Optional[str] = None) -> Dict[str, Any]:
    horse = await _horse(db, horse_id)
    owner = await may_write_as_owner(db, user, horse)
    if not owner and not _is_source_lead(user, horse):
        raise HTTPException(404, "Horse not found")
    if destination_barn_id == horse.get("barn_id"):
        raise HTTPException(422, "The horse is already at that barn")
    barn = await db.barns.find_one({"id": destination_barn_id}, {"_id": 0})
    if not barn_joining._is_real_barn(barn):
        raise HTTPException(404, "Barn not found")
    await require_schedule_releasable(db, horse_id, horse.get("barn_id"))
    await _no_open_move(db, horse_id)
    owner_account = await _owner_account(db, horse)
    # The owner agrees to every move of their horse. One with no account yet
    # cannot answer in the app, so the barn that holds their record acts.
    status = "awaiting_destination" if owner or not owner_account else "awaiting_owner"
    row = {**_base(user, horse, KIND_FACILITY, status, note), **await _guardians_of(db, horse),
           "destination_barn_id": destination_barn_id, "destination_barn_name": barn.get("name"),
           "owner_approved": bool(owner) or not owner_account}
    if transfer_id:
        # The physical stage of an ownership transfer (horse_transfer_continuity).
        row["transfer_id"] = transfer_id
    await te.reserve_creation(db, 'horse_open_move_claims', horse_id, row['id'], COLLECTION, {'completed','declined','cancelled'})
    if te.CURRENT.get():await te.update_one(db, 'horses', {'id':horse_id}, {'$set': {'last_move_request_id':row['id']}})
    await db[COLLECTION].insert_one(te.proven_row(dict(row), {"id":row["id"],"status":row["status"]}))
    await te.record_proof(db,user,{"id":row["id"],"status":row["status"]})
    return row


async def start_trainer_move(db, user, *, horse_id: str, new_trainer_user_id: str, note: Optional[str]) -> Dict[str, Any]:
    horse = await _horse(db, horse_id)
    barn_id = horse.get("barn_id")
    current = _current_trainer_id(horse)
    role = barn_scope.role_of(user)
    owner = await may_write_as_owner(db, user, horse)
    management = barn_scope.is_barn_management(user) and user.get("barn_id") == barn_id
    is_current = role == "trainer" and user.get("id") == current and user.get("barn_id") == barn_id
    asking = role == "trainer" and user.get("id") == new_trainer_user_id and user.get("barn_id") == barn_id
    if not (owner or management or is_current or asking):
        raise HTTPException(404, "Horse not found")
    if new_trainer_user_id == current:
        raise HTTPException(422, "That trainer already has this horse")
    from core.barn_members import members  # call time: harnesses stub core modules
    if new_trainer_user_id not in await members(db, barn_id, ("trainer",), only=[new_trainer_user_id]):
        raise HTTPException(404, "That trainer was not found at this horse's barn")
    new_trainer = await db.users.find_one({"id": new_trainer_user_id}, {"_id": 0, "id": 1, "full_name": 1, "email": 1})
    await _no_open_move(db, horse_id)
    # The new trainer asking needs the current trainer (or management) to
    # release the horse. Anyone else naming a new trainer needs that trainer
    # to accept.
    status = "awaiting_release" if asking and not (owner or management) else "awaiting_new_trainer"
    old = await db.users.find_one({"id": current}, {"_id": 0, "full_name": 1, "email": 1}) if current else None
    row = {**_base(user, horse, KIND_TRAINER, status, note), **await _guardians_of(db, horse),
           "from_trainer_user_id": current, "from_trainer_name": _name(old),
           "to_trainer_user_id": new_trainer_user_id, "to_trainer_name": _name(new_trainer)}
    await te.reserve_creation(db, 'horse_open_move_claims', horse_id, row['id'], COLLECTION, {'completed','declined','cancelled'})
    if te.CURRENT.get():await te.update_one(db, 'horses', {'id':horse_id}, {'$set': {'last_move_request_id':row['id']}})
    await db[COLLECTION].insert_one(te.proven_row(dict(row), {"id":row["id"],"status":row["status"]}))
    await te.record_proof(db,user,{"id":row["id"],"status":row["status"]})
    return row


async def trainers_for_horse(db, user, horse_id: str) -> List[Dict[str, Any]]:
    """The trainers at this horse's barn, for whoever may start a trainer move."""
    horse = await _horse(db, horse_id)
    here = user.get("barn_id") == horse.get("barn_id")
    if not (await may_write_as_owner(db, user, horse) or (here and barn_scope.is_barn_lead(user))):
        raise HTTPException(404, "Horse not found")
    from core.barn_members import member_ids  # call time: harnesses stub core modules
    trainer_ids = await member_ids(db, horse.get("barn_id"), ("trainer",))
    rows = await db.users.find({"id": {"$in": trainer_ids}}, {"_id": 0, "id": 1, "full_name": 1, "email": 1}).to_list(None)
    current = _current_trainer_id(horse)
    return [{"id": r["id"], "full_name": _name(r), "current": r["id"] == current} for r in rows if r.get("id")]


# ---- who may answer --------------------------------------------------------

def _may_answer(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    uid, status = user.get("id"), row.get("status")
    if status == "awaiting_owner":
        return uid in _owner_side(row)
    if status == "awaiting_destination":
        return barn_scope.is_barn_lead(user) and user.get("barn_id") == row.get("destination_barn_id")
    if status == "awaiting_new_trainer":
        return uid == row.get("to_trainer_user_id")
    if status == "awaiting_release":
        return uid == row.get("from_trainer_user_id") or (
            barn_scope.is_barn_management(user) and user.get("barn_id") == row.get("source_barn_id"))
    return False


def _is_party(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    uid = user.get("id")
    if uid in ([row.get("initiated_by_user_id"), row.get("from_trainer_user_id"), row.get("to_trainer_user_id")]
               + _owner_side(row)):
        return True
    return barn_scope.is_barn_lead(user) and user.get("barn_id") in (row.get("source_barn_id"), row.get("destination_barn_id"))


async def _guardian_stands(db, user, row: Dict[str, Any]) -> bool:
    """A move carries the guardians it started with, for sync reads. The link is read live, so one that has ended, or a
    minor who has come of age, leaves their guardian seeing and doing nothing."""
    uid = user.get("id")
    if uid not in (row.get("owner_guardian_user_ids") or []) or uid in (row.get("owner_user_ids") or []) or barn_scope.is_barn_lead(user):
        return True
    horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0})
    return bool(horse) and await may_write_as_owner(db, user, horse)


async def _load(db, user, move_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": move_id}, {"_id": 0})
    if not row or not _is_party(user, row) or not await _guardian_stands(db, user, row):
        raise HTTPException(404, "Move not found")
    if row.get('editor_effect_request_id') and row['editor_effect_request_id'] != te.CURRENT.get():
        raise HTTPException(409, 'A previous move action needs a verified outcome.')
    return row


async def _save(db, row: Dict[str, Any], user, action: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    now = _now()
    history = list(row.get("history") or []) + [{"at": now, "by_user_id": user.get("id"), "action": action,
                                                  "status": fields.get("status", row.get("status"))}]
    await te.update_one(db, COLLECTION, {"id": row["id"]}, te.proven_update({"$set": {**fields, "updated_at": now, "history": history}, "$unset": {"editor_effect_request_id": ""}}, {"id":row["id"],"status":fields.get("status",row.get("status"))}))
    saved=await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    await te.record_proof(db,user,{"id":row["id"],"status":saved["status"]})
    if saved.get("kind") == KIND_FACILITY and saved["status"] in ("completed", "declined", "cancelled"):
        from core import horse_transfer_continuity
        await horse_transfer_continuity.on_move_finished(db, saved)
    return saved


def _may_delete_own_training(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """A trainer who no longer has the horse may clear their own session
    records for it: the trainer it was handed on from, or a trainer of the
    barn it left."""
    uid = user.get("id")
    if row.get("status") != "completed" or barn_scope.role_of(user) != "trainer" or not uid:
        return False
    if uid in (row.get("training_deleted_by") or {}):
        return False
    if row.get("kind") == KIND_TRAINER:
        return uid == row.get("from_trainer_user_id")
    return user.get("barn_id") == row.get("source_barn_id")


def view(user: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "history"}
    out["can_answer"] = _may_answer(user, row)
    out["can_cancel"] = row.get("status") in OPEN_STATUSES and (
        user.get("id") == row.get("initiated_by_user_id") or user.get("id") in _owner_side(row))
    out["can_delete_own_training"] = _may_delete_own_training(user, row)
    out["can_delete_retained"] = bool(
        row.get("kind") == KIND_FACILITY and row.get("status") == "completed" and not row.get("retained_deleted_at")
        and barn_scope.is_barn_management(user) and user.get("barn_id") == row.get("source_barn_id"))
    return out


async def list_for(db, user) -> List[Dict[str, Any]]:
    uid = user.get("id")
    clauses: List[Dict[str, Any]] = [{"initiated_by_user_id": uid}, {"owner_user_ids": uid}, {"owner_guardian_user_ids": uid},
                                     {"from_trainer_user_id": uid}, {"to_trainer_user_id": uid}]
    if barn_scope.is_barn_lead(user):
        clauses += [{"source_barn_id": user.get("barn_id")}, {"destination_barn_id": user.get("barn_id")}]
    rows = await db[COLLECTION].find({"$or": clauses}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return [view(user, r) for r in rows if await _guardian_stands(db, user, r)]


# ---- answering ---------------------------------------------------------------

async def cancel(db, user, move_id: str) -> Dict[str, Any]:
    row = await _load(db, user, move_id)
    if not view(user, row)["can_cancel"]:
        raise HTTPException(403, "Only the person who started the move, or the owner, can cancel it")
    if not barn_scope.is_barn_lead(user):
        await refuse_a_minor(db, user, row.get("source_barn_id"))
    return view(user, await _save(db, row, user, "cancelled", {"status": "cancelled"}))


async def _refuse_unless_it_can_answer(db, user, row: Dict[str, Any]) -> None:
    if not _may_answer(user, row):
        raise HTTPException(403, "This move is not waiting on you")
    if row['status']=='awaiting_owner' and not await may_write_as_owner(db, user, await _horse(db,row['horse_id'])):
        raise HTTPException(403, 'Only a current owner can answer this horse move.')


async def decline(db, user, move_id: str, reason: Optional[str]) -> Dict[str, Any]:
    row = await _load(db, user, move_id)
    await _refuse_unless_it_can_answer(db, user, row)
    return view(user, await _save(db, row, user, "declined", {"status": "declined", "decline_reason": (reason or "").strip()[:500] or None}))


async def approve(db, user, move_id: str) -> Dict[str, Any]:
    row = await _load(db, user, move_id)
    await _refuse_unless_it_can_answer(db, user, row)
    if row.get("kind") == KIND_FACILITY and row["status"] == "awaiting_destination":
        # Before the editor claim, so a held move is not left awaiting a verified outcome.
        await require_schedule_releasable(db, row["horse_id"], row.get("source_barn_id"))
    await te.claim_move(db, row)
    status = row["status"]
    if status == "awaiting_owner":
        return view(user, await _save(db, row, user, "owner_approved", {"status": "awaiting_destination", "owner_approved": True}))
    if status == "awaiting_release":
        # The new trainer asked, so their agreement is already given.
        return await _complete_trainer(db, user, row, "released")
    if status == "awaiting_new_trainer":
        return await _complete_trainer(db, user, row, "accepted")
    return await _complete_facility(db, user, row)


async def _complete_trainer(db, user, row: Dict[str, Any], action: str) -> Dict[str, Any]:
    horse = await _horse(db, row["horse_id"])
    if horse.get("barn_id") != row.get("source_barn_id"):
        raise HTTPException(409, "The horse has left that barn; start again")
    await te.update_one(db, "horses", {"id": horse["id"]}, {"$set": {
        "trainer_id": row["to_trainer_user_id"], "trainer_name": row.get("to_trainer_name"),
        "trainer_changed_at": _now(), "trainer_change_move_id": row["id"]}})
    return view(user, await _save(db, row, user, action, {"status": "completed", "completed_at": _now()}))


async def _release_schedule(db, horse_id: str, barn_id: str, now: str) -> Dict[str, int]:
    """F-35-8: the old barn's task engine lets the horse go. A template that
    was only this horse's is deactivated and its future scheduled tasks
    removed; a template shared with other horses drops this horse from its
    linked horses, as do its future tasks. Anything started or completed
    stays as the barn's record. The new barn puts the horse on its own meals."""
    from core.care_instruction_versions import MARKER
    # A template carrying a versioned care instruction is Care's to change,
    # never released here (the move was held if one existed when checked).
    templates = await db.task_templates.find(
        {"barn_id": barn_id, "active": True, "linked_horse_ids": horse_id, MARKER: {"$exists": False}},
        {"_id": 0, "id": 1, "linked_horse_ids": 1},
    ).to_list(500)
    retired = unlinked = removed = 0
    for tpl in templates:
        linked = [h for h in (tpl.get("linked_horse_ids") or []) if h != horse_id]
        future = {"barn_id": barn_id, "template_id": tpl["id"], "status": "scheduled", "scheduled_at": {"$gt": now}}
        if linked:
            await te.update_one(db, "task_templates", {"id": tpl["id"]}, {"$set": {"linked_horse_ids": linked, "updated_at": now}})
            rows = await db.tasks.find(future, {"_id": 0, "id": 1, "linked_horse_ids": 1}).to_list(1000)
            for t in rows:
                await te.update_one(db, "tasks", {"id": t["id"]}, {"$set": {
                    "linked_horse_ids": [h for h in (t.get("linked_horse_ids") or []) if h != horse_id], "updated_at": now}})
            unlinked += 1
        else:
            await te.update_one(db, "task_templates", {"id": tpl["id"]}, {"$set": {"active": False, "updated_at": now}})
            res = await te.delete_many(db, "tasks", future)
            removed += int(getattr(res, "deleted_count", 0) or 0)
            retired += 1
    held = await db.task_templates.count_documents(
        {"barn_id": barn_id, "active": True, "linked_horse_ids": horse_id, MARKER: {"$exists": True}})
    summary = {"templates_retired": retired, "templates_unlinked": unlinked, "future_tasks_removed": removed}
    if held:  # left for Care's writer; said, not hidden
        summary["templates_held_for_care"] = held
    return summary


async def carry_health_history(db, horse_id: str, source: str, destination: str, *, now: str,
                               stamp: Dict[str, Any]) -> Dict[str, int]:
    """A cleaned copy of the horse's health records for the barn it arrives at, with only what travels
    (``CARRIED_FIELDS``); the originals stay with the old barn. Shared by a facility move and a sale to another barn.
    ``stamp`` names what carried them (the move or the transfer)."""
    from core import clinical_corrections
    from core import shared_visit_records as svr
    carried: Dict[str, int] = {}
    for name, fields in CARRIED_FIELDS.items():
        # FF-06-R008-A: a row recorded on the wrong horse never travels with it (the lead, 22 Nov 2026).
        corrected = name in clinical_corrections.FIELDS
        # G-071: a vet or farrier visit for several horses travels with each of them, cut for that horse alone: the
        # copy names only this horse, so what was typed or paid for the whole visit stays behind (shared_visit_records).
        visit = name in svr.NOTE_FIELDS
        here = {"horse_id": horse_id, "barn_id": source}
        # What the old barn archived when it removed what it kept never travels (core/retained_archive).
        rows = await db[name].find(not_archived({**(svr.listing_every_horse(here) if visit else here),
                                                 **(clinical_corrections.NOT_ON_THE_WRONG_HORSE if corrected else {})}),
                                   {"_id": 0}).to_list(5000)
        copied = 0
        for old in rows:
            # Each copy remembers the record it began as, so a barn never
            # receives a record it already holds: a horse that goes away and
            # comes back does not arrive with its history twice.
            origin = old.get("carried_origin_id") or old.get("id")
            there = {"horse_id": horse_id, "barn_id": destination,
                     "$or": [{"id": origin}, {"carried_origin_id": origin}]}
            # A visit the barn already lists under this horse (it is on the original there) is not brought again.
            # An archived original there doesn't count: a horse back at a barn that removed what it kept of it gets
            # its history again, in sight.
            if origin and await db[name].find_one(not_archived(svr.listing_every_horse(there) if visit else there),
                                                  {"_id": 0, "id": 1}):
                continue
            def copy_of(row: Dict[str, Any], *, name=name, fields=fields, corrected=corrected, origin=origin,
                        visit=visit) -> Dict[str, Any]:
                if visit:
                    row = svr.for_reader(row, {horse_id}, name, prefer=horse_id)
                new = {k: row[k] for k in fields if k in row}
                if visit and row.get("notes_state"):
                    new["notes_state"] = row["notes_state"]   # the sentence travels as a state, not a typed note
                if corrected:   # its label and each version's kind, values and date: never the reason, never a person
                    new.update(clinical_corrections.carried(row, fields))   # each version: only what the copy carries
                new.update({"id": f"{name[:3]}_{uuid.uuid4().hex[:24]}", "horse_id": horse_id, "barn_id": destination,
                            "created_at": row.get("created_at") or now, **stamp, "carried_at": now, "carried_origin_id": origin})
                return new
            # 14d: the copy goes without its author; the owner still reads who recorded it (core/authorship.py). Kept
            # first, so a copy is never left without it: a repeat keeps the first.
            await authorship.keep_for_the_owner(db, name, horse_id, origin, old, now=now)
            if corrected and clinical_corrections.enabled():
                # FF-06-R008-A: made in one transaction that reads the entry again and writes it, so a correction or a
                # wrong-horse marking is never missed by the copy.
                if not await clinical_corrections.carry_copy(db, name, old, copy_of):
                    continue   # marked on the wrong horse since it was read: it doesn't travel
            else:
                await db[name].insert_one(copy_of(old))
            copied += 1
        carried[name] = copied
    return carried


SALE_REQUESTS = "horse_transfer_requests"  # routes.horse_transfers.TRANSFER_REQUEST_COLLECTION
ARRIVAL_CLAIM_MINUTES = 10


async def arrive_after_sale(db, transfer_id: str, horse_id: str, source: str, destination: str, now: str) -> bool:
    """A sale to another barn carries what a move carries: the health history's cleaned copies (the originals stay)
    and the equipment. One pass at a time claims it, so overlapping passes don't copy twice; a failed pass hands its
    claim back; a claim left by a pass that died is taken over after ten minutes. False when another pass holds it."""
    claimed_at_dt = datetime.now(timezone.utc)   # the claim's own time, never a caller's: a long sweep's claims stay fresh
    claimed_at = claimed_at_dt.isoformat()
    stale = (claimed_at_dt - timedelta(minutes=ARRIVAL_CLAIM_MINUTES)).isoformat()
    claimed = await db[SALE_REQUESTS].update_one(
        {"id": transfer_id, "$or": [{"arrival": "due"}, {"arrival": "carrying", "arrival_claimed_at": {"$lt": stale}}]},
        {"$set": {"arrival": "carrying", "arrival_claimed_at": claimed_at}})
    if not claimed.modified_count:
        return False
    try:
        await carry_health_history(db, horse_id, source, destination, now=now, stamp={"carried_from_transfer_id": transfer_id})
        await db.horse_equipment.update_many({"horse_id": horse_id, "barn_id": source, "status": {"$ne": "retired"}},
                                             {"$set": {"barn_id": destination, "updated_at": now}})
    except Exception:
        await db[SALE_REQUESTS].update_one(
            {"id": transfer_id, "arrival": "carrying", "arrival_claimed_at": claimed_at}, {"$set": {"arrival": "due"}})
        raise
    await db[SALE_REQUESTS].update_one({"id": transfer_id}, {"$set": {"arrival": "done", "arrival_done_at": now}})
    return True


async def sweep_sale_arrivals(db, *, limit: int = 50, settle_minutes: int = 2) -> Dict[str, int]:
    """Finishes the arrivals a failure cut short, with nobody watching (the buyer can't retry: an accepted transfer
    has no Accept button). The history and equipment go from the barn the horse was sold from to the barn it is in
    now, so a horse moved or sold on meanwhile still gets them (a copy is never made twice: carry_health_history
    skips what that barn already holds); a horse back at that barn needs nothing. An acceptance that never rewrote
    its horse (no later owner change of any kind) is held as stalled and reported, never closed quietly. A just-accepted transfer
    is left a moment, so the sweep never reads a horse the acceptance hasn't rewritten yet."""
    now_dt = datetime.now(timezone.utc)
    stale = (now_dt - timedelta(minutes=ARRIVAL_CLAIM_MINUTES)).isoformat()
    settled = (now_dt - timedelta(minutes=settle_minutes)).isoformat()
    counts = {"arrived": 0, "closed": 0, "stalled": 0, "failed": 0}
    rows = await db[SALE_REQUESTS].find(
        {"status": "accepted", "accepted_at": {"$lt": settled},
         "$or": [{"arrival": "due"}, {"arrival": "carrying", "arrival_claimed_at": {"$lt": stale}}]},
        {"_id": 0, "id": 1, "horse_id": 1, "arrived_from_barn_id": 1, "destination_barn_id": 1, "accepted_at": 1}
    ).sort("accepted_at", 1).to_list(limit)
    for row in rows:
        now = datetime.now(timezone.utc).isoformat()
        source = row.get("arrived_from_barn_id")
        horse = await db.horses.find_one({"id": row.get("horse_id")},
                                         {"_id": 0, "barn_id": 1, "ownership_transfer_last_id": 1, "ownership_transfer_last_at": 1})
        if not horse or not source:
            logger.warning("Sale %s: no horse or source barn to carry from; arrival closed", row["id"])
            await _close_arrival(db, row["id"], "closed", now)
            counts["closed"] += 1
            continue
        # The acceptance stamps the horse with this sale's id and time; a later ownership change of any kind (another
        # sale, a management transfer) stamps a later time. Neither means the acceptance never rewrote the horse.
        if horse.get("ownership_transfer_last_id") != row["id"] and (horse.get("ownership_transfer_last_at") or "") < (row.get("accepted_at") or ""):
            logger.warning("Sale %s: accepted but its horse was never rewritten; arrival held for review", row["id"])
            await _close_arrival(db, row["id"], "stalled", now)
            counts["stalled"] += 1
            continue
        here = horse.get("barn_id")
        if not here or here == source:
            await _close_arrival(db, row["id"], "closed", now)   # back where its history is: nothing to carry
            counts["closed"] += 1
            continue
        try:
            if await arrive_after_sale(db, row["id"], row["horse_id"], source, here, now):
                counts["arrived"] += 1
                logger.info("Sale %s: carried the horse's history from %s to %s", row["id"], source, here)
        except Exception:
            logger.exception("Sale %s: carrying the horse's history to its new barn failed; the next sweep retries", row["id"])
            counts["failed"] += 1
    return counts


async def _close_arrival(db, transfer_id: str, state: str, now: str) -> None:
    await db[SALE_REQUESTS].update_one({"id": transfer_id, "arrival": {"$in": ["due", "carrying"]}},
                                       {"$set": {"arrival": state, "arrival_done_at": now}})


LEGACY_SALE_CARRY_ENV = "HLC_LEGACY_SALE_CARRY"


def legacy_sale_carry_on(env: Optional[Dict[str, str]] = None) -> bool:
    return (os.environ if env is None else env).get(LEGACY_SALE_CARRY_ENV, "").strip().lower() in ("1", "true", "yes")


async def mark_legacy_sale_arrivals(db, *, mark: bool, limit: int = 5000) -> Dict[str, Any]:
    """Sales to another barn accepted before #1219 moved only the equipment: the history stayed with the old barn,
    which the new barn no longer reads. With ``mark`` (HLC_LEGACY_SALE_CARRY on) each such sale is marked due once,
    and the sale-arrival sweep carries its history over; without it, a read-only count. A sale qualifies while it's
    accepted, wasn't staged (a staged sale's move carries), has a different source and destination, and its horse is
    still at the destination with this as its latest transfer. A sale already marked or arrived is never touched."""
    rows = await db[SALE_REQUESTS].find(
        {"status": "accepted", "arrival": {"$exists": False}, "continuity": {"$exists": False},
         "source_barn_id": {"$nin": [None, ""]}, "destination_barn_id": {"$nin": [None, ""]},
         "$expr": {"$ne": ["$source_barn_id", "$destination_barn_id"]}},
        {"_id": 0, "id": 1, "horse_id": 1, "source_barn_id": 1, "destination_barn_id": 1, "created_at": 1, "accepted_at": 1}
    ).sort("accepted_at", 1).to_list(limit)
    eligible, moved_during_sale = [], []
    for row in rows:
        horse = await db.horses.find_one({"id": row.get("horse_id")},
                                         {"_id": 0, "barn_id": 1, "ownership_transfer_last_id": 1, "ownership_transfer_last_at": 1})
        # Still at the barn it was sold to. A later owner change there (a resale, a management transfer) stamps a
        # later time and leaves the history this sale should have carried, as in the sweep.
        rewrote = horse and (horse.get("ownership_transfer_last_id") == row.get("id")
                             or (horse.get("ownership_transfer_last_at") or "") >= (row.get("accepted_at") or "~"))
        if not (rewrote and horse.get("barn_id") == row["destination_barn_id"]):
            continue
        # A facility move while the sale was open changed the barn the horse left from, which this old row can't tell:
        # reported for a person, never carried from the wrong barn.
        if row.get("created_at") and row.get("accepted_at") and await db[COLLECTION].find_one(
                {"horse_id": row["horse_id"], "kind": KIND_FACILITY, "status": "completed",
                 "completed_at": {"$gte": row["created_at"], "$lte": row["accepted_at"]}}, {"_id": 0, "id": 1}):
            moved_during_sale.append(row["id"])
            continue
        eligible.append(row)
    marked: List[str] = []
    if mark:
        now = datetime.now(timezone.utc).isoformat()
        for row in eligible:
            done = await db[SALE_REQUESTS].update_one(
                {"id": row["id"], "arrival": {"$exists": False}},
                {"$set": {"arrival": "due", "arrived_from_barn_id": row["source_barn_id"], "legacy_carry_marked_at": now}})
            if done.modified_count:
                marked.append(row["id"])
        logger.info("Legacy sale carry: %d sale(s) marked for the arrival sweep: %s", len(marked), ", ".join(marked) or "none")
    else:
        logger.info("Legacy sale carry is off (%s): %d sale(s) would be marked; nothing changed",
                    LEGACY_SALE_CARRY_ENV, len(eligible))
    if moved_during_sale:
        logger.warning("Legacy sale carry: %d sale(s) left for a person (the horse moved barns while the sale was open): %s",
                       len(moved_during_sale), ", ".join(moved_during_sale))
    return {"eligible": len(eligible), "marked": marked, "moved_during_sale": moved_during_sale}


async def _complete_facility(db, user, row: Dict[str, Any]) -> Dict[str, Any]:
    horse = await _horse(db, row["horse_id"])
    source, destination = row["source_barn_id"], row["destination_barn_id"]
    if horse.get("barn_id") != source:
        raise HTTPException(409, "The horse has left that barn; start again")
    # Checked again at acceptance: an instruction may have been bound since the move started.
    await require_schedule_releasable(db, horse["id"], source)
    now = _now()

    if te.CURRENT.get():await te.update_one(db, 'horses', {'id':horse['id']}, {'$set': {'move_in_progress_id':row['id']}})

    # 1. Health history: a cleaned copy for the new barn; the originals stay.
    carried = await carry_health_history(db, horse["id"], source, destination, now=now, stamp={"carried_from_move_id": row["id"]})

    # 2. The horse, its passport and its equipment go; barn details are cleared.
    horse_update: Dict[str, Any] = {"barn_id": destination, "moved_from_barn_id": source, "moved_at": now, "move_id": row["id"]}
    horse_update.update({field: None for field in _CLEARED_ON_ARRIVAL if field in horse})
    if barn_scope.role_of(user) == "trainer":
        horse_update.update({"trainer_id": user.get("id"), "trainer_name": _name(user)})
    await te.update_one(db, "horses", {"id": horse["id"], **({"barn_id": source, "move_in_progress_id": row["id"]} if te.CURRENT.get() else {})}, {"$set": horse_update, "$unset": {"move_in_progress_id": ""}})
    from core import care_ledger_turnout  # Care: the old barn's "Care Ledger had" notes stay behind
    await care_ledger_turnout.horse_moved(db, horse["id"])
    schedule_release = await _release_schedule(db, horse["id"], source, now)
    await db.horse_passports.update_many({"horse_id": horse["id"], "barn_id": source}, {"$set": {"barn_id": destination}})
    await db.horse_equipment.update_many({"horse_id": horse["id"], "barn_id": source, "status": {"$ne": "retired"}},
                                         {"$set": {"barn_id": destination, "updated_at": now}})

    # 3. Each owner's account follows, unless another of their horses stays,
    #    they work at the old barn, or their home role there is not an owner's
    #    (a rider or parent stays); one with no horse there who does not work
    #    there loses their owner membership. The first owner with an account
    #    is the one reported.
    owner = await _owner_account(db, horse)
    outcomes: Dict[str, str] = {}
    ended: List[str] = []
    for uid in _owner_user_ids(horse):
        person = owner if owner and owner["id"] == uid else await db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0})
        if person and uid not in outcomes:
            outcomes[uid], gone = await _settle_owner(db, person, horse, row, user, now)
            ended += gone
    owner_outcome = outcomes.get(owner["id"], "no_account") if owner else "no_account"
    return view(user, await _save(db, row, user, "accepted", {
        "status": "completed", "completed_at": now, "accepted_by_user_id": user.get("id"), "accepted_by_name": _name(user),
        "carried_counts": carried, "owner_account_outcome": owner_outcome,
        "owner_other_horses_at_source": owner_outcome == "stays_other_horses",
        "owner_source_memberships_ended": ended, "owner_account_outcomes": outcomes,
        "schedule_release": schedule_release}))


async def _settle_owner(db, owner: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any], user, now: str):
    """Where one owner's account ends up after their horse moved, and which of
    their memberships at the old barn ended. Returns (outcome, ended ids)."""
    source, destination = row["source_barn_id"], row["destination_barn_id"]
    staying = await db.horses.count_documents({"barn_id": source, "id": {"$ne": horse["id"]}, **_owned_by_clause(owner["id"])})
    staff = await _is_staff_at(db, owner, source)
    # Only an owner account moves with the horse; a rider or parent whose home
    # is the old barn keeps it (their reason to be there is not the horse).
    other_role = barn_scope.role_of(owner) not in ACCOUNT_FOLLOWS_ROLES
    if owner.get("barn_id") == destination:
        outcome = "already_at_destination"
    elif owner.get("barn_id") != source:
        outcome = "account_elsewhere"
    elif staying or staff or other_role:
        # FD-2026-10-05-50: the account stays home and gains a
        # membership at the new barn, so the owner can switch to it.
        await upsert_invite_membership(
            db, owner, invite={"role": "horse_owner", "id": row["id"], "invited_by_id": user.get("id")},
            barn_id=destination, is_primary=False)
        outcome = "stays_other_horses" if staying else "stays_staff" if staff else "stays_other_role"
    else:
        update = {"barn_id": destination, "workspace": barn_joining.WORKSPACE_BARN, "previous_workspace_id": source,
                  "joined_barn_at": now, "joined_via_move_id": row["id"]}
        await te.update_one(db, "users", {"id": owner["id"]}, {"$set": update})
        await backfill_account_memberships_from_users(db, users=[{**owner, **update}])
        outcome = "moved_with_horse"
    if staying or staff:
        return outcome, []
    return outcome, await _end_owner_memberships(db, owner, source, row, now,
                                                 still_member=outcome == "stays_other_role")


def _owned_by_clause(user_id: str) -> Dict[str, Any]:
    """Every field a horse names an owner in (as _owner_user_ids reads them)."""
    return {"$or": [{field: user_id} for field in
                    ("owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids")]}


def _in_barn(barn_id: str) -> Dict[str, Any]:
    """A membership row of this barn. account_id only counts when the row has
    no barn_id: a row whose barn_id was corrected (F-30-10) belongs to that barn."""
    from core.barn_members import placed_at  # call time: harnesses stub core modules
    return placed_at(barn_id)


async def _is_staff_at(db, person: Dict[str, Any], barn_id: str) -> bool:
    """Whether the person works at this barn: their home barn with a staff role,
    or an active staff membership there. Owning a horse is not working there."""
    if person.get("barn_id") == barn_id and barn_scope.role_of(person) in barn_scope.BARN_STAFF_ROLES:
        return True
    return bool(await db.account_memberships.find_one(
        {"user_id": person["id"], "membership_status": MEMBERSHIP_STATUS_ACTIVE, "role": {"$in": sorted(barn_scope.BARN_STAFF_ROLES)},
         **_in_barn(barn_id)}, {"_id": 0, "id": 1}))


async def _end_owner_memberships(db, owner: Dict[str, Any], source: str, row: Dict[str, Any], now: str,
                                 *, still_member: bool = False) -> List[str]:
    """Founder decision, 28 Oct 2026: an owner whose last horse has left a barn,
    and who does not work there, is no longer a member of it. Their owner
    memberships there end (kept, not deleted); a later invite reactivates the
    same row. Other kinds of membership (rider, parent) are not owner
    memberships and stay. The owner is told once. Safe to repeat."""
    rows = await db.account_memberships.find(
        {"user_id": owner["id"], "membership_status": MEMBERSHIP_STATUS_ACTIVE, "role": "horse_owner",
         "source": {"$ne": SOURCE_USERS_MIRROR}, **_in_barn(source)},
        {"_id": 0, "id": 1}).to_list(50)
    ids = [r["id"] for r in rows if r.get("id")]
    if ids:
        await db.account_memberships.update_many(
            {"id": {"$in": ids}, "membership_status": MEMBERSHIP_STATUS_ACTIVE},
            {"$set": {"membership_status": MEMBERSHIP_STATUS_ENDED, "ended_at": now,
                      "ended_reason": "last_horse_moved_away", "ended_by_move_id": row["id"], "updated_at": now}})
    # An account that has just left its home barn is told even without a row
    # to end; one that keeps its home there (stays_other_role) only of what ended.
    left_home = owner.get("barn_id") == source and not still_member
    # The wording: still a member in another role, by their home there or by
    # another active membership such as rider or parent by invite.
    still_member = still_member or bool(await db.account_memberships.find_one(
        {"user_id": owner["id"], "membership_status": MEMBERSHIP_STATUS_ACTIVE, "role": {"$ne": "horse_owner"},
         "source": {"$ne": SOURCE_USERS_MIRROR}, **_in_barn(source)}, {"_id": 0, "id": 1}))
    if ids or left_home:
        try:
            await _notify_left_barn(db, owner["id"], row, source, now, still_member=still_member)
        except Exception:  # the notice is not worth failing a completed move over
            logger.exception("Horse move %s: could not notify owner %s that their membership ended", row["id"], owner["id"])
    return ids


async def _notify_left_barn(db, user_id: str, row: Dict[str, Any], source: str, now: str,
                            *, still_member: bool = False) -> None:
    if await db.notifications.find_one({"user_id": user_id, "event_id": row["id"], "event_type": "barn_membership_ended"},
                                       {"_id": 1}):
        return
    from core.tenancy import find_barn_doc
    try:
        barn = await find_barn_doc(db, source, {"_id": 0, "name": 1})
    except Exception:
        barn = None
    name = (barn or {}).get("name") or "the barn"
    if still_member:
        title = f"You are no longer an owner at {name}"
        summary = (f"Your last horse at {name} has moved, so your owner membership there has ended. "
                   f"You are still a member of {name} in your other role there.")
    else:
        title = f"You are no longer a member of {name}"
        summary = (f"Your last horse at {name} has moved, so your membership there has ended. "
                   f"{name} can invite you again if you need to rejoin.")
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, {
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": row["id"], "event_type": "barn_membership_ended",
        "category": "horse_move", "title": title, "summary": summary,
        "task_id": None, "subject_horse_ids": [row.get("horse_id")] if row.get("horse_id") else [],
        "occurred_at": now, "read_at": None, "created_at": now,
    })


# The phase the removal's hold trace names, as core/retention's job names its passes (the lead on #1672, 8023155691).
HOLDS_PHASE = "horse_move_retained"


# What the removal deletes; the clinical side (core/retained_archive.COLLECTIONS) is archived instead.
_CLINICAL_RETAINED = ("medications", "vet_records", "farrier_history", "injuries", "wellness")
DELETED_COLLECTIONS = tuple(name for name in RETAINED_COLLECTIONS if name not in _CLINICAL_RETAINED)


def _removal_ran(move: Dict[str, Any]) -> bool:
    """The old barn has run its removal for this move: finished, or held open by a hold (#2238)."""
    return bool(move.get("retained_deleted_at") or move.get("retained_partly_deleted_at"))


async def _needed_by_another_horse(db, record: Dict[str, Any], horse_id: str, source: str) -> bool:
    """A vet or farrier visit shared with another horse stays where it is while that horse needs it at this barn (the
    lead on #1672, 8029691823 and 8033271976): it's still here, or a stay of it here hasn't had its removal run. Only
    when every completed move of it away from here has had its removal run is the visit no longer needed for it. The
    confirmation names one horse, so it never hides another's visit early. Anything that isn't a horse id, and a horse
    that never moved away from here (sold, or deleted), counts as another horse that needs it: the safe side."""
    from core import shared_visit_records as svr
    for other in svr.named_horses(record):
        if other == horse_id:
            continue
        if not isinstance(other, str) or not other:
            return True
        horse = await db.horses.find_one({"id": other}, {"_id": 0, "barn_id": 1})
        if horse is not None and horse.get("barn_id") == source:
            return True
        moves = await db[COLLECTION].find(
            {"kind": KIND_FACILITY, "status": "completed", "horse_id": other, "source_barn_id": source},
            {"_id": 0, "retained_deleted_at": 1, "retained_partly_deleted_at": 1}).to_list(None)
        if not moves or not all(_removal_ran(move) for move in moves):
            return True
    return False


async def delete_retained(db, user, move_id: str, *, report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The old barn's management removes what it kept about a horse that has
    left. The new barn's copies are separate rows and are not touched.

    The clinical side is archived, not deleted (the product answer of 24 Dec 2026, 09:38Z; the lead on #1672,
    8028475205 and 8033271976): the orders, their medication logs (with the logs' correction records), vet and
    farrier records, injuries and wellness checks are stamped (core/retained_archive) and hidden from every read at
    once, held or not, and kept for at least seven years from the removal (core/retention CLINICAL_RECORD_COLLECTIONS).
    A vet or farrier visit another horse still needs here stays as it is (_needed_by_another_horse), counted as kept for
    another horse, and is archived when that horse's removal runs.

    The daily checks, ledger alerts and feed tasks are deleted, and a legal hold wins over that (the lead, 8023155691):
    - the active holds are read once, at the start;
    - each of these collections loses only the rows no hold covers (core/retention.hold_clauses).

    The barn sees the counts per collection, archived and deleted, and one total kept back (``retained_kept_back``),
    never that a hold exists. Which hold kept how many goes to ``report``, for the audit row alone, as the retention
    job reports it (its hold trace, behind COMMS_FEATURES=retention_hold_trace). While anything is kept back the
    removal stays open: a later run takes what's no longer held, and the counts add up, each row once. Under the
    editor every step's rows are counted against its bound before anything changes."""
    row = await _load(db, user, move_id)
    if not view(user, row)["can_delete_retained"]:
        raise HTTPException(403, "Only the management of the barn the horse left can delete what it kept")
    from core import medication_orders, retention
    from core import retained_archive as ra
    from core import shared_visit_records as svr
    holds = await retention.all_active_legal_holds(db)
    # FF-10-R010: an order a person's request made keeps its record, so a retry of that save is never made twice. Only
    # the orders whose records were kept are archived below: one saved meanwhile stays (CodeRabbit on #2056).
    kept = await medication_orders.keep_request_records(db, row["horse_id"], row["source_barn_id"])
    await te.claim_move(db, row)
    source, horse_id = row["source_barn_id"], row["horse_id"]
    held: Dict[str, int] = {}
    trace: Optional[Dict[Any, Any]] = {} if holds and retention.hold_trace_enabled() else None

    # The clinical side: what to archive in each collection, as a query, chosen before anything is written.
    here = {"horse_id": horse_id, "barn_id": source}
    to_archive: Dict[str, Optional[Dict[str, Any]]] = {}
    orders_query = {"$and": [medication_orders.deletable_orders(horse_id, source, kept), ra.NOT_ARCHIVED]}
    orders = await db.medications.find(not_archived(orders_query), {"_id": 0, "id": 1}).to_list(None)
    to_archive["medications"] = orders_query if orders else None
    med_ids = sorted({m["id"] for m in orders if m.get("id")})
    to_archive["medication_logs"] = {"barn_id": source, "medication_id": {"$in": med_ids}, **ra.NOT_ARCHIVED} \
        if med_ids else None
    kept_for_other: Dict[str, int] = {}
    for name in ("vet_records", "farrier_history", "injuries", "wellness"):
        visit = name in svr.NOTE_FIELDS
        query = {**(svr.listing_every_horse(here) if visit else here), **ra.NOT_ARCHIVED}
        found = await db[name].find(query, {"_id": 1, "id": 1, "horse_id": 1, "horse_ids": 1}).to_list(None)
        needed = [record for record in found
                  if visit and await _needed_by_another_horse(db, record, horse_id, source)]
        if needed:
            kept_for_other[name] = len(needed)
            # Each by its _id, or its id where a store has none: one with neither leaves out every row without an id,
            # which keeps too much, never too little.
            query = {"$and": [query, {"$nor": [{"_id": r["_id"]} if "_id" in r else {"id": r.get("id")}
                                               for r in needed]}]}
        to_archive[name] = query if len(found) > len(needed) else None

    async def unheld(name: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """``query`` less the rows a hold covers, which are counted (and traced) as kept back. With no hold, ``query``."""
        open_query, held_query = retention._split_by_holds(query, retention.hold_clauses(name, holds))
        if held_query is not None:
            n = await db[name].count_documents(held_query)
            if n:
                held[name] = held.get(name, 0) + n
                if trace is not None:
                    await retention._count_by_hold(db, name, query, holds, trace, HOLDS_PHASE, n)
        return open_query

    # The rest: what's deleted, less what a hold keeps.
    to_delete = {name: await unheld(name, dict(here)) for name in DELETED_COLLECTIONS}
    bound: Dict[str, List[Dict[str, Any]]] = {}
    if te.CURRENT.get():
        # The editor's bound, counted as te.delete_many counts it, before anything changes: every step's rows. The
        # rows archived are exactly the rows read here, as te.delete_many binds its own.
        over = []
        for name, query in to_archive.items():
            if query is not None:
                bound[name] = await db[name].find(query).to_list(te.REMOVAL_LIMIT + 1)
                if len(bound[name]) > te.REMOVAL_LIMIT:
                    over.append(name)
        for name, query in to_delete.items():
            if len(await db[name].find(query).to_list(te.REMOVAL_LIMIT + 1)) > te.REMOVAL_LIMIT:
                over.append(name)
        if over:
            raise HTTPException(409, "This removal requires a bounded review.")

    now = _now()
    stamp = {"$set": {ra.ARCHIVED_AT: now, ra.ARCHIVED_BY_MOVE: row["id"]}}
    for name, query in to_archive.items():
        if query is None:
            continue
        if name in bound:
            rows = bound[name]
            if not rows:
                continue
            result = await db[name].update_many(
                {"$and": [query, {"$expr": {"$in": ["$$ROOT", {"$literal": rows}]}}]}, stamp)
            if result.modified_count != len(rows):
                raise HTTPException(409, "A retained record changed. Check the held action.")
        else:
            await db[name].update_many(query, stamp)
    deleted: Dict[str, int] = {}
    for name, query in to_delete.items():
        result = await te.delete_many(db, name, query)
        deleted[name] = getattr(result, "deleted_count", 0)

    kept_back = sum(held.values())
    counts = dict(row.get("retained_deleted_counts") or {})
    for name, n in deleted.items():
        counts[name] = counts.get(name, 0) + n
    # Counted by this move's stamp, not by what this run stamped (the lead on #2298, 8115658672): the rows are stamped
    # before the move row is saved, so after a failed save the retry finds them archived already, and an earlier run
    # held open counts here too. Each row once. It reads archived rows on purpose: it's the archive's own count.
    archived_counts: Dict[str, int] = {}
    for name in ra.COLLECTIONS:
        n = await db[name].count_documents({ra.ARCHIVED_BY_MOVE: row["id"]})
        if n:
            archived_counts[name] = n
    fields: Dict[str, Any] = {"retained_deleted_by_user_id": user.get("id"), "retained_deleted_counts": counts,
                              "retained_archived_counts": archived_counts,
                              "retained_kept_for_other_horse": kept_for_other, "retained_kept_back": kept_back}
    if kept_back:
        fields["retained_partly_deleted_at"] = now        # still open, so it can be finished once the hold lifts
    else:
        fields["retained_deleted_at"] = now
    saved = await _save(db, row, user, "retained_partly_deleted" if kept_back else "retained_deleted", fields)
    if report is not None:
        report.update({"retained_kept_back": kept_back, "kept_back_counts": dict(held)})
        if trace is not None:
            report["hold_trace"] = retention._hold_trace(holds, trace)
    return view(user, saved)


async def delete_own_training(db, user, move_id: str) -> Dict[str, Any]:
    """A trainer removes their own session records for a horse that has left
    their care. Nothing of the barn's, and nothing of another trainer's."""
    row = await _load(db, user, move_id)
    if not _may_delete_own_training(user, row):
        raise HTTPException(403, "Only a trainer who no longer has this horse can remove their own session records for it")
    await te.claim_move(db, row)
    uid = user["id"]
    result = await te.delete_many(db, "training", {
        "horse_id": row["horse_id"], "barn_id": row["source_barn_id"],
        "$or": [{"trainer_id": uid}, {"trainer_user_id": uid}]})
    done = dict(row.get("training_deleted_by") or {})
    done[uid] = {"at": _now(), "count": getattr(result, "deleted_count", 0)}
    return view(user, await _save(db, row, user, "own_training_deleted", {"training_deleted_by": done}))

