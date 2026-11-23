"""Shared sign-up payload fields for tests that create marketplace accounts.

FD-2026-09-09-06 (docs/FOUNDER_DECISIONS_2026-09-09.md) makes phone,
country/state, consent, and a per-path profile required on the public
``/auth/signup`` route for horse owners, trainers, barn owners, and service
providers. Tests that only need *an account* merge these in so the request
is the shape the sign-up page sends; the rules themselves are pinned in
tests/test_signup_required_fields.py.
"""
from __future__ import annotations

from typing import Any, Dict

_PROFILES: Dict[str, Dict[str, str]] = {
    "horse_owner": {"horse_name": "Test Horse", "horse_relationship": "owner"},
    "trainer": {"display_name": "Test Training", "facility_affiliation": "Independent",
                "service_area": "Lexington, KY", "role_type": "independent"},
    "barn_owner": {"facility_name": "Test Stables", "facility_address": "1 Barn Lane, Lexington, KY",
                   "facility_role": "owner"},
    "service_provider": {"provider_type": "farrier", "billing_identity": "individual",
                         "service_area": "Lexington, KY", "credential_license": "KY-FAR-0001"},
}


def presented_versions() -> Dict[str, str]:
    from core.signup_requirements import TERMS_VERSION, PRIVACY_VERSION
    return {"terms_version": TERMS_VERSION, "privacy_version": PRIVACY_VERSION}


def accepted_documents() -> Dict[str, Any]:
    """The choices made by a synthetic person reviewing both current documents."""
    return {**presented_versions(), "accept_terms": True, "accept_privacy": True}


def signup_fields(role: str = "horse_owner", **profile_overrides: Any) -> Dict[str, Any]:
    """The FD-06 required fields for ``role``; merge into a signup payload."""
    profile = dict(_PROFILES.get(role, {}))
    profile.update(profile_overrides)
    return {
        **presented_versions(),
        "phone": "555-0100",
        "country": "US",
        "state": "KY",
        "accept_terms": True,
        "accept_privacy": True,
        "profile": profile,
    }
