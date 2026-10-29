"""routes/provider_visit_prep.py — "Visit prep": what happens before a
provider's visit (FF-26-R004). See core/provider_visit_prep.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``visit_prep``.

Provider side (provider roles, Premium ``client_notes``):
  POST /service-provider/visit-prep/templates        a reusable "Before the visit" template
  GET  /service-provider/visit-prep/templates
  POST /service-provider/visit-prep                  apply a template to a granted horse and a day
  GET  /service-provider/visit-prep                  own visit-prep lists

Horse side (the owner; the barn's staff with health:read; the horse's trainer):
  GET  /horses/{horse_id}/visit-prep
  POST /horses/{horse_id}/visit-prep/{list_id}/items/{key}   the assignee's outcome, or a readiness answer
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_visit_prep as prep
from core.horse_ledger_grants import is_removed_custodian
from core.leasee_grants import is_assigned_trainer, is_owner_of
from core.provider_lessee_reads import is_active_lessee
from core.permissions import require_permission
from core.provider_access import is_provider_user
from core.provider_entitlements import require_provider_capability
from core.tenancy import resolve_barn_id

HEALTH_READ = "health:read"


class TemplateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    items: List[Dict[str, Any]] = Field(..., min_length=1, max_length=prep.MAX_ITEMS)


class ApplyIn(BaseModel):
    template_id: str = Field(..., min_length=1, max_length=120)
    horse_id: str = Field(..., min_length=1, max_length=120)
    day: str = Field(..., max_length=20)
    assignments: Dict[str, str] = Field(default_factory=dict)


class RecordIn(BaseModel):
    value: str = Field(..., max_length=20)
    note: Optional[str] = Field(None, max_length=500)
    expected_recorded_at: Optional[str] = Field(None, max_length=40)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-visit-prep"])

    def _enabled() -> None:
        if not prep.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _provider(user, request: Request) -> None:
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        await require_provider_capability(db, user, prep.CAPABILITY, request=request,
                                          resource_type="provider_visit_prep")

    async def _horse(user, horse_id: str, *, write: bool = False) -> Dict[str, Any]:
        if is_provider_user(user):
            raise HTTPException(403, "Providers read visit prep through /service-provider/visit-prep")
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if horse and is_owner_of(user, horse):
            return horse
        if not horse or is_removed_custodian(user, horse):  # FD-27: the same 404 as another barn's horse
            raise HTTPException(404, "Horse not found")
        # Founder decision 27 Oct 2026 ("All three"): an active leasee reads visit prep, read-only.
        if await is_active_lessee(db, user, horse):
            if write:
                raise HTTPException(403, "A leasee reads visit prep; the owner or the barn answers it.")
            return horse
        if is_assigned_trainer(user, horse):
            return horse
        if horse.get("barn_id") != resolve_barn_id(user):
            raise HTTPException(404, "Horse not found")
        require_permission(user, HEALTH_READ)
        return horse

    @router.post("/service-provider/visit-prep/templates", status_code=201, dependencies=gated)
    async def create_template(body: TemplateIn, request: Request, user=Depends(get_current_user)):
        await _provider(user, request)
        row = await prep.create_template(db, user, name=body.name, items=body.items)
        await audit.record(action="provider.visit_prep.template_created", user=user, request=request,
                           resource_type="provider_visit_prep_template", resource_id=row["id"])
        return row

    @router.get("/service-provider/visit-prep/templates", dependencies=gated)
    async def templates(request: Request, user=Depends(get_current_user)):
        await _provider(user, request)
        return {"items": await prep.list_templates(db, user), "kinds": list(prep.KINDS)}

    @router.post("/service-provider/visit-prep", status_code=201, dependencies=gated)
    async def apply(body: ApplyIn, request: Request, user=Depends(get_current_user)):
        await _provider(user, request)
        out = await prep.apply_template(db, user, template_id=body.template_id, horse_id=body.horse_id,
                                        day=body.day, assignments=body.assignments)
        await audit.record(action="provider.visit_prep.applied", user=user, request=request,
                           barn_id=out.get("barn_id"), resource_type="provider_visit_prep", resource_id=out["id"],
                           metadata={"horse_id": out["horse_id"], "day": out["day"]})
        return out

    @router.get("/service-provider/visit-prep", dependencies=gated)
    async def own(request: Request, user=Depends(get_current_user)):
        await _provider(user, request)
        return {"items": await prep.list_for_provider(db, user)}

    @router.get("/horses/{horse_id}/visit-prep", dependencies=gated)
    async def for_horse(horse_id: str, user=Depends(get_current_user)):
        return {"items": await prep.list_for_horse(db, await _horse(user, horse_id))}

    @router.post("/horses/{horse_id}/visit-prep/{list_id}/items/{key}", dependencies=gated)
    async def record(horse_id: str, list_id: str, key: str, body: RecordIn, request: Request,
                     user=Depends(get_current_user)):
        horse = await _horse(user, horse_id, write=True)
        out = await prep.record(db, user, horse, list_id, key, value=body.value, note=body.note,
                                expected_recorded_at=body.expected_recorded_at)
        await audit.record(action="provider.visit_prep.item_recorded", user=user, request=request,
                           barn_id=horse.get("barn_id"), resource_type="provider_visit_prep", resource_id=list_id,
                           metadata={"key": key, "value": body.value})
        return out

    return router
