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

Riders without a profile type keep the birthdate age gate and must accept
both legal texts. They do not need the four paths’ other profile fields. Since FD-2026-09-09-30
(core/signup_profile_types.py) every public profile type collects the common
fields and consent on top of its role's fields; riders over 18 and guardians
add the facility contact. The limited individual-owner trial is the
horse-owner path: the facility, trainer, or provider it names is the "stable
or facility association".

Name, email and password are validated by the request model and the
existing checks; this module covers everything else. Vocabularies are
closed so the values are reportable, never free text pretending to be a
category.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException
from pydantic import BaseModel, StrictBool

from core import signup_profile_types as profile_types

DECIDED_PATH_ROLES = ("horse_owner", "trainer", "barn_owner", "service_provider")

TERMS_VERSION = "2026-09-14"
PRIVACY_VERSION = "2026-09-14"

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
    the four decided paths require the two agreements only. With one (FD-2026-09-09-30),
    every type needs the common fields and consent, the FD-06 fields of its
    role except those the type waives, and the type's own fields.
    """
    ptype = profile_types.get(profile_type) if profile_type else None
    if ptype is None and role not in DECIDED_PATH_ROLES:
        return missing_agreements(body), {}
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


class AgreementChoices(BaseModel):
    accept_terms: Optional[StrictBool] = None
    accept_privacy: Optional[StrictBool] = None
    terms_version: Optional[str] = None
    privacy_version: Optional[str] = None


def require_presented_versions(body: Dict[str, Any]) -> List[str]:
    presented = [body.get("terms_version"), body.get("privacy_version")]
    if presented != [TERMS_VERSION, PRIVACY_VERSION]:
        raise HTTPException(409, {"code": "legal_versions_changed",
                                  "message": "Reload this page to review the current Terms of Service and Privacy Policy, then agree again."})
    return presented


def missing_agreements(body: Dict[str, Any]) -> List[str]:
    """Each document requires a separate affirmative choice."""
    return [field for field in ("accept_terms", "accept_privacy") if body.get(field) is not True]


def consent_record(body: Dict[str, Any], *, now_iso: str, ip: Optional[str],
                   source: str = "marketplace_signup") -> Optional[Dict[str, Any]]:
    """Record only the editions presented to the signer and still current at acceptance."""
    if missing_agreements(body):
        return None
    terms, privacy = require_presented_versions(body)
    return {
        "terms_version": terms,
        "privacy_version": privacy,
        "terms_accepted_at": now_iso,
        "privacy_accepted_at": now_iso,
        "source": source,
        "ip": ip,
    }


def describe_missing(missing: Iterable[str]) -> str:
    return ", ".join(LABELS.get(m, m.replace("_", " ")) for m in missing)
