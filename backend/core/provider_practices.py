"""core/provider_practices.py — practice-level Connected Accounts (KYC-2).

Founder decision, 8 Sep 2026 (expanded launch scope, item 3): the
practice-level payout architecture is designed now and flagged off unless a
launch provider is a clinic, farrier group, or multi-practitioner business.
This module is the KYC-2 slice of docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md:
the ``provider_practices`` and ``provider_practice_memberships`` documents
(§3.1, §3.2), the Authorized Representative attestation that unlocks account
creation, the membership lifecycle rules, and the practice's payout
eligibility overlay (no Authorized Representative freezes the practice to
``restricted``). Payee resolution — a practice actually receiving an
invoice's money — is KYC-3 and is not here; ``checkout_block_reason`` is
provided so that slice has one rule to call.

Feature flag (§5): ``PROVIDER_PRACTICE_ACCOUNTS_ENABLED``, default off. With
it off every practice route returns 404 and the admin KYC roster lists
individuals only. The eligibility object on an existing practice row is
still maintained by the ``account.updated`` webhook, because a row can only
exist if the flag was on when it was created and Stripe's view of that
account must never go stale.

Pure helpers (no database access); routes/provider_practices.py and
routes/admin_billing_actions.py do the reads and writes.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from core import provider_kyc as kyc
from core.provider_access import PROVIDER_ROLES
from core.provider_payments import CONNECT_STATUS_NOT_STARTED
from core.tenancy import stamp_barn

FLAG = "PROVIDER_PRACTICE_ACCOUNTS_ENABLED"


def practice_accounts_enabled() -> bool:
    return os.environ.get(FLAG, "").strip().lower() in ("1", "true", "yes")


# --- vocabulary (§3.1, §3.2) ------------------------------------------------------

BUSINESS_TYPE = "company"  # fixed: a sole proprietor is an individual account, not a practice

CATEGORY_VET = "vet"
CATEGORY_FARRIER = "farrier"
CATEGORY_SERVICE = "service"
CATEGORIES = (CATEGORY_VET, CATEGORY_FARRIER, CATEGORY_SERVICE)
CATEGORY_BY_ROLE = {"veterinarian": CATEGORY_VET, "farrier": CATEGORY_FARRIER, "service_provider": CATEGORY_SERVICE}

ROLE_OWNER = "owner"
ROLE_AUTHORIZED_REPRESENTATIVE = "authorized_representative"
ROLE_PRACTITIONER = "practitioner"
ROLE_BILLING = "billing"
ROLES = (ROLE_OWNER, ROLE_AUTHORIZED_REPRESENTATIVE, ROLE_PRACTITIONER, ROLE_BILLING)
# owner and authorized_representative may manage the account; practitioner
# may invoice on the practice's behalf (KYC-3); billing may read.
MANAGE_ROLES = frozenset({ROLE_OWNER, ROLE_AUTHORIZED_REPRESENTATIVE})
INVOICING_ROLES = frozenset({ROLE_OWNER, ROLE_AUTHORIZED_REPRESENTATIVE, ROLE_PRACTITIONER})
# Roles an invitation may carry. authorized_representative is never assigned:
# it is earned by attesting (§3.2).
INVITABLE_ROLES = (ROLE_OWNER, ROLE_PRACTITIONER, ROLE_BILLING)

STATUS_INVITED = "invited"
STATUS_ACTIVE = "active"
STATUS_SUSPENDED = "suspended"
STATUS_LEFT = "left"
STATUSES = (STATUS_INVITED, STATUS_ACTIVE, STATUS_SUSPENDED, STATUS_LEFT)

ATTESTATION_VERSION = "2026-09-08.v1"
NO_AUTHORIZED_REPRESENTATIVE = "no_authorized_representative"

PRACTICE_VIEW_FIELDS = (
    "id", "barn_id", "name", "legal_name", "business_type", "category",
    "stripe_connect_account_id", "stripe_connect_status", "stripe_connect_created_at",
    "stripe_connect_updated_at", "authorized_representative", "created_by", "created_at", "updated_at",
)
MEMBERSHIP_VIEW_FIELDS = (
    "id", "practice_id", "user_id", "role", "status", "invited_by", "invited_at", "joined_at", "ended_at",
    "suspended_at", "updated_at", "attestation",
)


def is_provider_role(role: Any) -> bool:
    return (role or "").strip().lower() in PROVIDER_ROLES


# --- documents ----------------------------------------------------------------------

def new_practice(user: Dict[str, Any], *, name: str, legal_name: str, category: str,
                 now: datetime) -> Dict[str, Any]:
    """A practice row. ``barn_id`` is the tenancy stamp of the founding
    provider's barn scope (§3.1); access is decided by membership, not by
    barn, because a practice is a person-level grouping like the
    Connected Account itself."""
    ts = kyc.iso(now)
    doc = {
        "id": f"prac_{uuid.uuid4().hex}",
        "name": name.strip(),
        "legal_name": legal_name.strip(),
        "business_type": BUSINESS_TYPE,
        "category": category,
        "stripe_connect_account_id": None,
        "stripe_connect_status": CONNECT_STATUS_NOT_STARTED,
        "stripe_connect_business_type": BUSINESS_TYPE,
        "stripe_connect_created_at": None,
        "stripe_connect_updated_at": None,
        "payout_eligibility": None,
        "authorized_representative": None,
        "created_by": user.get("id"),
        "created_at": ts,
        "updated_at": ts,
    }
    return stamp_barn(user, doc)


def new_membership(practice: Dict[str, Any], user_id: str, *, role: str, status: str,
                   invited_by: Optional[str], now: datetime) -> Dict[str, Any]:
    ts = kyc.iso(now)
    return {
        "id": f"pm_{uuid.uuid4().hex}",
        "barn_id": practice.get("barn_id"),
        "practice_id": practice["id"],
        "user_id": user_id,
        "role": role,
        "status": status,
        "invited_by": invited_by,
        "invited_at": ts,
        "joined_at": ts if status == STATUS_ACTIVE else None,
        "ended_at": None,
        "suspended_at": None,
        "attestation": None,
        "updated_at": ts,
    }


def attestation(*, full_name: str, title: str, now: datetime) -> Dict[str, Any]:
    return {"full_name": full_name.strip(), "title": title.strip(), "attested_at": kyc.iso(now),
            "attestation_version": ATTESTATION_VERSION}


def representative_record(membership: Dict[str, Any]) -> Dict[str, Any]:
    """The practice-row pointer at its current Authorized Representative
    (§3.1): who accepted Stripe's terms on the practice's behalf."""
    att = membership.get("attestation") or {}
    return {"user_id": membership.get("user_id"), "full_name": att.get("full_name"), "title": att.get("title"),
            "attested_at": att.get("attested_at"), "attestation_version": att.get("attestation_version"),
            "membership_id": membership.get("id")}


# --- membership rules (§3.2) ------------------------------------------------------------

def is_active(membership: Optional[Dict[str, Any]]) -> bool:
    return bool(membership) and membership.get("status") == STATUS_ACTIVE


def is_attested(membership: Optional[Dict[str, Any]]) -> bool:
    """An active member who has attested. An owner who attests keeps the
    ``owner`` role and carries the attestation; anyone else becomes
    ``authorized_representative``. Either counts."""
    return is_active(membership) and bool(membership.get("attestation"))


def can_manage(membership: Optional[Dict[str, Any]]) -> bool:
    return is_active(membership) and membership.get("role") in MANAGE_ROLES


def can_invoice(membership: Optional[Dict[str, Any]]) -> bool:
    return is_active(membership) and membership.get("role") in INVOICING_ROLES


def active_attested(memberships: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [m for m in memberships if is_attested(m)]


def active_managers(memberships: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [m for m in memberships if can_manage(m)]


def choose_representative(memberships: Iterable[Dict[str, Any]],
                          current: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Which membership the practice row should point at after a change:
    the current one while it is still active and attested, otherwise the
    most recent remaining attestation, otherwise none (the practice is then
    frozen to ``restricted`` until someone attests)."""
    attested = active_attested(memberships)
    if not attested:
        return None
    if current and current.get("user_id"):
        for m in attested:
            if m.get("user_id") == current["user_id"]:
                return m
    return sorted(attested, key=lambda m: (m.get("attestation") or {}).get("attested_at") or "")[-1]


