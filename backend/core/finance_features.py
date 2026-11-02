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
BARN_CREDIT = "barn_credit"  # FF-34-R004: an overpayment stays the payer's credit with the barn
NONPAYMENT_READ_ONLY = "nonpayment_read_only"  # FF-35-R006: read-only from day 14 past due (replaces the day-60 block)


def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}
