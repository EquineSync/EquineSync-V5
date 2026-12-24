"""Ownership transfer as staged continuity (FF-07-R005, R010, R011).

Accepting a transfer changes who owns the horse. It does not move the horse,
end its care at the barn it is in, or close the case. Five stages are recorded
on the transfer request, against the same Horse ID:

* **proposal**: the transfer was started (the request's creation fields);
* **acceptance**: the new owner accepted. Ownership changes in one
  transaction with the archive snapshot, and only if the horse and request
  still match what the new owner reviewed;
* **physical_movement**: not applicable when the horse stays at its barn.
  Otherwise pending until a facility move (FD-2026-10-05-49) linked to the
  transfer completes. The move copies health history and moves equipment;
  this module never does;
* **responsibility_access**: who owned the horse before and after, and
  whether the new owner can reach the barn the horse is still at;
* **reconciliation**: the new owner, or the management of the barn the horse
  is at, confirms each critical care item (active medication, open injury,
  stall rest) captured at acceptance. Not required when the horse stays and
  has none.

The case stays ``held`` until the horse has moved (or did not need to) and
reconciliation is recorded. Repeating an action with the same ``request_id``
returns the recorded result instead of applying it twice.

Only used when ``HLC_FEATURES`` names ``staged_transfers``; otherwise the
original single-step acceptance in routes/horse_transfers.py runs.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import barn_scope, emergency_vet_record
from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, is_owner_of, stands_for_owner
from core.retained_archive import not_archived

log = logging.getLogger(__name__)

REQUESTS = "horse_transfer_requests"
ARCHIVES = "horse_transfer_archives"
SCHEMA = 1
HELD, COMPLETED = "held", "completed"
# Every field acceptance reads from the horse must be unchanged when it writes.
_HORSE_GUARD = ("barn_id",) + OWNER_FIELDS + OWNER_LIST_FIELDS
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _name(person: Optional[Dict[str, Any]]) -> Optional[str]:
    return (person or {}).get("full_name") or (person or {}).get("email")


def request_id_of(value: Optional[str]) -> str:
    if not isinstance(value, str) or not _REQUEST_ID.fullmatch(value):
        raise HTTPException(422, "A request_id of 6 to 128 letters, digits, '-' or '_' is required.")
    return value


def owner_ids(horse: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    values: List[Any] = [horse.get(f) for f in OWNER_FIELDS]
    for f in OWNER_LIST_FIELDS:
        values += list(horse.get(f) or [])
    for value in values:
        if value and value not in out:
            out.append(value)
    return out


def _cross_barn(transfer: Dict[str, Any]) -> bool:
    destination = transfer.get("destination_barn_id")
    return bool(destination and destination != transfer.get("source_barn_id"))


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


async def critical_items(db, horse: Dict[str, Any], session=None) -> List[Dict[str, Any]]:
    """Care that must not be dropped when the horse changes hands."""
    hid, barn = horse["id"], horse.get("barn_id")
    today = _today()
    items: List[Dict[str, Any]] = []
    meds = await db.medications.find(not_archived({"horse_id": hid, "barn_id": barn}),
                                     {"_id": 0, "id": 1, "name": 1, "dosage": 1, "end_date": 1},
                                     session=session).to_list(200)
    for med in meds:
        end = str(med.get("end_date") or "")[:10]
        if med.get("id") and not (end and end < today):
            label = " ".join(str(v) for v in (med.get("name"), med.get("dosage")) if v) or "Medication"
            items.append({"id": f"medication:{med['id']}", "kind": "medication", "label": label})
    from core.clinical_corrections import NOT_MARKED   # FF-06-R008-A: an injury marked as never real isn't care to keep
    injuries = await db.injuries.find(not_archived({"horse_id": hid, "barn_id": barn, "status": {"$ne": "resolved"},
                                                    **NOT_MARKED}),
                                      {"_id": 0, "id": 1, "title": 1}, session=session).to_list(100)
    items += [{"id": f"injury:{row['id']}", "kind": "injury", "label": row.get("title") or "Open injury"}
              for row in injuries if row.get("id")]
    rests = await db.stall_rest_orders.find({"horse_id": hid, "ended_at": None},
                                            {"_id": 0, "id": 1, "reason": 1}, session=session).to_list(20)
    items += [{"id": f"stall_rest:{row['id']}", "kind": "stall_rest",
               "label": "Stall rest" + (f": {row['reason']}" if row.get("reason") else "")}
              for row in rests if row.get("id")]
    return sorted(items, key=lambda item: item["id"])


def _as_reviewed(items: Iterable[Dict[str, Any]]) -> List[List[Any]]:
    """Each critical item as the new owner reviewed it: its id and the words shown. An item corrected since (FF-06-R008-A
    lets the barn correct an open injury's title) is a change to what was reviewed."""
    return [[item["id"], item.get("label")] for item in items]


def review_version(transfer: Dict[str, Any], horse: Dict[str, Any], items: Iterable[Dict[str, Any]]) -> str:
    """What the new owner reviewed: the request, the horse's barn and owners,
    and the critical items. Any change means a fresh review."""
    basis = {
        "transfer": {k: transfer.get(k) for k in ("id", "status", "updated_at", "from_owner_user_id",
                                                  "to_owner_user_id", "source_barn_id", "destination_barn_id")},
        "horse": {k: horse.get(k) for k in _HORSE_GUARD},
        "items": _as_reviewed(items),
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True, default=str).encode()).hexdigest()


