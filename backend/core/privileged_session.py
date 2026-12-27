"""core/privileged_session.py — the privileged session (P01-D / ADM-003 part 2,
Founder decision D-03 accepted with amendments 15 Oct 2026).

A platform role is not enough to use a privileged endpoint. The request must
arrive on a **privileged session**: a sign-in for which this module holds a
row proving (1) the account is MFA-enrolled, (2) this very session completed
a second factor (an authenticator code or a vault-held recovery code; never a
remembered device), (3) the session is within 30 minutes of its last
privileged activity and within 12 hours of sign-in, and (4) it has not been
revoked. Sensitive and critical actions also need a **step-up**: a second
factor re-verified within the last 10 minutes on this same session for this
same user.

How it fits together

* `routes/auth.py` opens a session row at sign-in (`open_session`) for every
  account that holds a platform role, records which factors were used (`amr`)
  and puts `sid`, `amr` and `auth_time` in the access token. A refresh carries
  those claims forward unchanged: it neither restarts the absolute clock nor
  counts as activity.
* `core/auth.get_current_user` evaluates the token against the row on every
  request by a platform-role holder (`evaluate`) and attaches the verdict as
  ``user["_privileged_session"]``. Ordinary customers never carry one and are
  untouched.
* `core/permissions.require_platform_role` (every privileged route) and the
  few custom platform gates call `enforce`, which refuses unless the verdict
  is present and ok, then `touch_activity`. Product routes with a platform
  branch call `ok`, falling through to their ordinary customer branch.
* Sensitive actions call `enforce_step_up`; `POST /api/auth/mfa/step-up`
  records the re-verification on the row (`record_step_up`). The sensitive
  inventory is `STEP_UP_ACTIONS` below (R-465-01): every entry's handler
  calls `enforce_step_up` before its first effect, and `enforce` itself
  refuses a request on an inventory route whose step-up is stale, so an
  alias or a shared entry point that reaches any platform gate is covered
  even where a handler was missed.
* Every session row records the account's `session_version` and the factor
  generation (`mfa_generation`: the `mfa_enrolled_at` it was proven with) at
  sign-in, and every refresh token records the `session_version` too. The
  verdict refuses a row whose version is older than the account's current
  one (the operator reset, sign-out-everywhere and turning the factor off
  all bump it) or whose generation is not the account's current factor (a
  replaced authenticator ends every other session), and `auth_security`
  refuses an older-version refresh token. None of this compares clocks
  across hosts. The `session_barrier_at` stamp the reset also writes is a
  second, time-based guard for rows that predate the version field.

Absence of a verdict is a refusal: a user dict that did not come through the
authentication layer (or came through one that does not evaluate sessions) is
not a privileged session. Every refusal carries the ``X-Privileged-Session``
header with a stable code so the admin shell can react, and is audited as a
denial by the gate that raised it.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from fastapi import HTTPException

from core.permissions import PLATFORM_ROLES, platform_role

logger = logging.getLogger(__name__)

IDLE_MINUTES = 30
ABSOLUTE_HOURS = 12
STEP_UP_MINUTES = 10
COLLECTION = "privileged_sessions"
HEADER = "X-Privileged-Session"
STRONG_FACTORS = frozenset({"otp", "recovery"})
# Background reads the admin shell makes on its own clock; they never count as
# the person doing something.
NON_ACTIVITY_PATHS = frozenset({"/api/admin/portal/health"})

VERDICT_KEY = "_privileged_session"

# Refusal codes → (status, message). 403 on purpose: a 401 would make the
# client's refresh-and-retry run, and a refreshed token carries the same
# session, so the answer would not change.
REFUSALS: Dict[str, tuple] = {
    "no_verdict": (403, "Privileged session required: sign in again"),
    "enrolment_required": (403, "MFA enrolment required for platform access"),
    "no_session": (403, "Privileged session required: sign in again"),
    "revoked": (403, "Privileged session ended: sign in again"),
    "expired_absolute": (403, "Privileged session expired (12 hours): sign in again"),
    "expired_idle": (403, "Privileged session expired (30 minutes idle): sign in again"),
    "mfa_not_proven": (403, "This session did not complete MFA: sign in again"),
    "step_up_required": (403, "Step-up verification required: confirm your authenticator code"),
}
STEP_UP_CAPABILITY = "admin:step_up"
SESSION_CAPABILITY = "admin:privileged_session"
# The stamp on a user row after which no earlier session or refresh token is
# honoured (set by scripts/reset_platform_mfa.py before any per-row revocation).
BARRIER_FIELD = "session_barrier_at"

# ---------------------------------------------------------------------------
# D-03 (4): the sensitive / critical inventory that needs a step-up within the
# last ten minutes. Full mounted paths, as core/audit_policy.py writes them.
# Sources: the D-08 fail-closed set (money / messaging / critical), the D-08a
# classes whose Founder note names the D-03 step-up (access change, financial
# configuration, eligibility override, cryptographic custody, destructive
# maintenance), the financial-repair resyncs and backfill Codex named in
# R-465-01, the facility-access grant and the review-queue decisions (the
# same access change as the portal's approve / reject), and the editor
# aliases of every covered portal action. Ordinary administrative mutations
# (support notes, assignment and status, facility profile edits, review
# notes, webhook-event notes, KYC review records) are deliberately not here:
# D-08a classes them as administrative, with no step-up note.
_STEP_UP_MONEY = {
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/refund"),
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/void"),
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/credit"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/void"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/refund"),
    ("POST", "/api/admin/billing/dunning/tick"),
    ("POST", "/api/admin/billing/operations/{operation_id}/reconcile"),
}
_STEP_UP_MESSAGING = {
    ("POST", "/api/admin/subscriptions/email-pass"),
    ("POST", "/api/admin/digest/run-now"),                 # emails every barn's owners (lead, 4 Nov 2026)
    ("POST", "/api/admin/weekly-recap/run-now"),
    ("POST", "/api/admin/care-reminders/run"),
    ("POST", "/api/admin/billing/kyc/reminders/run"),
    ("POST", "/api/admin/provider-invoices/run"),          # materialises invoices and sends reminders
    # Codex R-465-M01: the platform's own messaging entry points outside /api/admin.
    ("POST", "/api/notifications/sms/proof-send"),           # a text to any number through the platform's Twilio account
    ("POST", "/api/notifications/drain"),                    # one pass dispatches every barn's queued events
}
_STEP_UP_CRITICAL = {
    ("POST", "/api/admin/retention/legal-holds"),
    ("POST", "/api/admin/retention/legal-holds/{hold_id}/lift"),
    ("POST", "/api/admin/portal/users/{user_id}/suspend"),
    ("POST", "/api/admin/portal/facilities/{barn_id}/disable"),
}
_STEP_UP_ACCESS_CHANGE = {
    ("POST", "/api/admin/portal/users/{user_id}/approve"),
    ("POST", "/api/admin/portal/users/{user_id}/reject"),
    ("POST", "/api/admin/portal/users/{user_id}/reactivate"),
    ("POST", "/api/admin/portal/facilities/{barn_id}/reenable"),
    ("POST", "/api/admin/review-queue/{user_id}/approve"),
    ("POST", "/api/admin/review-queue/{user_id}/reject"),
    # Founder decision, 25 Oct 2026: a provider credential decision changes the
    # provider's verified standing; access_change. Founder Q24-1, 15 Nov 2026:
    # SA PA decide (provider_credentials.DECIDER_ROLES); SUP reads the queue and a
    # credential's detail but does not decide.
    ("POST", "/api/admin/provider-credentials/{credential_id}/decision"),
    # The lead's ruling, 24 Nov 2026 (#1706): a super admin's reopen of a final decline returns the credential to
    # review, so it is an access change too. Its handler has stepped up since #1706; this adds the central check.
    ("POST", "/api/admin/provider-credentials/{credential_id}/reopen"),
}
_STEP_UP_FINANCIAL_POLICY = {
    ("PUT", "/api/admin/billing/providers/{user_id}/fee-tier"),
    ("PUT", "/api/admin/billing/practices/{practice_id}/fee-tier"),
    ("PUT", "/api/admin/billing/barns/{barn_id}/platform-fee"),
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/override"),
    ("POST", "/api/admin/billing/comps"),
    ("POST", "/api/admin/billing/comps/{subscription_id}/end"),
    # A free period is a comp with an end (core/free_periods.py): giving one, moving its end and ending it.
    ("POST", "/api/admin/billing/free-periods"),
    ("POST", "/api/admin/billing/free-periods/{subscription_id}/end-date"),
    ("POST", "/api/admin/billing/free-periods/{subscription_id}/end"),
    # An account set up with a free period, and its set-password link sent again (free-period slice 2).
    ("POST", "/api/admin/billing/free-periods/set-up"),
    ("POST", "/api/admin/billing/free-periods/{subscription_id}/set-up-link"),
}
_STEP_UP_FINANCIAL_REPAIR = {
    ("POST", "/api/admin/billing/resync"),
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/resync"),
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/resync"),  # FF-33-R004 (Finance, 9 Nov 2026)
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-lookup"),  # FF-33-R001 (Finance, 22 Nov 2026)
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup"),  # FF-33-R001 PR 3 (Finance, 24 Nov 2026)
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-settle"),  # FF-33-R001, Q33 (Finance, 29 Nov 2026)
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-settle"),  # FF-33-R001, Q33 (Finance, 29 Nov 2026)
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-release"),  # FF-33-R001 PR 5, Q4 (Finance, 12 Dec 2026)
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-release"),  # FF-33-R001 PR 5, Q4 (Finance, 12 Dec 2026)
    ("POST", "/api/admin/billing/barn-credit/applications/{entry_id}/give-back"),  # FU-FIN-05 (Finance, 9 Nov 2026)
    ("POST", "/api/admin/billing/trainer-package-purchases/{purchase_id}/resync"),
    ("POST", "/api/admin/billing/payouts/backfill"),
}
# The editor-command aliases (#406) call the wrapped portal handler, so the
# handler's own step-up applies; they are listed so the central check in
# `enforce` matches the alias path too.
STEP_UP_ALIASES = {
    "/api/editor-commands/admin_user_action_editor/approve": "/api/admin/portal/users/{user_id}/approve",
    "/api/editor-commands/admin_user_action_editor/reject": "/api/admin/portal/users/{user_id}/reject",
    "/api/editor-commands/admin_user_action_editor/suspend": "/api/admin/portal/users/{user_id}/suspend",
    "/api/editor-commands/admin_user_action_editor/reactivate": "/api/admin/portal/users/{user_id}/reactivate",
    "/api/editor-commands/admin_facility_status_editor/disable": "/api/admin/portal/facilities/{barn_id}/disable",
    "/api/editor-commands/admin_facility_status_editor/reenable": "/api/admin/portal/facilities/{barn_id}/reenable",
    # R-465-M01: the SMS proof editor command calls the proof-send handler; its
    # `fresh_confirmed` flag is client input, never a re-verified factor.
    "/api/editor-commands/notification_sms_proof/send": "/api/notifications/sms/proof-send",
}
_STEP_UP_ALIAS_ROUTES = {("POST", alias) for alias in STEP_UP_ALIASES}
# Apply-only: the same route serves a dry run (no effect, no step-up) and an
# apply run (step-up). Their handlers gate on the body; the path matcher
# leaves them alone.
STEP_UP_ON_APPLY_ACTIONS = frozenset({
    ("POST", "/api/admin/retention/run"),
    ("POST", "/api/admin/retention/recovery/rewrap"),
})
STEP_UP_ACTIONS = frozenset(_STEP_UP_MONEY | _STEP_UP_MESSAGING | _STEP_UP_CRITICAL | _STEP_UP_ACCESS_CHANGE
                            | _STEP_UP_FINANCIAL_POLICY | _STEP_UP_FINANCIAL_REPAIR | _STEP_UP_ALIAS_ROUTES)
STEP_UP_CLASS = {**{p: "money" for p in _STEP_UP_MONEY}, **{p: "messaging" for p in _STEP_UP_MESSAGING},
                 **{p: "critical" for p in _STEP_UP_CRITICAL}, **{p: "access_change" for p in _STEP_UP_ACCESS_CHANGE},
                 **{p: "financial_policy" for p in _STEP_UP_FINANCIAL_POLICY},
                 **{p: "financial_repair" for p in _STEP_UP_FINANCIAL_REPAIR},
                 **{p: "alias" for p in _STEP_UP_ALIAS_ROUTES},
                 **{p: "apply_only" for p in STEP_UP_ON_APPLY_ACTIONS}}
# Platform-only branches that need the session verdict but not the step-up,
# with the reason (R-465-02): named so the inventory is explicit about them.
VERDICT_ONLY_PLATFORM_BRANCHES = {
    ("POST", "/api/notifications/push-proof/send-me"): "sends only to the caller's own registered device",
}


def _route_regex(template: str):
    import re
    return re.compile("^" + re.sub(r"\{[^/]+\}", "[^/]+", re.escape(template).replace(r"\{", "{").replace(r"\}", "}")) + "/?$")


_STEP_UP_MATCHERS = [(method, _route_regex(path)) for method, path in STEP_UP_ACTIONS]


def requires_step_up(method: Optional[str], path: Optional[str]) -> bool:
    """True when (method, path) is on the step-up inventory (apply-only routes
    excluded: their handlers decide from the body)."""
    if not method or not path:
        return False
    m = method.upper()
    return any(m == meth and rx.match(path) for meth, rx in _STEP_UP_MATCHERS)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse(value: Any) -> Optional[datetime]:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def holds_platform_role(user: Mapping[str, Any]) -> bool:
    return platform_role(user) in PLATFORM_ROLES


def strong(amr: Iterable[str]) -> bool:
    return bool(STRONG_FACTORS & {str(a) for a in (amr or [])})


def token_claims(session: Mapping[str, Any]) -> Dict[str, Any]:
    """The claims an access token carries for this session."""
    return {"sid": session["sid"], "amr": list(session.get("amr") or []), "auth_time": session["auth_time"]}


async def open_session(db, user: Mapping[str, Any], *, amr: List[str], user_agent: Optional[str] = None,
                       ip: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Start a session at sign-in. Returns the token claims. For a
    platform-role holder a `privileged_sessions` row is written (acknowledged
    insert; a sign-in whose row cannot be written yields no privileged
    session, so the token still works for ordinary access only). A sign-in
    with a strong factor is itself a step-up for the next ten minutes."""
    now = now or _now()
    sid = uuid.uuid4().hex
    claims = {"sid": sid, "amr": list(amr), "auth_time": _iso(now)}
    if not holds_platform_role(user):
        return claims
    proven = strong(amr)
    row = {
        "sid": sid,
        "user_id": user["id"],
        "platform_role": platform_role(user),
        "amr": list(amr),
        # The binds that end this session without a clock: the account's
        # session_version at sign-in, and the factor generation it was proven
        # with (None for a password-only sign-in, which proves nothing).
        "session_version": int(user.get("session_version") or 0),
        "mfa_generation": user.get("mfa_enrolled_at") if proven else None,
        "created_at": _iso(now),
        "auth_time": _iso(now),
        "last_activity_at": _iso(now),
        "mfa_proven_at": _iso(now) if proven else None,
        "step_up_at": _iso(now) if proven else None,
        "revoked_at": None,
        "revoked_reason": None,
        "user_agent": (user_agent or "")[:200],
        "ip": ip,
    }
    await db[COLLECTION].insert_one(row)
    return claims


