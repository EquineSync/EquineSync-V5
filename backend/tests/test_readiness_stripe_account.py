"""Readiness reports which Stripe account the configured key belongs to
(Directive 26 F-26-4). The lookup must use the key's own account, never a
positional account id, and must never fail readiness."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

import stripe  # noqa: E402


def test_stripe_client_own_account_method_exists_and_takes_no_account_id():
    import inspect
    client = stripe.StripeClient("sk_test_placeholder")
    assert hasattr(client.v1.accounts, "retrieve_current")
    params = list(inspect.signature(client.v1.accounts.retrieve_current).parameters)
    assert "account" not in params


def test_system_readiness_uses_retrieve_current():
    src = open(os.path.join(os.path.dirname(__file__), "..", "routes", "system.py")).read()
    assert "v1.accounts.retrieve_current()" in src
    assert "v1.accounts.retrieve()" not in src
