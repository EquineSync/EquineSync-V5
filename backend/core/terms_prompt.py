"""#1587 PR 5a: the Terms of Service and Privacy Policy at sign-in, behind IDENTITY_FEATURES=terms_prompt.

The lead's decision (#1587, 15 Dec): a person with no Terms agreement on record must agree before they continue; a
person who agreed to an earlier version gets a reminder that does not block. This module says where a person stands
and builds the record of an agreement given after sign-up. It holds nobody: the hold is PR 5b, behind its own switch.

Where a person stands (`status_for`):
- "none": no agreement on record. An agreement is a sign-up receipt (`signup_consent`) or an agreement given here
  (`terms_acceptance`) holding both accepted times.
- "older": an agreement on record, none of them to the current pair.
- "current": an agreement to the current pair is on record.
- "not_asked": a child's own login: 13 to 17 or under 13 by the age the account records (its date of birth, else its
  band). The lead (#1587, 15 Dec): the hold never applies to a child's account; the verified guardian is asked for each
  child. An account whose age isn't known is asked as an adult.
Sign-up's receipt and an agreement here are kept apart, so each says where it was given (`source`); the newer one
names what was agreed.

PR 5b, behind IDENTITY_FEATURES=terms_hold with terms_prompt also on (without it there is no way to agree): a person
with no agreement on record is held (`held`). core.auth.get_current_user refuses them every route but the allowed paths
(`hold_allows`), as it does an account awaiting review, and the payment gate gives the same answer. The lead (#1587,
15 Dec): if agreement status can't be read, the person isn't held, and it is logged.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Mapping, Optional

from core import signup_requirements as rules
from core.minor_safety import (IDENTITY_FEATURES_ENV, MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13,
                               MINOR_STATUS_UNKNOWN, minor_status_from_birthdate, normalize_minor_status)

logger = logging.getLogger(__name__)
# Accounts whose status couldn't be read, already logged by this process: the app polls, so once is enough. Bounded,
# so a store full of damaged rows can't grow it without limit.
_LOGGED: set = set()
_LOGGED_LIMIT = 10_000


def _first_time(kind: str, user: Dict[str, Any]) -> bool:
    """True the first time this process meets this kind of fault on this account. Each caller logs its own fixed
    template (test_sentry_no_record_content: a template is never built from values)."""
    key = (kind, user.get("id"))
    if key in _LOGGED:
        return False
    if len(_LOGGED) >= _LOGGED_LIMIT:
        _LOGGED.clear()
    _LOGGED.add(key)
    return True

SWITCH = "terms_prompt"
HOLD_SWITCH = "terms_hold"
SOURCE = "sign_in_prompt"
NOT_ASKED = frozenset({MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13})
RECORD_FIELDS = ("signup_consent", "terms_acceptance")
# Text, as the review hold's refusal is, so a client that shows only a text refusal (mobile/App.tsx, which has no
# agreement form) shows these words. frontend/src/lib/termsHold.js matches them exactly.
HOLD_REFUSAL = ("Please agree to the Terms of Service and Privacy Policy to continue. If you can't agree here, "
                "sign in on the web to read them and agree.")
# What a held person can still reach (approved by the lead, 15 Dec): sign-in and sign-out, password, sessions and
# two-step sign-in (all of /api/auth, which also answers /auth/me and the agreement itself), their data export and
# account deletion. Two more keep those working (the independent review, 17 Dec): recording a date of birth, which
# comes first because it can show the account is a child's, and sign-out turning off this device's push token.
# Routes with paths below them are prefixes; the rest are matched exactly, since a longer path is another route
# (POST /api/account/export/delete is /account/{target_user_id}/delete).
HOLD_ALLOWED_PREFIXES = ("/api/auth", "/api/account/private-export", "/api/account/private-closure-export")
HOLD_ALLOWED_EXACT = frozenset({
    "/api/account/export", "/api/account/delete", "/api/account/deletion-check", "/api/account/deletion-preview",
    "/api/me/birthdate", "/api/notifications/push-token/disable",
    # The lead (#1587, 17 Dec): a person who won't agree can still stop a paid plan, in the customer portal, with the
    # route's own checks. Buying a plan, the reinstatement fee and every other billing route stay held.
    "/api/subscriptions/customer-portal",
})


def _switches(env: Optional[Mapping[str, str]]) -> set:
    raw = (env if env is not None else os.environ).get(IDENTITY_FEATURES_ENV) or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return SWITCH in _switches(env)


def hold_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """The hold's own name, and the prompt's: without a way to agree nobody may be held."""
    return {SWITCH, HOLD_SWITCH} <= _switches(env)


def _agreements(user: Dict[str, Any]) -> list:
    """The agreements on record, each with both accepted times."""
    out = []
    for key in RECORD_FIELDS:
        record = user.get(key)
        if isinstance(record, dict) and record.get("terms_accepted_at") and record.get("privacy_accepted_at"):
            out.append(record)
    return out


# The lead (#1587, 17 Dec, point 9): a login whose own row records no age takes the age of the profile behind it. Set
# per request by load_linked_age, never stored, and kept out of every response (core.helpers.USER_SECRET_FIELDS).
LINKED_AGE = "_terms_linked_age"
LINKED_AGE_UNREADABLE = "unreadable"


class LinkedAgeUnreadable(Exception):
    """The account records no age of its own, and the profile behind it couldn't be read."""