def _verdict(code: Optional[str], **extra) -> Dict[str, Any]:
    out = {"ok": code is None, "code": code, "sid": None, "amr": [], "auth_time": None,
           "mfa_proven_at": None, "step_up_at": None, "last_activity_at": None, "path": None,
           "method": None, "step_up_needed": False}
    out.update(extra)
    return out


async def evaluate(db, user: Mapping[str, Any], payload: Mapping[str, Any], path: Optional[str],
                   now: Optional[datetime] = None, method: Optional[str] = None) -> Dict[str, Any]:
    """The verdict for one request by a platform-role holder. Checks, in
    order: enrolment; a session row for the token's ``sid``; revocation
    (including a session that began before the user's ``session_barrier_at``);
    the 12-hour absolute clock from ``auth_time``; the 30-minute idle clock
    from the row's last privileged activity; the factor proof. An expired
    session is marked revoked so every later request answers the same way.
    ``step_up_needed`` records whether this request's route is on the
    step-up inventory; `enforce` refuses it when the step-up is stale."""
    now = now or _now()
    base = {"path": path, "method": (method or "").upper() or None, "sid": payload.get("sid"),
            "amr": list(payload.get("amr") or []), "auth_time": payload.get("auth_time"),
            "step_up_needed": requires_step_up(method, path)}
    if not user.get("mfa_enabled"):
        return _verdict("enrolment_required", **base)
    sid = payload.get("sid")
    if not sid:
        return _verdict("no_session", **base)
    row = await db[COLLECTION].find_one({"sid": sid, "user_id": user.get("id")}, {"_id": 0})
    if not row:
        return _verdict("no_session", **base)
    base.update({"mfa_proven_at": row.get("mfa_proven_at"), "step_up_at": row.get("step_up_at"),
                 "last_activity_at": row.get("last_activity_at"), "amr": list(row.get("amr") or base["amr"]),
                 "auth_time": row.get("auth_time") or base["auth_time"]})
    if row.get("revoked_at"):
        return _verdict("revoked", **base)
    if int(row.get("session_version") or 0) < int(user.get("session_version") or 0):
        await revoke(db, sid, "session_version", now=now)
        return _verdict("revoked", **base)
    if row.get("mfa_generation") and row.get("mfa_generation") != user.get("mfa_enrolled_at"):
        await revoke(db, sid, "factor_replaced", now=now)
        return _verdict("revoked", **base)
    started = _parse(row.get("auth_time")) or _parse(payload.get("auth_time"))
    barrier = _parse(user.get(BARRIER_FIELD))
    if barrier is not None and (started is None or started <= barrier):
        await revoke(db, sid, "session_barrier", now=now)
        return _verdict("revoked", **base)
    if started is None or started + timedelta(hours=ABSOLUTE_HOURS) <= now:
        await revoke(db, sid, "expired_absolute", now=now)
        return _verdict("expired_absolute", **base)
    last = _parse(row.get("last_activity_at")) or started
    if last + timedelta(minutes=IDLE_MINUTES) <= now:
        await revoke(db, sid, "expired_idle", now=now)
        return _verdict("expired_idle", **base)
    if not (row.get("mfa_proven_at") and strong(row.get("amr") or [])):
        return _verdict("mfa_not_proven", **base)
    return _verdict(None, **base)


