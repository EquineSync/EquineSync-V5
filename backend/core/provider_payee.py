"""core/provider_payee.py — payee resolution for provider invoices (KYC-3).

docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md §3.5 (Legal-Payee Principle) and
the founder decisions of 9 Sep 2026: the practice flag and KYC-3 are launch
scope (FD-2026-09-09-09), and a practice member may invoice **either
individually or through the practice**, with the choice captured per
invoice, auditable, and visible to admins (FD-2026-09-09-10).

At provider invoice creation the payee is decided once and stored on the
invoice (``payee_kind``, ``payee_id``, ``payee_connect_account_id`` and the
fields around them):

1. With ``PROVIDER_PRACTICE_ACCOUNTS_ENABLED`` on, when the invoicing user
   holds an ``active`` membership with an invoicing role (``practitioner``,
   ``owner``, ``authorized_representative``) in a practice whose payout
   eligibility is ``eligible``, and the user selected that practice (or it is
   their only eligible practice), the payee is the practice.
2. Otherwise the payee is the individual user's own account, exactly as
   before KYC-3.

A user with more than one eligible practice and no selection is asked to
choose (``422 payee_choice_required`` with the options). An explicit
``individual`` choice always wins. With the flag off nothing changes: every
invoice is billed by the individual, and a request naming a practice is
``404`` like every other practice surface.

Checkout reads the stored payee to pick the Connected Account that receives
the money, the block rule (onboarding incomplete, admin hold, and for a
practice the last-representative freeze), and the fee tier: a practice
carries its own ``provider_billing_tier`` and override, assigned through the
admin fee-tier endpoint for practices. Refunds reverse the transfer from the
account that received it (Stripe's ``reverse_transfer``) and record the
stored ``payee_connect_account_id`` on the refund and in the ledger.

Pure resolution logic plus the reads it needs; no writes happen here.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from core import provider_kyc as kyc
from core import provider_practices as practices

PAYEE_INDIVIDUAL = "individual"
PAYEE_PRACTICE = "practice"
PAYEE_KINDS = (PAYEE_INDIVIDUAL, PAYEE_PRACTICE)

# How the payee on an invoice came to be (FD-2026-09-09-10: the choice is
# captured and auditable).
CHOICE_REQUESTED = "requested"                        # the provider named the payee
CHOICE_ONLY_ELIGIBLE_PRACTICE = "only_eligible_practice"  # §3.5 default: their one eligible practice
CHOICE_DEFAULT_INDIVIDUAL = "default_individual"      # no eligible practice, or the flag is off
CHOICES = (CHOICE_REQUESTED, CHOICE_ONLY_ELIGIBLE_PRACTICE, CHOICE_DEFAULT_INDIVIDUAL)

CODE_CHOICE_REQUIRED = "payee_choice_required"

INVOICE_PAYEE_FIELDS = (
    "payee_kind", "payee_id", "payee_name", "payee_connect_account_id", "payee_choice",
    "payee_membership_role", "billed_by",
)

_INDIVIDUAL_PROJECTION = {
    "_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1,
    "stripe_connect_account_id": 1, "stripe_connect_status": 1, "payout_eligibility": 1,
    "provider_billing_tier": 1, "provider_billing_fee_bps_override": 1,
}


class PayeeError(Exception):
    """A resolution refusal the route turns into an HTTP error."""

    def __init__(self, status: int, message: str, *, code: Optional[str] = None,
                 options: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.options = options or []

    def detail(self) -> Any:
        if not self.code:
            return self.message
        return {"code": self.code, "message": self.message, "options": self.options}


# --- documents ----------------------------------------------------------------------

async def _fresh_user(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The practitioner's current row: the Connected Account id and name
    come from the database, not from whatever the session carried."""
    row = await db.users.find_one({"id": user.get("id")}, _INDIVIDUAL_PROJECTION)
    return {**user, **(row or {})}


def individual_payee(user: Dict[str, Any], choice: str) -> Dict[str, Any]:
    name = user.get("full_name") or user.get("email")
    return {
        "payee_kind": PAYEE_INDIVIDUAL,
        "payee_id": user.get("id"),
        "payee_name": name,
        "payee_connect_account_id": user.get("stripe_connect_account_id"),
        "payee_choice": choice,
        "payee_membership_role": None,
        "billed_by": name,
    }


def practice_payee(practice: Dict[str, Any], membership: Dict[str, Any], choice: str) -> Dict[str, Any]:
    return {
        "payee_kind": PAYEE_PRACTICE,
        "payee_id": practice.get("id"),
        "payee_name": practice.get("name"),
        "payee_connect_account_id": practice.get("stripe_connect_account_id"),
        "payee_choice": choice,
        "payee_membership_role": membership.get("role"),
        "billed_by": practice.get("name"),
    }


