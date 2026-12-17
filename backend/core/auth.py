"""Authentication & authorization infrastructure (Phase 3G).

JWT issuance/verification, password hashing, the ``get_current_user`` FastAPI
dependency (including the Security Patch 2E email-verification defense-in-depth
gate), and the barn-setup role guard. Relocated verbatim from ``server.py``
during the app-assembly refactor — behavior is identical.
"""
import os
from datetime import datetime, timezone, timedelta
from typing import Optional

import bcrypt
import jwt as pyjwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from core.config import JWT_SECRET, JWT_ALG, user_verification_ok
from core.db import db
from core.permissions import require
from core.tenancy import resolve_barn_id
from core.logging_config import set_user_context
from auth_security import JWT_EXP_HOURS, SESSION_VERSION_CLAIM, session_revoked
from core.session_epochs import epoch

security = HTTPBearer(auto_error=False)


def hash_pwd(p: str) -> str:
    return bcrypt.hashpw(p.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def verify_pwd(p: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(p.encode('utf-8'), h.encode('utf-8'))
    except Exception:
        return False


def create_token(user_id: str, role: str, barn_id: Optional[str] = None, session_version: int = 0,
                 session_claims: Optional[dict] = None) -> str:
    """Mints an access token. Same claims as routes/auth.create_token (this
    copy is handed to the invites router by server.py), including the
    G1 A12 session_version claim that "sign out everywhere" invalidates.
    P01-D (D-03): ``session_claims`` (``sid``, ``amr``, ``auth_time`` from
    core/privileged_session.open_session) identify the sign-in session and
    the factors it used; a refresh carries them forward unchanged."""
    now = datetime.now(timezone.utc)
    payload = {
        'sub': user_id,
        'role': role,
        'iat': now,
        'exp': now + timedelta(hours=JWT_EXP_HOURS),
        SESSION_VERSION_CLAIM: epoch(session_version),
    }
    for key in ("sid", "amr", "auth_time"):
        if session_claims and session_claims.get(key) is not None:
            payload[key] = session_claims[key]
    # Phase 4A: forward-compat barn_id claim. Authorization/scoping always reads
    # the fresh user document, never this claim.
    if barn_id is not None:
        payload['barn_id'] = barn_id
    return pyjwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


# Audit finding A0 (2 Oct 2026): a public signup as trainer, barn owner or
# service provider is stored with role_status "pending_review", and nothing
# checked that mark on a request, so an unreviewed account held its role's
# full authority in the barn public signups land in. Until approved (or once
# rejected) such an account reaches only what it needs to finish signing up.
# Founder, 12 Nov 2026: new sign-ups in these roles are no longer held, so
# they start "active" and never meet this guard. It stays for accounts an
# admin rejects and for accounts that were pending before that decision.
PENDING_ROLE_STATUSES = frozenset({"pending_review", "rejected"})
_REVIEWED_ROLES = frozenset({"trainer", "barn_owner", "service_provider"})  # the roles held for review before 12 Nov 2026
_PENDING_ALLOWED_PATH_PARTS = (
    "/auth/", "-intake/", "/guardian/", "/rider/", "/account", "/support", "/subscriptions",
    "/billing/subscription", "/notifications",
    # FF-27-R002: a provider under review must be able to submit the credential
    # the review checks. A claim verifies nothing until a reviewer decides it.
    "/service-provider/credentials",
)
PENDING_REFUSAL = "Your account is awaiting review. You will be able to use this once it is approved."


def pending_account_blocked(user, path: Optional[str]) -> bool:
    status = str((user or {}).get("role_status") or "").strip().lower()
    # F-30-3: an invited or legacy account carries no role_status and is
    # active. A marketplace signup in a reviewed role always gets one, so a
    # missing value there is a damaged record, never an approval.
    if (not status and (user or {}).get("signup_source") == "marketplace"
            and str((user or {}).get("role") or "").strip().lower() in _REVIEWED_ROLES):
        status = "pending_review"
    if status not in PENDING_ROLE_STATUSES:
        return False
    return not any(part in (path or "") for part in _PENDING_ALLOWED_PATH_PARTS)


async def _audit_private_context_denial(user, request):
    """Record authenticated AI/recovery denials without claiming target access.

    The event belongs to the actor's authoritative home context. A requested
    barn, record id, query, body, credentials and raw headers never enter it.
    Existing audit fail-open behavior cannot turn a refusal into access.
    """
    if request is None:
        return
    path = request.url.path
    resources = (
        ('/api/ai/draft-jobs', 'ai_draft'),
        ('/api/recovery-drafts', 'private_input_recovery'),
        ('/api/account/private-export', 'private_input_recovery'),
        ('/api/account/private-closure-export', 'private_input_recovery'),
    )
    resource = next((kind for prefix, kind in resources if path == prefix or path.startswith(prefix + '/')), None)
    if resource is None:
        return
    try:
        from core import audit
        from core.logging_config import request_id_var
        method = request.method if request.method in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'} else 'OTHER'
        actor = {key: user.get(key) for key in ('id', 'barn_id', 'role')}
        await audit.record(action='ai_recovery.context_denied', user=actor,
            resource_type=resource, outcome='denied', status_code=403,
            metadata={'reason': 'active_context_unavailable', 'method': method,
                      'request_id': request_id_var.get()}, _db=db)
    except Exception:
        # The compliance writer is already fail-open; keep the same refusal if
        # loading or invoking it also fails. Never retry the protected action.
        pass


async def get_current_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(security),
                           request: Request = None):
    if not creds:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = pyjwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALG])
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid token")
    user = await db.users.find_one({"id": payload['sub']}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    # Admin-3 (round-2 Codex blocker, round-3 fix): suspension MUST be
    # enforced on every product endpoint that uses the SHARED core/auth
    # dependency — not only on the auth-router endpoints. Block here so
    # any router that calls `Depends(get_current_user)` from
    # `core.auth` (horses, barns, schedules, owners, etc.) rejects a
    # suspended user's still-valid token on the next request. Response
    # text is intentionally generic so a probing client cannot
    # distinguish suspended vs invalid token.
    # FF-04-R009: a deleted or disabled account's unexpired token ends the
    # same way at effective termination.
    if (str(user.get("account_status") or "").strip().lower() in {"suspended", "deleted", "disabled"}
            or user.get("disabled")):
        raise HTTPException(status_code=401, detail="Session unavailable")
    # G1 A12 (V5F-014): sign-out-everywhere ends older tokens now (auth_security).
    if session_revoked(user, payload):
        raise HTTPException(status_code=401, detail="Session ended")
    # Founder answer 13 (9 Nov 2026), IDENTITY_FEATURES=under_13_guardian_profiles: a child's own login under 13 is
    # locked once a guardian is linked. Computed per request (one read, rider accounts only), so it ends a live token
    # at once and lifts by itself when the link ends or the child turns 13.
    if "under_13_guardian_profiles" in (os.environ.get("IDENTITY_FEATURES") or "").lower():
        from core.guardian_managed_login import refuse_if_guardian_managed
        await refuse_if_guardian_managed(db, user, status_code=401)
    # Defense-in-depth (Security Patch 2E hardening): when email verification is
    # enforced, block unverified users even if they hold an old/pre-issued token.
    # Missing email_verified is treated as verified (legacy/backfilled users).
    if not user_verification_ok(user):
        raise HTTPException(status_code=403, detail="Email not verified")
    if pending_account_blocked(user, request.url.path if request is not None else None):
        raise HTTPException(status_code=403, detail=PENDING_REFUSAL)
    # #1587 PR 5b (IDENTITY_FEATURES=terms_hold): no Terms agreement on record holds the person, read from the user row
    # on every request, so agreeing ends it on this same session.
    from core import terms_prompt
    if terms_prompt.hold_enabled():
        await terms_prompt.load_linked_age(db, user)     # only for an account whose own row records no age
    if terms_prompt.hold_blocks(user, request.url.path if request is not None else None):
        raise HTTPException(status_code=403, detail=terms_prompt.HOLD_REFUSAL)
    # Phase 4A: attach the authoritative barn scope from the user doc
    # (source of truth — never the JWT claim; missing => primary, legacy-safe).
    user["barn_id"] = resolve_barn_id(user)
    # FD-2026-10-05-50: one sign-in, several barns. The client may name another
    # barn the person is a member of; the membership is checked here, on every
    # request, and the request then runs in that barn with that membership's
    # role. With no header the person is in their home barn, as before.
    from core.active_barn import HEADER as _ACTIVE_BARN_HEADER, apply_active_barn
    try:
        await apply_active_barn(db, user, request.headers.get(_ACTIVE_BARN_HEADER) if request is not None else None)
    except HTTPException as denial:
        if denial.status_code == 403:
            await _audit_private_context_denial(user, request)
        raise
    # G1 WS-E (ES-FEAT-IDENTITY-012): capabilities delegated to this user right now.
    from core.delegation import active_delegated_capabilities
    user["delegated_capabilities"] = await active_delegated_capabilities(db, user)
    # P01-D (D-03): a platform-role holder carries the verdict on this sign-in
    # session (enrolment, session row, 12 h absolute, 30 min idle, factor
    # proof, step-up). Every privileged gate refuses without an ok verdict;
    # ordinary customer access never reads it. Evaluated here, on the real
    # authentication path, whatever sign-in page issued the token.
    from core import privileged_session
    if privileged_session.holds_platform_role(user):
        user[privileged_session.VERDICT_KEY] = await privileged_session.evaluate(
            db, user, payload, request.url.path if request is not None else None,
            method=request.method if request is not None else None)
    # Phase 10A: best-effort log correlation (opaque ids only; never affects auth).
    set_user_context(user_id=user.get("id"), barn_id=user.get("barn_id"), role=user.get("role"))
    return user


def require_setup_role(user):
    """Stable Owner / Admin / Barn Manager can edit barn-level setup.

    Phase 4C: behavior-identical re-expression through the centralized
    capability map (same roles, same 403 message).
    """
    require(user, "barn:manage")
