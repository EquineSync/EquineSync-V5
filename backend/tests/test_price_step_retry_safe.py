"""A plan's price change is finished at Stripe's redelivery when it failed part-way (the lead's ruling, 17 Nov 2026).

When a subscription moves to another price, the update handler stores the new plan kind and refreshes the plan's
limits, on the plan's row and on the account that holds it. It stores the event's new PRICE first, with the rest of
the row. A failure anywhere in the step after that left the row with the new price and some of the old plan's
values, and Stripe's redelivery of the event then saw no price change (the stored price already matched), skipped
the step, and repaired nothing: the limits stayed the old plan's until some later price change. Recorded on #1557;
on #1566 the re-point after an unpaid plan is paid again copied such a stale row onto the account.

Now an update that changes no price puts right a plan whose stored kind or limits are not those of the plan its
price sells. The redelivery is such an update, so it finishes what the step left undone; so is the next event of a
plan an earlier failure already left stale. (A first build also moved the price to the end of the step. Its mutant
survived: with the repair in place no test could tell the two orders apart, so the step is as it was.)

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
    # What people are held to is built from the row's plan kind by the account sync, which runs after the step and
    # the repair: the account's own record names the new plan.
    assert db.account_subscriptions.find_one({"account_id": barn_id})["plan_code"] == "advanced_barn"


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
    and the plan is whole: the redelivery sees the stored price, skips the step, and the repair finishes it. Before
    this it left the old plan's limits in place."""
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


# ---- A six-month price is a price of the plan too -----------------------------------------------------------------

def _answer(db, event):
    """What the webhook recorded as its answer to this event."""
    return db.billing_events.find_one({"stripe_event_id": event["id"]})["summary"]


def test_a_move_to_a_six_month_price_is_the_plan_that_price_sells(client, isolated_app_database, stripe):  # noqa: F811
    """The catalog holds three price ids for a plan that prices six months (monthly, six-month, annual). The step
    looked a price up by the monthly and annual ids only, so a plan moved to a six-month price kept the old plan's
    kind and limits. The lead's ruling, 18 Nov 2026."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    db.plans.update_one({"tier_code": "advanced_barn"}, {"$set": {"stripe_price_id_six_month": "price_bigger_six"}})
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_bigger_six"
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["stripe_price_id"], row["plan_tier_code"], row["entitlements_snapshot"]) == ("price_bigger_six", "advanced_barn", BIGGER)
    assert db.barns.find_one({"id": barn_id})["subscription_entitlements"] == BIGGER


def test_a_plan_with_no_row_yet_at_a_six_month_price_is_recorded_as_the_plan_it_is(client, isolated_app_database, stripe):  # noqa: F811
    """The other lookup by price: a plan the app has no row for, whose event does not name its plan kind, is
    recorded from the plan its price sells. A six-month price was not found, and the event was sent back to Stripe
    to retry with nothing recorded."""
    from test_barn_plan_buyer_deleted import _barn, _member, _plan, _sub
    db = isolated_app_database
    _plan(db)
    _a_bigger_plan(db)
    db.plans.update_one({"tier_code": "advanced_barn"}, {"$set": {"stripe_price_id_six_month": "price_bigger_six"}})
    barn_id = _barn(db)
    buyer, _headers = _member(db, barn_id, "barn_manager")
    sid = _sub(stripe)
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    del event["data"]["object"]["metadata"]["plan_tier_code"]
    event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_bigger_six"
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["plan_tier_code"], row["entitlements_snapshot"]) == ("advanced_barn", BIGGER)


# ---- Plans an earlier failure already left stale ------------------------------------------------------------------
# These rows are seeded as the OLD step left them when it failed (the new price stored, the rest not): today's step
# cannot produce them. (The path for a plan with no row yet still can store an old plan kind beside a new price: it
# reads the plan kind the event names before it looks at the price. The repair puts that right too.) The update that
# repairs them carries the price the row already has.

def _stale(db, barn_id, sid, row=None, account=None):
    db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$set": {"stripe_price_id": "price_bigger", **(row or {})}})
    if account is not None:
        db.barns.update_one({"id": barn_id}, {"$set": {"subscription_entitlements": account}})


@pytest.mark.parametrize("left_as, row, account", [
    ("the old plan kind and limits", {}, None),
    ("the new plan kind with the old limits", {"plan_tier_code": "advanced_barn"}, None),
    ("the row whole and the account's copy old", {"plan_tier_code": "advanced_barn", "entitlements_snapshot": BIGGER},
     {"horses": 10}),
])
def test_a_plan_left_stale_by_an_earlier_failure_is_put_right_at_its_next_update(
        client, isolated_app_database, stripe, left_as, row, account):  # noqa: F811
    """The lead's ruling on #1566's thread: a plan whose stored kind or limits do not match the plan its price
    sells is put right at its next update, on the row and on the account that points at it. Before, only another
    change of price repaired it, and an operator's re-sync could not."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    _stale(db, barn_id, sid, row, account)
    event = _moves_to_the_bigger_plan(buyer, barn_id, sid)                 # the price the row already has
    assert client.post(WEBHOOK, json=event).status_code == 200
    _whole(db, barn_id, sid)
    assert "plan_values_repaired" in _answer(db, event)
    assert _me(client, headers)["subscription"]["plan_tier_code"] == "advanced_barn"


