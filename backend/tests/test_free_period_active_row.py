"""PR C: one active-row check for every reader that judges a barn or trainer plan (the lead, #1670 comment 7797977380).

A status cannot carry an end, so a free period whose end has passed still read as active wherever only its status was
asked. ``core.entitlements.is_entitlement_active_row`` takes the row: its status is an active one, and its free period,
if it has one, is still in force (``core.free_periods.in_force``). ``store_subscriptions.is_active``,
``subscription_to_account_limits_shape`` and the horse-week summary's barn-plan read call it.

The lead's three things to cover:
- Rows that lose the end: both shapes the account records are written from carry it, and a test here fails if either
  drops it.
- Stored answers: ``account_usage_limits`` is written when a row changes, never when the clock passes the end. Its two
  readers (``GET /billing/usage`` and the pulse's plan card) ask the stored row's end at read time
  (``entitlements.limits_in_force``). ``account_subscriptions`` has no reader. Only a comp's stored row lapses, so an
  end an older worker left on a paid plan's row takes nothing away.
- The other callers of ``is_active`` keep their answers: a lapsed free period never reaches them, or they already ask
  its end (the PR's description says which).
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from core import comped_plans, entitlements, free_periods
from core.auth import create_token
from core.store_subscriptions import is_active
from core.subscription_records import account_subscription_shape

END = datetime(2027, 3, 1, 17, 0, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)
BARN = "barn_active_row"


def _free_period(**extra):
    return {"id": f"comp_{BARN}", "barn_id": BARN, "owner_user_id": "mgr", "plan_tier_code": "starter_barn",
            "status": "active", "billing_provider": comped_plans.PROVIDER, "purchase_platform": "admin",
            free_periods.FIELD: free_periods.stored(END), "current_period_end": free_periods.stored(END), **extra}


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        at = END - SECOND
    monkeypatch.setattr(free_periods, "now", lambda: Clock.at)
    return Clock


def _free_limits():
    return entitlements.subscription_to_account_limits_shape(subscription={"plan_code": "free"})


# --- the check ----------------------------------------------------------------------------------------------------

def test_the_active_row_check_asks_the_status_and_the_free_periods_end(clock):
    row = _free_period()
    assert entitlements.is_entitlement_active_row(row) is True
    clock.at = END
    assert entitlements.is_entitlement_active_row(row) is False                    # the end is not in force
    assert entitlements.is_entitlement_active_row({**row, "status": "canceled"}) is False
    no_end = {k: v for k, v in row.items() if k != free_periods.FIELD}
    assert entitlements.is_entitlement_active_row(no_end) is True                 # any other row: its status alone
    assert entitlements.is_entitlement_active_row({**no_end, "status": "past_due"}) is True
    assert entitlements.is_entitlement_active_row(None) is False


def test_is_active_asks_the_row(clock):
    assert is_active(_free_period()) is True
    clock.at = END + SECOND
    assert is_active(_free_period()) is False


# --- rows that lose the end ---------------------------------------------------------------------------------------

def test_both_shapes_keep_the_end_so_the_limits_lapse_with_it(clock):
    """The lead: sync_account_subscription_records writes from account_subscription_shape, which dropped the end, so
    the stored limits never lapsed. Both shapes carry it now, always as a key, so a later row without an end clears
    it."""
    account_row = account_subscription_shape(_free_period())
    assert account_row[free_periods.FIELD] == free_periods.stored(END)
    limits = entitlements.subscription_to_account_limits_shape(subscription=account_row)
    assert (limits["plan_code"], limits[free_periods.FIELD]) == ("starter_barn", free_periods.stored(END))
    clock.at = END
    lapsed = entitlements.subscription_to_account_limits_shape(subscription=account_row)
    free = _free_limits()
    assert lapsed["plan_code"] == "free"
    assert {k: lapsed[k] for k in ("horse_limit", "staff_limit", "owner_manager_limit")} == {
        k: free[k] for k in ("horse_limit", "staff_limit", "owner_manager_limit")}
    plain = account_subscription_shape({k: v for k, v in _free_period().items() if k != free_periods.FIELD})
    assert free_periods.FIELD in plain and plain[free_periods.FIELD] is None


def test_the_stored_records_keep_the_end(mongo_url, _require_mongo, clock):
    """A test that fails if either stored record drops the end: the sync writes both from the shapes."""
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.mongo import mongo_client_kwargs
    from core.subscription_records import sync_account_subscription_records

    async def run():
        client = AsyncIOMotorClient(mongo_url, **mongo_client_kwargs(mongo_url))
        db = client["es_active_row_" + uuid.uuid4().hex[:12]]
        try:
            await sync_account_subscription_records(db, _free_period())
            for name in ("account_subscriptions", "account_usage_limits"):
                stored = await db[name].find_one({"account_id": BARN})
                assert stored[free_periods.FIELD] == free_periods.stored(END), name
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


# --- stored answers, asked at read time ---------------------------------------------------------------------------

def test_the_stored_limits_are_asked_at_read_time(clock):
    stored = entitlements.subscription_to_account_limits_shape(subscription=account_subscription_shape(_free_period()))
    assert entitlements.limits_in_force(stored) == stored
    clock.at = END
    read = entitlements.limits_in_force(stored)
    assert (read["plan_code"], read["horse_limit"]) == ("free", _free_limits()["horse_limit"])
    assert entitlements.limits_in_force(None) is None
    plain = {"account_id": BARN, "horse_limit": 1}
    assert entitlements.limits_in_force(plain) == plain


PAID_PERIOD_END = END + timedelta(days=10)
AFTER_BOTH = END + timedelta(days=30)


def _paid(provider):
    """A paid plan's row, with its own billing period's end, as the Stripe and store writers store it (an ISO
    instant). Once that has passed too, only the provider says the row is not the free period's."""
    ids = ({"stripe_subscription_id": "sub_paid_1", "stripe_customer_id": "cus_paid_1"} if provider == "stripe"
           else {"store": provider, "store_product_id": "advanced_barn_monthly"})
    return {"id": f"{provider}_paid_{BARN}", "barn_id": BARN, "owner_user_id": "mgr", "plan_tier_code": "advanced_barn",
            "status": "active", "billing_provider": provider, "current_period_end": PAID_PERIOD_END.isoformat(),
            **ids}