async def preview(db, transfer: Dict[str, Any], horse: Dict[str, Any], *, labels: bool) -> Dict[str, Any]:
    items = await critical_items(db, horse)
    cross = _cross_barn(transfer)
    return {
        "review_version": review_version(transfer, horse, items),
        "ownership": {"from_owner_user_id": transfer.get("from_owner_user_id"),
                      "to_owner_user_id": transfer.get("to_owner_user_id")},
        "horse_stays_at_barn_id": horse.get("barn_id"),
        "physical_movement_required": cross,
        "destination_barn_id": transfer.get("destination_barn_id"),
        "critical_items": items if labels else _without_labels(items),
        "reconciliation_required": cross or bool(items),
        "successor_access": "membership_at_current_barn" if cross else "same_barn",
    }


def _horse_guard(horse: Dict[str, Any]) -> Dict[str, Any]:
    query: Dict[str, Any] = {"id": horse["id"]}
    # The previous owner's instruction is never part of what the buyer previews.
    # Its actual value and the ownership period are guarded at the write.
    for field in (*_HORSE_GUARD, emergency_vet_record.RECORD, emergency_vet_record.CHANGE,
                  "ownership_transfer_last_id", "ownership_transfer_last_at"):
        query[field] = horse[field] if field in horse else {"$exists": False}
    return query


async def _in_transaction(db, apply):
    async with await db.client.start_session() as session:
        return await session.with_transaction(
            apply, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
            max_commit_time_ms=10000)


def _changed(message: str) -> HTTPException:
    return HTTPException(409, {"code": "transfer_review_changed", "message": message})