def test_the_limits_shown_follow_the_catalog_as_enforcement_does(client, isolated_app_database, stripe):  # noqa: F811
    """The lead's ruling, 18 Nov 2026. The limits people are held to are read from the catalog by the plan's kind;
    nothing is grandfathered. The limits stored with a plan are what its page and the admin portal show, so they
    follow the catalog too: when a release changes a plan's limits, each subscriber's stored limits move at their
    plan's next update."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)            # starter_barn, 10 horses
    db.plans.update_one({"tier_code": "starter_barn"}, {"$set": {"feature_limits": {"horses": 12}}})
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["entitlements_snapshot"] == {"horses": 12}
    assert db.barns.find_one({"id": barn_id})["subscription_entitlements"] == {"horses": 12}


def test_a_plan_with_nothing_stale_is_not_repaired(client, isolated_app_database, stripe):  # noqa: F811
    """An ordinary update of a plan whose stored values match its price: the answer does not say repaired, and the
    account's record is not written."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    before = db.barns.find_one({"id": barn_id})
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert "plan_values_repaired" not in _answer(db, event)
    assert db.barns.find_one({"id": barn_id}) == before


@pytest.mark.parametrize("row_id", ["its own", "none"])
def test_a_repair_gives_no_paid_limits_to_an_account_the_plan_let_go(client, isolated_app_database, stripe, row_id):  # noqa: F811
    """The account's copy is repaired only where the account points at the plan. A plan that went unpaid let its
    account go (the free limits). A later update that is not a payment (paused) repairs the row and leaves the
    account's free limits alone. Also for a row with no id of its own (a shape the handlers do not write): the
    account's empty pointer must not read as pointing at it."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    _goes(client, buyer, barn_id, sid, "unpaid")
    free = db.barns.find_one({"id": barn_id})["subscription_entitlements"]
    assert free not in ({"horses": 10}, BIGGER)
    _stale(db, barn_id, sid, {"plan_tier_code": "advanced_barn"})
    if row_id == "none":
        db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$unset": {"id": ""}})
    event = _moves_to_the_bigger_plan(buyer, barn_id, sid, status="paused")
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["entitlements_snapshot"] == BIGGER
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (None, free)


def test_an_update_that_lets_the_account_go_leaves_it_no_paid_limits(client, isolated_app_database, stripe):  # noqa: F811
    """Independent money review. The repair runs before the handler lets an account go. On the very event that
    lets it go (the plan goes unpaid while the account still points at it, with a stale copy), the account ends
    with the free limits and no pointer, and the row is repaired all the same."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    _stale(db, barn_id, sid, {"plan_tier_code": "advanced_barn"})          # the account points, its copy is the old 10
    event = _moves_to_the_bigger_plan(buyer, barn_id, sid, status="unpaid")
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["entitlements_snapshot"] == BIGGER
    barn = db.barns.find_one({"id": barn_id})
    assert barn["subscription_id"] is None
    assert barn["subscription_entitlements"] not in ({"horses": 10}, BIGGER)


