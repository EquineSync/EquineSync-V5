"""#1588: emergency procedure approvals on the Authorization Record (design 7899218163, the owner's answers 7899354199).

Eight items sit inside the authorization object (horses.emergency_vet_authorization, core/safeguarding), so its rules
are theirs: the owner or a minor owner's verified guardian writes them (routes/safeguarding.py), whoever the record's
reader rule admits reads them (horse_documents.emergency_record_reader; a provider with a grant included, insurance
too), an earlier owner's never show (core/emergency_vet_record.current_record), and a sale ends them with the rest.
Where the emergency care clause already has a word, the record uses it: the barn's owner, manager and trainers
(emergency_care_clause.APPROVER_ROLES), and the alternate contact. The clause's own text doesn't change.

CARE_EMERGENCY_PROCEDURES_ENABLED (off unless set) gates writing them, as CARE_EMERGENCY_VET_LISTS_ENABLED gates the vet
lists. It never hides what is stored. With it off, a save takes none from the body and leaves the stored ones as they
are; with it on, an item the body leaves out (absent or null) stays as stored, and an empty value clears it. With it on,
a save that authorizes emergency treatment names who may approve it: a record saved before the roles reads without them
until its owner next saves.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

ENV = "CARE_EMERGENCY_PROCEDURES_ENABLED"
APPROVER_ROLES = ("owner", "manager", "trainers")       # emergency_care_clause.APPROVER_ROLES, in the clause's order
SURGERY = ("allowed", "not_allowed", "after_reaching_owner")
EUTHANASIA = ("permitted", "not_permitted")
FIELDS = ("approvers", "surgery_or_referral", "referral_hospital", "transport", "insurance", "alternate_contact",
          "euthanasia_if_unreachable", "drug_reactions")
TEXT_LIMITS = {"transport": 300, "drug_reactions": 1000}
PARTS = {
    "referral_hospital": ("Referral hospital", {"name": 120, "phone": 40}),
    "insurance": ("Insurance", {"insurer": 200, "policy_number": 100, "emergency_phone": 40}),
    "alternate_contact": ("Alternate contact", {"name": 200, "phone": 40, "relationship": 100}),
}
NAME_APPROVERS = "Choose who may approve emergency treatment up to your amount: the barn's owner, manager or trainers."


def enabled() -> bool:
    return str(os.environ.get(ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def stored(row: Any) -> Dict[str, Any]:
    """The items this authorization row holds: only those stored, so a row saved without them reads without them."""
    if not isinstance(row, dict):
        return {}
    return {field: row[field] for field in FIELDS if row.get(field) is not None}


def _text(value: Any, what: str, limit: int) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(422, f"{what} is text")
    value = value.strip()
    if len(value) > limit:
        raise HTTPException(422, f"{what} is at most {limit} characters")
    return value or None


def _approvers(value: Any) -> Optional[List[str]]:
    if not isinstance(value, list) or any(role not in APPROVER_ROLES for role in value):
        raise HTTPException(422, "Who may approve is the barn's owner, manager or trainers")
    if len(set(value)) != len(value):
        raise HTTPException(422, "Name each role who may approve once")
    return [role for role in APPROVER_ROLES if role in value] or None


def _choice(value: Any, options: tuple, what: str) -> Optional[str]:
    if value == "":
        return None
    if value not in options:
        raise HTTPException(422, f"{what} is one of: {', '.join(options)}")
    return value


def _parts(value: Any, field: str) -> Optional[Dict[str, Optional[str]]]:
    label, limits = PARTS[field]
    if not isinstance(value, dict):
        raise HTTPException(422, f"{label} has {', '.join(limits)}")
    extra = sorted(set(value) - set(limits))
    if extra:
        raise HTTPException(422, f"Unknown field for {label.lower()}: {extra[0]}")
    clean = {key: _text(value.get(key), f"{label}'s {key.replace('_', ' ')}", limit) for key, limit in limits.items()}
    if field == "referral_hospital" and clean["phone"] and not clean["name"]:
        raise HTTPException(422, "A referral hospital's phone needs a name")
    if field == "alternate_contact" and bool(clean["name"]) != bool(clean["phone"]):
        raise HTTPException(422, "An alternate contact needs a name and a phone")
    return clean if any(clean.values()) else None


def validate(body: Dict[str, Any]) -> Dict[str, Any]:
    """The items the body sends, each checked: one it leaves out (absent or null) is not among them; one sent empty is
    there as None, so the save clears it."""
    out: Dict[str, Any] = {}
    for field in FIELDS:
        if body.get(field) is None:
            continue
        value = body[field]
        if field == "approvers":
            out[field] = _approvers(value)
        elif field == "surgery_or_referral":
            out[field] = _choice(value, SURGERY, "Surgery or referral")
        elif field == "euthanasia_if_unreachable":
            out[field] = _choice(value, EUTHANASIA, "Humane euthanasia when you can't be reached")
        elif field in PARTS:
            out[field] = _parts(value, field)
        else:
            out[field] = _text(value, field.replace("_", " ").capitalize(), TEXT_LIMITS[field])
    return out


def keep_stored(clean: Dict[str, Any], row: Any) -> Dict[str, Any]:
    """A save's authorization with each item it doesn't send (every item, with the switch off) as the current owner's row
    stored it, then checked as a whole; an item sent empty is cleared. ``row`` is the current record: an earlier owner's
    items never carry."""
    for field, kept in stored(row).items():
        clean.setdefault(field, kept)
    for field in FIELDS:
        if field in clean and clean[field] is None:
            del clean[field]
    if enabled() and clean.get("authorized") and not clean.get("approvers"):
        raise HTTPException(422, NAME_APPROVERS)
    return clean


def audit_names(clean: Dict[str, Any]) -> List[str]:
    """Which items a save holds, for its audit row: names only, never what they say."""
    return sorted(field for field in FIELDS if clean.get(field) is not None)
