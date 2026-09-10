"""core/signup_profile_types.py — the public sign-up profile types (FD-2026-09-09-30).

Founder decision FD-2026-09-09-30 (docs/FOUNDER_DECISIONS_2026-09-09.md,
10 Sep 2026): the sign-up selector offers these profile types, in this
order:

 1. Horse Owner
 2. Horse Trainer
 3. Horse Trainer with Rider Lesson Program
 4. Equine Facility Owner (select all that apply: Boarding, Training,
    Breeding, Riding Lesson Provider (Western), Riding Lesson Provider
    (English), Riding Lesson (Combination), each lesson option asking the
    client to list disciplines; Other; Combination)
 5. Equine Facility Manager (the same service checkboxes)
 6. Veterinarian / Equine Health Professional
 7. Farrier
 8. Bodyworker
 9. Other Equine Service Provider (then specify the type)
10. Rider / Lesson Program Participant (Over 18)
11. Parent / Guardian of Rider
12. Prospective Horse Owner
13. Other

Founder ruling, 10 Sep: Rider (Over 18) and Parent / Guardian sign up
publicly into the limited-trial posture and must provide the facility name,
the name of the point of contact at the facility, the facility or trainer
phone number, and the facility's city and state. Staff stay invite-first
with the limited fallback.

Each profile type maps to one account role (the role model is unchanged),
a posture (``standard`` or ``limited_trial``), an enrollment path (stored
on the user row, read by core/limited_trial.py), the fields the type fixes
on the profile (a farrier's provider type is ``farrier``), and the fields
the type requires beyond the FD-06 role fields. This module is the single
statement of that rule; ``routes/auth.py`` enforces it on ``POST
/auth/signup`` and the sign-up page collects the same fields.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

DECISION = "FD-2026-09-09-30"

POSTURE_STANDARD = "standard"
POSTURE_LIMITED_TRIAL = "limited_trial"

# Enrollment paths (stored on the user row). The first four are the FD-06
# paths; the limited ones are read by core/limited_trial.py.
PATH_INDIVIDUAL_OWNER = "individual_horse_owner"
PATH_TRAINER = "trainer"
PATH_FACILITY = "barn_facility_owner"
PATH_SERVICE_PROVIDER = "service_provider"
PATH_LIMITED_RIDER = "limited_trial_rider"
PATH_LIMITED_GUARDIAN = "limited_trial_guardian"
PATH_LIMITED_PROSPECTIVE_OWNER = "limited_trial_prospective_owner"
PATH_LIMITED_OTHER = "limited_trial_other"

# --- facility services ---------------------------------------------------------------------

FACILITY_SERVICES: Tuple[Tuple[str, str], ...] = (
    ("boarding", "Boarding"),
    ("training", "Training"),
    ("breeding", "Breeding"),
    ("riding_lessons_western", "Riding Lesson Provider (Western)"),
    ("riding_lessons_english", "Riding Lesson Provider (English)"),
    ("riding_lessons_combination", "Riding Lesson Provider (Combination)"),
    ("other", "Other"),
    ("combination", "Combination"),
)
FACILITY_SERVICE_KEYS = tuple(k for k, _ in FACILITY_SERVICES)
# Each lesson option asks the client to list the disciplines taught.
LESSON_SERVICE_KEYS = ("riding_lessons_western", "riding_lessons_english", "riding_lessons_combination")

# --- provider types ------------------------------------------------------------------------

PROVIDER_TYPE_VETERINARIAN = "veterinarian"
PROVIDER_TYPE_FARRIER = "farrier"
PROVIDER_TYPE_BODYWORKER = "bodyworker"
PROVIDER_TYPE_OTHER = "other"

# --- the rider / guardian facility contact (founder ruling, 10 Sep) ------------------------

FACILITY_CONTACT_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("facility_name", "Facility name"),
    ("facility_point_of_contact", "Name of the point of contact at the facility"),
    ("facility_or_trainer_phone", "Facility or trainer phone number"),
    ("facility_city", "Facility city"),
    ("facility_state", "Facility state"),
)


@dataclass(frozen=True)
class ProfileType:
    id: str
    label: str
    role: str
    posture: str
    enrollment_path: str
    summary: str
    fixed_profile: Dict[str, Any] = field(default_factory=dict)
    # (field, label) pairs required on the profile beyond the FD-06 role fields.
    required_profile: Tuple[Tuple[str, str], ...] = ()
    facility_services: bool = False
    requires_birthdate: bool = False
    # FD-06 role fields the type does NOT collect (a prospective owner has no horse yet).
    waives_role_fields: Tuple[str, ...] = ()


PROFILE_TYPES: Tuple[ProfileType, ...] = (
    ProfileType(
        "horse_owner", "Horse Owner", "horse_owner", POSTURE_STANDARD, PATH_INDIVIDUAL_OWNER,
        "You own a horse and want its care, billing, and progress in one place.",
    ),
    ProfileType(
        "horse_trainer", "Horse Trainer", "trainer", POSTURE_STANDARD, PATH_TRAINER,
        "You train horses, independently or at a facility.",
        fixed_profile={"lesson_program": False},
    ),
    ProfileType(
        "horse_trainer_lesson_program", "Horse Trainer with Rider Lesson Program", "trainer", POSTURE_STANDARD,
        PATH_TRAINER,
        "You train horses and run a rider lesson program.",
        fixed_profile={"lesson_program": True},
        required_profile=(("lesson_disciplines_taught", "Disciplines taught in your lesson program"),),
    ),
    ProfileType(
        "equine_facility_owner", "Equine Facility Owner", "barn_owner", POSTURE_STANDARD, PATH_FACILITY,
        "You own a boarding, training, breeding, or lesson facility.",
        fixed_profile={"facility_role": "owner"},
        facility_services=True,
    ),
    ProfileType(
        "equine_facility_manager", "Equine Facility Manager", "barn_owner", POSTURE_STANDARD, PATH_FACILITY,
        "You manage a facility's daily operations on the owner's behalf.",
        fixed_profile={"facility_role": "manager"},
        facility_services=True,
    ),
    ProfileType(
        "veterinarian_equine_health_professional", "Veterinarian / Equine Health Professional", "service_provider",
        POSTURE_STANDARD, PATH_SERVICE_PROVIDER,
        "You provide veterinary or other equine health care.",
        fixed_profile={"provider_type": PROVIDER_TYPE_VETERINARIAN},
    ),
    ProfileType(
        "farrier", "Farrier", "service_provider", POSTURE_STANDARD, PATH_SERVICE_PROVIDER,
        "You provide hoof care.",
        fixed_profile={"provider_type": PROVIDER_TYPE_FARRIER},
    ),
    ProfileType(
        "bodyworker", "Bodyworker", "service_provider", POSTURE_STANDARD, PATH_SERVICE_PROVIDER,
        "You provide massage, chiropractic, or other bodywork.",
        fixed_profile={"provider_type": PROVIDER_TYPE_BODYWORKER},
    ),
    ProfileType(
        "other_equine_service_provider", "Other Equine Service Provider", "service_provider", POSTURE_STANDARD,
        PATH_SERVICE_PROVIDER,
        "You provide another equine service; tell us which.",
        fixed_profile={"provider_type": PROVIDER_TYPE_OTHER},
        required_profile=(("provider_type_detail", "The type of service you provide"),),
    ),
    ProfileType(
        "rider_lesson_participant", "Rider / Lesson Program Participant (Over 18)", "rider", POSTURE_LIMITED_TRIAL,
        PATH_LIMITED_RIDER,
        "You ride or take lessons at a facility and are over 18.",
        required_profile=FACILITY_CONTACT_FIELDS,
        requires_birthdate=True,
    ),
    ProfileType(
        "parent_guardian_of_rider", "Parent / Guardian of Rider", "parent", POSTURE_LIMITED_TRIAL,
        PATH_LIMITED_GUARDIAN,
        "You are the parent or guardian of a rider at a facility.",
        required_profile=FACILITY_CONTACT_FIELDS,
    ),
    ProfileType(
        "prospective_horse_owner", "Prospective Horse Owner", "horse_owner", POSTURE_LIMITED_TRIAL,
        PATH_LIMITED_PROSPECTIVE_OWNER,
        "You are looking to own a horse and want to follow one you are considering.",
        required_profile=(("ownership_interest", "What you are looking for"),),
        waives_role_fields=("horse_name", "horse_relationship"),
    ),
    ProfileType(
        "other", "Other", "horse_owner", POSTURE_LIMITED_TRIAL, PATH_LIMITED_OTHER,
        "None of the above fits; tell us how you are connected to horses.",
        required_profile=(("connection_description", "How you are connected to horses"),),
        waives_role_fields=("horse_name", "horse_relationship"),
    ),
)

PROFILE_TYPE_IDS: Tuple[str, ...] = tuple(p.id for p in PROFILE_TYPES)
PROFILE_TYPE_BY_ID: Dict[str, ProfileType] = {p.id: p for p in PROFILE_TYPES}
LIMITED_TRIAL_PATHS: Dict[str, Tuple[str, ...]] = {
    PATH_LIMITED_RIDER: ("rider",),
    PATH_LIMITED_GUARDIAN: ("parent",),
    PATH_LIMITED_PROSPECTIVE_OWNER: ("horse_owner",),
    PATH_LIMITED_OTHER: ("horse_owner",),
}
# Every role a profile type can create; the sign-up route accepts exactly these plus the FD-06 roles.
PROFILE_TYPE_ROLES: Tuple[str, ...] = tuple(dict.fromkeys(p.role for p in PROFILE_TYPES))


def get(profile_type: Optional[str]) -> Optional[ProfileType]:
    return PROFILE_TYPE_BY_ID.get((profile_type or "").strip().lower())


def _present(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def apply_fixed_profile(ptype: ProfileType, profile: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The profile with the type's fixed fields applied (a farrier is a
    farrier whatever the client sent)."""
    out = dict(profile or {})
    out.update(ptype.fixed_profile)
    return out


