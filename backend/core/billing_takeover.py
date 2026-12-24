"""Turning 18 PR 3 (#1672): a guardian link ends once the adult rider takes over their own billing.

The product decisions of 21 and 24 December 2026, and the Care and Safety lead's 7904482934 and 8019522190: turning 18
ends no guardian link. What ends one is the adult rider taking over the billing (core.rider_billing.guardian_stops).

Behind IDENTITY_FEATURES=billing_takeover_ends_link. Names only, for the tests written first.
"""
from __future__ import annotations

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "billing_takeover_ends_link"
REASON = "rider_took_over_billing"
