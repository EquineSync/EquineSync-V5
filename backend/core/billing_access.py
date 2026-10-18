"""Who may see billing (FD-2026-10-02-41).

Staff see the barn's invoices. A payer (a horse owner or a parent) sees and
pays their own. An account whose holder is a minor sees no billing at all,
whatever its role, and every other role (rider, groom, working student, care
partner) has no billing surface. One rule, applied wherever invoices are read.

Before this module the invoice list scoped only `horse_owner` and handed every
other barn member, a rider's account included, the barn's whole list.
"""
from __future__ import annotations

from datetime import date, datetime
import re
from typing import Any, Dict

from fastapi import HTTPException

from core.minor_safety import minor_status_from_birthdate

STAFF_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer"})
PAYER_ROLES = frozenset({"horse_owner", "parent"})
REFUSAL = "Billing is not available on this account"


def birthdate_conflicts_with_adult(value: Any) -> bool:
    """A supplied birthdate is evidence, never overridden by an adult label.

    Public dates use the calendar-only YYYY-MM-DD input contract. Native store
    date values retain their calendar date. Empty legacy fields add no evidence.
    """
    if value is None:
        return False
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return False
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
            return True
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return True
    elif isinstance(value, datetime):
        value = value.date()
    elif not isinstance(value, date):
        return True
    return minor_status_from_birthdate(value) != 'adult'


def is_minor_account(user: Dict[str, Any]) -> bool:
    user = user or {}
    status = user.get('minor_status')
    if status is not None and (not isinstance(status, str) or status.strip().lower() not in {'', 'adult'}):
        return True
    # Absence of both age fields preserves governed legacy access. Explicit
    # unknown/noncanonical status or a conflicting DOB must instead fail closed.
    return birthdate_conflicts_with_adult(user.get('birthdate'))


def require_not_minor(user: Dict[str, Any]) -> None:
    if is_minor_account(user):
        raise HTTPException(403, REFUSAL)


def billing_access(user: Dict[str, Any]) -> str:
    """"staff" or "payer"; 403 for a minor account and for every other role."""
    require_not_minor(user)
    role = (user or {}).get("role")
    if role in STAFF_ROLES:
        return "staff"
    if role in PAYER_ROLES:
        return "payer"
    raise HTTPException(403, REFUSAL)
