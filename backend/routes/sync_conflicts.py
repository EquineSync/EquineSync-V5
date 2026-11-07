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
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import audit
from core.field_reliability import SYNC_CONFLICTS, SYNC_CONFLICT_DECISIONS, now_iso
from core.horse_scope import fenced_horse_ids
from core.tenancy import barn_filter, resolve_barn_id

_LIST_ROLES = {"admin", "barn_manager", "barn_owner", "groom", "working_student", "trainer", "staff", "vet"}


class ResolveIn(BaseModel):
    decision: str
    note: Optional[str] = None


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["sync-conflicts"])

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
        rows = await db[SYNC_CONFLICTS].find(q, {"_id": 0}).sort("created_at", -1).to_list(limit)
        return {"items": rows, "count": len(rows)}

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

    async def _write_held_medication_log(conflict: Dict[str, Any], user) -> str:
        inc = dict(conflict.get("incoming") or {})
        log_id = f"ml_{uuid.uuid4().hex[:24]}"
        # The medication, not the held row: a merge since the write was held moves the medication to the kept horse.
        med = await db.medications.find_one({"id": inc.get("medication_id"), "barn_id": conflict["barn_id"]},
                                            {"_id": 0, "horse_id": 1})
        doc = {
            "id": log_id,
            "barn_id": conflict["barn_id"],
            "horse_id": (med or {}).get("horse_id") or conflict.get("horse_id"),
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
        written_id = None
        if body.decision in ("write_incoming", "both_distinct") and not conflict.get("incoming_written_id"):
            if conflict["kind"] == "daily_check":
                written_id = await _write_held_daily_check(conflict, user)
            elif conflict["kind"] == "medication_log":
                written_id = await _write_held_medication_log(conflict, user)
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
