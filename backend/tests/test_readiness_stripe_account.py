"""Public readiness and the private operator checks for FF-44-R001."""
import asyncio
import inspect
import json
import os
import re
import sys
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

import stripe  # noqa: E402


def test_stripe_client_own_account_method_exists_and_takes_no_account_id():
    client = stripe.StripeClient("sk_test_placeholder")
    assert hasattr(client.v1.accounts, "retrieve_current")
    params = list(inspect.signature(client.v1.accounts.retrieve_current).parameters)
    assert "account" not in params


@pytest.mark.parametrize(("key", "projection"), [
    ("", {"configured": False}),
    ("sk_test_fixture", {"configured": True, "mode": "test"}),
    ("rk_live_fixture", {"configured": True, "mode": "live"}),
])
def test_public_readiness_reports_only_configuration(monkeypatch, key, projection):

    from routes.system import build_router

    monkeypatch.setenv("STRIPE_API_KEY", key)
    router = build_router(AsyncMock())
    ready = next(route.endpoint for route in router.routes if route.path == "/health/ready")
    with patch.object(stripe, "StripeClient") as provider:
        provider.return_value.v1.accounts.retrieve_current.return_value = {"id": "acct_local_fixture"}
        response = asyncio.run(ready())
        assert json.loads(response.body)["stripe_account"] == projection
        provider.assert_not_called()


def test_the_rehearsal_runbook_says_readiness_makes_no_stripe_call():
    """FF-44-R001: the runbook said readiness "may look up the Stripe account on first request". It reads settings
    only, as the test above shows, so the runbook says that, and names where it does."""
    runbook = (os.path.join(os.path.dirname(__file__), "..", "..", "docs", "STAGING_REHEARSAL_RUNBOOK.md"))
    with open(runbook, encoding="utf-8") as handle:
        text = " ".join(handle.read().split())
    assert "may look up the Stripe account" not in text
    assert "The current `/api/health/ready` makes no provider call" in text
    assert "its Stripe block is configuration only" in text and "`_stripe_configuration`" in text
    # The login POST is still an effect to bind before a collector runs.
    assert "The legacy collector optionally POSTs `/api/auth/login`, which is not assumed to be free of authentication effects" in text


def test_billing_startup_incident_is_private_and_scoped(monkeypatch, caplog):
    from core import runtime_state

    monkeypatch.setattr(runtime_state, "_index_blocks", dict.fromkeys(runtime_state.INDEX_BLOCKS, True))
    monkeypatch.setattr(runtime_state, "_started_at_iso", "2030-01-01T00:00:00+00:00")
    for ok in (False, False, True, False):
        runtime_state.mark_index_block("billing_dedup", ok)

    messages = [record.getMessage() for record in caplog.records if record.name == "core.runtime_state.private_incident"]
    assert len(messages) == 2
    refs = set()
    for message in messages:
        assert "block=billing_dedup" in message
        assert "process_started_at=2030-01-01T00:00:00+00:00" in message
        assert "operator_role=render_service_log_operator" in message
        assert "release_action=hold_promotion" in message
        match = re.search(r"\bincident_ref=([a-f0-9]{32})\b", message)
        assert match
        refs.add(match.group(1))
    assert len(refs) == 2
    snapshot = json.dumps(runtime_state.snapshot())
    assert all(reference not in snapshot for reference in refs)
    assert "operator_role" not in snapshot
