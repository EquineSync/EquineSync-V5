"""A user row with a paid plan code and no status is not paid (lead, 13 Nov 2026, lows item 5 for #1446).

``normalize_subscription_status(None)`` reads "active", and the ``subscriptions`` readers rely on that: a
subscription row with no status recorded has always counted as in force. A *user row* is different: the two readers
that fall back to it (Provider Premium and the owner plan for "How was my horse's week?") now grant only on a
recorded active status. The 21q production count (13 Nov 2026) found no user row this turns off. The subscriptions
branch of each reader, and the shared default, are unchanged.

In-memory DBs: the provider reader is called directly; the AI horse week through its real routes
(tests/test_ai_horse_week.py), whose coverage check the owner-message draft shares. Synthetic people only.
"""
from __future__ import annotations

import asyncio

import pytest

from core import entitlements
from core import provider_entitlements as pe
from test_ai_care_checklists import environment  # noqa: F401  (autouse key setup, as test_ai_horse_week)
from test_ai_horse_week import ROOT, RECENT, on  # noqa: F401  (on: the AI switch fixture)
from test_ai_horse_week import setup as horse_week_world
from fastapi.testclient import TestClient

from test_ai_draft_pipeline import app_for
from test_ai_lesson_prep import DB

# A status that was never recorded. "absent" means no subscription_status key at all.
MISSING = [None, "", "absent"]
MISSING_IDS = ["none", "empty", "absent"]


def _provider(status, *, plan=pe.PROVIDER_PREMIUM_PLAN, plan_field="subscription_plan_code"):
    user = {"id": "p1", "role": "farrier", plan_field: plan}
    if status != "absent":
        user["subscription_status"] = status
    return user


def _resolve(db, user):
    return asyncio.run(pe.resolve_provider_entitlements(db, user))


# --- Provider Premium -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", MISSING, ids=MISSING_IDS)
def test_a_premium_plan_code_with_no_status_on_the_user_row_is_not_premium(status):
    got = _resolve(DB(), _provider(status))
    assert got["premium"] is False and got["plan_code"] == pe.PROVIDER_FREE_PLAN, status
    assert got["capabilities"]["client_invites"] != pe.STATE_GRANTED


def test_a_blank_status_on_the_user_row_is_still_not_premium():
    # Unchanged behaviour, pinned: a whitespace-only status was already refused before (it normalises to "").
    assert _resolve(DB(), _provider("   "))["premium"] is False


@pytest.mark.parametrize("status", MISSING, ids=MISSING_IDS)
def test_a_plan_carried_only_by_membership_tier_with_no_status_is_not_premium(status):
    assert _resolve(DB(), _provider(status, plan_field="membership_tier"))["premium"] is False


def test_a_plan_carried_only_by_membership_tier_with_an_active_status_is_premium():
    assert _resolve(DB(), _provider("active", plan_field="membership_tier"))["premium"] is True


def _canceled_premium_subscription():
    db = DB()
    db.subscriptions.rows = [{"id": "s1", "owner_user_id": "p1", "plan_tier_code": pe.PROVIDER_PREMIUM_PLAN,
                              "status": "canceled", "updated_at": RECENT}]
    return db


@pytest.mark.parametrize("status", MISSING, ids=MISSING_IDS)
def test_a_status_less_user_row_does_not_override_a_canceled_premium_subscription(status):
    """resolve_provider_entitlements lets the user row replace an inactive subscriptions result only when the user
    row is active. Before, a status-less user row counted as active and turned a canceled subscription into Premium."""
    got = _resolve(_canceled_premium_subscription(), _provider(status))
    assert got["premium"] is False
    assert got["source"] == "subscriptions" and got["subscription_status"] == "canceled", got


def test_an_active_user_row_still_overrides_a_canceled_premium_subscription():
    # The case that branch exists for: a recorded active status on the user row takes over.
    assert _resolve(_canceled_premium_subscription(), _provider("active"))["premium"] is True


def test_a_recorded_active_status_on_the_user_row_still_grants_premium():
    for status in ("active", "trialing", "past_due"):
        assert _resolve(DB(), _provider(status))["premium"] is True, status


def test_a_premium_subscription_row_with_no_status_still_reads_active():
    db = DB()
    db.subscriptions.rows = [{"id": "s1", "owner_user_id": "p1", "plan_tier_code": pe.PROVIDER_PREMIUM_PLAN,
                              "updated_at": RECENT}]   # no status recorded
    got = _resolve(db, _provider("absent", plan=None))
    assert got["premium"] is True and got["source"] == "subscriptions"


# --- The owner plan for the AI horse week ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", MISSING, ids=MISSING_IDS)
def test_an_owner_plan_code_with_no_status_on_the_user_row_may_not_ask(on, status):  # noqa: F811
    db, extractor, client = horse_week_world(plan="individual_owner", status=None if status == "absent" else status)
    if status == "absent":
        # No status key at all. The route reloads the account from the stored row (core/ai_workflows.current_actor),
        # so the pop is what matters; the session's own copy is rebuilt without the key too, so neither can carry it.
        db.users.rows[0].pop("subscription_status")
        actor = dict(db.users.rows[0])
        client = TestClient(app_for(db, actor, extractor=extractor))
    assert client.get(ROOT + "/offered").status_code == 403


def test_an_owner_plan_code_with_an_active_status_on_the_user_row_may_ask(on):  # noqa: F811
    _, _, client = horse_week_world(plan="individual_owner", status="active")
    assert client.get(ROOT + "/offered").json()["offered"] is True


def test_an_owner_subscription_row_with_no_status_still_reads_active(on):  # noqa: F811
    db, _, client = horse_week_world(plan=None, status=None)
    db.subscriptions.rows = [{"owner_user_id": "owner-a", "plan_tier_code": "individual_owner", "updated_at": RECENT}]
    assert client.get(ROOT + "/offered").json()["offered"] is True


# --- The shared default does not move -------------------------------------------------------------------------------

def test_the_shared_default_still_reads_a_missing_status_as_active():
    assert entitlements.normalize_subscription_status(None) == "active"
    assert entitlements.is_entitlement_active_status(None) is True
    assert entitlements.is_user_row_status_active(None) is False
    assert entitlements.is_user_row_status_active("active") is True
    assert entitlements.is_user_row_status_active("canceled") is False