def _age_of(record: Dict[str, Any]) -> str:
    """Its date of birth when that reads as a date, since it stays current as a person turns 18, else its band."""
    from_date = minor_status_from_birthdate(record.get("birthdate"))
    return from_date if from_date != MINOR_STATUS_UNKNOWN else normalize_minor_status(record.get("minor_status"))


def recorded_age(user: Dict[str, Any]) -> str:
    """The age the account records, read with the existing helpers (the lead, #1587, 15 Dec). When its own row records
    none, the age of its linked profile, if load_linked_age read one; a read that failed raises LinkedAgeUnreadable,
    which every reader of the status treats as status that can't be worked out."""
    own = _age_of(user)
    if own != MINOR_STATUS_UNKNOWN:
        return own
    linked = user.get(LINKED_AGE)
    if linked == LINKED_AGE_UNREADABLE:
        raise LinkedAgeUnreadable(user.get("id"))
    return linked or own


async def load_linked_age(db, user: Dict[str, Any], *, always: bool = False) -> None:
    """With the prompt on (or ``always``, for an invitation's form under account_terms), and only for an account whose
    own row records no age, read the age of the profile behind the login (account_lifecycle.find_linked_minor_profile)
    onto this request's user. No other account is read for, and an account is read once per request. A read that
    fails is marked, so the status reads as unknown (nobody held)."""
    if (not always and not enabled()) or LINKED_AGE in user or _age_of(user) != MINOR_STATUS_UNKNOWN:
        return
    from core import account_lifecycle
    try:
        profile = await account_lifecycle.find_linked_minor_profile(db, user)
    except Exception:
        user[LINKED_AGE] = LINKED_AGE_UNREADABLE
        return
    user[LINKED_AGE] = _age_of(profile) if profile else MINOR_STATUS_UNKNOWN


def asked(user: Dict[str, Any]) -> bool:
    """A child's own login isn't asked; adults and accounts whose age isn't known are."""
    return recorded_age(user) not in NOT_ASKED


def asked_or_not_when_unreadable(user: Dict[str, Any]) -> bool:
    """``asked``, except that an account whose linked profile couldn't be read is not asked: an invitation's form asks
    nobody it can't tell is an adult, and records nothing for them. An adult among them is asked at sign-in."""
    try:
        return asked(user)
    except LinkedAgeUnreadable:
        return False


def status_for(user: Dict[str, Any]) -> Dict[str, Any]:
    status: Dict[str, Any] = {"state": "none", "terms_version": rules.TERMS_VERSION,
                              "privacy_version": rules.PRIVACY_VERSION}
    if not asked(user):
        status["state"] = "not_asked"
        return status
    agreements = _agreements(user)
    if not agreements:
        return status
    current = (rules.TERMS_VERSION, rules.PRIVACY_VERSION)
    agreed = any((a.get("terms_version"), a.get("privacy_version")) == current for a in agreements)
    newest = max(agreements, key=lambda a: str(a.get("terms_accepted_at")))
    status.update(state="current" if agreed else "older", agreed_terms_version=newest.get("terms_version"),
                  agreed_privacy_version=newest.get("privacy_version"))
    return status


def acceptance_record(*, now_iso: str, ip: Optional[str], prior_state: str, source: str = SOURCE) -> Dict[str, Any]:
    """An agreement given after sign-up, to the current pair: the route has checked both yeses and the versions shown.
    ``source``: where it was given, the prompt at sign-in or an invitation's form (#1587 PR 3)."""
    return {
        "terms_version": rules.TERMS_VERSION,
        "privacy_version": rules.PRIVACY_VERSION,
        "versions_presented": True,
        "terms_accepted_at": now_iso,
        "privacy_accepted_at": now_iso,
        "source": source,
        "prior_state": prior_state,
        "ip": ip,
    }


def readable_status(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """`status_for` for /auth/me, or None, logged, when it can't be worked out: the person can still sign in."""
    try:
        return status_for(user)
    except Exception:
        if _first_time("me", user):
            logger.warning("terms_status for account %s can't be read; left out of /auth/me", user.get("id"),
                           exc_info=True)
        return None


def me_status(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What /auth/me and the agreement's answer say: where the person stands and, with the hold on, whether it holds
    them. None when it can't be read."""
    status = readable_status(user)
    if status is not None and hold_enabled():
        status["held"] = held(user)
    return status


def held(user: Dict[str, Any]) -> bool:
    """With the hold on: no agreement on record, and nothing on record that might be one.

    A record that is there but isn't an agreement this code can read, or status that can't be worked out, holds nobody
    (the lead, 15 Dec) and is logged, once per account in this process."""
    if not hold_enabled():
        return False
    try:
        if status_for(user)["state"] != "none":
            return False
        unreadable = [key for key in RECORD_FIELDS if user.get(key) is not None]
    except Exception:
        if _first_time("hold-status", user):
            logger.warning("terms hold: agreement status for account %s can't be read; not held", user.get("id"),
                           exc_info=True)
        return False
    if unreadable:
        if _first_time("hold-record", user):
            logger.warning("terms hold: %s on account %s can't be read as an agreement; not held",
                           ", ".join(unreadable), user.get("id"))
        return False
    return True


def hold_allows(path: Optional[str]) -> bool:
    if not path:
        return False
    return path in HOLD_ALLOWED_EXACT or any(path == p or path.startswith(p + "/") for p in HOLD_ALLOWED_PREFIXES)


def hold_blocks(user: Dict[str, Any], path: Optional[str]) -> bool:
    """core.auth.get_current_user and the payment gate refuse a held person every path but the allowed ones."""
    return not hold_allows(path) and held(user)
