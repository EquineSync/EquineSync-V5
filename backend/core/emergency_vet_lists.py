"""#1588: a horse owner's lists of approved and excluded vets, part of the horse's emergency veterinary authorization.

The lists sit inside the authorization object (horses.emergency_vet_authorization, core/safeguarding), so its rules are
theirs: the owner or a minor owner's verified guardian writes them (routes/safeguarding.py), whoever reads the record
reads them, an earlier owner's never show (core/emergency_vet_record.current_record), and a sale ends them with the rest
(core/horse_transfer_continuity). Each row is a vet's name, phone and practice: a name always; a phone on an approved vet,
whom staff will call, and optionally on an excluded one; the practice optionally. At most CAP vets a list.

CARE_EMERGENCY_VET_LISTS_ENABLED (off unless set) gates two things: writing the lists, and offering paragraph 3 of the
emergency care clause ("not listed as excluded", core/emergency_care_clause). It never hides lists already stored: a
clause in force may name them, and staff must still see who is on them. With it off, a save leaves the stored lists as
they are and takes none from the body.

A provider reads the approved vets and never the excluded ones (the lead's ruling, 20 Dec 2026): the provider reading
can be the vet the owner excluded. That holds on the record's own route and on a provider's horse reads
(core/provider_access.provider_horse_view).
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

ENV = "CARE_EMERGENCY_VET_LISTS_ENABLED"
APPROVED = "approved_vets"
EXCLUDED = "excluded_vets"
LISTS = (APPROVED, EXCLUDED)
LABELS = {APPROVED: "Approved Vets", EXCLUDED: "Excluded Vets"}
CAP = 10
LIMITS = {"name": 120, "phone": 40, "practice": 120}


def enabled() -> bool:
    return str(os.environ.get(ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def stored(row: Any) -> Dict[str, List[Dict[str, Any]]]:
    """The lists this authorization row holds: only those stored, so a row saved without them reads without them."""
    if not isinstance(row, dict):
        return {}
    return {field: row[field] for field in LISTS if isinstance(row.get(field), list)}


def without_excluded(record: Any) -> Any:
    """The authorization as a provider reads it: the approved vets, never the excluded ones."""
    if not isinstance(record, dict) or EXCLUDED not in record:
        return record
    return {k: v for k, v in record.items() if k != EXCLUDED}


def _text(value: Any, field: str, label: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(422, f"A vet's {field} in {label} is text")
    value = value.strip()
    if len(value) > LIMITS[field]:
        raise HTTPException(422, f"A vet's {field} in {label} is at most {LIMITS[field]} characters")
    return value or None


def _rows(body: Dict[str, Any], field: str) -> List[Dict[str, Optional[str]]]:
    label = LABELS[field]
    rows = body.get(field)
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise HTTPException(422, f"{label} is a list of vets")
    if len(rows) > CAP:
        raise HTTPException(422, f"{label} holds at most {CAP} vets")
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            raise HTTPException(422, f"Each vet in {label} has a name, a phone and a practice")
        extra = sorted(set(row) - set(LIMITS))
        if extra:
            raise HTTPException(422, f"Unknown field for a vet in {label}: {extra[0]}")
        vet = {key: _text(row.get(key), key, label) for key in LIMITS}
        if not vet["name"]:
            raise HTTPException(422, f"Each vet in {label} needs a name")
        if field == APPROVED and not vet["phone"]:
            raise HTTPException(422, f"Each vet in {label} needs a phone number, so staff can call them")
        clean.append(vet)
    return clean


def _same(vet: Dict[str, Optional[str]]):
    return ((vet["name"] or "").casefold(), (vet["practice"] or "").casefold())


def validate(body: Dict[str, Any], preferred_vet: Optional[str]) -> Dict[str, List[Dict[str, Optional[str]]]]:
    """Both lists as they are stored: every row checked, absent lists empty. A vet on both lists (the same name and
    practice, case ignored), or the preferred vet listed as excluded, is refused."""
    approved, excluded = _rows(body, APPROVED), _rows(body, EXCLUDED)
    both = {_same(v) for v in approved} & {_same(v) for v in excluded}
    if both:
        name = next(v["name"] for v in approved if _same(v) in both)
        raise HTTPException(422, f"{name} is on both Approved Vets and Excluded Vets. Keep them on one list.")
    preferred = (preferred_vet or "").strip().casefold()
    if preferred and any((v["name"] or "").casefold() == preferred for v in excluded):
        raise HTTPException(422, "Your preferred vet is listed as excluded. Change one of them.")
    return {APPROVED: approved, EXCLUDED: excluded}
