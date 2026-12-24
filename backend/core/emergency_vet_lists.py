"""#1588: a horse owner's lists of approved and excluded vets, part of the horse's emergency veterinary authorization.

The lists sit inside the authorization object (horses.emergency_vet_authorization, core/safeguarding), so its rules are
theirs: the owner or a minor owner's verified guardian writes them (routes/safeguarding.py), whoever reads the record
reads them, an earlier owner's never show (core/emergency_vet_record.current_record), and a sale ends them with the rest
(core/horse_transfer_continuity). Each row is a vet's name, phone and practice: a name always; a phone on an approved vet,
whom staff will call, and optionally on an excluded one; the practice optionally. At most CAP vets a list.

CARE_EMERGENCY_VET_LISTS_ENABLED (off unless set) gates two things: writing the lists, and offering paragraph 3 of the
emergency care clause ("not listed as excluded", core/emergency_care_clause). It never hides lists already stored: a
clause in force may name them, and staff must still see who is on them. With it off, a save leaves the stored lists as
they are and takes none from the body; with it on, a list the body leaves out (absent or null) stays as stored, so a page
or draft from before the lists were offered erases none, and an empty list clears one.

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


def _rows(rows: Any, field: str) -> List[Dict[str, Optional[str]]]:
    label = LABELS[field]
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


def _key(text: Optional[str]) -> str:
    """A name or practice as the checks compare it: case and spacing ignored."""
    return " ".join((text or "").split()).casefold()


def _same_vet(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """The same name, and the same practice or a practice left blank on either: "Dr A" with no practice may be any Dr A."""
    if _key(a.get("name")) != _key(b.get("name")):
        return False
    practices = _key(a.get("practice")), _key(b.get("practice"))
    return not all(practices) or practices[0] == practices[1]


def check(lists: Dict[str, Any], preferred_vet: Optional[str], *, editable: bool = True) -> None:
    """A vet on both lists, or the preferred vet listed as excluded, is refused. With the lists not editable (the switch
    off) only the preferred vet is checked: the stored lists stand as they are, and the words say what can change."""
    approved, excluded = lists.get(APPROVED) or [], lists.get(EXCLUDED) or []
    if editable:
        both = next((a for a in approved if any(_same_vet(a, e) for e in excluded)), None)
        if both:
            raise HTTPException(422, f"{both['name']} is on both Approved Vets and Excluded Vets. Keep them on one list.")
    preferred = _key(preferred_vet)
    listed = next((e for e in excluded if preferred and _key(e.get("name")) == preferred), None)
    if listed:
        raise HTTPException(422, "Your preferred vet is listed as excluded. Change one of them." if editable
                            else f"{listed['name']} is on your Excluded Vets list. Choose another preferred vet.")


def validate(body: Dict[str, Any], preferred_vet: Optional[str]) -> Dict[str, List[Dict[str, Optional[str]]]]:
    """The lists the body sends, each row checked: a list it leaves out (absent or null) is not among them."""
    sent = {field: _rows(body[field], field) for field in LISTS if body.get(field) is not None}
    check(sent, preferred_vet)
    return sent


def keep_stored(clean: Dict[str, Any], row: Any) -> Dict[str, Any]:
    """A save's authorization with each list it doesn't send (every list, with the switch off) as the current owner's
    row stored it, then checked as a whole. ``row`` is the current record: an earlier owner's lists never carry."""
    for field, kept in stored(row).items():
        clean.setdefault(field, kept)
    check(clean, clean.get("preferred_vet"), editable=enabled())
    return clean
