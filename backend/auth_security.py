"""
Auth hardening utilities:
- Short-lived JWT access tokens (default 4h)
- Refresh-token rotation (30d, hashed at rest, single-use)
- Security headers + CSP middleware
"""
from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timezone, timedelta
from typing import Optional

from fastapi import HTTPException, Request, Response
from core.session_epochs import access_revoked, epoch, proof_epoch

JWT_EXP_HOURS = int(os.environ.get("JWT_EXP_HOURS", "4"))
REFRESH_EXP_DAYS = int(os.environ.get("REFRESH_EXP_DAYS", "30"))


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


# ---------- refresh-token storage ----------

async def issue_refresh_token(db, user_id: str, *, session_version: int, user_agent: Optional[str] = None,
                              ip: Optional[str] = None, session_claims: Optional[dict] = None) -> str:
    """Mint a new refresh token, store its hash, return the raw value to caller.
    The session epoch (`session_version`, #462) is required and validated.
    P01-D (D-03): the sign-in session's claims (sid, amr, auth_time) travel
    with the refresh token so a rotation re-issues the same session, never a
    new one: the absolute clock and the factor proof are those of the
    original sign-in."""
    raw = secrets.token_urlsafe(48)
    doc = {
        "id": secrets.token_urlsafe(12),
        "user_id": user_id,
        "session_version": epoch(session_version),
        "token_hash": _hash_token(raw),
        "created_at": _iso(_now()),
        "expires_at": _iso(_now() + timedelta(days=REFRESH_EXP_DAYS)),
        "revoked": False,
        "rotated_to": None,
        "user_agent": (user_agent or "")[:200],
        "ip": ip,
        "session_claims": dict(session_claims) if session_claims else None,
    }
    await db.refresh_tokens.insert_one(doc)
    return raw