def option_view(practice: Dict[str, Any], membership: Dict[str, Any], *, now: Optional[datetime] = None,
                eligible: bool = True) -> Dict[str, Any]:
    return {
        "kind": PAYEE_PRACTICE,
        "practice_id": practice.get("id"),
        "name": practice.get("name"),
        "legal_name": practice.get("legal_name"),
        "membership_role": membership.get("role"),
        "status": practices.practice_status(practice, now),
        "eligible": eligible,
    }


def payee_summary(invoice: Dict[str, Any]) -> Dict[str, Any]:
    """The admin-visible and owner-visible record of who is paid and why."""
    kind = invoice.get("payee_kind") or PAYEE_INDIVIDUAL
    return {
        "kind": kind,
        "id": invoice.get("payee_id") or (invoice.get("provider_user_id") if kind == PAYEE_INDIVIDUAL else None),
        "name": invoice.get("payee_name") or invoice.get("provider_name"),
        "billed_by": billed_by(invoice),
        "choice": invoice.get("payee_choice"),
        "membership_role": invoice.get("payee_membership_role"),
        "connect_account_id": invoice.get("payee_connect_account_id"),
        "practitioner_user_id": invoice.get("provider_user_id"),
        "practitioner_name": invoice.get("provider_name"),
    }


def billed_by(invoice: Dict[str, Any]) -> Optional[str]:
    """The owner-facing "Billed by" line: the practice when it is the payee,
    otherwise the practitioner."""
    return invoice.get("billed_by") or invoice.get("payee_name") or invoice.get("provider_name")


# --- reads ------------------------------------------------------------------------------