def _set_by_an_older_writer(row):
    """A row's stored limits as a worker from before the account shapes carried the free period's end writes them. That
    worker never reads the end, so its shape is the row's plan whatever the clock says, and it has no key for the end:
    its ``$set`` leaves an end already on the account's row in place."""
    without_the_end = {k: v for k, v in row.items() if k != free_periods.FIELD}
    shape = entitlements.subscription_to_account_limits_shape(subscription=account_subscription_shape(without_the_end))
    shape.pop(entitlements.FREE_PERIOD_END)
    return shape


def _free_period_limits():
    return entitlements.subscription_to_account_limits_shape(subscription=account_subscription_shape(_free_period()))


def _limits(row):
    return {key: row[key] for key in ("plan_code", "horse_limit", "staff_limit", "owner_manager_limit")}


@pytest.mark.parametrize("provider", ["stripe", "apple", "google"])
def test_an_end_left_on_a_paid_plans_stored_limits_takes_nothing_away(clock, provider):
    """account_usage_limits is one row per account, written with $set. While old and new workers overlap, an old one
    can set a paid plan over a free period's stored limits and leave the free period's end behind. A free period is a
    comp row (core/free_periods.py), so only a comp's stored limits lapse at its end; the paid plan's stay as stored."""
    comp = entitlements.subscription_to_account_limits_shape(subscription=account_subscription_shape(_free_period()))
    stored = {**comp, **_set_by_an_older_writer(_paid(provider))}
    assert stored[free_periods.FIELD] == free_periods.stored(END) and stored["billing_provider"] == provider
    assert stored["plan_code"] == "advanced_barn"
    clock.at = END
    assert entitlements.limits_in_force(stored) == stored
    clock.at = END + timedelta(days=400)
    assert entitlements.limits_in_force(stored) == stored
    # A free period's own stored limits still lapse at its end.
    assert entitlements.limits_in_force(comp)["plan_code"] == "free"


