"""core/horse_identity_authority.py — who may change a horse's identity (FF-06-R001, founder C83 and C84, 4 Nov 2026).

The owner may change every identity item, with no approval. A change to breed, age, sex or date of birth saves a note
explaining it as part of the horse's passport. Barn management, a barn owner and a trainer submit a change request to
the owner instead (FF-06-R002, the next slice).

The lead's rulings, behind this switch (the founder may change them): the owner side is ``speaks_for_horse``, so a minor
owner's verified guardian speaks for them and the minor does not act alone. With no owner on file, barn management acts
as the owner until one is set, and the history says so. A barn-owned horse names the barn owner's account as its owner.

A date of birth is a full date, a year, or a two-year age range (18 to 20 years), which is kept with the day it was
stated, because an age moves and a date does not.

Behind ``HLC_FEATURES=identity_authority``.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core import barn_scope, hlc_features

FEATURE = hlc_features.IDENTITY_AUTHORITY
FIELDS = ("name", "breed", "color", "age", "height_hands", "microchip_number", "tattoo_number", "registry_numbers",
          "date_of_birth", "sex")
NOTE_FIELDS = ("breed", "age", "sex", "date_of_birth")
OWNER, MANAGEMENT_FOR_NO_OWNER = "owner", "management_for_no_owner"
REQUEST_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer"})
PRECISION_FIELD, AGE_RANGE_FIELD = "date_of_birth_precision", "age_range"
_BIRTH_DATE = re.compile(r"^\d{4}(-\d{2}-\d{2})?$")
TEXT_LIMIT, NOTE_LIMIT = 200, 1000


def enabled() -> bool:
    return hlc_features.enabled(FEATURE)


def no_owner_on_file(horse: Dict[str, Any]) -> bool:
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    return not any(horse.get(f) for f in OWNER_FIELDS) and not any(horse.get(f) for f in OWNER_LIST_FIELDS)


async def standing(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> Optional[str]:
    """How this person may change the horse's identity directly, or None."""
    from core import care_item_instructions as cii
    from core.minor_communication import resolve_minor_recipients
    if await cii.speaks_for_horse(db, user, horse, barn_id):
        minor = await resolve_minor_recipients(db, barn_id=barn_id, user_ids=[user["id"]])
        return None if minor else OWNER
    if barn_scope.is_barn_management(user) and user.get("barn_id") == barn_id and no_owner_on_file(horse):
        return MANAGEMENT_FOR_NO_OWNER
    return None


def field_authority(acting: Optional[str], user: Dict[str, Any]) -> Dict[str, str]:
    """What this person can do with each field: edit it, request a change, or neither."""
    value = "edit" if acting else "request" if barn_scope.role_of(user) in REQUEST_ROLES else "none"
    return {field: value for field in FIELDS}


def _text(field: str, value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value.strip()) > TEXT_LIMIT:
        raise HTTPException(422, f"{field.replace('_', ' ')} must be text of up to {TEXT_LIMIT} characters.")
    return value.strip() or None


def _number(field: str, value: Any, *, integer: bool, top: int) -> Any:
    if value is None or value == "":
        return None
    try:
        number = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{field.replace('_', ' ')} must be a number.") from None
    if isinstance(value, bool) or not 0 <= number <= top:
        raise HTTPException(422, f"{field.replace('_', ' ')} must be between 0 and {top}.")
    return number


