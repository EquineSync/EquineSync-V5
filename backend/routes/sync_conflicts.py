"""routes/sync_conflicts.py — WS-D4 staff review of held queued writes.

A queued field write that matched an existing record on arrival was not
written as a second record; it sits here until a staff member decides.
Listing is any in-barn staff role; resolving is barn management (admin, barn owner or barn manager).

Decisions:
  keep_existing   the held payload is discarded; the existing record stands.
  write_incoming  the held payload is written as its own record (the reviewer
                  has confirmed it was a distinct act).
  both_distinct   same as write_incoming, recorded with that reason.
For an incident conflict the incoming report was already written (safety
reports are never dropped), so every decision only closes the review.
For a held daily-check change (``daily_check_amend``, FF-39-R006 D5) the
decisions are keep_existing, which leaves the check as it is, and
write_incoming, which applies the change to the check through the horse
ledger's own amendment path (its audit row and its alert).

FF-39-R006 D4: the list names the fields that differ and sends no values. A held write's values show only in its own
comparison, to barn staff who may read its record, and a decision on a held change names the check version its
screen showed.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import audit
from core.field_reliability import SYNC_CONFLICTS, SYNC_CONFLICT_DECISIONS, decisions_for, field_differences, now_iso
from core.horse_scope import fenced_horse_ids
from core.tenancy import barn_filter, resolve_barn_id
from routes.admin_portal._helpers import _redact_stripe_in_string

_LIST_ROLES = {"admin", "barn_manager", "barn_owner", "groom", "working_student", "trainer", "staff", "vet"}

# FF-39-R006 D4: per held kind, its record's collection and the fields its review compares (the keys each route opens
# the conflict with), then the record's fields that say when its values were last written, first found first.
_COMPARED = {
    "daily_check": ("horse_daily_check_logs", ("status", "notes", "payload"), ("amended_at", "checked_at")),
    "daily_check_amend": ("horse_daily_check_logs", ("status", "notes", "payload"), ("amended_at", "checked_at")),
    "medication_log": ("medication_logs", ("status", "notes", "scheduled_time"), ("completed_at",)),
    "incident": ("incidents", ("type", "title", "severity", "description"), ("created_at",)),
}
_VERSION_CHANGED = "This check changed after you opened this list. Look at this change again before you choose."


def _safe(value: Any) -> Any:
    """The record reads' redaction (horse_ledger._scrub_strings): no Stripe-shaped string leaves a comparison."""
    if isinstance(value, str):
        return _redact_stripe_in_string(value)
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    return value


class ResolveIn(BaseModel):
    decision: str
    note: Optional[str] = None
    # FF-39-R006 D4: the held change's check version as the deciding screen showed it (the list's or the comparison's
    # ``existing_amended_at``). Checked when sent; a card opened before D4 sends none and reloads after each decision.
    existing_amended_at: Optional[str] = None


