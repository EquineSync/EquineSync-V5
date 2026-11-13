"""core/limited_trial.py — server-side enforcement of the limited individual-owner trial.

Founder decision FD-2026-09-09-02 (docs/FOUNDER_DECISIONS_2026-09-09.md)
makes "limited-trial enforcement" launch scope. RF5 documented the limited
seven-day individual-owner trial for riders, guardians, and staff who have
no invite yet, but nothing enforced it server-side (RF7 recorded the gap).
This module is the rule:

* A limited-trial account is a ``horse_owner`` created through the
  ``limited_individual_owner_trial`` enrollment path (stored by FD-06), or,
  since FD-2026-09-09-30, a rider, parent/guardian, prospective owner, or
  "other" account created through that profile type's limited path.
* The window is seven days from account creation
  (``limited_trial_expires_at``), stamped at sign-up and backfilled by the
  launch migrations for accounts created before this rule.
* While the window is open the account may hold at most one horse.
* After the window closes, and until the account converts, owner writes
  (creating or editing a horse) are refused with 402
  ``limited_trial_expired``. Reads continue: the horse-owner
  data-continuity carve-out that already governs dunning applies here too.
* Converted is ``core.paywall_gate.has_paid`` for the account's own workspace
  (lead's ruling, 13 Nov 2026): a paid plan in force there, or a payment once
  collected and kept. It is never the user row: Checkout and its webhooks do
  not write ``subscription_status`` or ``membership_tier`` there (only sign-up
  and the legacy membership routes do), so a payer never read as converted.
  If that plan cannot be read, the guards answer 503: the limits are not
  lifted, and a payer is not told their trial has ended. A store that did
  not answer is retryable (``plan_check_unavailable``, with Retry-After). Any
  other failure is a fault in the data or the code that a retry will not
  cure: it is logged as such and answers ``plan_check_failed``, which sends
  the person to support. Both are raised by a read before any write, so both
  release a Quick Add or setup-editor claim.
* ``/auth/me`` carries the state so the shell can show it.

``limited_trial_state`` is pure and is told whether the account converted;
``state_for`` and the two guards read that from the database, and only for a
limited-trial account.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException
from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)

LIMITED_TRIAL_ENROLLMENT_PATH = "limited_individual_owner_trial"
# FD-2026-09-09-30: the rider, guardian, prospective-owner, and other profile
# types also enter the limited-trial posture, each on its own enrollment
# path and for its own role (core/signup_profile_types.py is the source).
LIMITED_TRIAL_PATHS = {
    LIMITED_TRIAL_ENROLLMENT_PATH: ("horse_owner",),
    "limited_trial_rider": ("rider",),
    "limited_trial_guardian": ("parent",),
    "limited_trial_prospective_owner": ("horse_owner",),
    "limited_trial_other": ("horse_owner",),
}
LIMITED_TRIAL_DAYS = 7
LIMITED_TRIAL_HORSE_CAP = 1
PLAN_CHECK_UNAVAILABLE = {
    "code": "plan_check_unavailable",
    "message": "We couldn't check your plan just now. Nothing was changed; please try again in a moment.",
}


PLAN_CHECK_FAILED = {
    "code": "plan_check_failed",
    "message": "We couldn't check your plan, and trying again won't fix it. Nothing was changed. "
               "Please contact EquineSync support (support@equine-sync.com).",
}


class PlanCheckUnavailable(HTTPException):
    """503: the account's plan could not be read. It is raised by a read, before any write, so a caller holding a
    Quick Add claim may release it (core.quick_add_commands.refusal_writes_nothing) and the form may send again."""

    def __init__(self) -> None:
        super().__init__(503, dict(PLAN_CHECK_UNAVAILABLE), headers={"Retry-After": "5"})


class PlanCheckFailed(PlanCheckUnavailable):
    """503 for a plan read that failed for a reason other than the store not answering: a fault in the data or the
    code, which fails the same way each time. No Retry-After, and words that send the person to support.

    A subclass on purpose: it too is raised by a read before any write, so everything that releases a claim for
    ``PlanCheckUnavailable`` (Quick Add's ``also=``, the setup editor's ``refused_before_write=``) releases it for
    this, and a fault never holds a form for good."""

    def __init__(self) -> None:
        HTTPException.__init__(self, 503, dict(PLAN_CHECK_FAILED))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_limited_trial_path(enrollment_path: Optional[str], role: Optional[str]) -> bool:
    """A limited-trial account is one created on a limited enrollment path
    for the role that path serves."""
    return (role or "").strip().lower() in LIMITED_TRIAL_PATHS.get((enrollment_path or "").strip(), ())


def is_limited_trial_account(user: Optional[Dict[str, Any]]) -> bool:
    return bool(user) and is_limited_trial_path(user.get("enrollment_path"), user.get("role"))


def expires_at_for(created_at: Any, now: Optional[datetime] = None) -> str:
    start = _parse(created_at) or (now or now_utc())
    return (start + timedelta(days=LIMITED_TRIAL_DAYS)).isoformat()


def limited_trial_state(user: Optional[Dict[str, Any]], now: Optional[datetime] = None, *,
                        converted: bool) -> Optional[Dict[str, Any]]:
    """None for accounts outside the rule; otherwise the state the shell and
    the write guards read.

    ``converted`` is required and comes from ``converted_for``: the user row's
    ``subscription_status`` and ``membership_tier`` are never read here."""
    if not is_limited_trial_account(user):
        return None
    current = now or now_utc()
    expires_iso = user.get("limited_trial_expires_at") or expires_at_for(user.get("created_at"), current)
    expires = _parse(expires_iso)
    converted = converted is True
    expired = bool(expires and expires <= current) and not converted
    return {
        "limited": True,
        "expires_at": expires_iso,
        "expired": expired,
        "converted": converted,
        "horse_cap": LIMITED_TRIAL_HORSE_CAP,
        "days_remaining": max(0, (expires - current).days) if expires and not expired and not converted else 0,
    }


async def _plan_read(user: Optional[Dict[str, Any]], read):
    """Await one read the limits depend on. Neither answer is safe to assume when it fails, so it is refused: a store
    that did not answer as retryable, anything else as a fault that needs a person."""
    try:
        return await read()
    except PyMongoError as error:
        logger.exception("limited trial: the store did not answer for the plan of user %s", (user or {}).get("id"))
        raise PlanCheckUnavailable() from error
    except Exception as error:
        # Not a store failure: it will repeat for this account until someone fixes the data or the code. Neither read
        # raises an HTTPException today; one that began to (a refusal of its own) would be reported as this fault.
        logger.exception("limited trial: PLAN CHECK FAULT for user %s (%s); a retry will not cure it",
                         (user or {}).get("id"), type(error).__name__)
        raise PlanCheckFailed() from error


async def converted_for(db, user: Dict[str, Any]) -> bool:
    """Whether a limited-trial account's own workspace has a paid plan in force (``paywall_gate.has_paid``)."""
    from core import paywall_gate   # imported here: paywall_gate imports this module's pure helpers

    async def read():
        return await paywall_gate.has_paid(db, user) is True
    return await _plan_read(user, read)