async def _invoicing_memberships(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db.provider_practice_memberships.find(
        {"user_id": user.get("id"), "status": practices.STATUS_ACTIVE}, {"_id": 0}).to_list(200)
    return [m for m in rows if practices.can_invoice(m)]


async def practice_choices(db, user: Dict[str, Any], *, now: Optional[datetime] = None
                           ) -> List[Tuple[Dict[str, Any], Dict[str, Any], bool]]:
    """Every practice the user may invoice through, as (practice, membership,
    eligible). Empty, without touching the practice collections, while the
    flag is off."""
    if not practices.practice_accounts_enabled():
        return []
    out = []
    for m in await _invoicing_memberships(db, user):
        practice = await practices.with_current_representative(
            db, await db.provider_practices.find_one({"id": m.get("practice_id")}, {"_id": 0}))
        if not practice:
            continue
        out.append((practice, m, practices.practice_status(practice, now) == kyc.ELIGIBLE))
    return out


async def eligible_practices_for(db, user: Dict[str, Any], *, now: Optional[datetime] = None
                                 ) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    return [(p, m) for p, m, ok in await practice_choices(db, user, now=now) if ok]


async def payee_options(db, user: Dict[str, Any], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """What the invoice form offers: the individual account always, plus
    each practice the user may invoice through with its eligibility, and
    which one resolution would pick with no explicit choice."""
    choices = await practice_choices(db, user, now=now)
    eligible = [(p, m) for p, m, ok in choices if ok]
    if not eligible:
        default: Dict[str, Any] = {"kind": PAYEE_INDIVIDUAL, "choice": CHOICE_DEFAULT_INDIVIDUAL}
    elif len(eligible) == 1:
        default = {"kind": PAYEE_PRACTICE, "practice_id": eligible[0][0]["id"],
                   "choice": CHOICE_ONLY_ELIGIBLE_PRACTICE}
    else:
        default = {"kind": None, "choice": CODE_CHOICE_REQUIRED}
    return {
        "practice_accounts_enabled": practices.practice_accounts_enabled(),
        "individual": {
            "kind": PAYEE_INDIVIDUAL,
            "user_id": user.get("id"),
            "name": user.get("full_name") or user.get("email"),
            "status": kyc.effective_status(user.get("payout_eligibility") or {}, now)
            if user.get("payout_eligibility") else (kyc.ONBOARDING if user.get("stripe_connect_account_id")
                                                    else kyc.NOT_STARTED),
        },
        "practices": [option_view(p, m, now=now, eligible=ok) for p, m, ok in choices],
        "default": default,
    }


async def resolve_payee(db, user: Dict[str, Any], requested: Optional[Dict[str, Any]], *,
                        now: Optional[datetime] = None) -> Dict[str, Any]:
    """§3.5. ``requested`` is the invoice body's ``payee`` (``kind`` and, for a
    practice, ``practice_id``) or None."""
    kind = (requested or {}).get("kind")
    if kind is not None and kind not in PAYEE_KINDS:
        raise PayeeError(422, f"payee.kind must be one of: {', '.join(PAYEE_KINDS)}")
    if kind == PAYEE_PRACTICE and not practices.practice_accounts_enabled():
        # Nothing changes with the flag off: a practice payee is as unknown
        # as every other practice surface.
        raise PayeeError(404, "Unknown payee kind")
    if kind == PAYEE_INDIVIDUAL:
        return individual_payee(await _fresh_user(db, user), CHOICE_REQUESTED)

    choices = await practice_choices(db, user, now=now)
    eligible = [(p, m) for p, m, ok in choices if ok]

    if kind == PAYEE_PRACTICE:
        pid = (requested or {}).get("practice_id")
        if not pid:
            raise PayeeError(422, "payee.practice_id is required when payee.kind is 'practice'")
        for practice, membership in eligible:
            if practice.get("id") == pid:
                return practice_payee(practice, membership, CHOICE_REQUESTED)
        # Say why, in the order a provider can act on it.
        practice = await practices.with_current_representative(
            db, await db.provider_practices.find_one({"id": pid}, {"_id": 0}))
        if not practice:
            raise PayeeError(404, "Practice not found")
        membership = await db.provider_practice_memberships.find_one(
            {"practice_id": pid, "user_id": user.get("id")}, {"_id": 0})
        if not practices.can_invoice(membership):
            raise PayeeError(403, "An active practice membership with an invoicing role is required "
                                  "to bill through this practice.")
        status = practices.practice_status(practice, now)
        raise PayeeError(409, f"{practice.get('name') or 'This practice'} cannot receive payments right now "
                              f"(payout eligibility: {status}). Invoice individually, or resolve the "
                              f"practice's eligibility first.")

    # No explicit choice.
    if not eligible:
        return individual_payee(await _fresh_user(db, user), CHOICE_DEFAULT_INDIVIDUAL)
    if len(eligible) == 1:
        practice, membership = eligible[0]
        return practice_payee(practice, membership, CHOICE_ONLY_ELIGIBLE_PRACTICE)
    options = [{"kind": PAYEE_INDIVIDUAL, "user_id": user.get("id"),
                "name": user.get("full_name") or user.get("email")}]
    options += [option_view(p, m, now=now) for p, m in eligible]
    raise PayeeError(422, "You belong to more than one practice that can receive payments; "
                          "choose who bills this invoice.", code=CODE_CHOICE_REQUIRED, options=options)


# --- checkout and refunds: the stored payee is the truth ----------------------------------

async def load_payee_row(db, invoice: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """The account row money goes to for this invoice: the practice row when
    the invoice was billed through a practice, otherwise the practitioner's
    user row. Invoices from before KYC-3 carry no payee fields and are
    individual."""
    kind = invoice.get("payee_kind") or PAYEE_INDIVIDUAL
    if kind == PAYEE_PRACTICE:
        row = await practices.with_current_representative(
            db, await db.provider_practices.find_one({"id": invoice.get("payee_id")}, {"_id": 0}))
        return row, PAYEE_PRACTICE
    row = await db.users.find_one({"id": invoice.get("provider_user_id")}, _INDIVIDUAL_PROJECTION)
    return row, PAYEE_INDIVIDUAL


def checkout_block_reason(row: Optional[Dict[str, Any]], kind: str, *, now: Optional[datetime] = None
                          ) -> Optional[str]:
    if kind == PAYEE_PRACTICE:
        if not row:
            return "The practice that billed this invoice no longer exists."
        return practices.checkout_block_reason(row, now=now)
    return kyc.checkout_block_reason(row, now=now)


# FF-33-R004 PR 1 (Q10 on #1670): what the payer reads when the payee's account is no longer the one this invoice was
# issued to. Provider invoices have no reissue step of their own: the provider voids it and issues a new one, which
# stores the current account.
ACCOUNT_CHANGED = ("The payout account for this invoice changed after it was issued. The provider needs to reissue "
                   "the invoice before it can be paid.")


def account_changed_since_issue(invoice: Dict[str, Any], current_account: Optional[str]) -> bool:
    """Whether the payee's current account differs from the one stored on the invoice at issue. As the
    trainer-agreement rule (core/trainer_invoice_payments.py), only an account stored at issue is compared: an invoice
    from before KYC-3, or one issued before the payee had an account, is paid to the current one."""
    stored = invoice.get("payee_connect_account_id")
    return bool(stored) and stored != current_account


def fee_tier_of(row: Optional[Dict[str, Any]]) -> Tuple[Optional[str], Optional[int]]:
    """The payee's own tier and override: a practice carries the same two
    fields as an individual (§3.5)."""
    r = row or {}
    return r.get("provider_billing_tier"), r.get("provider_billing_fee_bps_override")


def refund_payee_metadata(invoice: Dict[str, Any]) -> Dict[str, str]:
    """What a refund records about where the money is reversed from."""
    return {
        "payee_kind": str(invoice.get("payee_kind") or PAYEE_INDIVIDUAL),
        "payee_id": str(invoice.get("payee_id") or invoice.get("provider_user_id") or ""),
        "payee_connect_account_id": str(invoice.get("payee_connect_account_id") or ""),
    }