def test_a_leftover_catalog_row_gives_its_price_but_not_its_limits(client, isolated_app_database, stripe):  # noqa: F811
    """Independent money review. Provisioning writes the catalog by today's plan codes and removes nothing, so a
    row under an old code (``starter`` for ``starter_barn``) can remain, and a price can be found on it. The plan
    kind is read through the code's aliases and the limits from the catalog's own row for that kind, as the price
    step reads them. The leftover row's frozen limits are not copied onto subscribers."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)            # starter_barn at price_starter, 10 horses
    db.plans.update_one({"tier_code": "starter_barn"},
                        {"$unset": {"stripe_price_id_monthly": ""}, "$set": {"feature_limits": {"horses": 12}}})
    db.plans.insert_one({"tier_code": "starter", "active": True, "stripe_price_id_monthly": "price_starter",
                         "feature_limits": {"horses": 3}})
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["plan_tier_code"], row["entitlements_snapshot"]) == ("starter_barn", {"horses": 12})
    assert db.barns.find_one({"id": barn_id})["subscription_entitlements"] == {"horses": 12}


def test_a_price_found_under_a_code_the_app_does_not_know_repairs_nothing(client, isolated_app_database, stripe):  # noqa: F811
    """Independent money review, second read. A catalog row can carry a code the app's own list of plans does not
    have. Stored on a plan as its kind, that code makes the account sync fail, on this event and on every later one
    of the plan: its let-go, its dunning and its cancellation record would never run. So a price found on such a
    row repairs nothing, and the update is processed as it always was."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)            # starter_barn at price_starter, 10 horses
    db.plans.update_one({"tier_code": "starter_barn"}, {"$unset": {"stripe_price_id_monthly": ""}})
    db.plans.insert_one({"tier_code": "summer_special", "active": True, "stripe_price_id_monthly": "price_starter",
                         "feature_limits": {"horses": 99}})
    for attempt in range(2):
        event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
        assert client.post(WEBHOOK, json=event).status_code == 200, attempt
        assert "plan_values_repaired" not in _answer(db, event)
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["plan_tier_code"], row["entitlements_snapshot"]) == ("starter_barn", {"horses": 10})
    assert db.barns.find_one({"id": barn_id})["subscription_entitlements"] == {"horses": 10}


def test_an_account_that_points_at_the_plan_by_its_row_id_has_its_copy_repaired(client, isolated_app_database, stripe):  # noqa: F811
    """Independent money review, second read. An account points at its plan by the plan's Stripe id or by the id of
    its row here (``billing_workspace.subscription_holds_barn`` reads both; the handlers write them equal, older
    rows need not be). The repair is now the only thing that finishes a failed price change, so it reads both too."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$set": {"id": "row_of_an_older_shape"}})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": "row_of_an_older_shape",
                                                   "subscription_entitlements": {"horses": 3}}})
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == ("row_of_an_older_shape", {"horses": 10})


# ---- CodeRabbit on #1572, round 1 ----------------------------------------------------------------------------------

def test_a_price_change_onto_a_row_under_a_code_the_app_does_not_know_changes_nothing_else(client, isolated_app_database, stripe):  # noqa: F811
    """The price step stored whatever code the catalog row carried. A code the app's own list of plans does not
    have makes the account sync fail, on that event and on every later one of the plan: a stuck live billing state.
    Before the lookup read six-month ids, a six-month price on such a row matched nothing; now it would match. The
    step applies a change only for a code the app knows (the repair's rule). Such a row is treated as a price the
    catalog does not know: the price is stored and nothing else changes."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)            # starter_barn, 10 horses
    db.plans.insert_one({"tier_code": "summer_special", "active": True, "stripe_price_id_six_month": "price_special",
                         "feature_limits": {"horses": 99}})
    for attempt in range(2):                                               # the change, then an ordinary update
        event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
        event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_special"
        assert client.post(WEBHOOK, json=event).status_code == 200, attempt
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["stripe_price_id"], row["plan_tier_code"], row["entitlements_snapshot"]) == (
        "price_special", "starter_barn", {"horses": 10})
    assert db.barns.find_one({"id": barn_id})["subscription_entitlements"] == {"horses": 10}
    assert db.account_subscriptions.find_one({"account_id": barn_id})["plan_code"] == "starter_barn"


