"""The website's demo-request form (FF-45-R004, founder rows B9/B35).

Dormant behind ``EXPERIENCE_FEATURES=lead_form``: while it is off the form
reports itself disabled and the post answers 404. The post needs no login, so
it is protected by a per-address rate limit, a hidden honeypot field, and a
signed form token that must be at least a few seconds and at most two hours
old. A bot posting straight away, a forged token or a filled honeypot gets the
same answer as an accepted lead and nothing is posted. A token older than two
hours (a tab left open) is answered 409 ``form_expired`` so the page can fetch
a fresh one and say so, instead of claiming a send that did not happen. Leads
go to Attio (core/attio_leads.py); none is stored here beyond a failed post
awaiting retry.

Each lead records which consent wording the visitor agreed to, the server's
time of the post, and the page the form was on (FF-45-R004). The wordings the
form has shown are kept in CONSENT_VERSIONS, oldest first and never removed, so
a page opened before new words went out still sends a version this server
knows. A post with no version came from a page older than versions, which
showed the first wording. A version this server does not know is refused with
409 ``consent_wording_changed``, and the page keeps what was typed.

Rate limits key on the visitor's address as Render's proxy reports it: the
rightmost ``X-Forwarded-For`` entry is the one the proxy appended, so a client
cannot choose its own bucket; without the header, the socket address.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from limits import parse
from limits.storage import storage_from_string
from limits.strategies import MovingWindowRateLimiter
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from core import attio_leads, experience_features
from core.client_ip import client_ip
from core.config import JWT_SECRET, rate_limit_enabled

ROLES = ("barn_owner_or_manager", "trainer", "horse_owner", "rider_or_parent", "service_provider", "other")
TOKEN_MIN_AGE_SECONDS = 3
TOKEN_MAX_AGE_SECONDS = 2 * 60 * 60
POST_DEADLINE_SECONDS = 20    # a lead takes several calls to Attio; past this it is held and the visitor answered
RECEIVED = {"received": True}
# Every consent wording the form has shown, oldest first. Append only: an open page can still send an old one.
# The form's CONSENT_VERSION and CONSENT_WORDS (frontend/src/components/LeadForm.jsx) are the last entry.
CONSENT_VERSIONS = {"1": "EquineSync may contact me about a demo. See the privacy policy."}
SOURCE_PAGES = ("/", "/pricing")     # the pages that show the form; anything else is recorded as "other"

logger = logging.getLogger(__name__)


def visitor_address(request: Request) -> str:
    """The shared trusted-address rule (core/client_ip.py), the same key the
    platform limiter uses. An unreadable trusted entry is one "unknown"
    bucket, never the client-chosen first entry or the proxy's socket."""
    return client_ip(request) or "unknown"


def build_visitor_limiter(limit_str: str, *, enabled: bool = True):
    """A per-visitor rate limit for these public routes (see visitor_address)."""
    limit = parse(limit_str)
    limiter = MovingWindowRateLimiter(storage_from_string("memory://"))

    async def _dependency(request: Request) -> None:
        if enabled and not limiter.hit(limit, "lead-form", request.url.path, visitor_address(request)):
            raise HTTPException(429, "Too many requests. Please try again later.")
    return _dependency


lead_rate_limiter = build_visitor_limiter("5/hour", enabled=rate_limit_enabled())
form_rate_limiter = build_visitor_limiter("60/hour", enabled=rate_limit_enabled())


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
    consent_version: Optional[str] = Field(default=None, max_length=40)
    source_page: Optional[str] = Field(default=None, max_length=200)
    form_token: str = Field(max_length=200)
    company_website: Optional[str] = Field(default=None, max_length=200)  # honeypot: people leave it empty

    @field_validator("name")
    @classmethod
    def _has_a_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter your name.")
        return value


def source_page(path: Optional[str]) -> str:
    """The page the form was on, as one of SOURCE_PAGES or "other"; a page too old to send it is "not recorded"."""
    if path is None:
        return "not recorded"
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = path.rstrip("/") or "/"
    return path if path in SOURCE_PAGES else "other"