async def accept(db, user, transfer: Dict[str, Any], horse: Dict[str, Any], *, request_id: str,
                 reviewed_version: Optional[str], reason: Optional[str], snapshot: Dict[str, Any],
                 policy_version: str, previous_owner_people: Optional[List[str]] = None) -> Dict[str, Any]:
    """Record acceptance and the ownership change; leave the horse where it is.

    The caller has checked the request is ready for this user to accept.
    """
    if transfer.get("from_owner_user_id") not in owner_ids(horse):
        raise _changed("The horse's ownership changed after this transfer was proposed.")
    if horse.get("barn_id") != transfer.get("source_barn_id"):
        raise _changed("The horse is no longer at the barn this transfer was proposed from.")
    items = await critical_items(db, horse)
    if reviewed_version != review_version(transfer, horse, items):
        raise _changed("Something changed since you reviewed this transfer. Review it again before accepting.")

    tid, uid, now = transfer["id"], user["id"], _now()
    new_owner = transfer["to_owner_user_id"]   # founder C104: a guardian accepts for a minor, and the minor is the owner
    cross = _cross_barn(transfer)
    previous = owner_ids(horse)
    archive_id = f"hta_{tid}"
    reconciliation = {"state": "open" if (cross or items) else "not_required"}
    continuity = {
        "schema": SCHEMA, "version": 1,
        "state": HELD if reconciliation["state"] == "open" else COMPLETED,
        "critical_items": items,
        "stages": {
            "proposal": {"state": "recorded", "at": transfer.get("created_at"),
                         "by_user_id": transfer.get("created_by_user_id")},
            "acceptance": {"state": "recorded", "at": now, "by_user_id": uid, "by_name": _name(user),
                           "request_id": request_id, "reason_provided": bool(reason)},
            "physical_movement": {"state": "pending" if cross else "not_applicable",
                                  "from_barn_id": transfer.get("source_barn_id"),
                                  "to_barn_id": transfer.get("destination_barn_id") if cross else None,
                                  "move_id": None},
            "responsibility_access": {"state": "recorded", "at": now, "previous_owner_ids": previous,
                                      "new_owner_id": new_owner,
                                      "successor_access": "pending" if cross else "same_barn"},
            "reconciliation": reconciliation,
        },
    }
    if continuity["state"] == COMPLETED:
        continuity["completed_at"] = now
    ownership = {"owner_id": new_owner, "primary_owner_id": new_owner, "owner_user_id": new_owner,
                 "secondary_owner_ids": [], "owner_user_ids": [new_owner],
                 "ownership_transfer_last_id": tid, "ownership_transfer_last_at": now}

    async def apply(session):
        care = await emergency_vet_record.transfer_updates_for(db, horse, ownership, tid, now, session=session)
        claimed = await db[REQUESTS].update_one(
            {"id": tid, "to_owner_user_id": new_owner, "status": transfer.get("status"),
             "updated_at": transfer.get("updated_at"), "continuity": {"$exists": False}},
            {"$set": {"status": "accepted", "accepted_at": now, "updated_at": now,
                      "acceptance_reason_provided": bool(reason), "archive_id": archive_id,
                      "continuity": continuity, "from_owner_people": previous_owner_people or [],
                      "acceptance_notices": "due"}},  # FF-07-R008: cleared once they are sent
            session=session)
        if claimed.matched_count != 1:
            raise _changed("This transfer changed while you were accepting it. Review it again.")
        await db[ARCHIVES].insert_one({"_id": archive_id, "id": archive_id, "transfer_id": tid,
                                       "horse_id": horse["id"], "policy_version": policy_version,
                                       "created_at": now, "snapshot": snapshot}, session=session)
        moved = await db.horses.update_one(_horse_guard(horse), {"$set": {**ownership, **care}}, session=session)
        if moved.matched_count != 1:
            raise _changed("The horse's record changed while you were accepting. Review it again.")
        from core.horse_scope import take_off_the_list
        await take_off_the_list(db, horse["id"], new_owner, session=session)
        # The care captured for handover is the care in this snapshot.
        if _as_reviewed(await critical_items(db, horse, session)) != _as_reviewed(items):
            raise _changed("The horse's care changed while you were accepting. Review it again.")

    await _in_transaction(db, apply)
    if cross:
        await grant_successor_access(db, await load(db, tid))
    return await load(db, tid)


