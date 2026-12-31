"""routes/auth.py — JWT auth + refresh-token rotation endpoints.

Factored out of server.py per blueprint §14. Exposes a build_router(...)
factory that depends only on the Mongo db handle.
"""
from __future__ import annotations

import logging
import html as html_lib
import os
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

import bcrypt
import jwt as pyjwt
import uuid

from fastapi import Response, APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr

import email_look
from auth_security import (
    JWT_EXP_HOURS,
    issue_refresh_token,
    rotate_refresh_token,
    revoke_refresh_token,
    revoke_all_user_refresh_tokens,
    session_revoked,
    SESSION_VERSION_CLAIM,
)
from core.config import (
    JWT_SECRET,
    JWT_ALG,
    app_base_url,
    recovery_frontend_url,
    is_production,
    enforce_email_verification,
    user_verification_ok,
    email_verify_ttl_hours,
    password_reset_ttl_hours,
    login_lockout_enabled,
    login_max_attempts,
    login_lockout_minutes,
    login_attempt_window_minutes,
)
from core.client_ip import client_ip
from core.rate_limit import auth_rate_limiter
from core import auth_abuse, google_account_signin as google_identity
from core.guardian_managed_login import ended_login_status
from mailer import send as send_email
from core.auth_tokens import (
    issue_token,
    consume_token,
    PURPOSE_PASSWORD_RESET,
    PURPOSE_EMAIL_VERIFY,
)
from core.login_attempts import check_lockout, record_failure, clear_attempts
from core.tenancy import PRIMARY_BARN_ID, find_barn_doc, resolve_barn_id, facility_status_for
from core import barn_joining
from core.dunning import dunning_status_for
from core import audit
from core import privileged_session
from core import lost_device
from core.minor_safety import account_creation_decision, minor_status_from_birthdate
from core import signup_requirements as signup_rules
from core import terms_prompt
from core import signup_profile_types as profile_types
from core import limited_trial
from core import horse_ledger_grants, leasee_grants
from core import provider_client_requests
from core.session_epochs import epoch, user_epoch, proof_epoch, epoch_query
from core.password_reset_sessions import reset_sessions

logger = logging.getLogger(__name__)

ROLES = ["admin", "barn_manager", "trainer", "groom", "working_student",
         "horse_owner", "rider", "parent", "veterinarian", "farrier",
         "barn_owner", "service_provider"]

# Marketplace signup roles (Equine Sync public signup flow).
# Founder, 12 Nov 2026 (supersedes FD-2026-09-09-07): barns, facilities,
# trainers and providers need no additional verification, so no public
# sign-up role is held for review and every one starts "active". A new
# sign-up acts only in its own private workspace (FD-2026-10-02-44), which is
# what removed the harm audit finding A0 described. The pending_review and
# rejected statuses, and the guard in core/auth.py, remain for accounts an
# admin rejects and for accounts held before this decision.
# FD-2026-09-09-30: the Parent / Guardian of Rider profile type creates a
# ``parent`` account on the limited-trial path.
MARKETPLACE_ROLES = ["horse_owner", "rider", "parent", "trainer", "barn_owner", "service_provider"]
# Empty by the decision above. Naming a role here holds its new sign-ups again.
MARKETPLACE_PENDING_REVIEW_ROLES: frozenset = frozenset()
MARKETPLACE_TIERS = {
    "free",
    "owner_rider",
    "trainer_provider",
    "barn_facility",
    "individual_owner",
    "private_owner_plus",
    "service_provider_free",
    "service_provider_premium",
    "starter_barn",
    "advanced_barn",
    "elite_barn",
    "trainer_no_lesson",
    "trainer_lesson_15",
    "trainer_lesson_50",
}
MODERN_STRIPE_PLAN_TIERS = {
    "individual_owner",
    "private_owner_plus",
    "service_provider_premium",
    "starter_barn",
    "advanced_barn",
    "elite_barn",
    "trainer_no_lesson",
    "trainer_lesson_15",
    "trainer_lesson_50",
}
FREE_SIGNUP_TIERS = {"free", "service_provider_free"}
# P1 (lead, 12 Nov 2026): a sign-up is never stored in an entitlement-active status without Stripe. Every paid tier
# Stripe Checkout does not sell (today the Phase 14 marketplace tiers owner_rider, trainer_provider, barn_facility,
# whose local seven-day no-card trial nothing ended and whose checkout is 410) is refused, for every role and path.
RETIRED_SIGNUP_TIERS = frozenset(MARKETPLACE_TIERS - MODERN_STRIPE_PLAN_TIERS - FREE_SIGNUP_TIERS)
RETIRED_TIER_DETAIL = {"code": "plan_retired",
                       "message": "That plan is no longer offered. Choose a current plan to create your account."}


# ---------------- helpers ----------------


def welcome_trial_line(user: dict, tier: str, tier_label: str, *, local_trial: bool, modern: bool) -> str:
    """The welcome email's trial sentence (FF-35-R002). Only the legacy
    marketplace tiers carry the local seven-day no-card trial; a modern plan's
    trial is Stripe's, decided at checkout by the same rule (FD-2026-10-07-51)."""
    if local_trial:
        return (f"Your 7-day free trial of the {tier_label} tier starts now. "
                "No card on file — we'll remind you before it ends.")
    if modern:
        from routes.subscriptions import trial_days_for
        days = trial_days_for(user, tier, 0)
        return (f"Your {days}-day free trial of the {tier_label} plan starts when you finish checkout."
                if days else f"Finish checkout to start the {tier_label} plan.")
    return ""

def hash_pwd(p: str) -> str:
    return bcrypt.hashpw(p.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_pwd(p: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(p.encode("utf-8"), h.encode("utf-8"))
    except Exception:
        return False


def create_token(user_id: str, role: str, barn_id: Optional[str] = None, session_version: int = 0,
                 session_claims: Optional[dict] = None) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=JWT_EXP_HOURS),
        # G1 A12 (V5F-014): the user's session_version at mint time; "sign out
        # everywhere" bumps it and auth_security.session_revoked refuses older
        # tokens on their next request, not at expiry.
        SESSION_VERSION_CLAIM: epoch(session_version),
    }
    # P01-D (D-03): the sign-in session's identity and factors (sid, amr,
    # auth_time); a refresh carries them forward unchanged.
    for key in ("sid", "amr", "auth_time"):
        if session_claims and session_claims.get(key) is not None:
            payload[key] = session_claims[key]
    # Phase 4A: forward-compat barn_id claim (never used for authorization).
    if barn_id is not None:
        payload["barn_id"] = barn_id
    return pyjwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _session_epoch(user):
    try:
        return user_epoch(user)
    except ValueError:
        raise HTTPException(401, "Session unavailable") from None


def new_id() -> str:
    return str(uuid.uuid4())


security = HTTPBearer(auto_error=False)


def make_current_user_dependency(db):
    """Returns a FastAPI dependency that resolves the current user from JWT."""
    async def _get(creds: Optional[HTTPAuthorizationCredentials] = Depends(security), request: Request = None):
        if not creds:
            raise HTTPException(status_code=401, detail="Not authenticated")
        try:
            payload = pyjwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALG])
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid token")
        user = await db.users.find_one({"id": payload["sub"]}, {"_id": 0, "password_hash": 0})
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        # Admin-3 (round-2 Codex blocker): suspended users must lose
        # access on the NEXT request — existing tokens stop working as
        # soon as the suspend mutation lands. The response stays generic
        # to avoid disclosing the reason to a probing client.
        if ended_login_status(user):
            raise HTTPException(status_code=401, detail="Session unavailable")
        # G1 A12 (V5F-014): sign-out-everywhere ends older tokens now (auth_security).
        if session_revoked(user, payload):
            raise HTTPException(status_code=401, detail="Session ended")
        # Founder answer 13 (9 Nov 2026): a child's own login under 13 is locked once a guardian is linked.
        if "under_13_guardian_profiles" in (os.environ.get("IDENTITY_FEATURES") or "").lower():
            from core.guardian_managed_login import refuse_if_guardian_managed
            await refuse_if_guardian_managed(db, user, status_code=401)
        # Defense-in-depth: block unverified users when enforcement is on, even
        # if they hold a pre-issued token. Missing field => treated as verified.
        if not user_verification_ok(user):
            raise HTTPException(status_code=403, detail="Email not verified")
        # Phase 4A: attach authoritative barn scope from the user doc.
        user["barn_id"] = resolve_barn_id(user)
        # FD-2026-10-05-50: the same active-barn step as core.auth.get_current_user,
        # so /auth/me reports the barn the rest of the app is working in.
        from core.active_barn import HEADER as _ACTIVE_BARN_HEADER, apply_active_barn
        await apply_active_barn(db, user, request.headers.get(_ACTIVE_BARN_HEADER) if request is not None else None)
        # G1 WS-E (ES-FEAT-IDENTITY-012): capabilities delegated to this user right now.
        from core.delegation import active_delegated_capabilities
        user["delegated_capabilities"] = await active_delegated_capabilities(db, user)
        # P01-D (D-03): the same privileged-session verdict core.auth attaches,
        # so /auth/* (step-up, factor replacement, /auth/me) sees this sign-in's state.
        if privileged_session.holds_platform_role(user):
            user[privileged_session.VERDICT_KEY] = await privileged_session.evaluate(
                db, user, payload, request.url.path if request is not None else None,
                method=request.method if request is not None else None)
        if request is not None:
            request.state.auth_claims = payload
        return user
    return _get


def user_safe(user: dict) -> dict:
    """One serializer, one denylist (core.helpers.USER_SECRET_FIELDS)."""
    from core.helpers import _user_safe
    return _user_safe(user)


def _with_standing_barns(user: dict, safe: dict, barns: list) -> list:
    """FF-02-R005 (a), the page's mirror: a request in another barn lists the home barn and the barn it stands in,
    even when ``barns_for``'s own read of the memberships answers none (``other_memberships`` answers ``[]`` on a
    failed read). ``apply_active_barn`` read them once already to put the request in that barn, so both are known.

    Without them ``barns`` was left out, ``home_role`` is stripped below, and the page read the barn's role as the
    person's own (``frontend/src/lib/billingAccess.js`` ``ownRole``). Both are sent, not the home entry alone: alone,
    it would be named as the barn stood in (``AppShell`` ``activeContextName``). Nothing changes at home, at sign-in
    (no request barn), or when the read answers."""
    home, here = user.get("home_barn_id"), user.get("barn_id")
    if not home or not here or here == home:
        return barns
    out = list(barns)
    if not any(entry.get("home") for entry in out):
        out.insert(0, {"barn_id": home, "role": user.get("home_role"), "home": True, "name": None, "active": False})
    if not any(entry.get("barn_id") == here for entry in out):
        out.append({"barn_id": here, "role": user.get("role"), "home": False, "name": safe.get("barn_name"),
                    "active": True})
    return out


