"""core/signup_requirements.py — required sign-up fields per public enrollment path.

Founder decision FD-2026-09-09-06 (docs/FOUNDER_DECISIONS_2026-09-09.md):
each of the four public enrollment paths must collect a fixed set of fields
at sign-up. This module is the single statement of that rule; the public
sign-up route (``POST /auth/signup`` in routes/auth.py) enforces it
server-side and the sign-up page collects the same fields.

The decided fields, verbatim:

* Horse owner: name, email, phone, password, stable or facility association
  if applicable, horse name, horse relationship/authority, country/state,
  consent to terms and privacy.
* Trainer: name, email, phone, password, business or individual display
  name, facility affiliation, service area, role type, country/state,
  consent.
* Barn owner/facility: owner/admin name, email, phone, password, facility
  legal/display name, physical address, country/state, facility role
  authority, consent.
* Service provider: name, email, phone, password, provider type, business
  or individual billing identity, service area, country/state,
  credential/license field when applicable, consent.

Riders are not one of the four decided paths and, without a profile type,
keep the birthdate age gate only; with ``IDENTITY_FEATURES=account_terms``
(#1587) a role-only rider or parent also agrees to both documents. Since
FD-2026-09-09-30 (core/signup_profile_types.py) every public profile type
collects the common fields and consent on top of its role's fields; riders
over 18 and guardians add the facility contact. The limited individual-owner
trial is the horse-owner path: the facility, trainer, or provider it names is
the "stable or facility association".

Name, email and password are validated by the request model and the
existing checks; this module covers everything else. Vocabularies are
closed so the values are reportable, never free text pretending to be a
category.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from core import signup_profile_types as profile_types
from core.minor_safety import IDENTITY_FEATURES_ENV

DECIDED_PATH_ROLES = ("horse_owner", "trainer", "barn_owner", "service_provider")

TERMS_VERSION = "2026-12-27"
PRIVACY_VERSION = "2026-12-28"
# #1587: every version each document has been published at, oldest first. A version change adds the new date here and
# keeps the earlier ones, so a page or app still showing an earlier version is recorded as having shown it.
PUBLISHED_TERMS_VERSIONS: Tuple[str, ...] = ("2026-09-14", "2026-12-27")
PUBLISHED_PRIVACY_VERSIONS: Tuple[str, ...] = ("2026-09-14", "2026-12-15", "2026-12-17", "2026-12-26",
                                               "2026-12-27", "2026-12-28")

# #1587: with this switch on, a sign-up whose versions aren't the current ones, or that sends none, is refused, and a
# role-only rider or parent agrees to both documents; direct registration (PR 2) and accepting an invitation (PR 3) are
# checked the same way. Off is the earlier behaviour: none of them is refused over versions.
# Either way the receipt records the versions the form showed when both are published versions, and otherwise says it
# could not confirm them.
ACCOUNT_TERMS_SWITCH = "account_terms"


def account_terms_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(IDENTITY_FEATURES_ENV) or ""
    return ACCOUNT_TERMS_SWITCH in {part.strip().lower() for part in raw.split(",") if part.strip()}

HORSE_RELATIONSHIPS = ("owner", "co_owner", "lessee", "authorized_agent", "rider", "guardian", "staff")
TRAINER_ROLE_TYPES = ("independent", "facility_trainer", "clinician")
FACILITY_ROLES = ("owner", "manager", "authorized_agent")
PROVIDER_TYPES = ("veterinarian", "farrier", "bodyworker", "dentist", "hauler", "other")
BILLING_IDENTITIES = ("individual", "business")
# Provider types whose credential or license field is required ("when applicable").
LICENSED_PROVIDER_TYPES = ("veterinarian", "farrier")

# Top-level request fields every decided path needs beyond name/email/password.
COMMON_REQUIRED = ("phone", "country", "state")

# Profile fields per path: (field, label, allowed values or None).
PROFILE_REQUIRED: Dict[str, Tuple[Tuple[str, str, Optional[Tuple[str, ...]]], ...]] = {
    "horse_owner": (
        ("horse_name", "Horse name", None),
        ("horse_relationship", "Your relationship to the horse", HORSE_RELATIONSHIPS),
    ),
    "trainer": (
        ("display_name", "Business or individual display name", None),
        ("facility_affiliation", "Facility affiliation", None),
        ("service_area", "Service area", None),
        ("role_type", "Trainer role type", TRAINER_ROLE_TYPES),
    ),
    "barn_owner": (
        ("facility_name", "Facility legal or display name", None),
        ("facility_address", "Facility physical address", None),
        ("facility_role", "Your facility role authority", FACILITY_ROLES),
    ),
    "service_provider": (
        ("provider_type", "Provider type", PROVIDER_TYPES),
        ("billing_identity", "Business or individual billing identity", BILLING_IDENTITIES),
        ("service_area", "Service area", None),
    ),
}

# Optional-but-recorded fields per path ("if applicable").
PROFILE_OPTIONAL: Dict[str, Tuple[str, ...]] = {
    "horse_owner": ("facility_association",),
    "service_provider": ("credential_license",),
}

# Legacy profile keys the sign-up page used before FD-06; accepted as aliases.
PROFILE_ALIASES = {
    "barn_owner": {"facility_name": ("barn_name",)},
    "horse_owner": {"facility_association": ("facility_or_provider_name",)},
    "service_provider": {"provider_type": ("service_type",)},
}

LABELS = {
    "phone": "Phone",
    "country": "Country",
    "state": "State or province",
    "accept_terms": "Consent to the Terms of Service",
    "accept_privacy": "Consent to the Privacy Policy",
    "credential_license": "Credential or license",
}
for _role, _fields in PROFILE_REQUIRED.items():
    for _name, _label, _ in _fields:
        LABELS.setdefault(_name, _label)
LABELS.update({k: v for k, v in profile_types.LABELS.items() if k not in LABELS})


def _present(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _clean(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def normalize_profile(role: str, profile: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Copy the profile, resolving legacy aliases onto the decided keys."""
    out = dict(profile or {})
    for key, aliases in PROFILE_ALIASES.get(role, {}).items():
        if not _present(out.get(key)):
            for alias in aliases:
                if _present(out.get(alias)):
                    out[key] = out[alias]
                    break
    return out


