"""A date of birth on every new account (founder, 9 Nov 2026 19:29:22Z).

Founder: "To deal with the recorded age issue- let's have birthdays be included and required during sign up path."

Behind IDENTITY_FEATURES=birthdate_required, off by default. With it on:

- every way a person creates their own account asks for a date of birth and refuses one without it: public sign-up
  (/auth/signup, every profile type), /auth/register, and accepting an invitation as a new account;
- the date goes where every age reader already looks (users.birthdate, and users.minor_status from it), so it drives
  the under-13 rule, guardian routing and billing age;
- the age rule is the founder's of 6 Sep 2026 (core.minor_safety.account_creation_decision), now for every role, not
  riders only: under 13 has no account (a guardian's profile instead), 13 to 17 is started by a guardian, 18 and over
  signs up directly;
- an existing account with no age on record is asked for it at its next sign-in, a step that cannot be skipped
  (/auth/me sets needs_birthdate; POST /me/birthdate records it once). The lead's proposal, to confirm with the
  founder on the sign-up walk-through.

A barn admin the founder provisions (POST /barns) is not signing up themselves, so no date is asked there; that admin
is asked at first sign-in like any account with no age.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional

from fastapi import HTTPException

from core.minor_safety import (IDENTITY_FEATURES_ENV, MINOR_STATUS_UNKNOWN, account_creation_decision,
                               minor_status_from_birthdate, normalize_minor_status)

SWITCH = "birthdate_required"
MISSING_MESSAGE = "Enter your date of birth to create an account."
INVALID_MESSAGE = "Enter a valid date of birth"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(IDENTITY_FEATURES_ENV) or ""
    return SWITCH in {part.strip().lower() for part in raw.split(",") if part.strip()}


def has_age(account: Optional[Dict[str, Any]]) -> bool:
    """True when the account itself holds an age: a date, or a band other than unknown."""
    account = account or {}
    if str(account.get("birthdate") or "").strip():
        return True
    return normalize_minor_status(account.get("minor_status")) != MINOR_STATUS_UNKNOWN


def age_for_new_account(birthdate: Optional[str]) -> Dict[str, Any]:
    """The age fields for a new account, or 422 when the date is missing or not a real date. The caller then applies
    `creation_gate` (it audits a refusal in its own words)."""
    if not str(birthdate or "").strip():
        raise HTTPException(422, MISSING_MESSAGE)
    status = minor_status_from_birthdate(birthdate)
    if status == MINOR_STATUS_UNKNOWN:
        raise HTTPException(422, INVALID_MESSAGE)
    return {"birthdate": str(birthdate).strip()[:10], "minor_status": status}


# Lead, 9 Nov 2026: a refusal names who can act and is never a dead end. A parent or guardian signs up on the
# public "Parent / Guardian of Rider" path (core.signup_profile_types), and adds the child from there.
GUARDIAN_SIGNUP = {"label": "A parent or guardian can sign up here",
                   "path": "/signup?profile_type=parent_guardian_of_rider&role=parent"}
# True of today's code: a parent or guardian signs up on the public path and records their rider in their own account
# (routes/guardian_intake.py, the guardian intake screen); a 13 to 17 rider's own login is then given by their barn
# (issue-login), never created by the parent. Under 13 has no login of their own.
TEEN_REFUSAL = ("You need to be 18 or over to sign up yourself. A parent or guardian signs up first and adds you; "
                "your barn then sets up your own login.")
CHILD_REFUSAL = "You need to be 18 or over to sign up yourself. A parent or guardian signs up and adds you to their account."


def creation_gate(minor_status: Any) -> Dict[str, str]:
    """The founder's 6 Sep 2026 age gate for a new account (only "allow" may create it)."""
    return account_creation_decision(minor_status)


def refusal_detail(gate: Dict[str, str]) -> Dict[str, Any]:
    """The 403 detail for a refused self sign-up: the gate's code, words that name who can act, and where they act."""
    from core.minor_safety import ACCOUNT_CREATION_BLOCKED_UNDER_13
    message = CHILD_REFUSAL if gate["reason_code"] == ACCOUNT_CREATION_BLOCKED_UNDER_13 else TEEN_REFUSAL
    return {"code": gate["reason_code"], "message": message, "next": dict(GUARDIAN_SIGNUP)}