async def user_safe_with_context(db, user: dict) -> dict:
    safe = user_safe(user)
    from core.billing_responsibility import capabilities
    try:
        safe["billing_capabilities"] = await capabilities(db, user)
    except Exception:
        # A billing projection outage must not prevent signing in. Its own
        # endpoints still enforce current authority and the UI offers retry.
        safe["billing_capabilities"] = {"draft_invoices": False, "manage_invoices": False, "manage_responsibilities": False,
                                        "my_bills": False, "review_responsibility": False, "unavailable": True}
    from core import inventory_operations
    try:
        safe["purchase_orders"] = await inventory_operations.holds_purchase_orders(db, user)
    except Exception:  # a menu entry; its own page and routes still check
        safe["purchase_orders"] = False
    # G-151: the capabilities delegated to this person right now, which the app's can() reads, so a sign-in's own
    # response carries them as /auth/me does. /auth/me's user already has them from its dependency, so it isn't read
    # twice. Read at the barn resolve_barn_id gives, the barn whose role this reports. The non-strict read: a store
    # that can't answer grants nothing and doesn't stop the sign-in.
    if "delegated_capabilities" not in user:
        from core.delegation import active_delegated_capabilities
        safe["delegated_capabilities"] = await active_delegated_capabilities(db, user)
    role = (safe.get("role") or "").strip().lower()
    # The Settings account card shows the barn's name, falling back to its id;
    # the response never carried the name, so production showed the id.
    if safe.get("barn_id") and not safe.get("barn_name"):
        try:
            barn = await find_barn_doc(db, safe["barn_id"], {"_id": 0, "name": 1})
        except Exception:  # a store with no barns answers no name; the id still shows
            barn = None
        if barn and barn.get("name"):
            safe["barn_name"] = barn["name"]
    # FD-2026-10-05-50: the barns this person can work in, for the switcher.
    # Present only when there is more than one.
    try:
        from core.active_barn import barns_for
        barns = await barns_for(db, user)
    except Exception:
        barns = []
    barns = _with_standing_barns(user, safe, barns)
    if len(barns) > 1:
        safe["barns"] = barns
    for internal in ("home_role", "home_workspace", "active_membership_id"):
        safe.pop(internal, None)
    if role in {"admin", "barn_owner"} and not safe.get("platform_role"):
        # FF-05-R001: progress is per person and barn. Setup counts as complete for this barn when this person
        # completed it here (a record from before, with no barn, still answers), or when this barn's setup was
        # launched by anyone (only /onboarding/complete stamps completed_at; a joining member's row never does).
        from core.onboarding_progress import find_progress
        barn = resolve_barn_id(safe)
        mine = await find_progress(db, safe["id"], barn, {"_id": 0, "completed": 1})
        launched = None if (mine or {}).get("completed") else await db.onboarding_progress.find_one(
            {"barn_id": barn, "completed": True, "completed_at": {"$nin": [None, ""]}}, {"_id": 0, "completed": 1})
        completed = bool((mine or {}).get("completed") or launched)
        safe["onboarding_completed"] = completed
        safe["facility_setup_complete"] = completed
    # FF-04-R008: a rider account with no age is asked for its date of birth. With IDENTITY_FEATURES=
    # birthdate_required (founder, 9 Nov 2026) every account with no age is, and the app makes it a step that cannot
    # be skipped (birthdate_required tells it which), unless a barn record already speaks for the age.
    from routes.adulthood import rider_age_missing
    from core import signup_birthdate
    if signup_birthdate.enabled():
        if not signup_birthdate.has_age(user):
            from core.minor_communication import barn_records_age_for
            if not await barn_records_age_for(db, user):
                safe["needs_birthdate"] = True
                safe["birthdate_required"] = True
    elif rider_age_missing(user):
        safe["needs_birthdate"] = True
    # Founder, 17 Dec 2026: a person who has not chosen the app's colours is offered the choice when the app opens.
    if not safe.get("app_look"):
        safe["choose_look"] = True
    # #1587 PR 5a (IDENTITY_FEATURES=terms_prompt): where the person stands on the Terms of Service and Privacy Policy.
    # It reads the records on the user row, which the safe copy leaves out. PR 5b: with terms_hold on it also says
    # whether the hold applies; status that can't be read is left out (logged) rather than failing the sign-in.
    if terms_prompt.enabled():
        await terms_prompt.load_linked_age(db, user)      # a login whose own row records no age: its profile's age
        terms_status = terms_prompt.me_status(user)
        if terms_status is not None:
            safe["terms_status"] = terms_status
        # #1587 PR 4 (IDENTITY_FEATURES=guardian_terms): the app asks for the children a guardian agrees for only while
        # this is on, so with it off no screen sends that request.
        from core import guardian_terms
        if guardian_terms.enabled():
            safe["guardian_terms"] = True
    # Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): the app asks for a guardian's waiting requests
    # (a minor's accept of another barn's invitation) only while this is on.
    from core import guardian_first_joins
    if guardian_first_joins.enabled():
        safe["guardian_first_joins"] = True
    # FD-02 limited-trial enforcement: the shell reads the window and the cap.
    # It is the state the write guards enforce: converted is the workspace's paid plan, never the user row. A plan
    # that cannot be read must not stop a sign-in; the state then makes no claim, and the guards answer 503.
    try:
        trial = await limited_trial.state_for(db, user)
    except HTTPException:
        trial = limited_trial.unavailable_state(user)
    if trial:
        safe["limited_trial"] = trial
    # Founder, 10 Nov 2026: payment info before access (core/paywall_gate.py). The app sends a self-serve horse owner
    # (and a barn owner or trainer while PAYWALL_GATE_ROLES names the role) whose workspace has no paid plan in force
    # to billing, and the management of a barn made by sign-up that has never paid; the product API refuses them 402 either way. A failure here
    # must not stop a sign-in, and the server gate still refuses.
    from core import paywall_gate
    try:
        # Slice 1b: read-only after a free period that ended unpaid (payment_required is then false, so the app does
        # not send them to billing); the app shows why it cannot save. Present only then: with FINANCE_FEATURES
        # lacking free_period this is payment_required alone, and this answer is today's.
        required, read_only = await paywall_gate.payment_required_and_free_period_read_only(db, user)
        safe["payment_required"] = required
        if read_only:
            # Before the barn-plan read below, so a failure there leaves the app its reason for refusing saves.
            safe["free_period_read_only"] = True
        # Which refusal it is, for the Subscription page's words: the barn they stand in needs a barn plan. A barn
        # read-only after its free period needs one just the same (slice 1b; with the switch off, as today).
        safe["barn_plan_required"] = (required or read_only) and await paywall_gate.barn_payment_required(db, user)
    except Exception:
        logger.exception("auth/me: payment_required read failed for user %s; reported false", user.get("id"))
        safe["payment_required"] = False
        safe["barn_plan_required"] = False
    return safe


async def client_meta(request: Optional[Request]):
    ua = request.headers.get("user-agent") if request else None
    ip = client_ip(request)
    return ua, ip


# ---------------- request bodies ----------------

# Public self-registration always creates a safe, low-privilege account
# (Security Patch 2E). Privileged roles (admin/barn_manager/trainer/staff) are
# ONLY granted via the authenticated admin invite flow or the startup seed.
PUBLIC_REGISTRATION_ROLE = "horse_owner"


def should_issue_session_on_register(email_verified: bool, enforce: bool) -> bool:
    """Decide whether registration may return access/refresh tokens.

    When email-verification enforcement is ON, a freshly registered (unverified)
    user must NOT receive a usable session — they have to verify first. When
    enforcement is OFF (default), the existing auto-login behavior is preserved.
    """
    return email_verified or not enforce


class UserCreate(BaseModel):
    email: EmailStr
    password: str
    full_name: str
    # IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): required then; ignored with the switch off.
    birthdate: Optional[str] = None
    # NOTE: `role` is intentionally accepted-but-ignored on public registration.
    # Any client-supplied value is discarded; the server forces a safe default.
    role: Optional[str] = None
    # #1587 PR 2: as on public sign-up, each document's yes and the versions the form showed beside them. Any type is
    # taken, so only an exact `true` is a yes (the model would read "true" as one) and a value that isn't a published
    # version is recorded as unconfirmed, never refused by the model.
    accept_terms: Any = None
    accept_privacy: Any = None
    terms_version: Any = None
    privacy_version: Any = None


class MfaVerifyBody(BaseModel):
    """G1 WS-E (ES-FEAT-IDENTITY-004): second step of sign-in."""
    challenge: str
    code: str
    # Founder finding 24 Sep 2026: a code at every sign-in is too much for a
    # phone in a barn. True asks for a device token that skips the second
    # factor on this browser for TRUSTED_DEVICE_DAYS.
    remember_device: bool = False


class MfaCodeBody(BaseModel):
    code: str


class LoginBody(BaseModel):
    # Use str (not EmailStr) so reserved/special-use TLDs (.test/.localhost
    # used by seed accounts + integration tests) aren't rejected upstream.
    email: str
    password: str
    # A trusted-device token from an earlier "remember this device"; ignored
    # unless it is valid, unexpired and still listed on the account.
    device_token: Optional[str] = None


class RefreshBody(BaseModel):
    refresh_token: str


class ForgotPasswordBody(BaseModel):
    email: EmailStr


class ResetPasswordBody(BaseModel):
    token: str
    new_password: str


class TokenBody(BaseModel):
    token: str


class ResendVerificationBody(BaseModel):
    email: EmailStr


class MarketplaceSignupBody(BaseModel):
    """Public marketplace signup payload — distinct from /auth/register.

    /auth/register stays locked to PUBLIC_REGISTRATION_ROLE per Security Patch 2E.
    /auth/signup is the consumer-facing onboarding flow that accepts the five
    marketplace roles and an optional profile blob.
    """
    email: EmailStr
    password: str
    full_name: str
    # FD-2026-09-09-30: optional when ``profile_type`` is given (the type fixes the role).
    role: Optional[str] = None
    phone: Optional[str] = None
    location: Optional[str] = None
    tier: Optional[str] = None  # legacy marketplace tier or modern plan code
    profile: Optional[dict] = None  # role-specific skippable fields
    # Founder decision, 6 Sep 2026: a rider signing up directly must declare a
    # birthdate so the age gate below can actually run. Other marketplace
    # roles (owner/trainer/barn_owner/service_provider) are adult-only roles
    # by definition and don't need this.
    birthdate: Optional[str] = None
    # FD-2026-09-09-06: the four decided enrollment paths must collect
    # phone, country/state, the per-path profile fields, and consent to the
    # terms and privacy policy (core/signup_requirements.py). Riders keep the
    # birthdate gate only.
    country: Optional[str] = None
    state: Optional[str] = None
    accept_terms: Optional[bool] = None
    accept_privacy: Optional[bool] = None
    # #1587: the Terms of Service and Privacy Policy versions the form showed beside the two boxes. They are recorded,
    # and with IDENTITY_FEATURES=account_terms checked against the current ones (core/signup_requirements.py). Any
    # type is taken: a value that isn't a published version is recorded as unconfirmed, never refused by the model.
    terms_version: Any = None
    privacy_version: Any = None
    enrollment_path: Optional[str] = None
    # FD-2026-09-09-30: one of core/signup_profile_types.py's ordered types.
    # When present it decides the role, the enrollment path, the fixed
    # profile fields, and the required fields. Optional so the pre-FD-30
    # request shape keeps working.
    profile_type: Optional[str] = None


