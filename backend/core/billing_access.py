"""Who may see billing (FD-2026-10-02-41).

Staff see the barn's invoices. A payer (a horse owner or a parent) sees and
pays their own. An account whose holder is a minor sees no billing at all,
whatever its role, and every other role (rider, groom, working student, care
partner) has no billing surface. One rule, applied wherever invoices are read.

Before this module the invoice list scoped only `horse_owner` and handed every
other barn member, a rider's account included, the barn's whole list.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import HTTPException

from core.minor_safety import MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN

STAFF_ROLES = frozenset({"admin", "barn_owner", "barn_manager", "trainer"})
PAYER_ROLES = frozenset({"horse_owner", "parent"})
# An explicit "unknown" fails closed, the rule the safeguarding suite locks for
# every guarded action. Accounts with no minor_status recorded are adults'.
MINOR_ACCOUNT_STATUSES = frozenset({MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN})
REFUSAL = "Billing is not available on this account"


def is_minor_account(user: Dict[str, Any]) -> bool:
    return str((user or {}).get("minor_status") or "").strip().lower() in MINOR_ACCOUNT_STATUSES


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
