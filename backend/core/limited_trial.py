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
* After the window closes, and until a paid plan is active or trialing
  through Stripe, owner writes (creating or editing a horse) are refused
  with 402 ``limited_trial_expired``. Reads continue: the horse-owner
  data-continuity carve-out that already governs dunning applies here too.
* ``/auth/me`` carries the state so the shell can show it.

Pure helpers; the routes call them.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException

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
# Subscription states that end the limitation because a real plan is in force.
CONVERTED_STATUSES = {"active", "trialing", "paid", "past_due"}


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


def limited_trial_state(user: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """None for accounts outside the rule; otherwise the state the shell and
    the write guards read."""
    if not is_limited_trial_account(user):
        return None
    current = now or now_utc()
    expires_iso = user.get("limited_trial_expires_at") or expires_at_for(user.get("created_at"), current)
    expires = _parse(expires_iso)
    converted = (user.get("subscription_status") or "").strip().lower() in CONVERTED_STATUSES \
        and (user.get("membership_tier") or "free") not in ("free", "")
    expired = bool(expires and expires <= current) and not converted
    return {
        "limited": True,
        "expires_at": expires_iso,
        "expired": expired,
        "converted": converted,
        "horse_cap": LIMITED_TRIAL_HORSE_CAP,
        "days_remaining": max(0, (expires - current).days) if expires and not expired and not converted else 0,
    }


def block_reason(user: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> Optional[str]:
    """Why an owner write must be refused, or None."""
    state = limited_trial_state(user, now)
    if state and state["expired"]:
        return "limited_trial_expired"
    return None


def require_write_allowed(user: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> None:
    reason = block_reason(user, now)
    if reason:
        raise HTTPException(402, {
            "code": reason,
            "message": "Your limited seven-day trial has ended. Choose a plan to keep editing; "
                       "your records stay readable.",
        })


async def require_horse_capacity(db, user: Dict[str, Any], now: Optional[datetime] = None) -> None:
    """Refuse a new horse beyond the limited-trial cap (409) or after expiry (402)."""
    state = limited_trial_state(user, now)
    if not state:
        return
    require_write_allowed(user, now)
    if state["converted"]:
        return
    count = await db.horses.count_documents({"barn_id": user.get("barn_id"), "owner_id": user.get("id")})
    if count >= LIMITED_TRIAL_HORSE_CAP:
        raise HTTPException(409, {
            "code": "limited_trial_horse_cap",
            "message": f"The limited trial covers {LIMITED_TRIAL_HORSE_CAP} horse. Choose a plan to add more.",
        })