# ---------------- transactional email helpers ----------------

def _accepted(result) -> bool:
    """Preserve a claim for possible acceptance, including timeouts, and release definite non-deliveries."""
    return not (isinstance(result, dict) and result.get("status") in ("error", "sandbox", "dev_logged"))


def _recovery_rate_limiter(ip_limiter, db):
    """The two recovery routes' visible limit. With IDENTITY_FEATURES=uniform_auth_limits it is auth_abuse's per-client
    limit, shared by both screens, so a person meets one limit with one set of words; otherwise today's per-IP-and-path
    limit, bound here as the decorator bound it before. As a dependency it runs before the body is validated, so a
    request whose body doesn't fit the schema is counted too, as the IP limit counts it (a body that isn't JSON at all
    is refused before either runs), and nothing about it depends on the address."""
    import inspect
    if not inspect.iscoroutinefunction(ip_limiter):   # the IP limiters are async; anything else is a wiring mistake
        raise TypeError("the recovery routes' IP limiter must be an async function")
    takes_request = bool(inspect.signature(ip_limiter).parameters)   # none, or the request, as the IP limiters take

    async def recovery_rate_limiter(request: Request) -> None:
        if auth_abuse.enabled():
            await auth_abuse.check_client(db, client_ip(request))
            return
        await (ip_limiter(request) if takes_request else ip_limiter())
    return recovery_rate_limiter


async def _send_verification_email(user: dict, raw: str, ttl_hours: int, preserve_ambiguity: bool = False):
    base = recovery_frontend_url()
    if not base:
        return False
    verify_url = f"{base}/verify-email?token={raw}"
    verify_url_html = html_lib.escape(verify_url, quote=True)
    try:
        sent = await send_email(
            to=user["email"],
            subject="Confirm your EquineSync email",
            template="verify_email",
            variables={
                "full_name": user.get("full_name", "there"),
                "verify_url": verify_url,
                "verify_url_html": verify_url_html,
                "ttl_label": f"{ttl_hours} hours",
            },
            base="_base_auth",
            **({"preserve_ambiguity": True} if preserve_ambiguity else {}),
        )
    except Exception:
        logger.warning("verification email send failed")
        return False
    return _accepted(sent)


async def _send_email_verified_app_download(user: dict):
    try:
        await send_email(
            to=user["email"],
            subject="You're verified — download EquineSync",
            template="email_verified_app_download",
            variables={
                "full_name": user.get("full_name", "there"),
                "download_url": html_lib.escape(_app_download_url(), quote=True),
            },
            base="_base_auth",
        )
    except Exception:
        logger.exception("email-verified app-download follow-up failed")


def _app_download_url() -> str:
    configured = (
        os.environ.get("MOBILE_APP_DOWNLOAD_URL")
        or os.environ.get("APP_DOWNLOAD_URL")
        or ""
    ).strip()
    if configured.startswith(("https://", "http://")):
        return configured
    base = app_base_url()
    return base or "https://www.equine-sync.com"


async def _send_reset_email(user: dict, raw: str, ttl_hours: int, preserve_ambiguity: bool = False):
    base = recovery_frontend_url()
    if not base:
        return False
    reset_url = f"{base}/reset-password?token={raw}"
    label = "1 hour" if ttl_hours == 1 else f"{ttl_hours} hours"
    try:
        sent = await send_email(
            to=user["email"],
            subject="Reset your EquineSync password",
            template="password_reset",
            variables={
                "full_name": user.get("full_name", "there"),
                "reset_url": reset_url,
                "ttl_label": label,
            },
            base="_base_auth",
            **({"preserve_ambiguity": True} if preserve_ambiguity else {}),
        )
    except Exception:
        logger.warning("reset email send failed")
        return False
    return _accepted(sent)


# ---------------- router factory ----------------

