"""routes/provider_referrals.py — referral codes and the retained-payment
trigger (FF-27-R006; founder rows A26 and B19, 27 Oct 2026). See
core/provider_referrals.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``referrals``.

  GET  /me/referral-code      the person's code (made on first ask; vets and minors excluded)
  POST /me/referral           a new barn's founder, trainer or non-vet provider claims a code for their account
  GET  /me/referrals          referrals the person made, the one made for their account, and what to offer them
  POST /admin/referrals/run   one trigger pass (super_admin, platform_admin; privileged session)
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_referrals as pr
from core.permissions import require_platform_role


class ClaimIn(BaseModel):
    code: str = Field(..., min_length=1, max_length=40)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["referrals"])

    def _enabled() -> None:
        if not pr.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    @router.get("/me/referral-code", dependencies=gated)
    async def code(user=Depends(get_current_user)):
        return await pr.my_code(db, user)

    @router.post("/me/referral", status_code=201, dependencies=gated)
    async def claim(body: ClaimIn, request: Request, user=Depends(get_current_user)):
        row = await pr.claim(db, user, body.code)
        await audit.record(action="referral.claimed", user=user, request=request, resource_type="referral",
                           resource_id=row["id"], metadata={"referred_kind": row["referred_kind"]})
        return row

    @router.get("/me/referrals", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await pr.mine(db, user), **await pr.offers(db, user)}

    @router.post("/admin/referrals/run", dependencies=gated)
    async def run(request: Request, user=Depends(get_current_user)):
        require_platform_role(user, "super_admin", "platform_admin")
        out = await pr.run(db)
        await audit.record(action="referral.trigger_pass", user=user, request=request, resource_type="referral",
                           resource_id="pass", metadata=out)
        return out

    return router
