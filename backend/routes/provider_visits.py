"""routes/provider_visits.py — planned provider visits with flexible timing
and per-horse results (FF-26-R002, FF-26-R005). See core/provider_visits.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``provider_visits``.

Provider side (provider roles, Premium ``client_notes``, current grant per horse):
  POST /service-provider/visits                        plan a visit
  GET  /service-provider/visits                        own visits, with state and summary
  POST /service-provider/visits/{id}/reschedule        new timing; the old one is kept
  POST /service-provider/visits/{id}/cancel
  POST /service-provider/visits/{id}/results           one horse's result, or a correction

Horse side (the owner, or the barn's staff with health:read):
  GET  /horses/{horse_id}/provider-visits              this horse's part of every visit
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_booking_requests as bk
from core import provider_visit_requests as vr
from core import provider_visits as pv
from core.horse_ledger_grants import is_removed_custodian
from core.provider_lessee_reads import is_active_lessee
from core.permissions import require_permission
from core.provider_access import is_provider_user
from core.provider_entitlements import require_provider_capability
from core.tenancy import resolve_barn_id

HEALTH_READ = "health:read"


class PlanIn(BaseModel):
    horse_ids: List[str] = Field(..., min_length=1, max_length=pv.MAX_HORSES)
    category: str = Field(..., max_length=40)
    service: str = Field(..., min_length=1, max_length=200)
    timing: Dict[str, Any]
    operation_id: Optional[str] = None
    visit_mode: Optional[str] = Field(None, max_length=20)   # in_person (default) or virtual, with visit_modes on


class RescheduleIn(BaseModel):
    timing: Dict[str, Any]
    reason: Optional[str] = Field(None, max_length=500)
    expected_revision: int = Field(..., ge=0)


class CancelIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)
    expected_revision: int = Field(..., ge=0)


class ResultIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=120)
    outcome: str = Field(..., max_length=20)
    service_performed: Optional[str] = Field(None, max_length=500)
    notes: Optional[str] = Field(None, max_length=4000)
    remaining_work: Optional[str] = Field(None, max_length=2000)
    follow_up_due: Optional[str] = Field(None, max_length=20)
    performed_on: Optional[str] = Field(None, max_length=20)
    corrects_version: Optional[int] = Field(None, ge=1)
    operation_id: Optional[str] = None
    expected_revision: int = Field(..., ge=0)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-visits"])

    def _enabled() -> None:
        if not pv.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _provider(user, request: Request, resource_id: Optional[str] = None) -> None:
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        await require_provider_capability(db, user, pv.CAPABILITY, request=request,
                                          resource_type="provider_visit", resource_id=resource_id)

    async def _audit(action, user, request, row, **metadata):
        await audit.record(action=f"provider.visit.{action}", user=user, request=request, barn_id=row.get("barn_id"),
                           resource_type="provider_visit", resource_id=row["id"], metadata=metadata)

    @router.post("/service-provider/visits", status_code=201, dependencies=gated)
    async def plan(body: PlanIn, request: Request, user=Depends(get_current_user)):
        await _provider(user, request)
        pv.refuse_server_operation(body.operation_id)   # the accept and booking paths plan under those ids (#2073)
        row, created = await pv.plan(db, user, horse_ids=body.horse_ids, category=body.category,
                                     service=body.service, timing=body.timing, operation_id=body.operation_id,
                                     visit_mode=body.visit_mode)
        if created:
            await _audit("planned", user, request, row, horse_ids=row["horse_ids"], mode=row["timing"]["mode"])
        return await pv.view(db, row)

    @router.get("/service-provider/visits", dependencies=gated)
    async def own(request: Request, user=Depends(get_current_user)):
        await _provider(user, request)
        return {"items": await pv.for_provider(db, user), **({"visit_modes": True} if pv.modes_enabled() else {})}

    @router.post("/service-provider/visits/{visit_id}/reschedule", dependencies=gated)
    async def reschedule(visit_id: str, body: RescheduleIn, request: Request, user=Depends(get_current_user)):
        await _provider(user, request, visit_id)
        row = await pv.reschedule(db, user, visit_id, timing=body.timing, reason=body.reason,
                                  expected_revision=body.expected_revision)
        await _audit("rescheduled", user, request, row, mode=row["timing"]["mode"])
        await vr.visit_changed(db, row, "rescheduled")   # a barn's group visit: the owner side is told
        await bk.visit_changed(db, row, "rescheduled")   # a booking request: it takes the new time, the requester told
        return await pv.view(db, row)

    @router.post("/service-provider/visits/{visit_id}/cancel", dependencies=gated)
    async def cancel(visit_id: str, body: CancelIn, request: Request, user=Depends(get_current_user)):
        await _provider(user, request, visit_id)
        row = await pv.cancel(db, user, visit_id, reason=body.reason, expected_revision=body.expected_revision)
        await _audit("cancelled", user, request, row)
        await vr.visit_changed(db, row, "cancelled")
        await bk.visit_changed(db, row, "cancelled")     # a booking request: it closes or shows the cancel
        return await pv.view(db, row)

    @router.post("/service-provider/visits/{visit_id}/results", dependencies=gated)
    async def result(visit_id: str, body: ResultIn, request: Request, user=Depends(get_current_user)):
        await _provider(user, request, visit_id)
        from core import provider_service_closure

        async def repair(visit):   # a replay refused once the grant ended still repairs the care ledger (#2054)
            await provider_service_closure.sync_ledger(db, visit, body.horse_id, user=user, request=request)
        row, created = await pv.record_result(
            db, user, visit_id, horse_id=body.horse_id, outcome=body.outcome,
            service_performed=body.service_performed, notes=body.notes, remaining_work=body.remaining_work,
            follow_up_due=body.follow_up_due, performed_on=body.performed_on,
            corrects_version=body.corrects_version, operation_id=body.operation_id,
            expected_revision=body.expected_revision, repair=repair)
        if created:
            await _audit("result_recorded", user, request, row, horse_id=body.horse_id, outcome=body.outcome,
                         correction=body.corrects_version is not None)
        # FF-46-R008 (PROVIDER_FEATURES=service_closure): a completion goes into the care ledger; a replay
        # repeats it safely, so a retried write heals a ledger write that did not happen. FF-10-R010: the answer
        # says when the entry wasn't written (care_ledger), and whether sending the same result again can help.
        synced = await provider_service_closure.sync_ledger(db, row, body.horse_id, user=user, request=request)
        out = await pv.view(db, row)
        word = provider_service_closure.ledger_outcome(synced)
        return {**out, "care_ledger": word} if word else out

    @router.get("/horses/{horse_id}/provider-visits", dependencies=gated)
    async def horse_visits(horse_id: str, user=Depends(get_current_user)):
        if is_provider_user(user):
            raise HTTPException(403, "Providers read their visits through /service-provider/visits")
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        # The owner side reads as an owner (founder, 31 Oct 2026 15:21Z: everything about the care of an owner's
        # horse is visible to the owner): a direct owner, an owner named through a linked owner record, or a
        # minor owner's verified guardian, the same scope Care's reads use. Management access is unchanged.
        from core.care_item_instructions import speaks_for_horse
        owner = bool(horse) and await speaks_for_horse(db, user, horse, horse.get("barn_id") or "")
        # Founder decision 27 Oct 2026 ("All three"): an active leasee reads, read-only, the visits made in the
        # horse's current barn (barn-scoped like the FD-08 lessee reads; the owner sees every barn's).
        lessee = not owner and bool(horse) and not is_removed_custodian(user, horse) \
            and await is_active_lessee(db, user, horse)
        if not owner and not lessee:
            # FD-27: a custodian the owner removed gets the same 404 as another barn's horse.
            if not horse or horse.get("barn_id") != resolve_barn_id(user) or is_removed_custodian(user, horse):
                raise HTTPException(404, "Horse not found")
            require_permission(user, HEALTH_READ)
        # What the provider typed is for the owner side and an active leasee (founder Q2, 31 Oct 2026): barn
        # management reads each result's structured rest, not the typed words (13:10Z; lead decision 31 Oct).
        items = await pv.for_horse(db, horse, owner=owner, provider_words=owner or lessee)
        if owner:
            from core import provider_word_sharing as ws   # imports core.provider_visits
            await ws.owner_choices(db, user, horse, items)
            from core import dispute_cases   # FF-46-R010: adds can_complain, only under PROVIDER_FEATURES=disputes
            await dispute_cases.offer_visit_complaints(db, user, horse, items)
        return {"items": items}

    return router