def build_router(db) -> APIRouter:
    if auth_abuse.enabled():
        auth_abuse.warm()   # FF-03-R007: the first unknown address must not also pay for making the fixed hash
    router = APIRouter()
    # Bound here, where the route decorators read auth_rate_limiter before FF-03-R007, so it is the same limiter.
    recovery_rate_limiter = _recovery_rate_limiter(auth_rate_limiter, db)
    get_current_user = make_current_user_dependency(db)

    @router.post("/auth/register", dependencies=[Depends(auth_rate_limiter)])
    async def register(request: Request, body: UserCreate):
        # Security Patch 2E: never trust a client-supplied role on public
        # registration. Privileged roles come only from admin invites / seed.
        existing = await db.users.find_one({"email": body.email.lower()})
        if existing:
            raise HTTPException(400, "Email already registered")
        # #1587 PR 2: the same check as public sign-up. With IDENTITY_FEATURES=account_terms a form that didn't show the
        # current versions (or doesn't say) answers sign-up's 409, then each document needs its own yes; both before the
        # age gate, and nothing is written. Off, nothing is refused here.
        payload = body.model_dump()
        terms_required = signup_rules.account_terms_enabled()
        versions_detail = signup_rules.versions_refusal(payload, required=terms_required)
        if versions_detail:
            await audit.record(action="auth.signup_rejected", actor_email=body.email.lower(), request=request,
                               resource_type="user", outcome="denied", status_code=409,
                               metadata={"path": "register", "code": versions_detail["code"]})
            raise HTTPException(409, versions_detail)
        missing_yes = signup_rules.missing_agreements(payload) if terms_required else []
        if missing_yes:
            await audit.record(action="auth.signup_rejected", actor_email=body.email.lower(), request=request,
                               resource_type="user", outcome="denied", status_code=422,
                               metadata={"path": "register", "missing": missing_yes})
            raise HTTPException(422, signup_rules.agreements_refusal(missing_yes))
        from core import signup_birthdate
        age: dict = {}
        if signup_birthdate.enabled():   # founder, 9 Nov 2026: every sign-up gives a date of birth
            age = signup_birthdate.age_for_new_account(body.birthdate)
            gate = signup_birthdate.creation_gate(age["minor_status"])
            if gate["decision"] != "allow":
                await audit.record(action="auth.signup_blocked", actor_email=body.email.lower(), request=request,
                                   resource_type="user", outcome="denied",
                                   metadata={"reason_code": gate["reason_code"], "role": PUBLIC_REGISTRATION_ROLE})
                raise HTTPException(403, signup_birthdate.refusal_detail(gate))
        user = {
            "id": new_id(),
            "email": body.email.lower(),
            "full_name": body.full_name,
            **age,
            "role": PUBLIC_REGISTRATION_ROLE,
            # FD-2026-10-02-44: a public signup starts in a private workspace of
            # its own (set below), never the shared primary barn. It then
            # creates a barn or asks to join one (core/barn_joining.py).
            "password_hash": hash_pwd(body.password),
            "email_verified": False,
            "created_at": now_iso(),
        }
        user.update(barn_joining.signup_workspace_fields(user))  # FD-2026-10-02-44: its own workspace
        # #1587 PR 2: the versions shown are the versions recorded, whatever the switch, as on public sign-up. Nothing is
        # recorded without both yeses.
        consent = signup_rules.consent_record(payload, now_iso=user["created_at"], ip=(await client_meta(request))[1],
                                              source="registration")
        if consent:
            user["signup_consent"] = consent
        await db.users.insert_one(user)
        # FD-08, FD-27 and provider requests addressed to this email wait until the email is verified (verify_email
        # below): a signup alone doesn't prove the inbox, so it binds nothing addressed to it.
        # Issue + send an email-verification token (best-effort; never blocks signup).
        verify_ttl = email_verify_ttl_hours()
        raw_verify = await issue_token(db, user["id"], PURPOSE_EMAIL_VERIFY, verify_ttl)
        await _send_verification_email(user, raw_verify, verify_ttl)

        # Security Patch 2E: when verification is enforced, do NOT hand back a
        # usable session for an unverified account — the user must verify first.
        if not should_issue_session_on_register(user["email_verified"], enforce_email_verification()):
            resp = {
                "pending_verification": True,
                "message": "Account created. Please verify your email before signing in.",
                "user": await user_safe_with_context(db, user),
            }
            return resp

        # P01-D (D-03): a sign-up is a password-established session.
        ua, ip = await client_meta(request)
        source_epoch = _session_epoch(user)
        claims = await privileged_session.open_session(db, user, amr=["pwd"], user_agent=ua, ip=ip)
        token = create_token(user["id"], user["role"], resolve_barn_id(user),
                             session_version=source_epoch, session_claims=claims)
        refresh = await issue_refresh_token(db, user["id"], session_version=source_epoch, user_agent=ua, ip=ip,
                                            session_claims=claims)
        resp = {
            "token": token,
            "refresh_token": refresh,
            "expires_in_seconds": JWT_EXP_HOURS * 3600,
            "user": await user_safe_with_context(db, user),
        }
        return resp

    @router.get("/auth/signup/profile-types")
    async def signup_profile_types():
        """FD-2026-09-09-30: the public sign-up profile types, in the founder's
        order, with the role each creates and the fields it needs."""
        from core import signup_birthdate
        from core import signup_requirements as signup_rules
        catalog = {"decision": profile_types.DECISION, "profile_types": profile_types.catalog(),
                   "birthdate_required": signup_birthdate.enabled(),
                   "facility_contact_fields": [{"name": n, "label": lb}
                                               for n, lb in profile_types.FACILITY_CONTACT_FIELDS]}
        # FF-02-R009 (IDENTITY_FEATURES=account_terms): the pair sign-up checks, so a page that shows an older version
        # says so before anything is sent. The sign-up itself still checks it (signup_rules.versions_refusal).
        if signup_rules.account_terms_enabled():
            catalog.update(terms_version=signup_rules.TERMS_VERSION, privacy_version=signup_rules.PRIVACY_VERSION)
        return catalog

    @router.post("/auth/signup", dependencies=[Depends(auth_rate_limiter)])
    async def marketplace_signup(request: Request, body: MarketplaceSignupBody):
        """EquineSync public marketplace signup (riders, owners, trainers,
        barns, service providers). Distinct from /auth/register — that path
        remains role-locked per Security Patch 2E. No role is held for review
        (founder, 12 Nov 2026); see MARKETPLACE_PENDING_REVIEW_ROLES.
        """
        role = (body.role or "").strip().lower()
        # FD-2026-09-09-30: the profile type is the public selector; it fixes
        # the role and the enrollment path.
        ptype = None
        if body.profile_type:
            ptype = profile_types.get(body.profile_type)
            if ptype is None:
                raise HTTPException(400, {"code": "unknown_profile_type",
                                          "message": "Choose one of the sign-up profile types.",
                                          "profile_types": list(profile_types.PROFILE_TYPE_IDS)})
            if role and role != ptype.role:
                raise HTTPException(400, f"The {ptype.label} profile type creates a {ptype.role} account.")
            role = ptype.role
        if role not in MARKETPLACE_ROLES:
            raise HTTPException(400, f"Invalid role. Choose one of {MARKETPLACE_ROLES}.")
        enrollment_path = ptype.enrollment_path if ptype else ((body.enrollment_path or "").strip() or None)
        if body.tier and body.tier not in MARKETPLACE_TIERS:
            raise HTTPException(400, f"Invalid tier. Choose one of {sorted(MARKETPLACE_TIERS - RETIRED_SIGNUP_TIERS)}.")
        if len(body.password) < 8:
            raise HTTPException(400, "Password must be at least 8 characters")
        existing = await db.users.find_one({"email": body.email.lower()})
        if existing:
            raise HTTPException(400, "Email already registered")
        # #1587: the versions the form showed are the versions recorded. With IDENTITY_FEATURES=account_terms a form
        # that didn't show the current ones (or doesn't say) is refused, before the other fields, so it is told to
        # reload before the person fixes anything else on it, and nothing is written. Off, nothing is refused here.
        versions_detail = signup_rules.versions_refusal(body.model_dump(),
                                                        required=signup_rules.account_terms_enabled())
        if versions_detail:
            await audit.record(
                action="auth.signup_rejected", actor_email=body.email.lower(), request=request,
                resource_type="user", outcome="denied", status_code=409,
                metadata={"role": role, "profile_type": ptype.id if ptype else None, "code": versions_detail["code"]},
            )
            raise HTTPException(409, versions_detail)
        # FD-2026-09-09-06: required fields per decided path, enforced here
        # so no client can create a thinner account than the sign-up page.
        missing, invalid = signup_rules.validate_marketplace_signup(
            role, body.model_dump(), body.profile, profile_type=ptype.id if ptype else None)
        from core import signup_birthdate
        birthdate_required = signup_birthdate.enabled()   # founder, 9 Nov 2026: every sign-up gives a date of birth
        if ((ptype and ptype.requires_birthdate) or birthdate_required) and not body.birthdate:
            missing.append("birthdate")
        if missing or invalid:
            await audit.record(
                action="auth.signup_rejected", actor_email=body.email.lower(), request=request,
                resource_type="user", outcome="denied", status_code=422,
                metadata={"role": role, "profile_type": ptype.id if ptype else None,
                          "missing": missing, "invalid": sorted(invalid)},
            )
            raise HTTPException(422, {
                "code": "signup_fields_required",
                "role": role,
                "missing": missing,
                "invalid": invalid,
                "message": "Required sign-up fields are missing: " + signup_rules.describe_missing(missing)
                if missing else "Some sign-up fields have values outside the allowed choices.",
            })
        # Founder decision, 6 Sep 2026: a rider is the one marketplace role a
        # minor could plausibly be signing up as. Require a birthdate and run
        # the age gate before this path can ever create a login for one.
        minor_status = None
        if role == "rider" or birthdate_required:
            if not body.birthdate:
                raise HTTPException(422, "birthdate is required to sign up as a rider")
            minor_status = (signup_birthdate.age_for_new_account(body.birthdate)["minor_status"] if birthdate_required
                            else minor_status_from_birthdate(body.birthdate))
            gate = account_creation_decision(minor_status)
            if gate["decision"] != "allow":
                await audit.record(
                    action="auth.signup_blocked",
                    actor_email=body.email.lower(),
                    request=request,
                    resource_type="user",
                    outcome="denied",
                    metadata={"reason_code": gate["reason_code"], "role": role},
                )
                raise HTTPException(403, signup_birthdate.refusal_detail(gate) if birthdate_required
                                    else {"code": gate["reason_code"], "message": gate["message"]})
        role_status = "pending_review" if role in MARKETPLACE_PENDING_REVIEW_ROLES else "active"
        # Lead's rulings, 10 Nov 2026: "free" is never a self-serve horse owner's choice, and one who names no plan is
        # put on the owner plan, so they choose and pay before access (core/paywall_gate.py).
        from core import paywall_gate

        async def refuse_plan(detail: dict, tier: str) -> None:
            # The plan refusals are recorded like the fields-required one, with nothing the person typed: the tier is
            # one of MARKETPLACE_TIERS (checked above) and the profile type one of the catalogue's ids.
            await audit.record(
                action="auth.signup_rejected", request=request, resource_type="user", outcome="denied",
                status_code=422, metadata={"role": role, "profile_type": ptype.id if ptype else None,
                                           "code": detail["code"], "tier": tier},
            )
            raise HTTPException(422, detail)

        if body.tier and paywall_gate.refuses_signup_tier(role, body.tier, enrollment_path):
            await refuse_plan(paywall_gate.signup_detail(role), body.tier)
        chosen_tier = body.tier or paywall_gate.default_signup_tier(role, enrollment_path)
        is_modern_stripe_plan = chosen_tier in MODERN_STRIPE_PLAN_TIERS
        # A paid plan is a Stripe Checkout plan: the account waits at "pending_payment" and Stripe owns the trial and
        # payment state after checkout.session.completed. Any other paid tier is refused (RETIRED_SIGNUP_TIERS); the
        # limited-trial paths included, which the paywall gate's own refusal spares.
        if chosen_tier not in FREE_SIGNUP_TIERS and not is_modern_stripe_plan:
            await refuse_plan(RETIRED_TIER_DETAIL, chosen_tier)
        sub_status = "pending_payment" if is_modern_stripe_plan else "free"
        trial_expires_at = None
        user = {
            "id": new_id(),
            "email": body.email.lower(),
            "full_name": body.full_name,
            "role": role,
            "role_status": role_status,
            "password_hash": hash_pwd(body.password),
            "email_verified": False,
            "phone": body.phone,
            "location": body.location,
            "country": (body.country or "").strip() or None,
            "state": (body.state or "").strip() or None,
            "profile": signup_rules.stored_profile(role, body.profile, profile_type=ptype.id if ptype else None),
            "profile_type": ptype.id if ptype else None,
            "enrollment_path": enrollment_path,
            # FD-02 limited-trial enforcement: the seven-day window starts now
            # on every limited path (FD-30 added the rider, guardian,
            # prospective-owner, and other paths to the legacy owner one).
            "limited_trial_expires_at": (
                limited_trial.expires_at_for(None)
                if limited_trial.is_limited_trial_path(enrollment_path, role) else None),
            "signup_consent": signup_rules.consent_record(
                body.model_dump(), now_iso=now_iso(), ip=(await client_meta(request))[1]),
            "birthdate": ((signup_birthdate.age_for_new_account(body.birthdate)["birthdate"] if birthdate_required
                           else body.birthdate) if (role == "rider" or birthdate_required) else None),
            "minor_status": minor_status if (role == "rider" or birthdate_required) else None,
            "membership_tier": chosen_tier,
            "subscription_plan_code": chosen_tier,
            "subscription_customer_type": (
                "individual_owner"
                if chosen_tier in {"individual_owner", "private_owner_plus"}
                else "facility"
                if chosen_tier in {"starter_barn", "advanced_barn", "elite_barn"}
                else "trainer"
                if chosen_tier.startswith("trainer_")
                else "service_provider"
                if chosen_tier.startswith("service_provider")
                else "legacy_marketplace"
            ),
            "subscription_status": sub_status,
            "trial_expires_at": trial_expires_at,
            "trial_used": False,
            "signup_source": "marketplace",
            "created_at": now_iso(),
        }
        user.update(barn_joining.signup_workspace_fields(user))  # FD-2026-10-02-44: its own workspace
        await db.users.insert_one(user)
        # FD-08, FD-27 and provider requests addressed to this email wait until the email is verified (verify_email
        # below): a signup alone doesn't prove the inbox, so it binds nothing addressed to it.
        # Best-effort verification email (never blocks signup).
        verify_ttl = email_verify_ttl_hours()
        raw_verify = await issue_token(db, user["id"], PURPOSE_EMAIL_VERIFY, verify_ttl)
        await _send_verification_email(user, raw_verify, verify_ttl)
        # Best-effort marketplace welcome email — never blocks signup.
        try:
            from mailer import send as _send_mail
            # FD-2026-09-20-28 PA-06: a client is never shown a bare "Admin";
            # the barn-scoped label is "Barn Admin (Stable Owner)".
            from core.constants import ROLE_LABELS as _role_labels
            role_label = _role_labels.get(role, role.replace("_", " ").title())
            tier_label = chosen_tier.replace("_", " ").title()
            extra = ""
            if role_status == "pending_review":
                extra = (
                    "Our team is reviewing your account. You can finish setting it "
                    "up in the meantime, and the workspace opens once it is approved. "
                    "We'll email you when that happens."
                )
            else:
                extra = welcome_trial_line(user, chosen_tier, tier_label,
                                           local_trial=bool(trial_expires_at), modern=is_modern_stripe_plan)
            html = email_look.message(
                f'<div style="{email_look.TITLE}">Welcome to EquineSync.</div>'
                f"<p>Hi {user['full_name']},</p>"
                f"<p>You're in as a <strong>{role_label}</strong>. {extra}</p>"
                f"<p>Pop back into your dashboard whenever you're ready — your profile, network, and tools are waiting.</p>"
                f'<div style="{email_look.SMALL}">Every Horse. Every Task. In Sync.</div>'
            )
            await _send_mail(
                to=user["email"],
                subject="Welcome to EquineSync",
                html=html,
            )
        except Exception:
            logger_local = __import__("logging").getLogger(__name__)
            logger_local.exception("welcome email failed (non-blocking)")

        # Per user direction: allow full login but mark with a banner — so we
        # always issue a session here (email-verify gate still respected if ON).
        if not should_issue_session_on_register(user["email_verified"], enforce_email_verification()):
            resp = {
                "pending_verification": True,
                "message": "Account created. Please verify your email before signing in.",
                "user": await user_safe_with_context(db, user),
            }
            return resp

        # P01-D (D-03): a sign-up is a password-established session.
        ua, ip = await client_meta(request)
        source_epoch = _session_epoch(user)
        claims = await privileged_session.open_session(db, user, amr=["pwd"], user_agent=ua, ip=ip)
        token = create_token(user["id"], user["role"], resolve_barn_id(user),
                             session_version=source_epoch, session_claims=claims)
        refresh = await issue_refresh_token(db, user["id"], session_version=source_epoch, user_agent=ua, ip=ip,
                                            session_claims=claims)
        await audit.record(
            action="auth.marketplace_signup", user=user, request=request,
            resource_type="user", resource_id=user["id"],
            metadata={"role": role, "role_status": role_status, "tier": user["membership_tier"]},
        )
        resp = {
            "token": token,
            "refresh_token": refresh,
            "expires_in_seconds": JWT_EXP_HOURS * 3600,
            "user": await user_safe_with_context(db, user),
        }
        return resp

    def _attempt_identity(email, user):
        """FF-03-R007: who an auth event names. A real account is named by its address; with uniform_auth_limits on, an
        address with no account is never stored as typed (it may be a password in the wrong box), only as a short keyed
        tag that groups repeated attempts."""
        if user or not auth_abuse.enabled():
            return {"actor_email": email, "metadata": {}}
        return {"actor_email": None, "metadata": {"identifier": auth_abuse.identifier_tag(email)}}

    async def _issue_and_send(kind, user, ttl, epoch=None, address=None, claim=None):
        """FF-03-R007: the token and the mail, after the answer, so a real account takes no longer to answer than an
        address with no account. (Outside production the token is returned for testing, so it is issued inline.)"""
        try:
            if kind == "reset":
                raw = await issue_token(db, user["id"], PURPOSE_PASSWORD_RESET, ttl, session_version=epoch)
            else:
                raw = await issue_token(db, user["id"], PURPOSE_EMAIL_VERIFY, ttl)
        except Exception:  # noqa: BLE001 - after the answer there is nobody to tell; keep it in the log
            logger.exception("FF-03-R007: recovery %s after the answer failed", kind)
            await auth_abuse.release(db, address or user["email"], kind, claim)
            return
        await _send_and_settle(kind, address or user["email"], user, raw, ttl, claim)

    async def _send_and_settle(kind, address, user, raw, ttl, claim):
        """FF-03-R007: send, and if the provider refuses the mail, give back what this request claimed against the
        address, so a refused send never counts as a link the address holds."""
        sender = _send_reset_email if kind == "reset" else _send_verification_email
        if await sender(user, raw, ttl, preserve_ambiguity=True) is False:   # only a definite refusal is given back
            await auth_abuse.release(db, address, kind, claim)

    @router.post("/auth/login", dependencies=[Depends(auth_rate_limiter)])
    async def login(request: Request, body: LoginBody):
        # FF-03-R007: with the switch on, one normal form for the lookup, the lockout key and the tag, so " a@b" can't
        # be counted apart from "a@b" (which would tell an account from none by when the lockout lands).
        email = body.email.strip().lower() if auth_abuse.enabled() else body.email.lower()
        ip = client_ip(request)
        # FF-03-R007: with uniform_auth_limits on, the account is read first so failures for an address with no account
        # are counted under its keyed tag rather than what was typed.
        uniform = auth_abuse.enabled()
        user = await db.users.find_one({"email": email}) if uniform else None
        attempts = auth_abuse.lockout_key(email, bool(user)) if uniform else email
        # Account-level brute-force lockout (Phase 2D).
        if login_lockout_enabled():
            remaining = await check_lockout(db, attempts)
            if remaining:
                mins = (remaining + 59) // 60
                who = _attempt_identity(email, user)
                await audit.record(
                    action="auth.login.locked", actor_email=who["actor_email"], request=request,
                    resource_type="session", outcome="denied", status_code=423,
                    metadata={"reason": "account_locked", "retry_after_minutes": mins, **who["metadata"]},
                )
                raise HTTPException(
                    423,
                    f"Account temporarily locked due to repeated failed attempts. "
                    f"Try again in {mins} minute(s).",
                )
        if uniform:   # FF-03-R007: exactly one bcrypt check, whatever is (or isn't) stored
            matched = auth_abuse.password_matches(body.password, (user or {}).get("password_hash"))
        else:
            user = await db.users.find_one({"email": email})
            matched = bool(user) and verify_pwd(body.password, user.get("password_hash", ""))
        if not user or not matched:
            if login_lockout_enabled():
                await record_failure(
                    db, attempts,
                    max_attempts=login_max_attempts(),
                    window_minutes=login_attempt_window_minutes(),
                    lockout_minutes=login_lockout_minutes(),
                    ip=ip,
                )
            who = _attempt_identity(email, user)
            await audit.record(
                action="auth.login.failure", actor_email=who["actor_email"], request=request,
                barn_id=(resolve_barn_id(user) if user else None),
                resource_type="session", outcome="failure", status_code=401,
                metadata={"reason": "invalid_credentials", **who["metadata"]},
            )
            raise HTTPException(401, "Invalid credentials")
        # Successful auth — clear any failed-attempt history.
        if login_lockout_enabled():
            await clear_attempts(db, attempts)
        return await _finish_signin(user, request, body.device_token, "pwd")

    async def _finish_signin(user, request, device_token, first_factor):
        ua, ip = await client_meta(request)
        # Admin-3 (round-2 Codex blocker): block login for suspended
        # accounts. Generic 401 so a probing client cannot distinguish
        # bad password vs suspended account; the audit row carries the
        # real reason for the operations team.
        status = ended_login_status(user)
        if status:
            await audit.record(
                action="auth.login.failure", user=user, request=request,
                resource_type="session", outcome="denied", status_code=401,
                metadata={"reason": f"account_{status}"},
            )
            raise HTTPException(401, "Invalid credentials")
        # Email-verification gate is OFF by default (ENFORCE_EMAIL_VERIFICATION).
        # Missing field is treated as verified so existing users are never locked out.
        if enforce_email_verification() and not user.get("email_verified", True):
            raise HTTPException(
                403,
                "Email not verified. Please check your inbox for the verification link.",
            )
        # G1 WS-E (ES-FEAT-IDENTITY-004): a second factor, when the account has one.
        if user.get("mfa_enabled"):
            # P01-D (D-03 (2)): a remembered device never substitutes for the
            # second factor on a platform-role account, whichever sign-in page
            # sent it; the device token is ignored and the challenge issued.
            if device_token and not privileged_session.holds_platform_role(user) \
                    and await _trusted_device_ok(user, device_token):
                await audit.record(action="auth.login.mfa_trusted_device", user=user, request=request, resource_type="session", resource_id=user["id"])
                return await _issue_session(user, request, ua, ip, amr=[first_factor, "device"])
            if device_token and privileged_session.holds_platform_role(user):
                await audit.record(action="auth.login.mfa_device_ignored", user=user, request=request, resource_type="session",
                                   resource_id=user["id"], metadata={"reason": "platform_role_requires_second_factor"})
            factor_claims = {"first_factor": first_factor}
            if first_factor == "google":
                factor_claims["link_generation"] = user.get(google_identity.GENERATION)
            challenge = pyjwt.encode({**factor_claims, "sub": user["id"], "purpose": "mfa", SESSION_VERSION_CLAIM: _session_epoch(user), "jti": uuid.uuid4().hex, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}, JWT_SECRET, algorithm=JWT_ALG)
            await audit.record(action="auth.login.mfa_required", user=user, request=request, resource_type="session", resource_id=user["id"])
            # can_remember_device lets the sign-in screen offer "Remember this
            # device" only where it can be kept: P01-D never remembers a
            # platform-role account (above, and at mfa/verify). Added field;
            # an older screen that ignores it still shows its box.
            return {"mfa_required": True, "challenge": challenge, "expires_in_seconds": 300,
                    "can_remember_device": not privileged_session.holds_platform_role(user)}
        return await _issue_session(user, request, ua, ip, amr=[first_factor])

    async def _trusted_device_ok(user, device_token: str) -> bool:
        """A device token skips the second factor when it verifies, names this
        user, has not expired, and its id is still listed on the account
        (turning the factor off, signing out everywhere, or re-enrolling
        clears the list)."""
        from core import mfa as mfa_core
        try:
            claims = pyjwt.decode(device_token, JWT_SECRET, algorithms=[JWT_ALG])
        except Exception:
            return False
        if claims.get("purpose") != "mfa_device" or claims.get("sub") != user["id"]:
            return False
        try:
            proof_epoch(user, claims, SESSION_VERSION_CLAIM)
        except ValueError:
            return False
        listed = {d.get("hash") for d in (user.get("mfa_trusted_devices") or [])}
        return mfa_core.hash_device(str(claims.get("jti") or "")) in listed

    async def _remember_device(user, ua, ip) -> str:
        from core import mfa as mfa_core
        jti = uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        exp = now + timedelta(days=mfa_core.TRUSTED_DEVICE_DAYS)
        entry = {"hash": mfa_core.hash_device(jti), "created_at": now.isoformat(), "expires_at": exp.isoformat(),
                 "user_agent": (ua or "")[:200], "ip": ip}
        kept = [d for d in (user.get("mfa_trusted_devices") or []) if (d.get("expires_at") or "") > now.isoformat()][-9:]
        changed = await db.users.update_one(
            {"id": user["id"], **epoch_query(user), "mfa_enabled": True,
             "mfa_trusted_devices": user["mfa_trusted_devices"] if "mfa_trusted_devices" in user else {"$exists": False}},
            {"$set": {"mfa_trusted_devices": kept + [entry]}})
        if changed.matched_count != 1:
            raise HTTPException(401, "Sign in again")
        return pyjwt.encode({"sub": user["id"], "purpose": "mfa_device", SESSION_VERSION_CLAIM: user_epoch(user), "jti": jti, "iat": now, "exp": exp}, JWT_SECRET, algorithm=JWT_ALG)

    async def _issue_session(user, request: Request, ua, ip, *, amr):
        # Founder answer 13 (9 Nov 2026): only now, with the password and any second factor proved, may the reply say
        # this login is a child's that a guardian manages; before this point it stays "Invalid credentials".
        if "under_13_guardian_profiles" in (os.environ.get("IDENTITY_FEATURES") or "").lower():
            from core.guardian_managed_login import guardian_managed, GUARDIAN_MANAGED_MESSAGE
            if await guardian_managed(db, user):
                await audit.record(
                    action="auth.login.failure", user=user, request=request,
                    resource_type="session", outcome="denied", status_code=403,
                    metadata={"reason": "guardian_managed", "amr": list(amr)},
                )
                raise HTTPException(403, GUARDIAN_MANAGED_MESSAGE)
        # P01-D (D-03): the sign-in session is opened once, with the factors it
        # used; the access token and the refresh token both carry its claims
        # and the account's session epoch (#462).
        source_epoch = _session_epoch(user)
        claims = await privileged_session.open_session(db, user, amr=amr, user_agent=ua, ip=ip)
        token = create_token(user["id"], user["role"], resolve_barn_id(user),
                             session_version=source_epoch, session_claims=claims)
        refresh = await issue_refresh_token(db, user["id"], session_version=source_epoch, user_agent=ua, ip=ip,
                                            session_claims=claims)
        user = dict(user)
        if privileged_session.holds_platform_role(user):
            # R-465-06: the sign-in response reports the new session's state the
            # same way /auth/me does, so the admin shell needs no reload to learn
            # that enrolment is required or that the session is proven. Derived
            # from what was just written; no re-read of the row.
            user["privileged_session"] = privileged_session.state_at_sign_in(user, claims)
        safe_user = await user_safe_with_context(db, user)
        if amr[0] == "google" and not await db.users.find_one({
            **google_identity.account_snapshot(user), google_identity.SUBJECT: user[google_identity.SUBJECT],
        }, {"_id": 1}):
            # The session's issuance linearizes at this final read. A change
            # that won the race leaves neither bearer in the response. Revoke
            # only the two resources belonging to this unpublished sign-in.
            await revoke_refresh_token(db, refresh)
            if privileged_session.holds_platform_role(user):
                await privileged_session.revoke(db, claims["sid"], "google_link_changed")
            raise HTTPException(401, google_identity.INVALID)
        await audit.record(
            action="auth.login.success", user=user, request=request,
            resource_type="session", resource_id=user["id"], metadata={"amr": list(amr), "sid": claims["sid"][:8]},
        )
        return {
            "token": token,
            "refresh_token": refresh,
            "expires_in_seconds": JWT_EXP_HOURS * 3600,
            "user": safe_user,
        }

    MFA_MAX_ATTEMPTS = 5

    @router.post("/auth/mfa/verify", dependencies=[Depends(auth_rate_limiter)])
    async def mfa_verify(request: Request, body: MfaVerifyBody):
        """Second step of sign-in: the authenticator code or a recovery code."""
        from core import mfa as mfa_core
        try:
            claims = pyjwt.decode(body.challenge, JWT_SECRET, algorithms=[JWT_ALG])
        except Exception:
            raise HTTPException(401, "Sign in again")
        if claims.get("purpose") != "mfa":
            raise HTTPException(401, "Sign in again")
        user = await db.users.find_one({"id": claims.get("sub")})
        first_factor = claims.get("first_factor", "pwd")  # legacy password challenges
        if first_factor not in ("pwd", "google"):
            raise HTTPException(401, "Sign in again")
        if not user or not user.get("mfa_enabled") or ended_login_status(user):
            raise HTTPException(401, "Sign in again")
        if first_factor == "google":
            if not user.get(google_identity.SUBJECT) or user.get(google_identity.GENERATION) != claims.get("link_generation"):
                raise HTTPException(401, "Sign in again")
        if not user_verification_ok(user):
            raise HTTPException(401, "Sign in again")
        try:
            proof_epoch(user, claims, SESSION_VERSION_CLAIM)
        except ValueError:
            raise HTTPException(401, "Sign in again") from None
        attempts_key = {"user_id": user["id"], "challenge_id": claims.get("jti")}
        tries = await db.mfa_attempts.find_one(attempts_key, {"_id": 0, "count": 1}) or {"count": 0}
        if tries["count"] >= MFA_MAX_ATTEMPTS:
            raise HTTPException(423, "Too many codes tried. Sign in again.")
        ua, ip = await client_meta(request)
        code = (body.code or "").strip()
        ok = mfa_core.verify_totp(user.get("mfa_secret") or "", code)
        used_recovery = False
        if not ok:
            # R-465-03: one atomic, acknowledged removal; a code consumed by a
            # concurrent sign-in or step-up is refused here, never restored.
            # #462: the removal is also bound to the epoch snapshot this
            # challenge was proven against, so a reset in between refuses it.
            try:
                used_recovery = ok = await mfa_core.claim_recovery(
                    db.users, user["id"], code, enrolled_at=user.get("mfa_enrolled_at"), secret=user.get("mfa_secret"),
                    bind=epoch_query(user))
            except mfa_core.RecoveryClaimUnknown:
                await audit.record(action="auth.mfa.failure", user=user, request=request, resource_type="session",
                                   outcome="failure", status_code=503, metadata={"reason": "recovery_claim_unknown"})
                raise HTTPException(503, "Could not verify the code right now; try again")
        if not ok:
            await db.mfa_attempts.update_one(attempts_key, {"$inc": {"count": 1}}, upsert=True)
            await audit.record(action="auth.mfa.failure", user=user, request=request, resource_type="session", outcome="failure", status_code=401)
            raise HTTPException(401, "That code did not match")
        await db.mfa_attempts.delete_many({"user_id": user["id"]})
        await audit.record(action="auth.mfa.success", user=user, request=request, resource_type="session", resource_id=user["id"],
                           metadata={"recovery_code_used": used_recovery, "recovery_codes_left": len(user.get("mfa_recovery_hashes") or []) - (1 if used_recovery else 0)})
        try:
            out = await _issue_session(user, request, ua, ip, amr=[first_factor, "recovery" if used_recovery else "otp"])
        except Exception:
            if used_recovery:  # the session could not be issued: the single-use code goes back
                restored = await mfa_core.restore_recovery(db.users, user["id"], code, enrolled_at=user.get("mfa_enrolled_at"),
                                                           secret=user.get("mfa_secret"))
                await audit.record(action="auth.mfa.failure", user=user, request=request, resource_type="session",
                                   outcome="failure", status_code=500,
                                   metadata={"reason": "session_issue_failed", "recovery_code_used": True, "recovery_code_restored": restored})
            raise
        out["recovery_code_used"] = used_recovery
        # P01-D (D-03 (2)): a platform-role account is never remembered.
        if body.remember_device and not privileged_session.holds_platform_role(user):
            out["device_token"] = await _remember_device(user, ua, ip)
            out["device_token_days"] = mfa_core.TRUSTED_DEVICE_DAYS
        return out

    @router.post("/auth/mfa/step-up", dependencies=[Depends(auth_rate_limiter)])
    async def mfa_step_up(body: MfaCodeBody, request: Request, user=Depends(get_current_user)):
        """P01-D (D-03 (4)): re-verify the second factor for the current
        privileged session. Bound to this user and this session (``sid``);
        good for ten minutes; sensitive and critical actions require it. A
        recovery code counts, and is consumed."""
        from core import mfa as mfa_core
        privileged_session.enforce(user)
        row = await db.users.find_one({"id": user["id"]}, {"_id": 0, "mfa_enabled": 1, "mfa_secret": 1,
                                                           "mfa_recovery_hashes": 1, "mfa_enrolled_at": 1})
        if not row or not row.get("mfa_enabled"):
            raise HTTPException(409, "The second factor is not on")
        code = (body.code or "").strip()
        used_recovery = False
        ok = mfa_core.verify_totp(row.get("mfa_secret") or "", code)
        generation = {"enrolled_at": row.get("mfa_enrolled_at"), "secret": row.get("mfa_secret")}
        if not ok:
            # The session row must still be live before a single-use code is spent
            # on it (a refusal after the claim would cost the code for nothing).
            await privileged_session.require_live_row(db, user)
            # R-465-03: the same atomic claim the sign-in uses, bound to the
            # factor generation this request read; an unknown outcome grants nothing.
            try:
                used_recovery = ok = await mfa_core.claim_recovery(db.users, user["id"], code, **generation)
            except mfa_core.RecoveryClaimUnknown:
                await audit.record(action="auth.mfa.step_up_failure", user=user, request=request, resource_type="session",
                                   outcome="failure", status_code=503, metadata={"reason": "recovery_claim_unknown"})
                raise HTTPException(503, "Could not verify the code right now; try again")
        if not ok:
            await audit.record(action="auth.mfa.step_up_failure", user=user, request=request, resource_type="session",
                               outcome="failure", status_code=401)
            raise HTTPException(401, "That code did not match")
        stamp = datetime.now(timezone.utc)
        try:
            result = await privileged_session.record_step_up(db, user, now=stamp)
        except Exception as exc:
            if not used_recovery:
                raise
            # Codex R-465-M02 (and its delta review): a single-use code was spent
            # on this write. It goes back only on an ACKNOWLEDGED non-grant: the
            # refusal record_step_up raises itself (the gate refused before any
            # write, or the acknowledged update matched no open row). Any other
            # failure is an unknown outcome: the write may still land later, or
            # may have landed and been superseded by a later step-up. The row is
            # read back: a present stamp honours the grant; an absent or different
            # stamp proves nothing, so the code stays spent and the answer says so.
            if isinstance(exc, HTTPException):
                restored = await mfa_core.restore_recovery(db.users, user["id"], code, **generation)
                await audit.record(action="auth.mfa.step_up_failure", user=user, request=request, resource_type="session",
                                   outcome="failure", status_code=exc.status_code,
                                   metadata={"reason": "step_up_write_refused", "recovery_code_used": True, "recovery_code_restored": restored})
                if not restored:
                    raise HTTPException(exc.status_code, f"{exc.detail} (one recovery code was consumed and could not be restored)",
                                        headers=exc.headers)
                raise
            landed = await privileged_session.step_up_landed(db, user, stamp)
            if landed is True:
                await audit.record(action="auth.mfa.step_up", user=user, request=request, resource_type="session",
                                   resource_id=user["id"], metadata={"recovery_code_used": True, "write_acknowledged": False,
                                                                     "reconciled": "read_back"})
                return {"verified": True, **privileged_session.step_up_window(stamp), "recovery_code_used": True}
            await audit.record(action="auth.mfa.step_up_failure", user=user, request=request, resource_type="session",
                               outcome="failure", status_code=503,
                               metadata={"reason": "step_up_outcome_unknown", "recovery_code_used": True, "recovery_code_restored": False,
                                         "read_back": "failed" if landed is None else "stamp_not_seen"})
            raise HTTPException(503, "The step-up could not be confirmed and the recovery code may have been consumed; "
                                     "try the same code once more, then another code")
        await audit.record(action="auth.mfa.step_up", user=user, request=request, resource_type="session",
                           resource_id=user["id"], metadata={"recovery_code_used": used_recovery})
        return {"verified": True, **result, "recovery_code_used": used_recovery}

    @router.get("/auth/mfa")
    async def mfa_status(user=Depends(get_current_user)):
        row = await db.users.find_one({"id": user["id"]}, {"_id": 0, "mfa_enabled": 1, "mfa_enrolled_at": 1, "mfa_recovery_hashes": 1})
        return {"enabled": bool(row.get("mfa_enabled")), "enrolled_at": row.get("mfa_enrolled_at"), "recovery_codes_left": len(row.get("mfa_recovery_hashes") or [])}

    @router.post("/auth/mfa/enroll")
    async def mfa_enroll(request: Request, user=Depends(get_current_user)):
        """Start enrolment: a fresh secret the app scans; nothing changes until confirmed.
        P01-D (D-03 (5)): replacing an existing factor on a platform-role
        account is protected like portal access (privileged session plus
        step-up); first enrolment stays open to the signed-in account."""
        from core import mfa as mfa_core
        if user.get("mfa_enabled") and privileged_session.holds_platform_role(user):
            privileged_session.enforce_step_up(user)
        secret = mfa_core.generate_secret()
        await db.users.update_one({"id": user["id"]}, {"$set": {"mfa_pending_secret": secret}})
        uri = mfa_core.otpauth_uri(user.get("email") or user["id"], secret)
        return {"secret": secret, "otpauth_uri": uri, "qr_svg": mfa_core.otpauth_qr_svg(uri), "issuer": "EquineSync"}

    @router.post("/auth/mfa/confirm")
    async def mfa_confirm(body: MfaCodeBody, request: Request, user=Depends(get_current_user)):
        """Turn the second factor on once a code from the app matches; recovery codes are shown once."""
        from core import mfa as mfa_core
        row = await db.users.find_one({"id": user["id"]}, {"_id": 0, "mfa_pending_secret": 1})
        secret = (row or {}).get("mfa_pending_secret")
        if not secret:
            raise HTTPException(409, "Start enrolment first")
        if not mfa_core.verify_totp(secret, body.code):
            raise HTTPException(422, "That code did not match; check the app and try again")
        if user.get("mfa_enabled") and privileged_session.holds_platform_role(user):
            privileged_session.enforce_step_up(user)  # P01-D (D-03 (5)): replacement is protected
        plain, hashes = mfa_core.new_recovery_codes()
        now = datetime.now(timezone.utc).isoformat()
        replacement = bool(user.get("mfa_enabled"))
        await db.users.update_one({"id": user["id"]}, {"$set": {"mfa_enabled": True, "mfa_secret": secret, "mfa_recovery_hashes": hashes, "mfa_enrolled_at": now, "mfa_trusted_devices": []},
                                                       "$unset": {"mfa_pending_secret": ""}})
        ended = {}
        if replacement and privileged_session.holds_platform_role(user):
            # D-03 (5): a session proven with the old factor must not outlive it. The
            # replacing session moves to the new generation; every other session and
            # every other refresh token of the account ends now.
            ended = await privileged_session.factor_replaced(db, user, now)
        await audit.record(action="auth.mfa.enabled", user=user, request=request, resource_type="user", resource_id=user["id"],
                           metadata={"replacement": replacement, "platform_role": privileged_session.holds_platform_role(user), **ended})
        # P01-D: the session that enrolled did not complete MFA at sign-in; a
        # platform-role holder reaches the portal after signing in again.
        return {"enabled": True, "recovery_codes": plain,
                "sign_in_again": privileged_session.holds_platform_role(user) and not privileged_session.ok(user)}

    @router.post("/auth/mfa/disable")
    async def mfa_disable(body: MfaCodeBody, request: Request, user=Depends(get_current_user)):
        """Turning it off takes a current code (or a recovery code), then every other session ends."""
        from core import mfa as mfa_core
        row = await db.users.find_one({"id": user["id"]}, {"_id": 0, "mfa_enabled": 1, "mfa_secret": 1,
                                                           "mfa_recovery_hashes": 1, "mfa_enrolled_at": 1})
        if not row or not row.get("mfa_enabled"):
            raise HTTPException(409, "The second factor is not on")
        if privileged_session.holds_platform_role(user):
            privileged_session.enforce_step_up(user)  # P01-D (D-03 (5)): protected like portal access
        code = (body.code or "").strip()
        ok = mfa_core.verify_totp(row.get("mfa_secret") or "", code)
        if not ok:
            try:  # R-465-03: a recovery code is claimed atomically here too
                ok = await mfa_core.claim_recovery(db.users, user["id"], code, enrolled_at=row.get("mfa_enrolled_at"),
                                                   secret=row.get("mfa_secret"))
            except mfa_core.RecoveryClaimUnknown:
                await audit.record(action="auth.mfa.disable_failure", user=user, request=request, resource_type="user",
                                   outcome="failure", status_code=503, metadata={"reason": "recovery_claim_unknown"})
                raise HTTPException(503, "Could not verify the code right now; try again")
        if not ok:
            raise HTTPException(422, "That code did not match")
        await db.users.update_one({"id": user["id"]}, {"$set": {"mfa_enabled": False}, "$unset": {"mfa_secret": "", "mfa_recovery_hashes": "", "mfa_pending_secret": "", "mfa_trusted_devices": ""},
                                                       "$inc": {"session_version": 1}})
        await revoke_all_user_refresh_tokens(db, user["id"])
        await privileged_session.revoke_all(db, user["id"], "mfa_disabled")
        await audit.record(action="auth.mfa.disabled", user=user, request=request, resource_type="user", resource_id=user["id"],
                           metadata={"platform_role": privileged_session.holds_platform_role(user)})
        return {"enabled": False}

    @router.post("/auth/refresh", dependencies=[Depends(auth_rate_limiter)])
    async def refresh(request: Request, body: RefreshBody):
        ua, ip = await client_meta(request)
        rotation = await rotate_refresh_token(db, body.refresh_token, user_agent=ua, ip=ip)
        user = rotation["user"]
        ended_status = rotation.get("ended_status")
        if ended_status:
            await audit.record(
                action="auth.token.refresh_denied", user=user, request=request,
                resource_type="session", outcome="denied", status_code=401,
                metadata={"reason": f"account_{ended_status}"},
            )
            raise HTTPException(401, "Session unavailable")
        # Re-issue the original sign-in claims only after a confirmed commit.
        token = create_token(user["id"], user["role"], resolve_barn_id(user),
                             session_version=rotation["session_version"], session_claims=rotation["session_claims"])
        await audit.record(
            action="auth.token.refreshed", user=user, request=request,
            resource_type="session", resource_id=user["id"],
        )
        return {
            "token": token,
            "refresh_token": rotation["refresh_token"],
            "expires_in_seconds": JWT_EXP_HOURS * 3600,
            "user": await user_safe_with_context(db, user),
        }

    @router.post("/auth/logout")
    async def logout(body: RefreshBody, request: Request, user=Depends(get_current_user)):
        try:
            await revoke_refresh_token(db, body.refresh_token)
        except Exception:
            logger.exception("logout: refresh revoke failed")
        # P01-D (D-03): signing out ends this privileged session at once.
        verdict = privileged_session.verdict_of(user)
        if verdict and verdict.get("sid"):
            await privileged_session.revoke(db, verdict["sid"], "logout")
        await audit.record(
            action="auth.logout", user=user, request=request,
            resource_type="session", resource_id=user["id"],
        )
        return {"ok": True}

    async def end_every_session(user: dict, reason: str):
        await revoke_all_user_refresh_tokens(db, user["id"])
        # G1 A12 (V5F-014): every access token minted before this bump, on
        # every device, is refused by both JWT dependencies from the next
        # request on (auth_security.session_revoked).
        await db.users.update_one({"id": user["id"]}, {"$inc": {"session_version": 1}, "$set": {"mfa_trusted_devices": []}})
        await privileged_session.revoke_all(db, user["id"], "logout_all")  # P01-D
        # FF-39-R012: a signed-out device gets no more notifications (core/lost_device.py).
        await lost_device.end_push(db, user["id"], reason)

    @router.post("/auth/logout-all")
    async def logout_all(request: Request, user=Depends(get_current_user)):
        await end_every_session(user, "signed_out_everywhere")
        await audit.record(
            action="auth.logout_all", user=user, request=request,
            resource_type="session", resource_id=user["id"],
            metadata={"scope": "all_sessions"},
        )
        return {"ok": True}

    # FF-39-R009: the person's signed-in devices, and the devices they reported lost with whether each has
    # confirmed clearing what the app kept on it (core/lost_device.py).
    @router.get("/auth/devices")
    async def list_devices(user=Depends(get_current_user)):
        return {"devices": await lost_device.live_sessions(db, user),
                "clearing": await lost_device.clearing_requests(db, user["id"])}

    @router.post("/auth/devices/{session_id}/lost")
    async def report_device_lost(session_id: str, body: RefreshBody, request: Request, user=Depends(get_current_user)):
        lost_device.require_recent_sign_in(user, getattr(request.state, "auth_claims", None))
        clearing = await lost_device.ask_to_clear(db, user["id"], session_id, body.refresh_token)
        await end_every_session(user, "device_lost")
        # Filed under the person's own barn, not the one they are working in, so the device's confirmation (sent with
        # no session, below) lands beside it.
        own = ({**user, "barn_id": user["home_barn_id"], "role": user.get("home_role", user.get("role"))}
               if "home_barn_id" in user else user)
        await audit.record(
            action="auth.lost_device", user=own, request=request,
            resource_type="session", resource_id=user["id"],
            metadata={"scope": "all_sessions", "clearing_id": clearing["id"]},
        )
        return {"ok": True, "clearing": clearing}

    # Asked by a device whose session was refused, with the refresh token it holds: no session is needed, and the
    # answer is the same for a token that was not asked as for one that does not exist. A device signed out with
    # every other one, that can still be reported, is told to ask again at its next start (lost_device.ask_again).
    @router.post("/auth/device-clear", dependencies=[Depends(auth_rate_limiter)])
    async def device_clear_asked(body: RefreshBody):
        if await lost_device.pending_for(db, body.refresh_token):
            return {"clear": True}
        if await lost_device.ask_again(db, body.refresh_token):
            return {"clear": False, "ask_again": True}
        return {"clear": False}

    @router.post("/auth/device-clear/done", dependencies=[Depends(auth_rate_limiter)])
    async def device_clear_done(body: RefreshBody, request: Request):
        cleared = await lost_device.confirm_cleared(db, body.refresh_token)
        if cleared:
            # Filed under the person's own barn, beside the report.
            owner = await db.users.find_one({"id": cleared["user_id"]}, {"_id": 0, "id": 1, "email": 1, "role": 1, "barn_id": 1})
            await audit.record(
                action="auth.lost_device.cleared", user=owner or {"id": cleared["user_id"]}, request=request,
                resource_type="session", resource_id=cleared["user_id"], metadata={"clearing_id": cleared["id"]},
            )
        return {"ok": True}

    @router.post("/auth/terms/accept")
    async def accept_terms(request: Request, payload: dict = Body(default_factory=dict),
                           user=Depends(get_current_user)):
        # #1587 PR 5a (IDENTITY_FEATURES=terms_prompt): an agreement to the current Terms of Service and Privacy Policy
        # after sign-up, checked as sign-up checks it: the versions shown first (a stale page reloads before anything
        # else), then each document's own yes, exactly true. A held person reaches it (all of /api/auth is allowed).
        if not terms_prompt.enabled():
            raise HTTPException(404, "Not Found")
        await terms_prompt.load_linked_age(db, user)
        try:
            asked = terms_prompt.asked(user)
        except terms_prompt.LinkedAgeUnreadable:
            # The account records no age, and the profile behind it couldn't be read: an adult's agreement isn't
            # recorded for what may be a child's login. Nobody is held meanwhile (core.terms_prompt.held).
            raise HTTPException(503, {"code": "terms_status_unavailable",
                                      "message": "We couldn't check your account just now. Please try again in a few "
                                                 "minutes."})
        if not asked:
            raise HTTPException(403, {"code": "terms_not_asked", "message": (
                "A parent or guardian agrees to the Terms of Service and Privacy Policy for a child's account.")})
        refusal = signup_rules.versions_refusal(payload, required=True)
        if refusal:
            raise HTTPException(409, refusal)
        missing = signup_rules.missing_agreements(payload)
        if missing:
            raise HTTPException(422, signup_rules.agreements_refusal(missing))
        prior_state = terms_prompt.status_for(user)["state"]
        record = terms_prompt.acceptance_record(now_iso=now_iso(), ip=(await client_meta(request))[1],
                                                prior_state=prior_state)
        await db.users.update_one({"id": user["id"]}, {"$set": {"terms_acceptance": record}})
        await audit.record(
            action="auth.terms_accepted", user=user, request=request, resource_type="user", resource_id=user["id"],
            metadata={"terms_version": record["terms_version"], "privacy_version": record["privacy_version"],
                      "prior_state": prior_state},
        )
        # The hold reads the user row on every request, so the next one on this session is no longer held.
        return {"terms_status": terms_prompt.me_status({**user, "terms_acceptance": record})}

    @router.get("/auth/me")
    async def me(response: Response, user=Depends(get_current_user)):
        # This identity is request-specific even when the URL is unchanged.
        # Browser Back must not reuse a former account's private cache entry.
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        response.headers["Vary"] = "Authorization, X-Active-Barn"
        # Phase Admin-4b (additive): expose a generic `facility_status`
        # so the frontend can render a "Facility unavailable" banner
        # for soft-disabled barns. Other fields unchanged.
        user["facility_status"] = await facility_status_for(db, user)
        # G1 (second slice) — same additive pattern as facility_status above:
        # a generic {"stage", "restricted"} so the frontend can render a
        # staged dunning banner without exposing subscription internals.
        user["dunning_status"] = await dunning_status_for(db, user)
        # P01-D (D-03): the admin shell learns the state of this sign-in's
        # privileged session (a verdict code, never the secret or the row;
        # the raw verdict itself is a secret field and is stripped).
        verdict = privileged_session.verdict_of(user)
        if verdict is not None:
            user["privileged_session"] = privileged_session.public_state(verdict)
        return await user_safe_with_context(db, user)

    # ---------------- password reset ----------------

    @router.post("/auth/forgot-password", dependencies=[Depends(recovery_rate_limiter)])
    async def forgot_password(request: Request, body: ForgotPasswordBody, background: BackgroundTasks):
        uniform = auth_abuse.enabled()
        # With the switch on a link lasts at least an hour, so the token, the words and the link rule agree.
        ttl = max(password_reset_ttl_hours(), 1) if uniform else password_reset_ttl_hours()
        # FF-03-R007: per client (visible, in recovery_rate_limiter, before the body is read) and per address (silent,
        # never leaving the address without a valid link), known or not, shared with resend.
        user = await db.users.find_one({"email": body.email.lower()})
        source_epoch = None
        if user:
            try:
                source_epoch = user_epoch(user)
            except ValueError:
                # Damaged private state cannot create a legacy proof or make
                # the public recovery response enumerate an existing account.
                source_epoch = None
        mails = source_epoch is not None
        allowance = (await auth_abuse.address_allows(db, body.email, "reset", ttl, mails=mails)) if uniform else None
        send = allowance.send if uniform else True
        held = uniform and mails and not send
        # Always return the same response to avoid leaking which emails exist.
        resp = {
            "ok": True,
            "message": "If an account exists for that email, a reset link has been sent.",
        }
        if uniform:   # the same words whether mail went out now or a recent link still holds
            resp.update(message=auth_abuse.sent_message("reset", ttl), link_lasts_hours=ttl)
        delivery = {"email_dispatched": False}
        if user and send and source_epoch is not None:
            if uniform and is_production():
                background.add_task(_issue_and_send, "reset", user, ttl, source_epoch, body.email, allowance.claim)
            else:
                raw = await issue_token(db, user["id"], PURPOSE_PASSWORD_RESET, ttl, session_version=source_epoch)
                if uniform:
                    background.add_task(_send_and_settle, "reset", body.email, user, raw, ttl, allowance.claim)
                else:
                    delivery["email_dispatched"] = await _send_reset_email(user, raw, ttl)
            if uniform:
                delivery = {"email_queued": True}
        who = _attempt_identity(body.email.lower(), user)
        await audit.record(
            action="auth.password_reset.requested", request=request,
            user=(user or None), actor_email=who["actor_email"],
            resource_type="user", resource_id=(user["id"] if user else None),
            metadata={**delivery, **({"held": True} if held else {}), **who["metadata"]},
        )
        return resp

    @router.post("/auth/reset-password", dependencies=[Depends(auth_rate_limiter)])
    async def reset_password(request: Request, body: ResetPasswordBody):
        if len(body.new_password) < 8:
            raise HTTPException(400, "Password must be at least 8 characters")
        # Hash/time are stable across database-only transaction retries. No
        # success or all-session audit is emitted for an unconfirmed commit.
        u = await reset_sessions(db, body.token, hash_pwd(body.new_password), datetime.now(timezone.utc))
        verified_now = bool(u.pop("verified_now", False))
        if verified_now:
            # An account an administrator set up, given its first password through the link mailed to its address
            # (core/password_reset_sessions.py): that proved the inbox, so what was addressed to it binds now, as
            # verify-email binds it. The password is already set, so a failure here is logged, not answered.
            try:
                await _bind_proven_inbox(u["id"])
            except Exception:
                logger.warning("reset-password: binding what was addressed to a proven inbox failed", exc_info=True)
        await audit.record(
            action="auth.password_reset.completed", request=request, user=u,
            actor_email=(u or {}).get("email"),
            resource_type="user", resource_id=u["id"],
            metadata={"sessions_revoked": True, **({"email_verified": True} if verified_now else {})},
        )
        return {"ok": True, "message": "Password updated. Please sign in with your new password."}

    # ---------------- email verification ----------------

    @router.post("/auth/verify-email")
    async def verify_email(body: TokenBody, request: Request):
        rec = await consume_token(db, body.token, PURPOSE_EMAIL_VERIFY)
        if not rec:
            raise HTTPException(400, "Invalid or expired verification token")
        await db.users.update_one(
            {"id": rec["user_id"]}, {"$set": {"email_verified": True}}
        )
        u = await _bind_proven_inbox(rec["user_id"])
        if u and u.get("email"):
            await _send_email_verified_app_download(u)
        await audit.record(
            action="auth.email.verified", request=request, user=u,
            resource_type="user", resource_id=rec["user_id"],
        )
        return {"ok": True, "message": "Email verified."}

    async def _bind_proven_inbox(user_id):
        """Verify-email's binding, and a first password's set through an administrator's set-up link (reset_password
        above). Kept with verification: sign-up binds nothing (tests/test_email_grants_wait_for_verification.py).
        The inbox is proven now: what was addressed to this email binds to this account (FD-08, FD-27, provider
        requests). Each is idempotent, so a second verification binds nothing twice. Answers the account read."""
        u = await db.users.find_one(
            {"id": user_id},
            {"_id": 0, "id": 1, "email": 1, "full_name": 1, "role": 1, "barn_id": 1, "email_verified": 1},
        )
        if u:
            await leasee_grants.activate_pending_grants(db, u)
            await horse_ledger_grants.activate_pending_grants(db, u)
            await provider_client_requests.attach_pending_requests(db, u)
        return u

    @router.post("/auth/resend-verification", dependencies=[Depends(recovery_rate_limiter)])
    async def resend_verification(request: Request, body: ResendVerificationBody, background: BackgroundTasks):
        uniform = auth_abuse.enabled()
        ttl = max(email_verify_ttl_hours(), 1) if uniform else email_verify_ttl_hours()
        # FF-03-R007: the same limits as a password reset (the client's in recovery_rate_limiter), with this link's lifetime.
        user = await db.users.find_one({"email": body.email.lower()})
        wanted = bool(user and not user.get("email_verified", True))
        allowance = (await auth_abuse.address_allows(db, body.email, "verify", ttl, mails=wanted)) if uniform else None
        send = allowance.send if uniform else True
        resp = {
            "ok": True,
            "message": "If an account exists and is unverified, a new link has been sent.",
        }
        if uniform:
            resp.update(message=auth_abuse.sent_message("verify", ttl), link_lasts_hours=ttl)
        if wanted and not send:
            who = _attempt_identity(body.email.lower(), user)
            background.add_task(audit.record, action="auth.verification_resend.held", request=request, user=(user or None),
                                actor_email=who["actor_email"], resource_type="user", outcome="denied",
                                metadata={"held": True, **who["metadata"]})
        elif user and not user.get("email_verified", True):
            if uniform and is_production():
                background.add_task(_issue_and_send, "verify", user, ttl, None, body.email, allowance.claim)
            else:
                raw = await issue_token(db, user["id"], PURPOSE_EMAIL_VERIFY, ttl)
                if uniform:
                    background.add_task(_send_and_settle, "verify", body.email, user, raw, ttl, allowance.claim)
                else:
                    await _send_verification_email(user, raw, ttl)
        return resp

    from routes import google_account_signin
    router.include_router(google_account_signin.build_router(db, get_current_user, _finish_signin, verify_pwd))
    return router
