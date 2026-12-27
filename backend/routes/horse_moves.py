"""Moving a horse to a new facility or a new trainer (FD-2026-10-05-49).
The rules are in core/horse_moves.py."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from core import audit, barn_joining
from core import horse_moves as hm


class FacilityMoveIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=64)
    destination_barn_id: str = Field(..., min_length=1, max_length=64)
    note: Optional[str] = Field(None, max_length=500)


class TrainerMoveIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=64)
    new_trainer_user_id: str = Field(..., min_length=1, max_length=64)
    note: Optional[str] = Field(None, max_length=500)


class DeclineIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["horse-moves"])

    async def _audit(action: str, user, request: Request, row, status_code: int = 200, extra=None) -> None:
        metadata = {"kind": row.get("kind"), "horse_id": row.get("horse_id"), "status": row.get("status"),
                    "source_barn_id": row.get("source_barn_id"), "destination_barn_id": row.get("destination_barn_id"),
                    "owner_account_outcome": row.get("owner_account_outcome"),
                    "carried_counts": row.get("carried_counts"),
                    "retained_deleted_counts": row.get("retained_deleted_counts"),
                    # The clinical archive (the lead on #1672, 8028475205): per collection, which happened.
                    "retained_archived_counts": row.get("retained_archived_counts"),
                    "retained_kept_for_other_horse": row.get("retained_kept_for_other_horse"), **(extra or {})}
        await audit.record(action=action, user=user, request=request, resource_type="horse_move", resource_id=row["id"],
                           outcome="success", status_code=status_code, metadata=metadata, _db=db)

    @router.get("/horse-moves")
    async def list_moves(user=Depends(get_current_user)):
        return await hm.list_for(db, user)

    @router.get("/horse-moves/barns")
    async def search_destination_barns(q: str = "", user=Depends(get_current_user)):
        return await barn_joining.search_barns(db, q)

    @router.get("/horse-moves/trainers")
    async def trainers_for_horse(horse_id: str, user=Depends(get_current_user)):
        return await hm.trainers_for_horse(db, user, horse_id)

    @router.post("/horse-moves/facility", status_code=201)
    async def start_facility_move(body: FacilityMoveIn, request: Request, user=Depends(get_current_user)):
        row = await hm.start_facility_move(db, user, horse_id=body.horse_id, destination_barn_id=body.destination_barn_id, note=body.note)
        await _audit("horse_move.started", user, request, row, 201)
        return hm.view(user, row)

    @router.post("/horse-moves/trainer", status_code=201)
    async def start_trainer_move(body: TrainerMoveIn, request: Request, user=Depends(get_current_user)):
        row = await hm.start_trainer_move(db, user, horse_id=body.horse_id, new_trainer_user_id=body.new_trainer_user_id, note=body.note)
        await _audit("horse_move.started", user, request, row, 201)
        return hm.view(user, row)

    @router.post("/horse-moves/{move_id}/approve")
    async def approve_move(move_id: str, request: Request, user=Depends(get_current_user)):
        row = await hm.approve(db, user, move_id)
        await _audit("horse_move.completed" if row.get("status") == "completed" else "horse_move.approved", user, request, row)
        return row

    @router.post("/horse-moves/{move_id}/decline")
    async def decline_move(move_id: str, body: DeclineIn, request: Request, user=Depends(get_current_user)):
        row = await hm.decline(db, user, move_id, body.reason)
        await _audit("horse_move.declined", user, request, row)
        return row

    @router.post("/horse-moves/{move_id}/cancel")
    async def cancel_move(move_id: str, request: Request, user=Depends(get_current_user)):
        row = await hm.cancel(db, user, move_id)
        await _audit("horse_move.cancelled", user, request, row)
        return row

    @router.post("/horse-moves/{move_id}/delete-retained")
    async def delete_retained_records(move_id: str, request: Request, user=Depends(get_current_user)):
        # What a legal hold kept back, and which hold, goes to the audit row only (the lead on #1672, 8023155691).
        report: dict = {}
        row = await hm.delete_retained(db, user, move_id, report=report)
        await _audit("horse_move.retained_records_deleted", user, request, row, extra=report)
        return row

    @router.post("/horse-moves/{move_id}/delete-my-training")
    async def delete_my_training_records(move_id: str, request: Request, user=Depends(get_current_user)):
        row = await hm.delete_own_training(db, user, move_id)
        await _audit("horse_move.own_training_records_deleted", user, request, row)
        return row

    from core.transition_editor_commands import register_moves
    register_moves(router, db, get_current_user, {**globals(), **locals()})
    return router