def test_an_open_ended_comp_an_older_worker_set_over_a_free_periods_stored_limits_never_lapses(clock):
    """comped_plans.comp_row writes no current_period_end, so an open-ended comp set over a free period's stored limits
    by an older worker, which leaves the end behind, keeps the comp's limits at any instant."""
    stored = {**_free_period_limits(), **_set_by_an_older_writer(_free_period(current_period_end=None))}
    assert stored[free_periods.FIELD] == free_periods.stored(END) and stored["current_period_end"] is None
    assert stored["billing_provider"] == comped_plans.PROVIDER
    for at in (END, END + timedelta(days=400)):
        clock.at = at
        assert entitlements.limits_in_force(stored) == stored


@pytest.mark.parametrize("days", [30, -10], ids=["moved later", "moved earlier"])
def test_a_free_period_end_an_older_worker_moved_lapses_at_the_end_it_was_moved_to(clock, days):
    """Moving a free period's end writes current_period_end with it (routes/admin_billing_actions.py), and an older
    worker's shape leaves the old end on the stored limits. They lapse at the end it was moved to, later or earlier
    than the old one, and once lapsed they are the free plan's, without asking the old end again: moved earlier, it is
    still ahead."""
    moved = END + timedelta(days=days)
    comp = _free_period_limits()
    clock.at = END + timedelta(days=400)     # past both ends: an older worker's shape does not depend on the clock
    moved_end = free_periods.stored(moved)
    moved_row = _free_period(current_period_end=moved_end, **{free_periods.FIELD: moved_end})
    stored = {**comp, **_set_by_an_older_writer(moved_row)}
    assert (stored[free_periods.FIELD], stored["current_period_end"]) == (free_periods.stored(END), moved_end)
    clock.at = moved - SECOND
    read = entitlements.limits_in_force(stored)
    assert read == stored and _limits(read) == _limits(comp), "the comp's limits, just before the end it was moved to"
    clock.at = moved
    lapsed = entitlements.limits_in_force(stored)
    assert _limits(lapsed) == _limits(_free_limits()), "the free plan's, at the end it was moved to"
    assert (lapsed["account_id"], lapsed["billing_provider"]) == (BARN, comped_plans.PROVIDER)


@pytest.mark.parametrize("raw", ["not an instant", "", END + timedelta(days=30)], ids=["text", "empty", "a datetime"])
def test_a_period_end_that_cannot_be_read_counts_as_passed_and_is_logged(clock, caplog, raw):
    """The damage rule free_periods.in_force uses for the end itself: only the routes write these, as
    free_periods.stored writes them, so anything else set there (text, an empty string, a stored datetime) is damage,
    and damage never reads as a plan that has not ended."""
    stored = {**_free_period_limits(), "current_period_end": raw}
    clock.at = END - timedelta(days=1)               # before the end the row carries
    with caplog.at_level(logging.ERROR, logger="core.entitlements"):
        lapsed = entitlements.limits_in_force(stored)
    assert _limits(lapsed) == _limits(_free_limits())
    assert any("cannot be read" in r.getMessage() and repr(raw) in r.getMessage() for r in caplog.records), \
        [r.getMessage() for r in caplog.records]


