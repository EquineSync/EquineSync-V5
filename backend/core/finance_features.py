"""Per-environment switches for Finance features.

Staging runs with ``APP_ENV=production``, so the environment name cannot tell
staging from production. Each Finance feature is named in
``FINANCE_FEATURES``, a comma-separated list set per Render service. Unset
means every Finance feature is off, which is the production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "FINANCE_FEATURES"
REFERRAL_CREDIT = "referral_credit"
SERVICE_PLAN_INVOICES = "service_plan_invoices"
ACCOUNT_CREDIT = "account_credit"  # FF-14-R006: payer-to-trainer account credit
CHARGEBACKS = "chargebacks"  # FF-34-R005: non-subscription charge.dispute.* recorded as cases
INVOICE_DISPUTES = "invoice_disputes"  # FF-34-R005 C2: payer disputes on barn/trainer invoices
REFUND_APPROVAL = "refund_approval"  # FF-34-R002: a second approver for barn-invoice refunds over $500
PAYMENT_RECOVERY = "payment_recovery"  # FF-34-R006: reminders on days 1, 4 and 10 after a failed payment
BARN_CREDIT = "barn_credit"  # FF-34-R004: an overpayment stays the payer's credit with the barn
NONPAYMENT_READ_ONLY = "nonpayment_read_only"  # FF-35-R006: read-only from day 14 past due (replaces the day-60 block)
CONNECT_RESYNC = "connect_resync"  # FF-33-R004: an operator re-reads a Connect account from Stripe
CHECKOUT_LOOKUP = "checkout_lookup"  # FF-33-R001: an operator finds the session of a barn-invoice checkout whose Stripe reply was lost
# FF-33-R001 PR 3: the same for a provider-invoice checkout, on a switch of its own (Q36 on #1714, FD-2026-09-20-13: each
# surface goes live on its own evidence and its own dated PASS), so switching on the barn lookup never opens this one.
# FF-33-R001 PR 4 (the row's "same switch"): it also turns on the release of a provider invoice by its recorded
# session's unpaid checkout.session.expired (routes/service_provider_payments.py, expire_provider_checkout).
PROVIDER_CHECKOUT_LOOKUP = "provider_checkout_lookup"
CO_OWNER_PAYERS = "co_owner_payers"  # C98: any one co-owner designates or ends a provider payer
EXPORT_PROVENANCE = "export_provenance"  # FF-36-R004: the accounting CSV names barn, created time and mapping version
ESTIMATE_REVIEW = "estimate_review"  # FF-36-R001: party-specific planning review
FACILITY_INVOICE_TAX_DETAILS = "facility_invoice_tax_details"
SHARED_EXPENSE_SPLIT = "shared_expense_split"  # FF-36-R002: trainer-approved event planning splits
EXPENSE_CORRECTIONS = "expense_corrections"  # FF-36-R005: who entered an expense, review, and corrections that keep the original
# A platform administrator's free period (core/free_periods.py): the five admin routes exist only while it is on. A
# row that carries an end is read with it whatever this says (the lead's answer on the design, change 1).
FREE_PERIOD = "free_period"
# PR G: the three trainer plans' new names ("Trainer", "Trainer Lessons 15", "Trainer Lessons 50"), wherever the app
# names a plan (core/billing_provisioning.plan_name). Off, every plan is named as before. The Stripe products are
# renamed by hand before it is switched on; nothing here calls Stripe.
PLAN_NAMES = "plan_names"
# FF-33-R007 PR 2 (Q13 on #1670): a failed payout tells the payee in the app and is listed on the admin Alerts tab
# (core/payout_failure_notice.py). Off, payouts are recorded as before and nobody is told.
PAYOUT_FAILURE_NOTICE = "payout_failure_notice"
# FF-33-R004 PR 1 (Q10 on #1670): a provider invoice whose payee account changed since it was issued is refused at
# checkout until it is reissued, as trainer agreements are (core/provider_payee.account_changed_since_issue).
PAYEE_CONTINUITY = "payee_continuity"


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