def _sign(issued: int) -> str:
    return hmac.new(JWT_SECRET.encode("utf-8"), f"lead-form:{issued}".encode("utf-8"), hashlib.sha256).hexdigest()


def form_token(now: Optional[float] = None) -> str:
    issued = int(now if now is not None else time.time())
    return f"{issued}.{_sign(issued)}"


def token_age(token: str, now: Optional[float] = None) -> Optional[float]:
    """Seconds since a genuine token was issued, or None for anything forged or malformed."""
    issued_text, _, signature = (token or "").partition(".")
    if not (issued_text.isascii() and issued_text.isdigit() and signature.isascii() and len(issued_text) <= 12):
        return None
    if not hmac.compare_digest(signature.encode("ascii"), _sign(int(issued_text)).encode("ascii")):
        return None
    return (now if now is not None else time.time()) - int(issued_text)


def token_ok(token: str, now: Optional[float] = None) -> bool:
    age = token_age(token, now)
    return age is not None and TOKEN_MIN_AGE_SECONDS <= age <= TOKEN_MAX_AGE_SECONDS


def build_router(db) -> APIRouter:
    router = APIRouter()

    def on() -> bool:
        return experience_features.enabled(experience_features.LEAD_FORM)

    @router.get("/public/lead-form", dependencies=[Depends(form_rate_limiter)])
    async def lead_form(background: BackgroundTasks):
        if not on():
            return {"enabled": False}
        background.add_task(attio_leads.flush, db)
        # consent_versions also tells the page this server records the wording and the page.
        return {"enabled": True, "form_token": form_token(), "roles": list(ROLES),
                "consent_versions": list(CONSENT_VERSIONS)}

    @router.post("/public/leads", dependencies=[Depends(lead_rate_limiter)])
    async def submit_lead(body: LeadIn, background: BackgroundTasks):
        if not on():
            raise HTTPException(404, "Not found")
        if not body.consent:
            raise HTTPException(422, "Please agree to be contacted about EquineSync.")
        if (body.company_website or "").strip():
            return RECEIVED  # a bot: ignored, with the same answer
        age = token_age(body.form_token)
        if age is not None and age > TOKEN_MAX_AGE_SECONDS:
            # A person who left the tab open: say so, so the page can refresh.
            raise HTTPException(409, {"code": "form_expired", "message": "This form timed out. Please send it again."})
        if age is None or age < TOKEN_MIN_AGE_SECONDS:
            return RECEIVED  # forged, or posted the instant the page loaded: ignored
        version = body.consent_version or next(iter(CONSENT_VERSIONS))
        if version not in CONSENT_VERSIONS:
            raise HTTPException(409, {"code": "consent_wording_changed",
                                      "message": "This form has changed since the page opened. "
                                                 "Please reload the page and send it again."})
        lead = {"name": body.name.strip(), "email": str(body.email).lower(), "phone": (body.phone or "").strip() or None,
                "barn_name": (body.barn_name or "").strip() or None, "role": body.role,
                "horse_count": body.horse_count, "message": (body.message or "").strip() or None,
                # Set now, not when Attio is reached, so a held lead keeps the time the visitor agreed.
                "consent_version": version, "consent_at": attio_leads.consent_time(),
                "source_page": source_page(body.source_page)}
        progress: Dict[str, Any] = {}
        try:
            async with asyncio.timeout(POST_DEADLINE_SECONDS):
                await attio_leads.post_lead(lead, progress=progress)
        except (attio_leads.AttioError, TimeoutError) as exc:
            try:
                held = await attio_leads.hold(db, lead, str(exc) or "deadline", progress)
            except Exception:  # noqa: BLE001
                held = False
            if not held and progress.get("note_posted"):
                # What the visitor wrote is in Attio: asking them to send it again would only post it twice.
                logger.warning("a website lead's note was posted but its remaining steps could not be held")
            elif not held:
                raise HTTPException(503, "We couldn't send that just now. Please try again later.") from None
        background.add_task(attio_leads.flush, db)
        return RECEIVED

    return router