async def consume_refresh_token(db, raw: str) -> dict:
    """Validate a refresh proof and retain its authenticated epoch snapshot.

    The router owns the existing rotation writes. A late successor must retain
    this proof's epoch, so it cannot acquire post-reset authority.
    """
    th = _hash_token(raw)
    rec = await db.refresh_tokens.find_one({"token_hash": th}, {"_id": 0})
    # ``revoked`` is the canonical revocation field. A row carrying only
    # ``revoked_at`` is revoked too: the admin suspension marked rows that way
    # before it wrote ``revoked``, and those rows must stay refused.
    if not rec or rec.get("revoked") or rec.get("revoked_at"):
        raise HTTPException(401, "Invalid refresh token")
    try:
        expires_at = datetime.fromisoformat(rec["expires_at"])
        if expires_at.tzinfo is None or expires_at < _now():
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise HTTPException(401, "Invalid refresh token") from None
    user = await db.users.find_one({"id": rec["user_id"]}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(401, "User not found")
    # P01-D (R-465-04): a refresh token issued before the user's session
    # barrier is refused and revoked, whether or not the per-row revocation
    # that should have followed the barrier ever landed.
    if refresh_behind_barrier(user, rec):
        await db.refresh_tokens.update_one({"token_hash": th}, {"$set": {"revoked": True, "revoked_reason": "session_barrier"}})
        raise HTTPException(401, "Invalid refresh token")
    # #462 / P01-D (AR-1): the token's epoch must be the account's current one
    # (an operator reset, a password reset or sign-out-everywhere moved it);
    # the row is revoked with the reason so the refusal stays visible.
    try:
        authenticated_epoch = proof_epoch(user, rec)
    except ValueError:
        await db.refresh_tokens.update_one({"token_hash": th}, {"$set": {"revoked": True, "revoked_reason": "session_version"}})
        raise HTTPException(401, "Session ended") from None
    return {"record": rec, "user": user, "session_version": authenticated_epoch}


SESSION_BARRIER_FIELD = "session_barrier_at"


def refresh_behind_barrier(user: dict, record: dict) -> bool:
    """True when the user row carries ``session_barrier_at`` and the refresh
    token was issued at or before it (an unparsable issue time counts as
    before: the barrier is the safe side)."""
    barrier = (user or {}).get(SESSION_BARRIER_FIELD)
    if not barrier:
        return False
    try:
        barrier_at = datetime.fromisoformat(str(barrier).replace("Z", "+00:00"))
        issued_at = datetime.fromisoformat(str((record or {}).get("created_at")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return True
    if barrier_at.tzinfo is None:
        barrier_at = barrier_at.replace(tzinfo=timezone.utc)
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=timezone.utc)
    return issued_at <= barrier_at


async def revoke_refresh_token(db, raw: str):
    th = _hash_token(raw)
    await db.refresh_tokens.update_one({"token_hash": th}, {"$set": {"revoked": True}})


SESSION_VERSION_CLAIM = "sv"


def session_revoked(user: dict, payload: dict) -> bool:
    """G1 A12 (V5F-014): "sign out everywhere" bumps the user's
    session_version; an access token minted under a different version is
    refused on its next request, not at expiry. A counter, not a
    timestamp, so a sign-in in the same second as the revocation is still
    told apart. A legacy token without the claim counts as version 0, so
    it is refused only once the user has actually signed out everywhere.
    Explicit malformed epochs and non-access-purpose JWTs fail closed. Shared
    by both JWT dependencies (core.auth and the auth router's factory)."""
    return access_revoked(user, payload)


async def revoke_all_user_refresh_tokens(db, user_id: str):
    await db.refresh_tokens.update_many(
        {"user_id": user_id, "revoked": False},
        {"$set": {"revoked": True}},
    )


async def ensure_refresh_indexes(db):
    await db.refresh_tokens.create_index([("token_hash", 1)], unique=True)
    await db.refresh_tokens.create_index([("user_id", 1)])
    await db.refresh_tokens.create_index([("expires_at", 1)])


# ---------- security headers middleware ----------

class SecurityHeadersMiddleware:
    """Apply OWASP-recommended hardening headers + Content-Security-Policy.

    CSP is intentionally restrictive but permissive enough to keep the React
    SPA, the Made-with-Emergent badge, and Resend's transactional emails
    rendering correctly. Tighten further once we move to nonces.

    Pure ASGI on purpose (F-28-2, 2 Oct 2026). As a ``BaseHTTPMiddleware`` it
    ran the rest of the app in a separate task, so the ``user_id`` and
    ``barn_id`` that ``get_current_user`` records for the request log never
    reached the completion line the outer RequestContextMiddleware writes:
    every production access line had a null user. A header-only middleware has
    no need to buffer or re-task the request.
    """

    DEFAULT_CSP = (
        "default-src 'self'; "
        "img-src 'self' data: blob: https:; "
        "font-src 'self' data: https://fonts.gstatic.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://emergent.sh; "
        "connect-src 'self' https: wss:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    HEADERS = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "Cross-Origin-Opener-Policy": "same-origin",
        "X-Permitted-Cross-Domain-Policies": "none",
    }

    # FF-31-R006: an /api response that sets no Cache-Control of its own is never stored by a browser, proxy or
    # shared cache. Most carry a person's or a barn's records (an authenticated read, or a token-in-URL read such as
    # /api/invites/verify), and none sets freshness or validators. A route that wants caching sets its own header,
    # which is kept (GET /api/billing/plans-public sends "public, max-age=300").
    API_PREFIX = "/api"
    DEFAULT_API_CACHE_CONTROL = "no-store, private"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                present = {k.lower() for k, _ in headers}
                # setdefault semantics: a header the route already set is kept.
                wanted = dict(self.HEADERS)
                # CSP is configurable via env so admins can loosen it without a deploy
                wanted["Content-Security-Policy"] = os.environ.get("CSP_POLICY") or self.DEFAULT_CSP
                path = scope.get("path") or ""
                if path == self.API_PREFIX or path.startswith(self.API_PREFIX + "/"):
                    wanted["Cache-Control"] = self.DEFAULT_API_CACHE_CONTROL
                for name, value in wanted.items():
                    if name.lower().encode("latin-1") not in present:
                        headers.append((name.lower().encode("latin-1"), value.encode("latin-1")))
            await send(message)

        await self.app(scope, receive, send_with_headers)
