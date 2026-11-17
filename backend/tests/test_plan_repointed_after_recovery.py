"""An account is pointed back at its plan when the plan it let go is paid again (lead's ruling, 17 Nov 2026).

When a Stripe plan goes unpaid the webhook lets the account go: its pointer is cleared, its stored limits become the
free ones, and the plan is remembered as the last one the account let go. Stripe makes an unpaid subscription active
again when its open invoice is paid, and nothing pointed the account back: the update handler, the paid invoice and
the dunning recovery write no pointer. The customer was paying for a plan that ``GET /subscriptions/me`` did not
show (it follows the pointer), with no way to manage it, and the rule that refuses a second plan from another source
(it reads the pointed plan) did not see it.

Now the plan's own update points the account back, with its limits, when the plan is in force after the event and
the account has no pointer and last let go THIS plan. Nothing else is touched: a plan that took the pointer
meanwhile stays, a plan that ended is not revived, and an account that never let this plan go is not pointed.

The real app over a real MongoDB; Stripe is test_checkout_after_deletion's fake.
"""
from __future__ import annotations

import uuid

import pytest

from test_barn_plan_buyer_deleted import (WEBHOOK, _barn, _me, _member, _paid_checkout, _plan, _stored_barn_plan, _sub,
                                          _subscription_event)
from test_checkout_after_deletion import stripe  # noqa: F401  (the fixture)

UPDATED = "customer.subscription.updated"


def _bought(client, db, stripe):  # noqa: F811
    """A barn whose living manager bought it a plan: pointed at, with the plan's limits (10 horses)."""
    _plan(db)
    barn_id = _barn(db)
    buyer, headers = _member(db, barn_id, "barn_manager")
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    return barn_id, buyer, headers, sid


def _goes(client, buyer, barn_id, sid, status):
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status=status, created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200


def test_a_plan_that_went_unpaid_and_is_paid_again_is_the_accounts_plan_again(client, isolated_app_database, stripe):  # noqa: F811
    """Unpaid: the account is let go. Paid again: it is pointed back, with the plan's limits, and the billing read
    shows the plan again. Before this the pointer stayed empty for good."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    assert barn["subscription_entitlements"] != {"horses": 10}                 # let go: the free limits
    assert _me(client, headers)["subscription"] is None
    _goes(client, buyer, barn_id, sid, "active")
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    assert "last_inactive_subscription_id" not in barn                         # it is held again, not let go
    shown = _me(client, headers)["subscription"]
    assert (shown["status"], shown["plan_tier_code"]) == ("active", "starter_barn")


def test_a_plan_that_took_the_pointer_meanwhile_is_not_displaced(client, isolated_app_database, stripe):  # noqa: F811
    """While the first plan was unpaid the barn got another plan. The first one being paid again does not take the
    barn back from it: the pointer is written only where it is still empty and this plan was the last let go."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    other, _ = _member(db, barn_id, "barn_manager")
    theirs = _stored_barn_plan(db, barn_id, other)                           # points the barn at it
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_entitlements": {"horses": 25}}})
    _goes(client, buyer, barn_id, sid, "active")
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (theirs, {"horses": 25})
    assert barn["last_inactive_subscription_id"] == sid


def test_a_plan_that_ended_is_not_revived_by_a_later_event(client, isolated_app_database, stripe):  # noqa: F811
    """A cancelled plan cannot become active again at Stripe, so an "active" event for it is an old one arriving
    late. The account, which let that plan go when it ended, is not pointed back at it."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    ended = _subscription_event("customer.subscription.deleted", buyer, barn_id, sid, status="canceled")
    assert client.post(WEBHOOK, json=ended).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    _goes(client, buyer, barn_id, sid, "active")                             # the stale event
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    assert _me(client, headers)["subscription"] is None


@pytest.mark.parametrize("left", ["no plan is remembered as let go", "another plan was the last let go"])
def test_an_account_that_did_not_let_this_plan_go_is_not_pointed_at_it(client, isolated_app_database, stripe, left):  # noqa: F811
    """The pointer comes back only to the account that let THIS plan go. An account with no pointer for another
    reason (a plan moved away, a row filed on it by an older write) is left as it is."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    change = {"$set": {"subscription_id": None}}
    if left == "another plan was the last let go":
        change["$set"]["last_inactive_subscription_id"] = f"sub_{uuid.uuid4().hex[:10]}"
    db.barns.update_one({"id": barn_id}, change)
    _goes(client, buyer, barn_id, sid, "active")
    assert db.barns.find_one({"id": barn_id})["subscription_id"] is None


@pytest.mark.parametrize("still", ["unpaid", "paused", "incomplete"])
def test_a_plan_that_is_not_in_force_is_not_pointed_at(client, isolated_app_database, stripe, still):  # noqa: F811
    """Only a plan in force comes back: another event for a plan that is still unpaid, or paused, or awaiting
    payment, changes nothing. (Unpaid alone would not show it: an unpaid event lets the account go again.)"""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    _goes(client, buyer, barn_id, sid, still)
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)


def test_an_account_left_without_its_pointer_before_this_fix_is_put_right_at_the_plans_next_update(
        client, isolated_app_database, stripe):  # noqa: F811
    """An account whose plan was paid again BEFORE this change is in that state today: the plan in force, no
    pointer, the plan remembered as let go. Its next update (each renewal sends one) puts it right."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "last_inactive_subscription_id": sid,
                                                   "subscription_entitlements": {"horses": 1}}})
    assert _me(client, headers)["subscription"] is None
    _goes(client, buyer, barn_id, sid, "active")                             # a renewal: active before, active after
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    assert _me(client, headers)["subscription"]["status"] == "active"
