"""Who may ask Stead, the in-app AI assistant (FD-2026-12-18-01, step 1; plan section 7, "Adults only at the start").

An allow-list, so a role this file does not name, a platform role or one added later, is refused:

- barn owners, managers and facility admins (``barn_scope.BARN_MANAGEMENT_ROLES``);
- trainers;
- service providers (``provider_access.PROVIDER_ROLES``: vets, farriers, other providers);
- horse owners with a recorded adult date of birth. ``is_minor_account`` lets an account with no age fields through
  (governed legacy access); a horse owner needs the birthdate itself, as the plan's owner rule says.

Every one of them must also not be a minor account. Riders, working students, grooms, guardians and platform staff
are refused with the assistant's own notice, ``NOT_AVAILABLE`` (new wording: the AI Assistant page has none of its own). Platform staff are told apart by ``platform_role``,
not ``role``: a seeded staff account carries ``role: "admin"`` (scripts/seed_initial_admins.py), a barn management
role, so any account with a platform role is refused whatever its ``role`` says.
"""
from __future__ import annotations

from typing import Any, Mapping

from fastapi import HTTPException

from core.barn_scope import BARN_MANAGEMENT_ROLES
from core.billing_access import is_minor_account
from core.minor_safety import minor_status_from_birthdate
from core.permissions import platform_role
from core.provider_access import PROVIDER_ROLES

NOT_AVAILABLE = "The AI assistant isn't available on this account."

HORSE_OWNER = "horse_owner"
ROLES = frozenset(BARN_MANAGEMENT_ROLES | {"trainer"} | PROVIDER_ROLES | {HORSE_OWNER})


def may_ask(user: Mapping[str, Any] | None) -> bool:
    """True only for an allowed role on an account that is not a minor's (a horse owner: with an adult birthdate)."""
    user = dict(user or {})
    role = user.get("role")
    if not isinstance(role, str) or role not in ROLES or is_minor_account(user):
        return False
    if platform_role(user):   # any platform role, a known one or not: refusing is the safe side here
        return False
    if role == HORSE_OWNER:
        return minor_status_from_birthdate(user.get("birthdate")) == "adult"
    return True


def require_may_ask(user: Mapping[str, Any] | None) -> None:
    if not may_ask(user):
        raise HTTPException(403, NOT_AVAILABLE)