def _lesson_key(service: str) -> str:
    return f"lesson_disciplines_{service.rsplit('_', 1)[-1]}"


def validate_facility_services(profile: Dict[str, Any]) -> Tuple[List[str], Dict[str, str]]:
    """``facility_services`` is a non-empty list drawn from the closed
    vocabulary; each selected lesson option needs its disciplines listed;
    ``other`` needs a description."""
    missing: List[str] = []
    invalid: Dict[str, str] = {}
    services = profile.get("facility_services")
    if not isinstance(services, list) or not services:
        missing.append("facility_services")
        return missing, invalid
    cleaned = [str(s).strip().lower() for s in services if str(s).strip()]
    unknown = [s for s in cleaned if s not in FACILITY_SERVICE_KEYS]
    if unknown:
        invalid["facility_services"] = f"must be drawn from {', '.join(FACILITY_SERVICE_KEYS)}"
        return missing, invalid
    for service in LESSON_SERVICE_KEYS:
        if service in cleaned:
            disciplines = profile.get(_lesson_key(service))
            if isinstance(disciplines, str):
                disciplines = [d.strip() for d in disciplines.split(",") if d.strip()]
            if not isinstance(disciplines, list) or not [d for d in disciplines if _present(str(d))]:
                missing.append(_lesson_key(service))
    if "other" in cleaned and not _present(profile.get("facility_services_other")):
        missing.append("facility_services_other")
    return missing, invalid