def validate_marketplace_signup(role: str, body: Dict[str, Any], profile: Optional[Dict[str, Any]],
                                profile_type: Optional[str] = None) -> Tuple[List[str], Dict[str, str]]:
    """Return (missing, invalid) for a public sign-up.

    ``missing`` lists required fields that are absent or blank, as the
    request keys (profile fields are reported by their profile key).
    ``invalid`` maps a field to the reason its value is outside the closed
    vocabulary. Both empty means the path's requirements are met.

    Without a ``profile_type`` (the pre-FD-30 request shape) roles outside
    the four decided paths need nothing more, or, with the account_terms
    switch on, the two agreements only. With one (FD-2026-09-09-30),
    every type needs the common fields and consent, the FD-06 fields of its
    role except those the type waives, and the type's own fields.
    """
    ptype = profile_types.get(profile_type) if profile_type else None
    if ptype is None and role not in DECIDED_PATH_ROLES:
        return (missing_agreements(body) if account_terms_enabled() else []), {}
    prof = normalize_profile(role, profile)
    if ptype is not None:
        prof = profile_types.apply_fixed_profile(ptype, prof)
    missing: List[str] = []
    invalid: Dict[str, str] = {}

    for field in COMMON_REQUIRED:
        if not _present(body.get(field)):
            missing.append(field)
    missing.extend(missing_agreements(body))

    waived = set(ptype.waives_role_fields) if ptype is not None else set()
    for field, _label, allowed in PROFILE_REQUIRED.get(role, ()):
        if field in waived:
            continue
        value = prof.get(field)
        if not _present(value):
            missing.append(field)
        elif allowed and value.strip().lower() not in allowed:
            invalid[field] = f"must be one of {', '.join(allowed)}"

    if role == "service_provider":
        kind = (prof.get("provider_type") or "").strip().lower()
        if kind in LICENSED_PROVIDER_TYPES and not _present(prof.get("credential_license")):
            missing.append("credential_license")

    if ptype is not None:
        m, i = profile_types.validate_profile_type(ptype, prof)
        missing.extend(x for x in m if x not in missing)
        invalid.update(i)
    return missing, invalid