def _registry(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return _text("registry_numbers", value)
    if isinstance(value, list) and len(value) <= 20:
        return [_text("registry_numbers", item) for item in value]
    raise HTTPException(422, "registry numbers must be text or a short list.")


def _birth_date(value: Any, today: date) -> Tuple[Optional[str], Optional[str]]:
    """The date and how precisely it is known. A year, or a full date, never in the future."""
    if value is None or value == "":
        return None, None
    if not isinstance(value, str) or not _BIRTH_DATE.fullmatch(value):
        raise HTTPException(422, "The date of birth must be a year (2015) or a full date (2015-04-02).")
    precision = "day" if "-" in value else "year"
    try:
        first = date.fromisoformat(value) if precision == "day" else date(int(value), 1, 1)
    except ValueError:
        raise HTTPException(422, "That date does not exist.") from None
    if first > today or first.year < 1950:
        raise HTTPException(422, "The date of birth must be a past date from 1950 on.")
    return value, precision


def _age_range(value: Any, today: date) -> Dict[str, Any]:
    span = value if isinstance(value, dict) else {}
    low, high = (_number("age range", span.get(end), integer=True, top=60) for end in ("low", "high"))
    if low is None or high is None or not 0 < high - low <= 2:
        raise HTTPException(422, "An age range spans up to two years, such as 18 to 20.")
    return {"low": low, "high": high, "as_of": today.isoformat()}


def clean_updates(updates: Dict[str, Any], *, today: date) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """What the person changed, as the history names it, and the fields that go with a date of birth. An age range is
    recorded under ``date_of_birth``: it is one fact, stated less precisely. ``also`` wins where both name a field."""
    unknown = sorted(set(updates) - set(FIELDS) - {AGE_RANGE_FIELD})
    if unknown:
        raise HTTPException(422, "Only identity fields can be changed here: " + ", ".join(unknown))
    if "date_of_birth" in updates and AGE_RANGE_FIELD in updates:
        raise HTTPException(422, "Give a date of birth or an age range, not both.")
    clean: Dict[str, Any] = {}
    for field, value in updates.items():
        if field == "name" and not _text(field, value):
            raise HTTPException(422, "A horse needs a name.")
        if field == "age":
            clean[field] = _number(field, value, integer=True, top=60)
        elif field == "height_hands":
            clean[field] = _number(field, value, integer=False, top=30)
        elif field == "registry_numbers":
            clean[field] = _registry(value)
        elif field not in ("date_of_birth", AGE_RANGE_FIELD):
            clean[field] = _text(field, value)
    if not ("date_of_birth" in updates or AGE_RANGE_FIELD in updates):
        return clean, {}
    if AGE_RANGE_FIELD in updates:
        span = _age_range(updates[AGE_RANGE_FIELD], today)
        clean["date_of_birth"] = range_text(span)   # what the history and the note say; the field itself stays empty
        return clean, {"date_of_birth": None, AGE_RANGE_FIELD: span, PRECISION_FIELD: "age_range", "dob": range_text(span)}
    clean["date_of_birth"], precision = _birth_date(updates["date_of_birth"], today)
    # Older readers (the owner's care page, a grant's view) read ``dob`` as it stands.
    return clean, {AGE_RANGE_FIELD: None, PRECISION_FIELD: precision, "dob": clean["date_of_birth"]}


def range_text(span: Dict[str, Any]) -> str:
    return f"{span.get('low')} to {span.get('high')} years"


def stated_birth(horse: Dict[str, Any]) -> Optional[str]:
    """The date of birth as stated: a date beats an age range, which beats the older ``dob`` name. A correction that
    sets a date afterwards therefore stands."""
    if horse.get("date_of_birth"):
        return horse["date_of_birth"]
    span = horse.get(AGE_RANGE_FIELD)
    return range_text(span) if isinstance(span, dict) else horse.get("dob") or None


def birth_set_by_correction(current: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    """A reasoned correction that gives a date replaces a stored age range, and the older ``dob`` follows."""
    if "date_of_birth" not in updates or not isinstance(current.get(AGE_RANGE_FIELD), dict):
        return {}
    return {AGE_RANGE_FIELD: None, PRECISION_FIELD: None, "dob": updates["date_of_birth"]}


def _as_stored(value: Any) -> Any:
    return None if value in ("", []) else value


def changed(current: Dict[str, Any], clean: Dict[str, Any], also: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Only what differs from the horse as it stands, and what goes with it. A stated age range is the same fact
    whatever day it was stated."""
    changes = {k: v for k, v in clean.items() if k != "date_of_birth" and v != _as_stored(current.get(k))}
    if "date_of_birth" not in clean:
        return changes, {}
    if clean["date_of_birth"] == (stated_birth(current) or None):
        return changes, {}
    return {**changes, "date_of_birth": clean["date_of_birth"]}, also


def note_is_needed(changes: Dict[str, Any]) -> bool:
    return any(field in changes for field in NOTE_FIELDS)


def clean_note(value: Any) -> str:
    note = value.strip() if isinstance(value, str) else ""
    if len(note) > NOTE_LIMIT:
        raise HTTPException(422, f"Keep the note to {NOTE_LIMIT} characters.")
    return note


def view(horse: Dict[str, Any], acting: Optional[str], user: Dict[str, Any], passport: Optional[Dict[str, Any]],
         *, version: int) -> Dict[str, Any]:
    values = {field: horse.get(field) for field in FIELDS}
    by_range = not horse.get("date_of_birth") and isinstance(horse.get(AGE_RANGE_FIELD), dict)
    values["date_of_birth"] = None if by_range else stated_birth(horse)
    # The notes are part of the passport, so they go where the passport goes: a trainer asks, and does not read them.
    reads_notes = acting or barn_scope.is_barn_management(user)
    return {"horse_id": horse.get("id"), "name": horse.get("name"), "values": values, "version": version,
            "age_range": horse.get(AGE_RANGE_FIELD) if by_range else None,
            "date_of_birth_precision": "age_range" if by_range else horse.get(PRECISION_FIELD),
            "authority": field_authority(acting, user), "acting": acting, "note_fields": list(NOTE_FIELDS),
            "notes": notes_of(passport) if reads_notes else []}


def notes_of(passport: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The notes kept with a passport, newest first: why, what and when, without the values that were replaced."""
    rows = (passport or {}).get("identity_notes") or []
    return [{k: row.get(k) for k in ("id", "note", "fields", "created_at", "created_by_name")} for row in reversed(rows)]


def passport_recorded(passport: Optional[Dict[str, Any]]) -> bool:
    """A row holding only notes is not a recorded passport."""
    return any(key in (passport or {}) for key in ("lifecycle_state", "passport_number", "registry_name", "microchip_number",
                                                   "issued_by", "document_url", "notes"))