def validate_profile_type(ptype: ProfileType, profile: Optional[Dict[str, Any]]) -> Tuple[List[str], Dict[str, str]]:
    """The type's own requirements (the FD-06 role rules run separately)."""
    prof = apply_fixed_profile(ptype, profile)
    missing: List[str] = []
    invalid: Dict[str, str] = {}
    for name, _label in ptype.required_profile:
        if not _present(prof.get(name)):
            missing.append(name)
    if ptype.facility_services:
        m, i = validate_facility_services(prof)
        missing.extend(x for x in m if x not in missing)
        invalid.update(i)
    return missing, invalid


def stored_profile_extras(ptype: ProfileType, profile: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The type-specific fields as written to the user row: fixed fields,
    the service list normalised, discipline lists split from comma text."""
    prof = apply_fixed_profile(ptype, profile)
    out: Dict[str, Any] = dict(ptype.fixed_profile)
    if ptype.facility_services:
        services = prof.get("facility_services")
        if isinstance(services, list):
            out["facility_services"] = [str(s).strip().lower() for s in services if str(s).strip()]
        for service in LESSON_SERVICE_KEYS:
            key = _lesson_key(service)
            value = prof.get(key)
            if isinstance(value, str):
                value = [d.strip() for d in value.split(",") if d.strip()]
            if isinstance(value, list) and value:
                out[key] = [str(d).strip() for d in value if str(d).strip()]
        if _present(prof.get("facility_services_other")):
            out["facility_services_other"] = prof["facility_services_other"].strip()
    for name, _label in ptype.required_profile:
        value = prof.get(name)
        if isinstance(value, list):
            out[name] = [str(d).strip() for d in value if str(d).strip()]
        elif _present(value):
            out[name] = value.strip()
    return out


LABELS: Dict[str, str] = {
    "facility_services": "Facility services (select all that apply)",
    "facility_services_other": "Describe the other service",
    "lesson_disciplines_western": "Disciplines taught (Western lessons)",
    "lesson_disciplines_english": "Disciplines taught (English lessons)",
    "lesson_disciplines_combination": "Disciplines taught (Combination lessons)",
    "profile_type": "Profile type",
    "birthdate": "Date of birth",
}
for _p in PROFILE_TYPES:
    for _name, _label in _p.required_profile:
        LABELS.setdefault(_name, _label)


def catalog() -> List[Dict[str, Any]]:
    """The selector, as data, in the founder's order."""
    return [
        {
            "id": p.id, "label": p.label, "role": p.role, "posture": p.posture,
            "enrollment_path": p.enrollment_path, "summary": p.summary,
            "fixed_profile": dict(p.fixed_profile),
            "required_profile": [{"name": n, "label": lb} for n, lb in p.required_profile],
            "facility_services": ([{"key": k, "label": lb, "asks_disciplines": k in LESSON_SERVICE_KEYS}
                                   for k, lb in FACILITY_SERVICES] if p.facility_services else []),
            "requires_birthdate": p.requires_birthdate,
        }
        for p in PROFILE_TYPES
    ]


def describe(profile_type: str) -> str:
    p = get(profile_type)
    return p.label if p else profile_type


def ids_in_order(ids: Iterable[str]) -> bool:
    order = {pid: i for i, pid in enumerate(PROFILE_TYPE_IDS)}
    seen = [order[i] for i in ids if i in order]
    return seen == sorted(seen)
