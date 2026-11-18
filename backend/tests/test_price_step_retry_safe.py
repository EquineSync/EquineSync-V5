"""A plan's price change is finished at Stripe's redelivery when it failed part-way (the lead's ruling, 17 Nov 2026).

When a subscription moves to another price, the update handler stores the new plan kind and refreshes the plan's
limits, on the plan's row and on the account that holds it. It used to store the event's new PRICE first, with the
rest of the row. A failure anywhere in the step after that left the row with the new price and some of the old
plan's values, and Stripe's redelivery of the event then saw no price change (the stored price already matched),
skipped the step, and repaired nothing: the limits stayed the old plan's until some later price change. Recorded on
#1557; on #1566 the re-point after an unpaid plan is paid again copied such a stale row onto the account.

Now the new price is the LAST thing the step stores. Until it is stored the row still shows the old price, so a
redelivered event sees the change and runs the whole step again; each write in it can be made twice.

The real app over a real MongoDB; Stripe is test_checkout_after_deletion's fake.
"""
from __future__ import annotations

import pytest

from core import billing_workspace
from test_barn_plan_buyer_deleted import WEBHOOK, _me, _subscription_event
from test_checkout_after_deletion import stripe  # noqa: F401  (the fixture)
from test_plan_repointed_after_recovery import UPDATED, _bought, _goes

BIGGER = {"horses": 25}


def _a_bigger_plan(db):
    db.plans.update_one({"tier_code": "advanced_barn"},
                        {"$set": {"tier_code": "advanced_barn", "active": True, "stripe_price_id_monthly": "price_bigger",
                                  "feature_limits": BIGGER}}, upsert=True)


def _moves_to_the_bigger_plan(buyer, barn_id, sid, status="active"):
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status=status, created_ago=86400)
    event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_bigger"
    return event


def _once(monkeypatch, owner, name):
    """The named function fails the first time it is called and is itself again after."""
    real = getattr(owner, name)

    async def fails_once(*args, **kwargs):
        monkeypatch.setattr(owner, name, real)
        raise RuntimeError("the database blinked")
    monkeypatch.setattr(owner, name, fails_once)


def _whole(db, barn_id, sid):
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["stripe_price_id"], row["plan_tier_code"], row["entitlements_snapshot"]) == ("price_bigger", "advanced_barn", BIGGER)
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, BIGGER)


def test_a_price_change_stores_the_new_plan_and_its_limits(client, isolated_app_database, stripe):  # noqa: F811
    """With no failure the end state is what it always was: the new price, the new plan kind, its limits on the row
    and on the account, and the plan page shows the new plan."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    assert client.post(WEBHOOK, json=_moves_to_the_bigger_plan(buyer, barn_id, sid)).status_code == 200
    _whole(db, barn_id, sid)
    assert _me(client, headers)["subscription"]["plan_tier_code"] == "advanced_barn"


@pytest.mark.parametrize("fails_at", ["the refresh", "the catalog read for the limits", "the account's copy"])
def test_a_price_change_that_failed_part_way_is_finished_at_the_redelivery(
        client, isolated_app_database, stripe, monkeypatch, fails_at):  # noqa: F811
    """The step fails once, at each of its stages: before anything is refreshed; while the new limits are read from
    the catalog; after the row has its limits and before the account has its copy. Stripe delivers the event again,
    and the plan is whole. Before this the redelivery saw the stored price, skipped the step, and left the old
    plan's limits in place."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    event = _moves_to_the_bigger_plan(buyer, barn_id, sid)
    if fails_at == "the refresh":
        _once(monkeypatch, handlers, "_refresh_entitlements")
    elif fails_at == "the catalog read for the limits":
        _once(monkeypatch, handlers, "_resolve_plan_for_snapshot")
    else:
        _once(monkeypatch, billing_workspace, "subscription_holds_barn")
    assert client.post(WEBHOOK, json=event).status_code >= 500
    assert client.post(WEBHOOK, json=event).status_code == 200            # Stripe's redelivery
    _whole(db, barn_id, sid)


def test_a_plan_paid_again_at_a_new_price_comes_back_with_the_new_limits(
        client, isolated_app_database, stripe, monkeypatch):  # noqa: F811
    """#1566's limit, CodeRabbit's thread there. A plan went unpaid and its account was let go. The event that
    brings it back also carries a new price, and the refresh of its limits fails. At the redelivery the account is
    pointed back at the plan with the NEW plan's limits. Before this it came back with the old plan's: the
    redelivery skipped the refresh and the re-point copied the row's stale limits onto the account."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    _goes(client, buyer, barn_id, sid, "unpaid")
    assert db.barns.find_one({"id": barn_id})["subscription_id"] is None
    event = _moves_to_the_bigger_plan(buyer, barn_id, sid)
    _once(monkeypatch, handlers, "_refresh_entitlements")
    assert client.post(WEBHOOK, json=event).status_code >= 500
    assert client.post(WEBHOOK, json=event).status_code == 200
    _whole(db, barn_id, sid)
    assert _me(client, headers)["subscription"]["plan_tier_code"] == "advanced_barn"


def test_a_price_the_catalog_does_not_know_is_stored_and_changes_nothing_else(client, isolated_app_database, stripe):  # noqa: F811
    """A price with no plan here (one made by hand at Stripe) is stored on the row, as before, and the plan kind and
    limits stay. A second event at that price finds nothing left to do."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_made_by_hand"
    for _ in range(2):
        again = dict(event, id=f"{event['id']}{_}")
        assert client.post(WEBHOOK, json=again).status_code == 200
        row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
        assert (row["stripe_price_id"], row["plan_tier_code"], row["entitlements_snapshot"]) == (
            "price_made_by_hand", "starter_barn", {"horses": 10})
        assert db.barns.find_one({"id": barn_id})["subscription_entitlements"] == {"horses": 10}