def public_state(verdict: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """What a client may learn about the sign-in's privileged session (the
    admin shell reads it from /auth/me and from the sign-in responses): the
    verdict code and the two clocks it needs, never the sid or the row."""
    if verdict is None:
        return None
    return {"ok": bool(verdict.get("ok")), "code": verdict.get("code"),
            "step_up_at": verdict.get("step_up_at"), "auth_time": verdict.get("auth_time")}


def session_window(verdict: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """When this privileged session ends if nothing more happens on it, from the
    row the verdict was read from: the earlier of 30 minutes after its last
    privileged activity and 12 hours after sign-in (FF-42-R004: the admin
    shell's support banner shows this time, so a client clock never decides
    it). ``ends_by`` names the clock that ends it first. None for a verdict
    that is not ok, or one with no sign-in time."""
    if not verdict or not verdict.get("ok"):
        return None
    started = _parse(verdict.get("auth_time"))
    if started is None:
        return None
    idle = (_parse(verdict.get("last_activity_at")) or started) + timedelta(minutes=IDLE_MINUTES)
    absolute = started + timedelta(hours=ABSOLUTE_HOURS)
    ends, ends_by = (idle, "idle") if idle <= absolute else (absolute, "absolute")
    return {"expires_at": _iso(ends), "ends_by": ends_by}


def state_at_sign_in(user: Mapping[str, Any], claims: Mapping[str, Any]) -> Dict[str, Any]:
    """The public state of a session `open_session` has just written, derived
    from the user row and the claims (the row was just inserted; reading it
    back would only repeat what is in hand). Same shape as `public_state`."""
    amr = list(claims.get("amr") or [])
    auth_time = claims.get("auth_time")
    barrier, started = _parse(user.get(BARRIER_FIELD)), _parse(auth_time)
    if not user.get("mfa_enabled"):
        code = "enrolment_required"
    elif barrier is not None and (started is None or started <= barrier):
        code = "revoked"
    elif not strong(amr):
        code = "mfa_not_proven"
    else:
        code = None
    return {"ok": code is None, "code": code, "step_up_at": auth_time if code is None else None, "auth_time": auth_time}


async def require_live_row(db, user: Mapping[str, Any]) -> Dict[str, Any]:
    """Refuse unless the verdict's session row is still open right now (used
    before a single-use credential is spent on it). Returns the row."""
    v = enforce(user)
    row = await db[COLLECTION].find_one({"sid": v.get("sid"), "user_id": user["id"], "revoked_at": None}, {"_id": 0})
    if not row:
        _refuse("no_session", user, STEP_UP_CAPABILITY)
    return row


def verdict_of(user: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    v = (user or {}).get(VERDICT_KEY)
    return v if isinstance(v, dict) else None


def _refuse(code: str, user: Mapping[str, Any], capability: str) -> None:
    status, message = REFUSALS[code]
    try:
        from core.audit import record_denial
        record_denial(dict(user), capability, f"{message} [{code}]")
    except Exception:  # pragma: no cover - the denial row is best effort, the refusal is not
        pass
    raise HTTPException(status_code=status, detail=message, headers={HEADER: code})


def enforce(user: Mapping[str, Any]) -> Dict[str, Any]:
    """Refuse unless the request carries an ok verdict. Returns the verdict.
    On a route of the step-up inventory (``step_up_needed``, decided from
    the request's method and path when the verdict was evaluated) a stale
    step-up is refused here too, so every platform gate the request passes
    enforces D-03 (4) whichever handler or alias it reached."""
    v = verdict_of(user)
    if v is None:
        _refuse("no_verdict", user, SESSION_CAPABILITY)
    if not v.get("ok"):
        _refuse(v.get("code") or "no_session", user, SESSION_CAPABILITY)
    if v.get("step_up_needed") and not step_up_fresh(user):
        _refuse("step_up_required", user, STEP_UP_CAPABILITY)
    return v


def ok(user: Mapping[str, Any]) -> bool:
    """True when the request is on an ok privileged session (for product
    routes whose platform branch must otherwise fall back to the customer
    branch)."""
    v = verdict_of(user)
    return bool(v and v.get("ok"))


def step_up_fresh(user: Mapping[str, Any], now: Optional[datetime] = None) -> bool:
    v = verdict_of(user)
    if not v or not v.get("ok"):
        return False
    at = _parse(v.get("step_up_at"))
    return at is not None and at + timedelta(minutes=STEP_UP_MINUTES) > (now or _now())


def enforce_step_up(user: Mapping[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Refuse unless the privileged session is ok and a second factor was
    re-verified within the last ten minutes on this session."""
    v = enforce(user)
    if not step_up_fresh(user, now):
        _refuse("step_up_required", user, STEP_UP_CAPABILITY)
    return v


def touch_activity(user: Mapping[str, Any], db=None) -> None:
    """Record privileged activity on the session row, fire-and-forget (a lost
    write only shortens the idle window). Background polls do not count."""
    v = verdict_of(user)
    if not v or not v.get("ok") or not v.get("sid") or (v.get("path") in NON_ACTIVITY_PATHS):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if db is None:
        from core.db import db as _db
        db = _db
    stamp = _iso(_now())
    v["last_activity_at"] = stamp

    async def _write():
        try:
            await db[COLLECTION].update_one({"sid": v["sid"], "revoked_at": None}, {"$set": {"last_activity_at": stamp}})
        except Exception:  # pragma: no cover
            logger.warning("privileged_session: activity write failed for %s", v["sid"][:8])

    loop.create_task(_write())


def step_up_window(now: datetime) -> Dict[str, Any]:
    """The response shape of a recorded step-up at ``now``."""
    return {"step_up_at": _iso(now), "valid_until": _iso(now + timedelta(minutes=STEP_UP_MINUTES))}


async def record_step_up(db, user: Mapping[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """A second factor was just re-verified for this user on this session.
    Callers that spend a single-use credential on this write pass their own
    ``now`` so an unacknowledged write can be reconciled (``step_up_landed``)."""
    v = enforce(user)
    now = now or _now()
    res = await db[COLLECTION].update_one({"sid": v["sid"], "user_id": user["id"], "revoked_at": None},
                                          {"$set": {"step_up_at": _iso(now)}})
    if not getattr(res, "matched_count", 1):
        _refuse("no_session", user, STEP_UP_CAPABILITY)
    v["step_up_at"] = _iso(now)
    return step_up_window(now)


async def step_up_landed(db, user: Mapping[str, Any], now: datetime) -> Optional[bool]:
    """Codex R-465-M02: after ``record_step_up`` raised, was its write seen?
    True: the open row carries exactly this stamp (the grant stands, whatever
    the acknowledgement said). False: not observed at this instant, which is
    NOT proof of a non-grant: a pending write can still land, and a later
    step-up can have replaced the stamp (Codex delta review of 3a6fdd8).
    None: the read-back itself failed. Only True decides anything."""
    v = verdict_of(user) or {}
    try:
        row = await db[COLLECTION].find_one({"sid": v.get("sid"), "user_id": user["id"]},
                                            {"_id": 0, "step_up_at": 1, "revoked_at": 1})
    except Exception:
        logger.warning("privileged_session: step-up read-back failed for %s", str(v.get("sid") or "")[:8])
        return None
    if not row:
        return False
    return row.get("revoked_at") is None and row.get("step_up_at") == _iso(now)


async def mark_mfa_proven(db, user: Mapping[str, Any], factor: str, now: Optional[datetime] = None) -> None:
    """Not used at sign-in (open_session records it); kept for the one case
    where a session legitimately gains proof later: none today. Present so a
    future path cannot invent its own row shape."""
    now = now or _now()
    v = verdict_of(user)
    if not v or not v.get("sid"):
        return
    await db[COLLECTION].update_one({"sid": v["sid"], "user_id": user["id"], "revoked_at": None},
                                    {"$set": {"mfa_proven_at": _iso(now)}, "$addToSet": {"amr": factor}})


async def revoke(db, sid: Optional[str], reason: str, now: Optional[datetime] = None) -> None:
    if not sid:
        return
    await db[COLLECTION].update_one({"sid": sid, "revoked_at": None},
                                    {"$set": {"revoked_at": _iso(now or _now()), "revoked_reason": reason}})


async def factor_replaced(db, user: Mapping[str, Any], generation: str, now: Optional[datetime] = None) -> Dict[str, int]:
    """The account just confirmed a replacement authenticator. The session
    that did it moves to the new generation (it proved the new factor by
    confirming its code); every other open session of the account, and every
    refresh token that is not this session's, ends now: a session proven with
    the old factor must not outlive it (D-03 (5)). Returns the counts."""
    now = now or _now()
    v = verdict_of(user) or {}
    sid = v.get("sid")
    if sid:
        await db[COLLECTION].update_one({"sid": sid, "user_id": user["id"], "revoked_at": None},
                                        {"$set": {"mfa_generation": generation}})
        v["mfa_generation"] = generation
    others = await db[COLLECTION].update_many({"user_id": user["id"], "revoked_at": None, "sid": {"$ne": sid}},
                                              {"$set": {"revoked_at": _iso(now), "revoked_reason": "factor_replaced"}})
    tokens = await db.refresh_tokens.update_many({"user_id": user["id"], "revoked": False, "session_claims.sid": {"$ne": sid}},
                                                 {"$set": {"revoked": True, "revoked_reason": "factor_replaced"}})
    # (key names avoid the audit sanitiser's secret-looking words)
    return {"other_sessions_ended": int(getattr(others, "modified_count", 0) or 0),
            "other_refresh_revoked": int(getattr(tokens, "modified_count", 0) or 0)}


async def revoke_all(db, user_id: str, reason: str, now: Optional[datetime] = None) -> None:
    await db[COLLECTION].update_many({"user_id": user_id, "revoked_at": None},
                                     {"$set": {"revoked_at": _iso(now or _now()), "revoked_reason": reason}})


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("sid", 1)], unique=True)
    await db[COLLECTION].create_index([("user_id", 1), ("revoked_at", 1)])