async def load(db, transfer_id: str) -> Dict[str, Any]:
    row = await db[REQUESTS].find_one({"id": transfer_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Transfer request not found.")
    return row


async def _bump(db, transfer: Dict[str, Any], changes: Dict[str, Any]) -> bool:
    """Apply a continuity change only if nobody else changed it first."""
    version = transfer["continuity"]["version"]
    result = await db[REQUESTS].update_one(
        {"id": transfer["id"], "continuity.version": version},
        {"$set": {**changes, "continuity.version": version + 1, "updated_at": _now()}})
    return result.matched_count == 1


async def grant_successor_access(db, transfer: Dict[str, Any]) -> str:
    """Let the new owner reach the barn their horse is still at, the same way a
    move keeps an owner with horses at two barns (FD-2026-10-05-50). A failure
    is recorded, not hidden, and can be retried."""
    stage = transfer["continuity"]["stages"]["responsibility_access"]
    if stage.get("successor_access") not in ("pending", "failed"):
        return stage.get("successor_access")
    barn_id = transfer["source_barn_id"]
    owner = await db.users.find_one({"id": transfer["to_owner_user_id"]}, {"_id": 0, "password_hash": 0})
    outcome = "failed"
    try:
        if owner and owner.get("barn_id") == barn_id:
            outcome = "already_at_barn"
        elif owner:
            from core.account_memberships import upsert_invite_membership
            await upsert_invite_membership(
                db, owner, invite={"role": "horse_owner", "id": transfer["id"],
                                   "invited_by_id": transfer.get("created_by_user_id")},
                barn_id=barn_id, is_primary=False)
            outcome = "membership_granted"
    except Exception:  # noqa: BLE001 - the stage records the failure for a retry
        log.exception("successor access for transfer %s failed", transfer["id"])
    await _bump(db, transfer, {"continuity.stages.responsibility_access.successor_access": outcome})
    return outcome


def _current_barn(transfer: Dict[str, Any]) -> Optional[str]:
    physical = transfer["continuity"]["stages"]["physical_movement"]
    return physical.get("to_barn_id") if physical["state"] == "completed" else transfer.get("source_barn_id")


def _is_new_owner(user, transfer, acting: bool = False) -> bool:
    """The new owner, or ``acting``: this person stands for them now (founder C104; ``stands_for_owner``, read live)."""
    return acting or user.get("id") == transfer.get("to_owner_user_id")


async def _acting(db, user, transfer: Dict[str, Any]) -> bool:
    return await stands_for_owner(db, user, transfer.get("to_owner_user_id"), transfer.get("source_barn_id"))


def _is_management_at(user, barn_id) -> bool:
    return bool(barn_id) and barn_scope.is_barn_management(user) and user.get("barn_id") == barn_id


def may_see_care_labels(user, transfer: Dict[str, Any], acting: bool = False) -> bool:
    """Critical item names are care records. Before acceptance only the people
    who already hold them see the names; the new owner sees counts until the
    transfer is accepted (transfer policy v1)."""
    if not transfer.get("continuity"):
        return (user.get("id") == transfer.get("from_owner_user_id")
                or _is_management_at(user, transfer.get("source_barn_id")))
    return _is_new_owner(user, transfer, acting) or any(
        _is_management_at(user, transfer.get(k)) for k in ("source_barn_id", "destination_barn_id"))


ACCEPTABLE = ("pending_acceptance", "barn_approved")   # the statuses a new owner can accept from


def _without_labels(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"id": item["id"], "kind": item["kind"]} for item in items]


def _items_for(user, transfer: Dict[str, Any], items: List[Dict[str, Any]], acting: bool = False) -> List[Dict[str, Any]]:
    return items if may_see_care_labels(user, transfer, acting) else _without_labels(items)


def project(user, transfer: Dict[str, Any], acting: bool = False) -> Optional[Dict[str, Any]]:
    """What this person sees of the stages and what they may do next."""
    continuity = transfer.get("continuity")
    if not continuity:
        return None
    stages = continuity["stages"]
    physical, reconciliation = stages["physical_movement"], stages["reconciliation"]
    hold: List[str] = []
    if physical["state"] in ("pending", "starting", "in_progress"):
        hold.append("physical_movement_" + ("pending" if physical["state"] == "pending" else "in_progress"))
    if reconciliation["state"] == "open":
        hold.append("reconciliation_pending")
    held = continuity["state"] == HELD
    managing_here = _is_management_at(user, _current_barn(transfer))
    return {
        "state": continuity["state"], "version": continuity["version"], "hold_reasons": hold,
        "critical_items": _items_for(user, transfer, continuity["critical_items"], acting), "stages": stages,
        "completed_at": continuity.get("completed_at"),
        "can_start_move": held and physical["state"] == "pending" and (
            _is_new_owner(user, transfer, acting) or _is_management_at(user, transfer.get("source_barn_id"))),
        "can_reconcile": held and physical["state"] in ("completed", "not_applicable")
        and reconciliation["state"] == "open" and (_is_new_owner(user, transfer, acting) or managing_here),
        "can_retry_successor_access": held and _is_new_owner(user, transfer, acting)
        and stages["responsibility_access"].get("successor_access") in ("pending", "failed"),
    }


def waiting_on(transfer: Dict[str, Any]) -> Optional[str]:
    """What's left of an accepted transfer that's still held, in words for the barns doing it, or None."""
    state = transfer.get("continuity") or {}
    if state.get("state") != HELD:
        return None
    stages = state.get("stages") or {}
    moving = (stages.get("physical_movement") or {}).get("state") == "pending"
    checking = (stages.get("reconciliation") or {}).get("state") == "open"
    return ("The horse's move and the handover check are" if moving and checking else "The horse's move is" if moving
            else "The handover check is" if checking else "The rest of the handover is")


async def sync_physical(db, transfer: Dict[str, Any]) -> Dict[str, Any]:
    """Derive the physical stage from where the horse is and the moves open
    for it. A move made outside the transfer, a lost stage update or a crash
    between steps therefore cannot leave the stage wrong for long: the next
    read corrects it. Returns the current transfer."""
    from core import horse_moves
    continuity = transfer.get("continuity")
    if not continuity or continuity["state"] != HELD:
        return transfer
    physical = continuity["stages"]["physical_movement"]
    if physical["state"] in ("not_applicable", "completed"):
        return transfer
    if physical["state"] == "starting" and physical.get("starting_at", "") > _ago(STARTING_GRACE_SECONDS):
        return transfer  # a start is being made now
    to = physical["to_barn_id"]
    horse = await db.horses.find_one({"id": transfer["horse_id"]}, {"_id": 0, "barn_id": 1, "move_id": 1, "moved_at": 1})
    update = {k: v for k, v in physical.items() if k not in ("starting_at", "starting_by_user_id")}
    if horse and horse.get("barn_id") == to:
        update.update(state="completed", move_id=horse.get("move_id") or physical.get("move_id"),
                      completed_at=horse.get("moved_at") or _now())
    else:
        open_move = await db[horse_moves.COLLECTION].find_one(
            {"horse_id": transfer["horse_id"], "kind": horse_moves.KIND_FACILITY, "destination_barn_id": to,
             "status": {"$in": list(horse_moves.OPEN_STATUSES)}}, {"_id": 0, "id": 1})
        if open_move:
            update.update(state="in_progress", move_id=open_move["id"])
        else:
            update.update(state="pending", move_id=None)
            if physical.get("move_id"):
                last = await db[horse_moves.COLLECTION].find_one({"id": physical["move_id"]}, {"_id": 0, "status": 1})
                if last and last.get("status") in ("declined", "cancelled"):
                    update.update(last_move_id=physical["move_id"], last_move_outcome=last["status"])
    if update == physical:
        return transfer
    await _bump(db, transfer, {"continuity.stages.physical_movement": update})  # if lost, the next read derives it again
    return await load(db, transfer["id"])


STARTING_GRACE_SECONDS = 60


def _ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


async def start_move(db, user, transfer: Dict[str, Any], *, note: Optional[str]) -> Dict[str, Any]:
    """Begin the physical move, as an ordinary facility move linked to this
    transfer. The receiving barn still accepts the horse itself."""
    from core import horse_moves
    transfer = await sync_physical(db, transfer)
    physical = transfer["continuity"]["stages"]["physical_movement"]
    if physical["state"] in ("in_progress", "starting"):
        return transfer
    view = project(user, transfer, await _acting(db, user, transfer))
    if not view or not view["can_start_move"]:
        raise HTTPException(403, "Only the new owner or the barn the horse is at can start its move.")
    # Claim the start first, so two people pressing it at once make one move.
    claimed = {**physical, "state": "starting", "starting_at": _now(), "starting_by_user_id": user.get("id")}
    if not await _bump(db, transfer, {"continuity.stages.physical_movement": claimed}):
        return await sync_physical(db, await load(db, transfer["id"]))
    try:
        move = await horse_moves.start_facility_move(
            db, user, horse_id=transfer["horse_id"], destination_barn_id=physical["to_barn_id"],
            note=note, transfer_id=transfer["id"])
    except BaseException:
        current = await load(db, transfer["id"])
        await _bump(db, current, {"continuity.stages.physical_movement": physical})
        raise
    current = await load(db, transfer["id"])
    await _bump(db, current, {"continuity.stages.physical_movement": {
        **physical, "state": "in_progress", "move_id": move["id"], "started_at": _now(),
        "started_by_user_id": user.get("id")}})
    return await sync_physical(db, await load(db, transfer["id"]))


async def on_move_finished(db, move: Dict[str, Any]) -> None:
    """Called by horse_moves when a facility move ends. The move's own outcome
    is already saved: nothing here may fail it."""
    try:
        rows = await db[REQUESTS].find({"horse_id": move.get("horse_id"), "status": "accepted",
                                        "continuity.state": HELD}, {"_id": 0}).to_list(20)
        for transfer in rows:
            await sync_physical(db, transfer)
    except Exception:  # noqa: BLE001 - every read derives the stage again
        log.exception("transfer stage sync after move %s failed", move.get("id"))


async def reconcile(db, user, transfer: Dict[str, Any], *, request_id: str, continuity_version: Optional[int],
                    acknowledged: List[str], note: Optional[str]) -> Dict[str, Any]:
    """Close the case once every critical care item is confirmed handed over."""
    stage = transfer["continuity"]["stages"]["reconciliation"]
    if stage["state"] == "recorded" and stage.get("request_id") == request_id:
        return transfer
    view = project(user, transfer, await _acting(db, user, transfer))
    if not view or not view["can_reconcile"]:
        if view and view["hold_reasons"] and view["hold_reasons"][0].startswith("physical_movement"):
            raise HTTPException(409, "The horse has not arrived at its new barn yet.")
        raise HTTPException(403, "Only the new owner or the management of the barn the horse is at can reconcile.")
    if continuity_version != transfer["continuity"]["version"]:
        raise _changed("This transfer changed since you opened it. Review it again.")
    required = {item["id"] for item in transfer["continuity"]["critical_items"]}
    if set(acknowledged or []) != required:
        raise HTTPException(422, "Confirm each critical care item has been handed over.")
    now = _now()
    recorded = {"state": "recorded", "at": now, "by_user_id": user.get("id"), "by_name": _name(user),
                "request_id": request_id, "acknowledged": sorted(required),
                "note": (note or "").strip()[:1000] or None}
    if not await _bump(db, transfer, {"continuity.stages.reconciliation": recorded,
                                      "continuity.state": COMPLETED, "continuity.completed_at": now}):
        raise _changed("This transfer changed while you were saving. Review it again.")
    return await load(db, transfer["id"])
