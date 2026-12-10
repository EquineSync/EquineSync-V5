"""#1618, lead's ruling of 9 Dec 2026: GET /subscriptions/me's ``checkout_open`` is the predicate the checkout guard asks.

No database: every key mode and switch value, the field's helper against the guard POST /subscriptions/checkout calls.
The route's own answer is checked in test_billing_portal_own_plan.py.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from routes import subscriptions as S

CASES = [
    # (STRIPE_API_KEY, STRIPE_LIVE_CHECKOUT_ENABLED, open)
    ("sk_test_checkout_open", None, True),
    ("rk_test_checkout_open", "false", True),
    (None, None, True),
    ("sk_live_checkout_open", None, False),
    ("sk_live_checkout_open", "false", False),
    ("rk_live_checkout_open", None, False),
    ("sk_live_checkout_open", "true", True),
    ("rk_live_checkout_open", "true", True),
]


@pytest.mark.parametrize("key, switch, expected", CASES)
def test_checkout_open_is_what_the_checkout_guard_decides(monkeypatch, key, switch, expected):
    for name, value in (("STRIPE_API_KEY", key), ("STRIPE_LIVE_CHECKOUT_ENABLED", switch)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert S._checkout_open() is expected
    if expected:
        S._require_stripe_session_guard("checkout")
    else:
        with pytest.raises(HTTPException) as refused:
            S._require_stripe_session_guard("checkout")
        assert refused.value.status_code == 503