def _manager(db):
    db.barns.insert_one({"id": BARN, "name": "Active Row Barn", "status": "active", "timezone": "UTC",
                         "subscription_id": f"comp_{BARN}"})
    db.users.insert_one({"id": "mgr", "email": "mgr@example.test", "full_name": "Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.horses.insert_many([{"id": f"h{n}", "barn_id": BARN, "name": f"Horse {n}"} for n in range(3)])
    stored = entitlements.subscription_to_account_limits_shape(
        subscription=account_subscription_shape(_free_period()))
    db.account_usage_limits.insert_one(dict(stored))
    return {"Authorization": f"Bearer {create_token('mgr', 'barn_manager', BARN)}"}


def test_billing_usage_reads_the_free_plans_limits_once_the_free_period_has_ended(
        client, isolated_app_database, clock):
    headers = _manager(isolated_app_database)
    in_force = client.get("/api/billing/usage", headers=headers)
    assert in_force.status_code == 200, in_force.text
    assert in_force.json()["plan_tier_code"] == "starter_barn"
    clock.at = END
    lapsed = client.get("/api/billing/usage", headers=headers)
    assert lapsed.status_code == 200, lapsed.text
    assert lapsed.json()["plan_tier_code"] == "free"
    assert lapsed.json()["usage"]["horses"]["limit"] == _free_limits()["horse_limit"]


def test_billing_usage_keeps_a_paid_plan_an_older_worker_set_over_a_free_periods_stored_limits(
        client, isolated_app_database, clock):
    headers = _manager(isolated_app_database)          # the free period's stored limits, with its end
    isolated_app_database.account_usage_limits.update_one(
        {"account_id": BARN}, {"$set": _set_by_an_older_writer(_paid("stripe"))})
    stored = isolated_app_database.account_usage_limits.find_one({"account_id": BARN})
    assert stored[free_periods.FIELD] == free_periods.stored(END), "the older worker's $set leaves the end in place"
    clock.at = AFTER_BOTH                              # past the free period's end and the paid period's
    answer = client.get("/api/billing/usage", headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json()["plan_tier_code"] == "advanced_barn"
    assert answer.json()["usage"]["horses"]["limit"] == stored["horse_limit"] != _free_limits()["horse_limit"]


def test_the_pulse_plan_card_reads_the_free_plans_limit_once_the_free_period_has_ended(
        client, isolated_app_database, clock):
    from routes import pulse
    headers = _manager(isolated_app_database)
    isolated_app_database[pulse.VISIBILITY_POLICY_COLLECTION].insert_one({"barn_id": BARN, "mode": "community"})

    def plan_card():
        answer = client.get("/api/pulse/today", headers=headers)
        assert answer.status_code == 200, answer.text[:300]
        return answer.json()["cards"]["plan_usage"]
    paid = isolated_app_database.account_usage_limits.find_one({"account_id": BARN})["horse_limit"]
    assert paid != _free_limits()["horse_limit"]
    assert plan_card()["horse_limit"] == paid
    clock.at = END
    assert plan_card()["horse_limit"] == _free_limits()["horse_limit"]


# --- the horse-week summary's barn plan -----------------------------------------------------------------------------

def test_the_horse_week_summary_counts_a_barn_free_period_only_while_it_is_in_force(mongo_url, _require_mongo, clock):
    """The lead: ai_horse_week.py:71 judges a barn or trainer plan, so it asks the row; line 60 reads owner plans,
    which are never free periods, and is left alone."""
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import ai_horse_week
    from core.mongo import mongo_client_kwargs

    async def run():
        client = AsyncIOMotorClient(mongo_url, **mongo_client_kwargs(mongo_url))
        db = client["es_active_row_" + uuid.uuid4().hex[:12]]
        try:
            await db.barns.insert_one({"id": BARN, "subscription_id": f"comp_{BARN}"})
            await db.subscriptions.insert_one(_free_period())
            reader = {"id": "mgr", "barn_id": BARN, "role": "barn_manager"}
            assert await ai_horse_week._barn_plan(db, reader) == "starter_barn"
            clock.at = END
            assert await ai_horse_week._barn_plan(db, reader) is None
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())