def test_a_price_change_onto_a_leftover_row_stores_todays_code_and_the_catalogs_limits(client, isolated_app_database, stripe):  # noqa: F811
    """The same step, for a leftover row under an old code the app still reads (``professional`` for
    ``advanced_barn``). It stored the old code and that row's frozen limits, and the plan's next update then moved
    the limits (the repair) while the old code stayed. The step now stores today's code and the limits of the
    catalog's own row for it, as the repair does, so the two agree and nothing flips."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    db.plans.update_one({"tier_code": "advanced_barn"}, {"$unset": {"stripe_price_id_monthly": ""}})
    db.plans.insert_one({"tier_code": "professional", "id": "professional", "active": True,
                         "stripe_price_id_monthly": "price_bigger", "feature_limits": {"horses": 7}})
    event = _moves_to_the_bigger_plan(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 200
    _whole(db, barn_id, sid)
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["plan_id"] == "advanced_barn"
    again = dict(_moves_to_the_bigger_plan(buyer, barn_id, sid))
    assert client.post(WEBHOOK, json=again).status_code == 200
    assert "plan_values_repaired" not in _answer(db, again)                # the step left nothing for the repair


def test_a_repair_does_not_write_over_a_plan_that_moved_to_another_price_meanwhile(
        client, isolated_app_database, stripe, monkeypatch):  # noqa: F811
    """Events for one plan are not handled one at a time. Between the repair reading the plan and writing it,
    another event can move the plan to another price, with that price's kind and limits. The repair's write was
    filtered by the plan's id alone, so it put the older price's limits over them. It is now made only while the
    plan is still at the price the repair looked up, and where it is not, the account's copy is left too."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _a_bigger_plan(db)
    _stale(db, barn_id, sid, {"plan_tier_code": "advanced_barn"})          # at the bigger price, with the old limits
    real = handlers._resolve_plan_for_snapshot
    moved = []

    async def another_event_lands(*args, **kwargs):
        """The repair reads the catalog here, after looking the price up and before it writes."""
        if not moved:
            moved.append(1)
            db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$set": {
                "stripe_price_id": "price_starter", "plan_tier_code": "starter_barn",
                "entitlements_snapshot": {"horses": 10}}})
        return await real(*args, **kwargs)
    monkeypatch.setattr(handlers, "_resolve_plan_for_snapshot", another_event_lands)
    event = _moves_to_the_bigger_plan(buyer, barn_id, sid)                 # an event still at the bigger price
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert moved == [1]
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["stripe_price_id"], row["plan_tier_code"], row["entitlements_snapshot"]) == (
        "price_starter", "starter_barn", {"horses": 10})
    assert db.barns.find_one({"id": barn_id})["subscription_entitlements"] == {"horses": 10}
    assert "plan_values_repaired" not in _answer(db, event)


def _no_row_yet(db, stripe, price):
    """A plan the app has no row for, whose event does not name its plan kind, at this price."""
    from test_barn_plan_buyer_deleted import _barn, _member, _plan, _sub
    _plan(db)
    barn_id = _barn(db)
    buyer, _headers = _member(db, barn_id, "barn_manager")
    sid = _sub(stripe)
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    del event["data"]["object"]["metadata"]["plan_tier_code"]
    event["data"]["object"]["items"]["data"][0]["price"]["id"] = price
    return barn_id, sid, event


def test_a_plan_with_no_row_yet_at_a_price_under_an_unknown_code_is_not_recorded(client, isolated_app_database, stripe):  # noqa: F811
    """Independent money review, fourth read. The path for a plan with no row yet reads the price through the same
    lookup, so the same hole was open there: a six-month price on a row under a code the app does not know was
    matched, the plan was recorded under that code, the account was pointed at it, and the account sync failed on
    that event and every later one. Before six-month ids were read the event went back to Stripe with nothing
    recorded. It does again: only a code the app knows is recorded."""
    db = isolated_app_database
    db.plans.insert_one({"tier_code": "summer_special", "active": True, "stripe_price_id_six_month": "price_special",
                         "feature_limits": {"horses": 99}})
    barn_id, sid, event = _no_row_yet(db, stripe, "price_special")
    assert client.post(WEBHOOK, json=event).status_code >= 500             # back to Stripe, to retry
    assert db.subscriptions.find_one({"stripe_subscription_id": sid}) is None
    assert db.barns.find_one({"id": barn_id}).get("subscription_id") != sid


def test_a_plan_with_no_row_yet_at_a_price_on_a_leftover_row_is_recorded_under_todays_code(client, isolated_app_database, stripe):  # noqa: F811
    """The same path, for a leftover row under an old code the app still reads: the plan is recorded under today's
    code with the limits of the catalog's own row, as the price step and the repair record it."""
    db = isolated_app_database
    _a_bigger_plan(db)
    db.plans.update_one({"tier_code": "advanced_barn"}, {"$unset": {"stripe_price_id_monthly": ""}})
    db.plans.insert_one({"tier_code": "professional", "id": "professional", "active": True,
                         "stripe_price_id_monthly": "price_bigger", "feature_limits": {"horses": 7}})
    _barn_id, sid, event = _no_row_yet(db, stripe, "price_bigger")
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["plan_tier_code"], row["plan_id"], row["entitlements_snapshot"]) == ("advanced_barn", "advanced_barn", BIGGER)
