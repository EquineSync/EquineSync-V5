"""routes/testimonial_consents.py — testimonial consent records (FF-45-R005;
founder decisions 27 Oct 2026, A11 + B10). See core/testimonial_consents.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``testimonial_consents``.

Platform staff (super_admin, platform_admin; privileged session):
  POST /admin/testimonial-consents                       record a request for one person
  GET  /admin/testimonial-consents[?status=]
  GET  /admin/testimonial-consents/{consent_id}
  GET  /admin/testimonial-consents/{consent_id}/usable?medium=&channel=[&on=]
  POST /admin/testimonial-consents/{consent_id}/withdraw an unsigned request
  POST /admin/testimonial-consents/{consent_id}/revoke   a revocation given elsewhere (reason)

The person, or a current guardian of a minor:
  GET  /me/testimonial-consents
  POST /me/testimonial-consents/{consent_id}/sign        typed name against the exact terms_hash
  POST /me/testimonial-consents/{consent_id}/decline
  POST /me/testimonial-consents/{consent_id}/revoke      at any time
"""
from __future__ import annotations

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import audit
from core import testimonial_consents as tc
from core.permissions import require_platform_role


class RequestIn(BaseModel):
    subject_user_id: str = Field(..., min_length=1, max_length=120)
    testimonial: str = Field(..., max_length=8000)
    media: List[str] = Field(..., max_length=3)
    channels: List[str] = Field(..., max_length=3)
    audience: str = Field(..., max_length=1000)
    ends_on: str = Field(..., max_length=10)
    incentive: Optional[Any] = None


class SignIn(BaseModel):
    terms_hash: str = Field(..., max_length=64)
    typed_name: str = Field(..., max_length=400)


class ReasonIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["testimonial-consents"])

    def _enabled() -> None:
        if not tc.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action: str, user, request: Request, row) -> None:
        # FF-43-R005: the row names the person the consent is about. A person's or guardian's action answers with the
        # party view, which leaves the record's ids out on purpose (tc._party_view), so the subject is read from the
        # record itself. It never changes once requested. The party's answer is unchanged.
        subject = row.get("subject_user_id")
        if subject is None:
            stored = await db[tc.COLLECTION].find_one({"id": row["id"]}, {"_id": 0, "subject_user_id": 1})
            subject = (stored or {}).get("subject_user_id")
        await audit.record(action=f"testimonial_consent.{action}", user=user, request=request,
                           resource_type="testimonial_consent", resource_id=row["id"],
                           metadata={"subject_user_id": subject, "status": row.get("status")})

    @router.post("/admin/testimonial-consents", status_code=201, dependencies=gated)
    async def create(body: RequestIn, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *tc.STAFF_ROLES)
        row = await tc.request(db, user, body.model_dump())
        await _audit("requested", user, request, row)
        return row

    @router.get("/admin/testimonial-consents", dependencies=gated)
    async def listing(status: Optional[str] = Query(None, max_length=20), user=Depends(get_current_user)):
        require_platform_role(user, *tc.STAFF_ROLES)
        return {"items": await tc.listing(db, status=status)}

    @router.get("/admin/testimonial-consents/{consent_id}", dependencies=gated)
    async def one(consent_id: str, user=Depends(get_current_user)):
        require_platform_role(user, *tc.STAFF_ROLES)
        return await tc.get(db, consent_id)

    @router.get("/admin/testimonial-consents/{consent_id}/usable", dependencies=gated)
    async def usable(consent_id: str, medium: str = Query(..., max_length=20), channel: str = Query(..., max_length=20),
                     on: Optional[str] = Query(None, max_length=10), user=Depends(get_current_user)):
        require_platform_role(user, *tc.STAFF_ROLES)
        return await tc.usable(db, await tc.get(db, consent_id), medium=medium, channel=channel, on=on)

    @router.post("/admin/testimonial-consents/{consent_id}/withdraw", dependencies=gated)
    async def withdraw(consent_id: str, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *tc.STAFF_ROLES)
        row = await tc.withdraw(db, user, consent_id)
        await _audit("withdrawn", user, request, row)
        return row

    @router.post("/admin/testimonial-consents/{consent_id}/revoke", dependencies=gated)
    async def staff_revoke(consent_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *tc.STAFF_ROLES)
        row = await tc.staff_revoke(db, user, consent_id, reason=body.reason)
        await _audit("revoked", user, request, row)
        return row

    @router.get("/me/testimonial-consents", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await tc.mine(db, user)}

    @router.post("/me/testimonial-consents/{consent_id}/sign", dependencies=gated)
    async def sign(consent_id: str, body: SignIn, request: Request, user=Depends(get_current_user)):
        row = await tc.sign(db, user, consent_id, terms=body.terms_hash, typed_name=body.typed_name)
        await _audit("signed", user, request, row)
        return row

    @router.post("/me/testimonial-consents/{consent_id}/decline", dependencies=gated)
    async def decline(consent_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        row = await tc.decline(db, user, consent_id, reason=body.reason)
        await _audit("declined", user, request, row)
        return row

    @router.post("/me/testimonial-consents/{consent_id}/revoke", dependencies=gated)
    async def revoke(consent_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        row = await tc.revoke(db, user, consent_id, reason=body.reason)
        await _audit("revoked", user, request, row)
        return row

    return router