def build_router(*, db, get_current_user, held_change_appliers=None) -> APIRouter:
    """``held_change_appliers`` maps a held kind to the step that applies it to its record, filled by the route that
    owns that record when its router is built (routes/horse_ledger.py for ``daily_check_amend``)."""
    router = APIRouter(tags=["sync-conflicts"])
    appliers = held_change_appliers if held_change_appliers is not None else {}

    def _role(user) -> str:
        return (user.get("role") or "").strip().lower()

    @router.get("/sync-conflicts")
    async def list_conflicts(status: str = "open", horse_id: Optional[str] = None, limit: int = 50,
                             user=Depends(get_current_user)):
        if _role(user) not in _LIST_ROLES:
            raise HTTPException(403, "Insufficient role for sync review.")
        q: Dict[str, Any] = barn_filter(user, {})
        if status in ("open", "resolved"):
            q["status"] = status
        fenced = await fenced_horse_ids(db, user)  # FD-27: a held write shows the record it's about
        if horse_id in fenced:
            return {"items": [], "count": 0}
        if horse_id:
            q["horse_id"] = horse_id
        elif fenced:
            q["horse_id"] = {"$nin": fenced}
        limit = max(1, min(int(limit or 50), 200))
        # FF-39-R006 D4: names of the fields that differ, never their values; those are in the comparison below.
        rows = await db[SYNC_CONFLICTS].find(q, {"_id": 0, "incoming": 0}).sort("created_at", -1).to_list(limit)
        return {"items": rows, "count": len(rows)}

    @router.get("/sync-conflicts/{conflict_id}/comparison")
    async def compare_conflict(conflict_id: str, user=Depends(get_current_user)):
        """The record as it is now beside the held write, field by field, with when and by whom the held write was made.
        Only for barn staff, who read every record of these kinds in their barn, and never for a horse whose owner
        removed the reader (FD-27): the record's horse, and a medication note's medication's horse, are fenced."""
        from core import barn_scope
        if not barn_scope.is_barn_staff(user):
            raise HTTPException(403, "Insufficient role for sync review.")
        conflict = await db[SYNC_CONFLICTS].find_one(barn_filter(user, {"id": conflict_id}), {"_id": 0})
        if not conflict or conflict.get("kind") not in _COMPARED:
            raise HTTPException(404, "Sync conflict not found.")
        collection, keys, written_at = _COMPARED[conflict["kind"]]
        incoming = conflict.get("incoming") or {}
        if conflict["kind"] == "daily_check_amend":   # a change compares only the fields it sets
            keys = tuple(k for k in keys if k in incoming)
        record = None
        if conflict.get("existing_id"):
            record = await db[collection].find_one(barn_filter(user, {"id": conflict["existing_id"]}), {"_id": 0})
        current = record or {}
        horses = {conflict.get("horse_id"), current.get("horse_id")}
        if conflict["kind"] == "medication_log":
            horses.add(await _medication_horse(conflict))
        fenced = await fenced_horse_ids(db, user)
        if any(h in fenced for h in horses if h):
            raise HTTPException(404, "Sync conflict not found.")
        author = None
        if conflict.get("queued_by_user_id"):
            author = await db.users.find_one({"id": conflict["queued_by_user_id"]}, {"_id": 0, "full_name": 1})
        answer: Dict[str, Any] = {
            "id": conflict["id"], "kind": conflict["kind"], "item_label": conflict.get("item_label"),
            "fields": [{"field": k, "current": _safe(current.get(k)), "proposed": _safe(incoming.get(k)),
                        "differs": bool(field_differences(current, incoming, [k]))} for k in keys],
            "held_at": conflict.get("queued_at"),
            "held_by_name": (author or {}).get("full_name") or None,
            "record_at": next((current[k] for k in written_at if current.get(k)), None),
        }
        if conflict["kind"] == "daily_check_amend":
            answer["existing_amended_at"] = conflict.get("existing_amended_at")
            answer["edited_since_hold"] = current.get("amended_at") != conflict.get("existing_amended_at")
        return answer

    async def _write_held_daily_check(conflict: Dict[str, Any], user) -> str:
        inc = dict(conflict.get("incoming") or {})
        check_id = f"hdcl_{uuid.uuid4().hex[:24]}"
        doc = {
            "id": check_id,
            "horse_id": conflict["horse_id"],
            "barn_id": conflict["barn_id"],
            "task_id": inc.get("task_id"),
            "check_type": inc.get("check_type"),
            "status": inc.get("status") or "ok",
            "notes": inc.get("notes"),
            "payload": inc.get("payload") or {},
            "created_at": now_iso(),
            "checked_at": inc.get("checked_at") or conflict.get("queued_at") or now_iso(),
            "checked_by_user_id": conflict.get("queued_by_user_id"),
            "amended_at": None,
            "client_write_id": conflict.get("incoming_client_write_id"),
            "queued_at": conflict.get("queued_at"),
            "written_from_sync_conflict_id": conflict["id"],
        }
        await db.horse_daily_check_logs.insert_one(doc)
        return check_id

    async def _medication_horse(conflict: Dict[str, Any]) -> Optional[str]:
        """The held dose's horse: the medication's, not the held row's, since a merge since the write was held moves
        the medication to the kept horse. Read once per resolve, so the hold checks the horse the dose is written on
        (CodeRabbit on #1509)."""
        inc = conflict.get("incoming") or {}
        med = await db.medications.find_one({"id": inc.get("medication_id"), "barn_id": conflict["barn_id"]},
                                            {"_id": 0, "horse_id": 1})
        return (med or {}).get("horse_id") or None

    async def _write_held_medication_log(conflict: Dict[str, Any], user, med_horse: Optional[str]) -> str:
        inc = dict(conflict.get("incoming") or {})
        log_id = f"ml_{uuid.uuid4().hex[:24]}"
        doc = {
            "id": log_id,
            "barn_id": conflict["barn_id"],
            "horse_id": med_horse or conflict.get("horse_id"),
            "medication_id": inc.get("medication_id"),
            "scheduled_time": inc.get("scheduled_time"),
            "status": inc.get("status") or "given",
            "notes": inc.get("notes"),
            "completed_by": conflict.get("queued_by_user_id"),
            "completed_at": conflict.get("queued_at") or now_iso(),
            "client_log_id": conflict.get("incoming_client_write_id"),
            "client_write_id": conflict.get("incoming_client_write_id"),
            "queued_at": conflict.get("queued_at"),
            "schedule_conflict_state": "override_accepted",
            "written_from_sync_conflict_id": conflict["id"],
        }
        await db.medication_logs.insert_one(doc)
        return log_id

    async def _meet_the_queued_workers_hold(conflict: Dict[str, Any], med_horse: Optional[str]) -> None:
        """C65 (the lead, 15 Nov 2026): a held queued dose written as given is the queued worker's record, so it meets
        their urgent-instruction hold, not the manager's. The queue time is the device time: a dose queued before the
        urgent change is the truth about then, judged against the dose's scheduled time as a task's window is
        (care_instruction_reviews.require_reviewed). The refusal says whose review it waits for."""
        from core import care_instruction_reviews as cir
        inc = conflict.get("incoming") or {}
        worker = conflict.get("queued_by_user_id")
        status = str(inc.get("status") or "given").strip().lower()   # stored as queued, so as untidy as it came
        if status not in ("given", "completed") or not isinstance(worker, str) or not worker:
            return
        horses = [h for h in dict.fromkeys([med_horse, conflict.get("horse_id")]) if isinstance(h, str) and h]
        try:
            await cir.require_reviewed(db, {"id": worker}, conflict["barn_id"], horses, "done", conflict.get("queued_at"),
                                       {"scheduled_at": inc.get("scheduled_time")})
        except HTTPException as refusal:
            detail = refusal.detail if isinstance(refusal.detail, dict) else {}
            if refusal.status_code == 409 and detail.get("code") == "instruction_review_required":
                raise HTTPException(409, {**detail, "message": (
                    "The person who recorded this dose has an urgent care change for this horse they have not "
                    "reviewed yet. Once they review it, resolve this again.")}) from None
            raise

    @router.post("/sync-conflicts/{conflict_id}/resolve")
    async def resolve_conflict(conflict_id: str, body: ResolveIn, request: Request, user=Depends(get_current_user)):
        from core import barn_scope  # barn management resolves: admin, barn owner or manager (lead, 31 Oct)
        if not barn_scope.is_barn_management(user):
            raise HTTPException(403, "Only barn management (an admin, barn owner or barn manager) can resolve a sync conflict.")
        if body.decision not in SYNC_CONFLICT_DECISIONS:
            raise HTTPException(422, f"decision must be one of {list(SYNC_CONFLICT_DECISIONS)}")
        conflict = await db[SYNC_CONFLICTS].find_one(barn_filter(user, {"id": conflict_id}), {"_id": 0})
        if not conflict or conflict.get("horse_id") in await fenced_horse_ids(db, user):
            raise HTTPException(404, "Sync conflict not found.")
        if conflict.get("status") != "open":
            raise HTTPException(409, "Sync conflict already resolved.")
        if body.decision not in decisions_for(conflict["kind"]):
            raise HTTPException(422, f"decision must be one of {list(decisions_for(conflict['kind']))}")
        if conflict["kind"] == "daily_check_amend" and "existing_amended_at" in body.model_fields_set \
                and body.existing_amended_at != conflict.get("existing_amended_at"):
            # FF-39-R006 D4: another review carried this change on to a newer check since this screen read it.
            raise HTTPException(409, {"code": "sync_conflict_version_changed", "message": _VERSION_CHANGED})
        if conflict["kind"] == "daily_check_amend" and body.decision == "keep_existing" \
                and appliers.get("daily_check_amend_on_record") and await appliers["daily_check_amend_on_record"](conflict):
            # An Apply already wrote this change and did not finish: the check cannot be kept as it was.
            raise HTTPException(409, "This change is already on this check. Choose Apply This Change to finish its review.")
        written_id = None
        if body.decision in ("write_incoming", "both_distinct") and not conflict.get("incoming_written_id"):
            if conflict["kind"] == "daily_check_amend":
                written_id = await appliers["daily_check_amend"](conflict, user)
            elif conflict["kind"] == "daily_check":
                written_id = await _write_held_daily_check(conflict, user)
            elif conflict["kind"] == "medication_log":
                med_horse = await _medication_horse(conflict)   # read once: the horse checked is the horse written
                await _meet_the_queued_workers_hold(conflict, med_horse)   # before anything is written
                written_id = await _write_held_medication_log(conflict, user, med_horse)
        update = {
            "status": "resolved", "decision": body.decision, "resolved_at": now_iso(),
            "resolved_by_user_id": user.get("id"), "resolution_note_present": bool(body.note),
            "written_id": written_id or conflict.get("incoming_written_id"),
        }
        await db[SYNC_CONFLICTS].update_one({"id": conflict_id}, {"$set": update})
        await audit.record(
            action="sync_conflict.resolved", user=user, request=request, barn_id=resolve_barn_id(user),
            resource_type="sync_conflict", resource_id=conflict_id,
            metadata={"kind": conflict["kind"], "decision": body.decision, "written_id": update["written_id"]},
        )
        conflict.update(update)
        return conflict

    return router