def stored_profile(role: str, profile: Optional[Dict[str, Any]],
                   profile_type: Optional[str] = None) -> Dict[str, Any]:
    """The profile as written to the user row: aliases resolved, vocabulary
    values lower-cased, blank strings dropped, and (FD-30) the profile
    type's fixed and normalised fields applied last."""
    prof = normalize_profile(role, profile)
    out: Dict[str, Any] = {}
    vocab = {f: allowed for f, _l, allowed in PROFILE_REQUIRED.get(role, ()) if allowed}
    for key, value in prof.items():
        if isinstance(value, str):
            value = value.strip()
            if not value:
                continue
            if key in vocab:
                value = value.lower()
        out[key] = value
    ptype = profile_types.get(profile_type) if profile_type else None
    if ptype is not None:
        out.update(profile_types.stored_profile_extras(ptype, prof))
    return out


def missing_agreements(body: Dict[str, Any]) -> List[str]:
    """Each document needs its own yes: a field that is not exactly True is missing."""
    return [field for field in ("accept_terms", "accept_privacy") if body.get(field) is not True]


def agreements_refusal(missing: List[str]) -> Dict[str, Any]:
    """The 422 detail when a document lacks its yes, where the agreement isn't one of several sign-up fields: the
    agreement at sign-in (#1587 PR 5a) and direct registration (PR 2)."""
    return {"code": "agreements_required", "missing": missing,
            "message": "Please agree to the Terms of Service and the Privacy Policy to continue."}


def presented_versions(body: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """The (terms, privacy) pair the form says it showed, or None unless it sent both and each is a published version.

    Anything else a client sends (a date never published, any other text, a number) is not recorded as a version."""
    terms, privacy = body.get("terms_version"), body.get("privacy_version")
    if (isinstance(terms, str) and terms in PUBLISHED_TERMS_VERSIONS
            and isinstance(privacy, str) and privacy in PUBLISHED_PRIVACY_VERSIONS):
        return terms, privacy
    return None


def versions_refusal(body: Dict[str, Any], *, required: bool) -> Optional[Dict[str, Any]]:
    """The 409 detail when ``required`` (the account_terms switch) and the form didn't show the current pair, else None.

    Without the switch no sign-up is refused over versions: the native app bundles the web build, so after a version
    change it sends the old pair until its update is installed, and a refusal would shut it out of sign-up."""
    if not required or presented_versions(body) == (TERMS_VERSION, PRIVACY_VERSION):
        return None
    return {
        "code": "legal_versions_changed",
        # An installed app that predates this answer shows these words as they are, so they fit both a page that can
        # reload and an app that must update (the sign-up page shows its own words for each).
        "message": ("We couldn't confirm you were shown the current Terms of Service and Privacy Policy. "
                    "Reload the page, or update the app, to read them, then agree again."),
        "terms_version": TERMS_VERSION,
        "privacy_version": PRIVACY_VERSION,
    }


def consent_record(body: Dict[str, Any], *, now_iso: str, ip: Optional[str],
                   source: str = "marketplace_signup") -> Optional[Dict[str, Any]]:
    """What the user row keeps about the agreement, or None when either box was not ticked.

    The versions recorded are the ones the form showed, current or not (``versions_presented`` True). When the form
    didn't send both, each a published version, the current versions are recorded with ``versions_presented``
    False: the receipt says the form did not confirm what it showed."""
    if missing_agreements(body):
        return None
    shown = presented_versions(body)
    terms, privacy = shown if shown is not None else (TERMS_VERSION, PRIVACY_VERSION)
    return {
        "terms_version": terms,
        "privacy_version": privacy,
        "versions_presented": shown is not None,
        "terms_accepted_at": now_iso,
        "privacy_accepted_at": now_iso,
        "source": source,
        "ip": ip,
    }


def describe_missing(missing: Iterable[str]) -> str:
    return ", ".join(LABELS.get(m, m.replace("_", " ")) for m in missing)
