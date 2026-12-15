"""#1587 PR 5a: the Terms of Service and Privacy Policy at sign-in, behind IDENTITY_FEATURES=terms_prompt.

The lead's decision (#1587, 15 Dec): a person with no Terms agreement on record must agree before they continue; a
person who agreed to an earlier version gets a reminder that does not block. This module says where a person stands
and builds the record of an agreement given after sign-up. It holds nobody: the hold is PR 5b, behind its own switch.

Where a person stands (`status_for`):
- "none": no agreement on record. An agreement is a sign-up receipt (`signup_consent`) or an agreement given here
  (`terms_acceptance`) holding both accepted times.
- "older": an agreement on record, none of them to the current pair.
- "current": an agreement to the current pair is on record.
- "not_asked": a child's own login (minor_status 13 to 17 or under 13). The scope note has a verified guardian agree
  for each child (PR 4); whether a child's login is held waits for the lead's answer.
Sign-up's receipt and an agreement here are kept apart, so each says where it was given (`source`); the newer one
names what was agreed.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional

from core import signup_requirements as rules
from core.minor_safety import (IDENTITY_FEATURES_ENV, MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13,
                               normalize_minor_status)

SWITCH = "terms_prompt"
SOURCE = "sign_in_prompt"
NOT_ASKED = frozenset({MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13})


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(IDENTITY_FEATURES_ENV) or ""
    return SWITCH in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _agreements(user: Dict[str, Any]) -> list:
    """The agreements on record, each with both accepted times."""
    out = []
    for key in ("signup_consent", "terms_acceptance"):
        record = user.get(key)
        if isinstance(record, dict) and record.get("terms_accepted_at") and record.get("privacy_accepted_at"):
            out.append(record)
    return out


def asked(user: Dict[str, Any]) -> bool:
    """A child's own login isn't asked; adults and accounts of unknown age are."""
    return normalize_minor_status(user.get("minor_status")) not in NOT_ASKED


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


def acceptance_record(*, now_iso: str, ip: Optional[str], prior_state: str) -> Dict[str, Any]:
    """An agreement given here, to the current pair: the route has checked both yeses and the versions shown."""
    return {
        "terms_version": rules.TERMS_VERSION,
        "privacy_version": rules.PRIVACY_VERSION,
        "versions_presented": True,
        "terms_accepted_at": now_iso,
        "privacy_accepted_at": now_iso,
        "source": SOURCE,
        "prior_state": prior_state,
        "ip": ip,
    }