# --- current representative (FF-26-R007) ---------------------------------------------
#
# The practice row's ``authorized_representative`` pointer is re-pointed on
# every membership change, but an account-level change (suspension, deletion,
# effective termination) never touches the membership. These read-time
# overlays apply the one current-principal rule
# (``account_memberships.principal_is_current``) to the attesting person's own
# account, so an attestation by someone who can no longer act does not keep a
# practice payable. They never write.

_PRINCIPAL_PROJECTION = {"_id": 0, "id": 1, "account_status": 1, "status": 1, "role_status": 1, "disabled": 1}


async def current_attested(db, memberships: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Active attested memberships whose user account is current now."""
    from core.account_memberships import principal_is_current
    attested = active_attested(memberships)
    ids = sorted({m.get("user_id") for m in attested if m.get("user_id")})
    if not ids:
        return []
    rows = await db.users.find({"id": {"$in": ids}}, _PRINCIPAL_PROJECTION).to_list(len(ids))
    current = {row["id"] for row in rows if principal_is_current(row)}
    return [m for m in attested if m.get("user_id") in current]


async def with_current_representative(db, practice: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The practice as the eligibility rules should see it now: its pointer
    kept while that person is current, otherwise re-picked among current
    attested members, otherwise none (``restricted``,
    ``no_authorized_representative``). The stored row is unchanged."""
    if not practice or not has_representative(practice):
        return practice
    memberships = await db.provider_practice_memberships.find(
        {"practice_id": practice.get("id")}, {"_id": 0}).to_list(500)
    pointer = practice.get("authorized_representative")
    chosen = choose_representative(await current_attested(db, memberships), pointer)
    if chosen and chosen.get("user_id") == pointer.get("user_id"):
        return practice
    return {**practice, "authorized_representative": representative_record(chosen) if chosen else None}


# --- eligibility overlay (§3.2 last-representative rule, §3.3) ---------------------------

def has_representative(practice: Dict[str, Any]) -> bool:
    rep = practice.get("authorized_representative")
    return bool(rep and rep.get("user_id"))


def practice_status(practice: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """The seven-state status for a practice: Stripe's view via the shared
    eligibility object, an admin hold on top, and — unless the account is
    already held or closed — ``restricted`` while no Authorized
    Representative is on file."""
    if not practice.get("stripe_connect_account_id"):
        return kyc.NOT_STARTED
    elig = practice.get("payout_eligibility") or {}
    base = kyc.effective_status(elig, now) if elig else kyc.ONBOARDING
    if base in (kyc.ADMIN_HOLD, kyc.DISABLED):
        return base
    if not has_representative(practice):
        return kyc.RESTRICTED
    return base


def practice_reasons(practice: Dict[str, Any]) -> List[str]:
    reasons = list((practice.get("payout_eligibility") or {}).get("reasons") or [])
    if practice.get("stripe_connect_account_id") and not has_representative(practice):
        reasons.append(NO_AUTHORIZED_REPRESENTATIVE)
    return reasons


def eligibility_view(practice: Dict[str, Any], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Provider-facing projection, same shape as the individual one with the
    representative overlay applied."""
    view = kyc.eligibility_view(practice, now=now)
    # FF-33-R004 PR 2: the status in words isn't given for a practice. Its status and next step are overlaid below by
    # the representative rules, which the words don't cover, and no screen shows a practice's payout status yet.
    view.pop("words", None)
    status = practice_status(practice, now)
    view["status"] = status
    view["reasons"] = practice_reasons(practice)
    view["next_action"] = kyc.NEXT_ACTION_BY_STATUS.get(status, "none")
    view["onboarding_link_available"] = status not in (kyc.ADMIN_HOLD, kyc.DISABLED)
    view["has_authorized_representative"] = has_representative(practice)
    if practice.get("stripe_connect_account_id") and not has_representative(practice) \
            and status == kyc.RESTRICTED:
        view["next_action"] = "attest_authorized_representative"
    if not practice.get("stripe_connect_account_id") and not has_representative(practice):
        view["next_action"] = "attest_authorized_representative"
    return view


def admin_view(practice: Dict[str, Any], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    elig = practice.get("payout_eligibility") or {}
    rep = practice.get("authorized_representative") or {}
    return {
        "kind": "practice",
        "id": practice.get("id"),
        "user_id": None,
        "practice_id": practice.get("id"),
        "role": None,
        "full_name": practice.get("name"),
        "legal_name": practice.get("legal_name"),
        "email": None,
        "category": practice.get("category"),
        "business_type": BUSINESS_TYPE,
        "stripe_connect_status": practice.get("stripe_connect_status") or CONNECT_STATUS_NOT_STARTED,
        "has_account": bool(practice.get("stripe_connect_account_id")),
        "status": practice_status(practice, now),
        "stripe_status": elig.get("stripe_status"),
        "reasons": practice_reasons(practice),
        "current_deadline": elig.get("current_deadline"),
        "admin_hold": elig.get("admin_hold"),
        "stripe_snapshot_at": elig.get("stripe_snapshot_at"),
        "last_admin_action_id": elig.get("last_admin_action_id"),
        "authorized_representative": ({"user_id": rep.get("user_id"), "full_name": rep.get("full_name"),
                                       "title": rep.get("title"), "attested_at": rep.get("attested_at")}
                                      if rep else None),
    }


def checkout_block_reason(practice: Optional[Dict[str, Any]], *, now: Optional[datetime] = None) -> Optional[str]:
    """KYC-3 hook: why a payment to this practice must be refused, or None.
    Same rule as individuals (onboarding incomplete or an admin hold), plus
    the last-representative freeze."""
    row = practice or {}
    blocked = kyc.checkout_block_reason(row, now=now)
    if blocked:
        return blocked
    if not has_representative(row):
        return "This practice has no Authorized Representative on file."
    return None


# --- projections --------------------------------------------------------------------------

def practice_view(practice: Dict[str, Any]) -> Dict[str, Any]:
    return {k: practice.get(k) for k in PRACTICE_VIEW_FIELDS}


def membership_view(membership: Dict[str, Any], user_row: Optional[Dict[str, Any]] = None,
                    *, include_email: bool = False) -> Dict[str, Any]:
    out = {k: membership.get(k) for k in MEMBERSHIP_VIEW_FIELDS}
    out["can_manage"] = can_manage(membership)
    out["can_invoice"] = can_invoice(membership)
    out["is_attested"] = is_attested(membership)
    if user_row:
        out["full_name"] = user_row.get("full_name")
        out["provider_role"] = user_row.get("role")
        if include_email:
            out["email"] = user_row.get("email")
    return out
