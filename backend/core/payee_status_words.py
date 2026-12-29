"""FF-33-R004 PR 2 (Q9 on #1670): the payee's payout account status in words.

Q9 (7093829558): "keep today's rule: checkout needs charges **and** payouts enabled. The payee sees "Restricted"
with Stripe's next step." The scope this is built on is posted on #1670 (8061221211).

``words_for`` turns the status read behind the three Payouts panels (``provider_kyc.eligibility_view``: provider,
trainer and barn) into a label, one sentence and, where it applies, one line about taking payments. The panel
(frontend/src/components/ConnectStatusPanel.jsx) shows them in place of the raw state key and Stripe's field names.

Stripe's next step is read only from Stripe's own facts, never from its words:
- how many details it asks for (past due and currently due, each detail counted once) and its deadline;
- its ``under_review`` reason;
- otherwise Complete Verification, whose Stripe page lists each detail.
No Stripe field name and no Stripe text reaches these words.

The payments line says what checkout does (``provider_kyc.checkout_block_reason``, unchanged): a payment is taken only
while Stripe has both charges and payouts enabled.

Behind FINANCE_FEATURES=payee_continuity (``provider_kyc.eligibility_view``). Off, the read has no ``words``.
"""
from __future__ import annotations

from datetime import timezone
from typing import Any, Dict, Optional

from core import provider_kyc as kyc

LABELS = {
    kyc.NOT_STARTED: "Not Set Up",
    kyc.ONBOARDING: "Setup Unfinished",
    kyc.PENDING_VERIFICATION: "Pending",
    kyc.ELIGIBLE: "Verified",
    kyc.RESTRICTED: "Restricted",
    kyc.ADMIN_HOLD: "On Hold",
    kyc.DISABLED: "Closed by Stripe",
}

NOT_SET_UP = "Set up payouts with Stripe to take payments."
SETUP_UNFINISHED = "Finish setting up with Stripe to take payments."
VERIFIED = "Stripe has verified this account."
PENDING_DUE = "Stripe needs {n} more detail{s}{by}. Use Complete Verification to send them."
PENDING_CHECKING = "Stripe is checking the details you sent. Nothing is needed from you now."
RESTRICTED_DUE = ("Stripe has restricted this account and needs {n} more detail{s}{by}. "
                  "Use Complete Verification to send them.")
RESTRICTED_REVIEW = "Stripe has restricted this account while it reviews it. Nothing is needed from you now."
RESTRICTED_OTHER = "Stripe has restricted this account. Use Complete Verification to see what Stripe needs."
# The panel's existing line for a hold, unchanged.
ON_HOLD = "Payments to this account are on hold by EquineSync; contact support."
CLOSED = "Stripe has closed this account to payments. Contact support."

STILL_TAKING = "You can still take payments meanwhile."
PAYOUTS_OFF = "Payouts are off, so new payments can't be taken until Stripe turns them back on."
PAYMENTS_OFF = ("Stripe has turned off payments to this account, so new payments can't be taken until it turns "
                "them back on.")

UNDER_REVIEW = "under_review"  # Stripe's requirements.disabled_reason while it reviews the account

# Fixed English month names, so the date never follows the server's locale.
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def deadline_text(value: Any) -> Optional[str]:
    """Stripe's deadline as ``Jan 5, 2027``, in UTC; None when Stripe gives none."""
    when = kyc.parse_iso(value)
    if when is None:
        return None
    when = when.astimezone(timezone.utc)
    return f"{_MONTHS[when.month - 1]} {when.day}, {when.year}"


def details_asked(view: Dict[str, Any]) -> int:
    """How many details Stripe asks for: past due and currently due, each detail counted once."""
    names = {name for name in (view.get("past_due") or []) if isinstance(name, str) and name}
    names |= {name for name in (view.get("currently_due") or []) if isinstance(name, str) and name}
    return len(names)


def _due(template: str, count: int, deadline: Optional[str]) -> str:
    return template.format(n=count, s="" if count == 1 else "s", by=f" by {deadline}" if deadline else "")


def _payments_line(status: str, view: Dict[str, Any]) -> Optional[str]:
    if status not in (kyc.PENDING_VERIFICATION, kyc.RESTRICTED, kyc.ELIGIBLE):
        return None
    charges, payouts = bool(view.get("charges_enabled")), bool(view.get("payouts_enabled"))
    if not payouts:
        return PAYOUTS_OFF
    if not charges:
        return PAYMENTS_OFF
    return None if status == kyc.ELIGIBLE else STILL_TAKING


def words_for(view: Dict[str, Any], *, disabled_reason: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The label, the sentence and the payments line for one status read (``provider_kyc.eligibility_view``), or None
    for a status outside the seven.

    ``disabled_reason`` is Stripe's ``requirements.disabled_reason`` code from the stored eligibility; it is only
    compared, never shown."""
    status = view.get("status") or kyc.NOT_STARTED
    if status not in LABELS:
        return None
    count = details_asked(view)
    deadline = deadline_text(view.get("current_deadline"))
    if status == kyc.NOT_STARTED:
        sentence = NOT_SET_UP
    elif status == kyc.ONBOARDING:
        sentence = SETUP_UNFINISHED
    elif status == kyc.ELIGIBLE:
        sentence = VERIFIED
    elif status == kyc.PENDING_VERIFICATION:
        sentence = _due(PENDING_DUE, count, deadline) if count else PENDING_CHECKING
    elif status == kyc.RESTRICTED:
        if count:
            sentence = _due(RESTRICTED_DUE, count, deadline)
        elif disabled_reason == UNDER_REVIEW:
            sentence = RESTRICTED_REVIEW
        else:
            sentence = RESTRICTED_OTHER
    elif status == kyc.ADMIN_HOLD:
        sentence = ON_HOLD
    else:
        sentence = CLOSED
    return {"label": LABELS[status], "sentence": sentence,
            "payments": _payments_line(status, view)}
