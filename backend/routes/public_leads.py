"""The website's demo-request form (FF-45-R004, founder rows B9/B35).

Dormant behind ``EXPERIENCE_FEATURES=lead_form``: while it is off the form
reports itself disabled and the post answers 404. The post needs no login, so
it is protected by a per-address rate limit, a hidden honeypot field, and a
signed form token that must be at least a few seconds and at most two hours
old (a bot posting straight away, or replaying an old page, is ignored). Every
accepted or ignored post gets the same answer, so the endpoint reveals
nothing. Leads go to Attio (core/attio_leads.py); none is stored here beyond a
failed post awaiting retry.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from core import attio_leads, experience_features
from core.config import JWT_SECRET, rate_limit_enabled
from core.rate_limit import build_rate_limiter

ROLES = ("barn_owner_or_manager", "trainer", "horse_owner", "rider_or_parent", "service_provider", "other")
TOKEN_MIN_AGE_SECONDS = 3
TOKEN_MAX_AGE_SECONDS = 2 * 60 * 60
RECEIVED = {"received": True}

lead_rate_limiter = build_rate_limiter("5/hour", enabled=rate_limit_enabled())


class LeadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    phone: Optional[str] = Field(default=None, max_length=40)
    barn_name: Optional[str] = Field(default=None, max_length=160)
    role: str = Field(pattern="^(" + "|".join(ROLES) + ")$")
    horse_count: Optional[int] = Field(default=None, ge=0, le=10000)
    message: Optional[str] = Field(default=None, max_length=2000)
    consent: bool
    form_token: str = Field(max_length=200)
    company_website: Optional[str] = Field(default=None, max_length=200)  # honeypot: people leave it empty


def _sign(issued: int) -> str:
    return hmac.new(JWT_SECRET.encode("utf-8"), f"lead-form:{issued}".encode("utf-8"), hashlib.sha256).hexdigest()


def form_token(now: Optional[float] = None) -> str:
    issued = int(now if now is not None else time.time())
    return f"{issued}.{_sign(issued)}"


def token_ok(token: str, now: Optional[float] = None) -> bool:
    issued_text, _, signature = (token or "").partition(".")
    if not issued_text.isdigit() or not hmac.compare_digest(signature, _sign(int(issued_text))):
        return False
    age = (now if now is not None else time.time()) - int(issued_text)
    return TOKEN_MIN_AGE_SECONDS <= age <= TOKEN_MAX_AGE_SECONDS


def build_router(db) -> APIRouter:
    router = APIRouter()

    def on() -> bool:
        return experience_features.enabled(experience_features.LEAD_FORM)

    @router.get("/public/lead-form")
    async def lead_form(background: BackgroundTasks):
        if not on():
            return {"enabled": False}
        background.add_task(attio_leads.flush, db)
        return {"enabled": True, "form_token": form_token(), "roles": list(ROLES)}

    @router.post("/public/leads", dependencies=[Depends(lead_rate_limiter)])
    async def submit_lead(body: LeadIn, background: BackgroundTasks):
        if not on():
            raise HTTPException(404, "Not found")
        if not body.consent:
            raise HTTPException(422, "Please agree to be contacted about EquineSync.")
        if (body.company_website or "").strip() or not token_ok(body.form_token):
            return RECEIVED  # a bot or a stale page: ignored, with the same answer
        lead = {"name": body.name.strip(), "email": str(body.email).lower(), "phone": (body.phone or "").strip() or None,
                "barn_name": (body.barn_name or "").strip() or None, "role": body.role,
                "horse_count": body.horse_count, "message": (body.message or "").strip() or None}
        try:
            await attio_leads.post_lead(lead)
        except attio_leads.AttioError as exc:
            await attio_leads.hold(db, lead, str(exc))
        background.add_task(attio_leads.flush, db)
        return RECEIVED

    return router
