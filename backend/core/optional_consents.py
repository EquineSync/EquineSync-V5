"""Optional consents (FF-30-R002; founder answer 3c-1, 15 Nov 2026: "3c-1 optional").

A media / photo release is optional: refusing it never blocks a required
consent, and it never counts toward the paperwork a person's role requires.

Dormant behind ``COMMS_FEATURES=optional_consents``. Off, every read and write
is exactly as before. On:

* the code decides which types are optional, never a stored row. Templates
  made before the switch copied ``required_for_roles`` from the old contract
  (horse_owner, parent, rider for the media release), so a stored row cannot
  be trusted to say a type is optional;
* templates are stored as they always were, so switching off again changes
  nothing; a template is read as optional, required of no one, whenever it is
  listed, whether it was made before the switch or after;
* paperwork review lists an optional type apart from what is required, only
  where it was asked of the person, and leaves it out of the required counts;
* document rows read by managers and owners say ``consent``: "optional",
  "required" (the type's contract names a role, workflow or customer type it
  is required for) or "requested" (it names none, as a lease agreement), so
  the screens can show Required and Optional apart.

Nothing here sends, voids or declines anything. The signer can already
decline in DocuSign, which ends only that one request; an in-app "No thanks"
is a later slice (1b).
"""
from __future__ import annotations

from typing import Any, Dict, Mapping

from core.document_workflows import DOCUMENT_TYPE_MATRIX

FEATURE = "optional_consents"
OPTIONAL = "optional"
REQUIRED = "required"
REQUESTED = "requested"
OPTIONAL_CONSENT_TYPES = frozenset({"media_photo_release"})
_REQUIREMENT_FIELDS = ("required_for_customer_types", "required_for_roles", "required_for_workflows")


def enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(FEATURE)


def is_optional(document_type: Any) -> bool:
    return str(document_type or "").strip().lower() in OPTIONAL_CONSENT_TYPES


def consent_kind(document_type: Any) -> str:
    """From the code's contract for the type, never from a stored row."""
    if is_optional(document_type):
        return OPTIONAL
    contract = DOCUMENT_TYPE_MATRIX.get(str(document_type or "").strip().lower()) or {}
    return REQUIRED if any(contract.get(field) for field in _REQUIREMENT_FIELDS) else REQUESTED


def effective(row: Mapping[str, Any]) -> Dict[str, Any]:
    """A copy of a template or contract row as the code reads it: ``consent`` set from the document type and, for an
    optional type, nothing it is required for, whatever the row itself stored."""
    out = dict(row)
    out["consent"] = consent_kind(out.get("document_type"))
    if out["consent"] == OPTIONAL:
        for field in _REQUIREMENT_FIELDS:
            out[field] = []
    return out


def effective_matrix(matrix: Mapping[str, Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The document type matrix keyed by type, each entry read through ``effective``."""
    return {key: {k: v for k, v in effective({**value, "document_type": key}).items() if k != "document_type"}
            for key, value in matrix.items()}