async def state_for(db, user: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """``limited_trial_state`` with the conversion read from the database. An account outside the rule costs no read."""
    if not is_limited_trial_account(user):
        return None
    return limited_trial_state(user, now, converted=await converted_for(db, user))


def unavailable_state(user: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """What ``/auth/me`` carries when the plan cannot be read: the window and the cap, and no claim either way."""
    if not is_limited_trial_account(user):
        return None
    known = limited_trial_state(user, now, converted=False)
    return {"limited": True, "expires_at": known["expires_at"], "horse_cap": known["horse_cap"],
            "expired": None, "converted": None, "days_remaining": None, "unavailable": True}


def _refuse_if_expired(state: Optional[Dict[str, Any]]) -> None:
    if state and state["expired"]:
        raise HTTPException(402, {
            "code": "limited_trial_expired",
            "message": "Your limited seven-day trial has ended. Choose a plan to keep editing; "
                       "your records stay readable.",
        })


async def require_write_allowed(db, user: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> None:
    """Refuse an owner write after the window closes (402), unless the account converted."""
    _refuse_if_expired(await state_for(db, user, now))


async def require_horse_capacity(db, user: Dict[str, Any], now: Optional[datetime] = None) -> None:
    """Refuse a new horse beyond the limited-trial cap (409) or after expiry (402), unless the account converted."""
    state = await state_for(db, user, now)
    if not state:
        return
    _refuse_if_expired(state)
    if state["converted"]:
        return
    # The count is a read before any write too: a failure is refused the same way, not left as a bare 500.
    count = await _plan_read(user, lambda: db.horses.count_documents(
        {"barn_id": user.get("barn_id"), "owner_id": user.get("id")}))
    if count >= LIMITED_TRIAL_HORSE_CAP:
        raise HTTPException(409, {
            "code": "limited_trial_horse_cap",
            "message": f"The limited trial covers {LIMITED_TRIAL_HORSE_CAP} horse. Choose a plan to add more.",
        })
