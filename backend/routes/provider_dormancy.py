"""routes/provider_dormancy.py — provider dormancy, part A of FF-46-R009
(founder decision 27 Oct 2026, B17, 365 days). See core/provider_dormancy.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``dormancy``.

The horse's current adult owner, or a minor owner's verified guardian:
  GET  /me/dormant-providers                                  dormant providers with access to their horses
  POST /me/dormant-providers/{provider_user_id}/revoke        end that provider's own grants on them

Platform staff (super_admin, platform_admin):
  POST /admin/provider-dormancy/run                           one pass (the daily job, on demand)
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from core import audit
from core import provider_dormancy as pd
from core.permissions import require_platform_role


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-dormancy"])

    def _enabled() -> None:
        if not pd.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    @router.get("/me/dormant-providers", dependencies=gated)
    async def owner_view(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        return {"items": await pd.owner_view(db, user, horse_id)}

    @router.post("/me/dormant-providers/{provider_user_id}/revoke", dependencies=gated)
    async def revoke(provider_user_id: str, request: Request, user=Depends(get_current_user)):
        out = await pd.revoke_for_owner(db, user, provider_user_id, request=request)
        await audit.record(action="provider_dormancy.owner_revoked", user=user, request=request,
                           resource_type="provider_dormancy", resource_id=provider_user_id,
                           metadata={"horse_ids": out["horse_ids"], "ledger_grants_ended": out["ledger_grants_ended"],
                                     "assignments_ended": out["assignments_ended"],
                                     "assignment_ids": out["assignment_ids"],
                                     "on_behalf_of": out["on_behalf_of"]})
        return out

    @router.post("/admin/provider-dormancy/run", dependencies=gated)
    async def run_pass(request: Request, user=Depends(get_current_user)):
        require_platform_role(user, "super_admin", "platform_admin")
        out = await pd.run_pass(db)
        await audit.record(action="provider_dormancy.pass", user=user, request=request,
                           resource_type="provider_dormancy", resource_id="pass", metadata=out)
        return out

    return router
