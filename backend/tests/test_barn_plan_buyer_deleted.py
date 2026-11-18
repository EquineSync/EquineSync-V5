"""A barn's plan stays with the barn when its buyer's account is deleted (founder, 14 Nov 2026: "21g Keep Barn Plan";
lead's ruling, 15 Nov 2026).

Until now every plan a deleted account's Checkout or subscription event reported was cancelled at once. For a
person's own plan that is right and unchanged. For a barn's plan it took the plan from the whole barn. Now:
- the three webhook handlers store a REAL barn's plan and point the barn at it, as for a living buyer. "The barn's"
  is judged by the rule plans are filed by (core.billing_workspace.billing_barn_for): the buyer could bill that
  barn, it is not their own workspace, and the barn's record exists;
- nothing is cancelled automatically (founder's "21g Alert only"): the plan keeps billing the card that person
  entered, so support is told, from the rows as they are (admin alert ``barn_plan_buyer_deleted``; critical when
  the barn has no manager left);
- the barn's management reads one sentence on the Subscription page (a mark on the barn's billing view only).

The real app over a real MongoDB; Stripe is test_checkout_after_deletion's fake, which keeps its own state.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
import uuid

import pytest

from core.auth import create_token, hash_pwd
from core.billing_workspace import personal_workspace_id
from privileged_session_support import establish_privileged_session
from test_checkout_after_deletion import stripe  # noqa: F401  (the fixture)

WEBHOOK = "/api/webhook/stripe-subscriptions"
KEY = "barn_plan_buyer_deleted"


def _barn(db, name="Oak Hill"):
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": name, "stripe_customer_id": "cus_barn"})
    return barn_id


def _member(db, barn_id, role):
    """An account whose home is this barn, with this role there."""
    uid = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": f"Barn {role}", "role": role,
                         "barn_id": barn_id, "workspace": "barn", "minor_status": "adult",
                         "password_hash": hash_pwd("securepass1")})
    return uid, {"Authorization": f"Bearer {create_token(uid, role, barn_id)}"}


def _delete(db, uid, seconds_ago=3600):
    """What deleting an account leaves on its row (core/account_lifecycle.py): the role and barn stay."""
    when = datetime.fromtimestamp(int(time.time()) - seconds_ago, timezone.utc).isoformat()
    db.users.update_one({"id": uid}, {"$set": {"account_status": "deleted", "deleted_at": when,
                                               "email": f"deleted-{uid}@deleted.invalid", "full_name": "Deleted User"}})


def _plan(db):
    """The plan row checkout reads its price from, so the handlers resolve the tier and its entitlements."""
    db.plans.update_one({"tier_code": "starter_barn"},
                        {"$set": {"tier_code": "starter_barn", "active": True, "stripe_price_id_monthly": "price_starter",
                                  "feature_limits": {"horses": 10}}}, upsert=True)


def _paid_checkout(buyer, account, sid, amount=6999):
    """checkout.session.completed for a barn plan this person bought for ``account``, paid now."""
    now = int(time.time())
    return {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "checkout.session.completed", "created": now,
            "data": {"object": {"id": f"cs_{uuid.uuid4().hex[:8]}", "mode": "subscription", "subscription": sid,
                                "customer": "cus_barn", "amount_total": amount, "payment_status": "paid",
                                "created": now - 7200,
                                "metadata": {"barn_id": account, "owner_user_id": buyer,
                                             "plan_tier_code": "starter_barn", "billing_cycle": "monthly"}}}}


def _subscription_event(kind, buyer, account, sid, status="active", created_ago=60, tier="starter_barn"):
    now = int(time.time())
    return {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": kind, "created": now,
            "data": {"object": {"id": sid, "status": status, "customer": "cus_barn", "created": now - created_ago,
                                "metadata": {"barn_id": account, "owner_user_id": buyer,
                                             "plan_tier_code": tier, "billing_cycle": "monthly"},
                                "items": {"data": [{"price": {"id": "price_starter", "unit_amount": 6999}}]}}}}


def _sub(stripe, status="active"):  # noqa: F811
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": status,
                        "items": {"data": [{"price": {"id": "price_starter", "unit_amount": 6999}}]}}
    return sid


def _support(client, db):
    """The billing admin's alerts of this kind, as the admin page reads them."""
    admin_id = f"plat_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)
    answer = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    return [a for a in (body.get("items", body) if isinstance(body, dict) else body) if a["key"] == KEY]


def _me(client, headers, **params):
    answer = client.get("/api/subscriptions/me", headers=headers, params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


# --- the race: Checkout opened, the buyer's account deleted, the session paid ----------------------------------------
def test_a_barn_plan_paid_after_its_buyer_was_deleted_stays_with_the_barn_and_support_is_told(
        client, isolated_app_database, stripe):  # noqa: F811
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 200
    # Nothing is cancelled, and nothing marks a payment for a refund decision: the payment bought the barn its plan.
    assert stripe.cancels == []
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["barn_id"], row["status"], row["owner_user_id"], row["plan_tier_code"]) == (
        barn_id, "active", buyer, "starter_barn")
    assert "owner_deleted_payment_at" not in row and "canceled_reason" not in row
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == sid
    assert db.audit_log.find_one({"action": "billing.subscription_cancelled_owner_deleted", "resource_id": sid}) is None
    # Support is told. The buyer was the barn's only manager: nobody there can open its billing, so it is critical.
    [alert] = _support(client, db)
    assert (alert["severity"], alert["facility_id"], alert["count"]) == ("critical", barn_id, 1)
    assert alert["drill_in"]["kind"] == "subscription"
    # Stripe sends the session again under another event id: still one alert, and still nothing cancelled.
    again = {**event, "id": f"evt_{uuid.uuid4().hex[:12]}"}
    assert client.post(WEBHOOK, json=again).status_code == 200
    assert stripe.cancels == [] and len(_support(client, db)) == 1
    # With a living manager in the barn it is a warning: someone there can change the card.
    _, manager = _member(db, barn_id, "barn_manager")
    assert [a["severity"] for a in _support(client, db)] == ["warning"]
    # That manager reads the barn's plan, with the mark for the page's sentence, and no name or id of the buyer.
    mine = _me(client, manager)
    assert (mine["barn_id"], mine["subscription"]["plan_tier_code"]) == (barn_id, "starter_barn")
    assert mine["account"] == {"scope": "barn", "plan_buyer_gone": True}
    assert buyer not in str(mine) and "Deleted User" not in str(mine)
    # Never on a person's own view: the manager's own account, and a staff member of the barn.
    assert "plan_buyer_gone" not in _me(client, manager, scope="own")["account"]
    _, groom = _member(db, barn_id, "groom")
    assert "plan_buyer_gone" not in _me(client, groom)["account"]


@pytest.mark.parametrize("kind", ["customer.subscription.created", "customer.subscription.updated"])
def test_a_subscription_event_arriving_first_keeps_the_barns_plan_too(client, isolated_app_database, stripe, kind):  # noqa: F811
    """Stripe does not order its events. The plan's own event can arrive before the Checkout's: the same rule."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_owner")
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_subscription_event(kind, buyer, barn_id, sid)).status_code == 200
    assert stripe.cancels == []
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["barn_id"], row["status"], row["owner_user_id"]) == (barn_id, "active", buyer)
    assert "owner_deleted_payment_at" not in row
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == sid
    assert [a["facility_id"] for a in _support(client, db)] == [barn_id]
    # The Checkout's event then finds the plan stored: nothing is cancelled and nothing is listed twice.
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    assert stripe.cancels == [] and len(_support(client, db)) == 1


def test_a_kept_plan_is_never_judged_again_at_a_later_event(client, isolated_app_database, stripe):  # noqa: F811
    """The question is asked once. A renewal months later must not end the barn's plan because the departed person's
    row, or the barn's record, is no longer what it was (independent review, 16 Nov 2026): nothing is stopped
    automatically."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "active"
    # The departed person's row no longer says they manage the barn (their staff place was ended by a manager, say).
    db.users.update_one({"id": buyer}, {"$set": {"role": "groom"}})
    for kind in ("customer.subscription.updated", "customer.subscription.created"):
        assert client.post(WEBHOOK, json=_subscription_event(kind, buyer, barn_id, sid)).status_code == 200
    # Nor does a second delivery of the Checkout's own event end it.
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    assert stripe.cancels == []
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["status"], row["barn_id"]) == ("active", barn_id) and "canceled_reason" not in row
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == sid
    assert [a["facility_id"] for a in _support(client, db)] == [barn_id]


def test_a_plan_whose_cancel_stripe_did_not_confirm_is_not_listed_as_kept(client, isolated_app_database, stripe):  # noqa: F811
    """A plan the handlers are still trying to end is stored in force on the session's barn until Stripe confirms.
    It is the other alert's (critical there): support must not be told to keep it and replace its card."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    _, manager = _member(db, barn_id, "barn_manager")
    buyer, _ = _member(db, barn_id, "groom")                   # staff: their plan is not the barn's, so it is ended
    _delete(db, buyer)
    sid = _sub(stripe)
    stripe.cancel_outcomes = ["raise"]
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 502
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["status"], row["barn_id"]) == ("active", barn_id) and row["owner_deleted_cancel_failed_at"]
    assert _support(client, db) == []
    # Stripe retries: the same answer, not "already stored on a barn", and the cancel goes through.
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid, sid]
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "canceled"


def test_a_personal_plan_attached_to_a_facility_before_the_fix_is_never_kept_as_the_barns(
        client, isolated_app_database, stripe):  # noqa: F811
    """Before 27 Oct 2026 someone who did not manage a facility could attach a plan of their own to it
    (core/billing_workspace.py). Such a row sits on a facility and is still theirs: when they are deleted it is
    re-filed to their own account on a redelivery and ended, as before, and the facility keeps its own plan (the
    re-read of 73ec5eb3)."""
    db = isolated_app_database
    _plan(db)
    db.plans.update_one({"tier_code": "individual_owner"},
                        {"$set": {"tier_code": "individual_owner", "active": True,
                                  "stripe_price_id_monthly": "price_owner", "feature_limits": {"horses": 2}}}, upsert=True)
    barn_id = _barn(db)
    _member(db, barn_id, "barn_manager")
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": "sub_the_barns_own"}})
    buyer, _ = _member(db, barn_id, "groom")
    own = personal_workspace_id({"id": buyer})
    theirs = _sub(stripe)
    stripe.subs[theirs]["items"] = {"data": [{"price": {"id": "price_owner", "unit_amount": 1499}}]}
    db.subscriptions.insert_one({"id": theirs, "stripe_subscription_id": theirs, "barn_id": barn_id,
                                 "owner_user_id": buyer, "status": "active", "billing_provider": "stripe",
                                 "plan_tier_code": "individual_owner", "stripe_customer_id": "cus_barn"})
    _delete(db, buyer)
    # A redelivered created event, for a plan that began long before the deletion: re-filed to the person's own
    # account, never left on the facility, and the facility still points at its own plan.
    event = _subscription_event("customer.subscription.created", buyer, barn_id, theirs,
                                created_ago=90 * 86400, tier="individual_owner")
    event["data"]["object"]["items"] = {"data": [{"price": {"id": "price_owner", "unit_amount": 1499}}]}
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": theirs})["barn_id"] == own
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == "sub_the_barns_own"
    # Its Checkout event delivered again ends it: a deleted account is never billed for a plan of its own.
    replay = _paid_checkout(buyer, barn_id, theirs)
    replay["data"]["object"]["metadata"]["plan_tier_code"] = "individual_owner"
    assert client.post(WEBHOOK, json=replay).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [theirs]
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == "sub_the_barns_own"
    assert _support(client, db) == []


def test_a_plan_kept_after_an_unconfirmed_cancel_is_no_longer_marked_as_being_ended(
        client, isolated_app_database, stripe):  # noqa: F811
    """An event tried to end the plan (the barn had no record then) and Stripe did not confirm. By the retry the
    barn's record exists, so the plan is the barn's and is kept: it must not go on reading as "cancel failed",
    hidden from the alert that tells support its buyer has gone."""
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    stripe.cancel_outcomes = ["raise"]
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 502
    marked = db.subscriptions.find_one({"stripe_subscription_id": sid})
    assert marked["owner_deleted_cancel_failed_at"] and marked["owner_deleted_payment_at"]
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "active"
    # Neither the "cancel failed" mark nor the payment marked for a refund decision stays: the plan was kept.
    assert not {"owner_deleted_cancel_failed_at", "owner_deleted_payment_at", "owner_deleted_amount_cents"} & set(row)
    assert len(stripe.cancels) == 1                                  # the first attempt only
    assert [a["facility_id"] for a in _support(client, db)] == [barn_id]


def test_a_deleted_managers_own_plan_on_the_facility_is_never_kept_as_the_barns(client, isolated_app_database, stripe):  # noqa: F811
    """CodeRabbit on #1538. A manager could bill the facility, so the filing rule says the facility. Their OWN plan
    (an owner's, a trainer's) sitting on it, from before personal plans were filed on a person's own account, is
    still theirs: when they are deleted it is ended, and the facility keeps its own plan. Only a barn plan is the
    barn's."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": "sub_the_barns_own"}})
    buyer, _ = _member(db, barn_id, "barn_manager")
    theirs = _sub(stripe)
    db.subscriptions.insert_one({"id": theirs, "stripe_subscription_id": theirs, "barn_id": barn_id,
                                 "owner_user_id": buyer, "status": "active", "billing_provider": "stripe",
                                 "plan_tier_code": "individual_owner", "stripe_customer_id": "cus_barn"})
    _delete(db, buyer)
    replay = _paid_checkout(buyer, barn_id, theirs)
    replay["data"]["object"]["metadata"]["plan_tier_code"] = "individual_owner"
    assert client.post(WEBHOOK, json=replay).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [theirs]
    assert db.subscriptions.find_one({"stripe_subscription_id": theirs})["status"] == "canceled"
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == "sub_the_barns_own"
    # The same for one first seen now: a plan of their own that names the facility is not the barn's.
    first_seen = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, first_seen)
    event["data"]["object"]["metadata"]["plan_tier_code"] = "trainer_no_lesson"
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [theirs, first_seen]
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == "sub_the_barns_own"


@pytest.mark.parametrize("at_stripe", ["ended", "unreadable"])
def test_a_plan_with_an_unconfirmed_cancel_is_read_at_stripe_before_it_is_kept(client, isolated_app_database, stripe, at_stripe):  # noqa: F811
    """CodeRabbit on #1538. The earlier attempt to end it may have gone through with its reply lost. Before the plan
    is kept (the barn's record exists by the retry), Stripe is read: ended there, it is not kept and the barn is
    never pointed at it; unreadable, the event is retried and nothing changes."""
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    stripe.cancel_outcomes = ["raise"]
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 502
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["owner_deleted_cancel_failed_at"]
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    if at_stripe == "ended":
        stripe.subs[sid]["status"] = "canceled"            # the cancel had gone through; only its reply was lost
        assert client.post(WEBHOOK, json=event).status_code == 200
        row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
        assert row["status"] == "canceled" and "owner_deleted_cancel_failed_at" not in row
    else:
        del stripe.subs[sid]                               # Stripe cannot say
        assert client.post(WEBHOOK, json=event).status_code == 503
        row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
        assert row["status"] == "active" and row["owner_deleted_cancel_failed_at"]
        assert len(stripe.cancels) == 1                    # no second attempt to end a plan the rule would keep
    assert (db.barns.find_one({"id": barn_id}) or {}).get("subscription_id") != sid
    assert _support(client, db) == []


# --- what is still ended, as before ----------------------------------------------------------------------------------
def test_a_barn_tier_plan_with_no_barn_is_still_ended(client, isolated_app_database, stripe):  # noqa: F811
    """A barn plan bought in the buyer's own workspace, before any barn exists, has no barn to stay with."""
    db = isolated_app_database
    _plan(db)
    buyer = f"u_{uuid.uuid4().hex[:10]}"
    person = {"id": buyer, "email": f"{buyer}@example.com", "full_name": "Barn Owner", "role": "barn_owner",
              "workspace": "private", "minor_status": "adult", "signup_source": "marketplace"}
    person["barn_id"] = personal_workspace_id(person)
    db.users.insert_one(dict(person))
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, person["barn_id"], sid)).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "owner_deleted_before_payment"
    assert _support(client, db) == []


def test_a_plan_for_a_barn_its_buyer_could_not_bill_is_still_ended(client, isolated_app_database, stripe):  # noqa: F811
    """Staff never bill the barn they work in: such a plan is filed on the person's own account, so it is theirs."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    _member(db, barn_id, "barn_manager")                       # the barn has a living manager; it is not the buyer
    buyer, _ = _member(db, barn_id, "groom")
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "canceled"
    assert (db.barns.find_one({"id": barn_id}) or {}).get("subscription_id") != sid
    assert _support(client, db) == []


def test_a_plan_for_a_barn_with_no_record_is_still_ended(client, isolated_app_database, stripe):  # noqa: F811
    db = isolated_app_database
    _plan(db)
    buyer, _ = _member(db, "barn_never_made", "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, "barn_never_made", sid)).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "canceled"
    assert _support(client, db) == []
    # The same for a barn plan already stored in force on an account with no record: not "stored on a barn".
    stored = _sub(stripe)
    db.subscriptions.insert_one({"id": stored, "stripe_subscription_id": stored, "barn_id": "barn_never_made",
                                 "owner_user_id": buyer, "status": "active", "billing_provider": "stripe",
                                 "plan_tier_code": "starter_barn"})
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, "barn_never_made", stored)).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid, stored]
    assert db.subscriptions.find_one({"stripe_subscription_id": stored})["status"] == "canceled"


def test_a_plan_already_ended_is_never_kept_afterwards(client, isolated_app_database, stripe):  # noqa: F811
    """The plan was ended (the barn had no record). The barn's record then appears and the Checkout's event is
    delivered again: an ended plan is not revived, the barn is not pointed at it, and the payment stays marked."""
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 200
    ended = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert ended["status"] == "canceled" and ended["owner_deleted_payment_at"]
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    assert client.post(WEBHOOK, json={**event, "id": f"evt_{uuid.uuid4().hex[:12]}"}).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["owner_deleted_payment_at"] == ended["owner_deleted_payment_at"]
    assert (db.barns.find_one({"id": barn_id}) or {}).get("subscription_id") != sid
    assert [c["id"] for c in stripe.cancels] == [sid]            # ended once; no second cancel
    assert _support(client, db) == []


# --- the alert is read from the rows ---------------------------------------------------------------------------------
def test_support_is_told_of_a_buyer_deleted_by_any_route_and_the_alert_ends_when_the_buyer_is_a_living_manager(
        client, isolated_app_database, stripe):  # noqa: F811
    db = isolated_app_database
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    manager, headers = _member(db, barn_id, "barn_manager")
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": barn_id, "owner_user_id": buyer,
                                 "status": "active", "billing_provider": "stripe", "plan_tier_code": "starter_barn",
                                 "stripe_customer_id": "cus_barn", "created_at": "2026-10-01T00:00:00+00:00"})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": sid}})
    # A plan whose buyer is a living account is nobody's alert, and the page says nothing.
    assert _support(client, db) == [] and _me(client, headers)["account"] == {"scope": "barn"}
    # The buyer's account is deleted, by whatever route: no Stripe event is needed for support to be told.
    _delete(db, buyer)
    [alert] = _support(client, db)
    assert (alert["severity"], alert["facility_id"]) == ("warning", barn_id)
    assert _me(client, headers)["account"] == {"scope": "barn", "plan_buyer_gone": True}
    # A plan that has ended is not listed, and nor is one that Stripe does not bill (a comp carries no Stripe id).
    db.subscriptions.update_one({"id": sid}, {"$set": {"status": "canceled"}})
    assert _support(client, db) == [] and "plan_buyer_gone" not in _me(client, headers)["account"]
    db.subscriptions.update_one({"id": sid}, {"$set": {"status": "active", "billing_provider": "comped"}})
    assert _support(client, db) == [] and "plan_buyer_gone" not in _me(client, headers)["account"]
    db.subscriptions.update_one({"id": sid}, {"$set": {"billing_provider": "stripe"}})
    assert len(_support(client, db)) == 1
    # Once the plan's buyer is a living manager the alert ends by itself, and so does the page's sentence.
    db.subscriptions.update_one({"id": sid}, {"$set": {"owner_user_id": manager}})
    assert _support(client, db) == [] and _me(client, headers)["account"] == {"scope": "barn"}


def _stored_barn_plan(db, barn_id, buyer, **over):
    """A Stripe-billed barn plan in force, stored on the barn and pointed at by it, bought by this person."""
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": barn_id, "owner_user_id": buyer,
                                 "status": "active", "billing_provider": "stripe", "plan_tier_code": "starter_barn",
                                 "stripe_customer_id": "cus_barn", "created_at": "2026-10-01T00:00:00+00:00", **over})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": sid}})
    return sid


def _days_after(moment, days):
    return datetime.fromtimestamp(moment + days * 86400, timezone.utc).isoformat()


# What the webhook stores for a plan set to end (routes/subscriptions_webhook_handlers._cancel_state): the flag, and
# under Stripe's newer shape a date too. ``cancel_at`` is in days after the paid period's end (None: no date stored).
@pytest.mark.parametrize("status, cancel_at, billed_again", [
    ("active", None, False),          # the older shape: the flag alone
    ("active", 0, False),             # the newer shape: a date, the paid period's end
    ("trialing", None, False),        # a trial set to end: never billed
    ("past_due", None, True),         # its unpaid invoice is retried
    ("active", 90, True),             # a date after the paid period: the periods before it are billed
], ids=["the flag alone", "a date at the period's end", "a trial set to end", "past due", "a date after the period"])
def test_a_plan_set_to_end_with_no_further_charge_is_not_listed_as_still_billing(
        client, isolated_app_database, stripe, status, cancel_at, billed_again):  # noqa: F811
    """Lead's review of 417a8937 (B1). A manager who bought the barn's plan sets it to end at the period's end, then
    deletes their account: deletion lets that through, because the plan will not charge again
    (core.account_lifecycle.can_still_charge). The alert says "still billing a card" and the page says to contact
    support to move the plan to another card, and neither is true of it. Judged by the one rule deletion itself
    uses (``ends_without_another_charge``): a past-due plan and a plan with an end date after the paid period are
    still billed, so they are still listed."""
    db = isolated_app_database
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    _, headers = _member(db, barn_id, "barn_manager")
    now = int(time.time())      # read once: "at the period's end" must be the same second, whenever the test runs
    ending = {"status": status, "cancel_at_period_end": True, "current_period_end": _days_after(now, 20)}
    if cancel_at is not None:
        ending["cancel_at"] = _days_after(now, 20 + cancel_at)
    _stored_barn_plan(db, barn_id, buyer, **ending)
    _delete(db, buyer)
    listed, account = _support(client, db), _me(client, headers)["account"]
    if billed_again:
        assert [a["facility_id"] for a in listed] == [barn_id] and account == {"scope": "barn", "plan_buyer_gone": True}
    else:
        assert listed == [] and account == {"scope": "barn"}


def test_a_plan_that_is_not_a_barn_plan_is_never_listed_as_the_barns(client, isolated_app_database, stripe):  # noqa: F811
    """Lead's review of 417a8937 (S1). The webhook keeps only a barn plan (core.barn_plan.BARN_TIERS). A manager's
    own plan that sits on the facility, from before personal plans were filed on a person's own account, is theirs:
    it is not the kept plan the alert and the page sentence speak of. The tier alone decides it: the same row as a
    barn plan is listed."""
    db = isolated_app_database
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    _, headers = _member(db, barn_id, "barn_manager")
    sid = _stored_barn_plan(db, barn_id, buyer, plan_tier_code="individual_owner")
    _delete(db, buyer)
    assert _support(client, db) == [] and _me(client, headers)["account"] == {"scope": "barn"}
    db.subscriptions.update_one({"id": sid}, {"$set": {"plan_tier_code": "starter_barn"}})
    assert [a["facility_id"] for a in _support(client, db)] == [barn_id]
    assert _me(client, headers)["account"] == {"scope": "barn", "plan_buyer_gone": True}


def test_a_persons_own_plan_is_never_listed_as_a_barns(client, isolated_app_database, stripe):  # noqa: F811
    """A deleted person's own plan still in force (its cancel was not confirmed, say) is the other alert's."""
    db = isolated_app_database
    buyer = f"u_{uuid.uuid4().hex[:10]}"
    person = {"id": buyer, "email": f"{buyer}@example.com", "full_name": "Owner", "role": "horse_owner",
              "workspace": "private", "minor_status": "adult"}
    person["barn_id"] = personal_workspace_id(person)
    db.users.insert_one(dict(person))
    db.barns.insert_one({"id": person["barn_id"], "account_type": "individual_owner", "owner_user_id": buyer})
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": person["barn_id"],
                                 "owner_user_id": buyer, "status": "active", "billing_provider": "stripe",
                                 "plan_tier_code": "individual_owner"})
    # The same person's plan on an older own-account row, whose id is not derived from theirs, and a plan whose
    # account has no record at all: neither is a barn's. These two are BARN plans (one bought before its barn
    # existed sits on its buyer's own account), so their kind does not pass them over: only the account's record does.
    db.barns.insert_one({"id": "acct_legacy_own", "account_type": "individual_owner", "owner_user_id": buyer})
    for account in ("acct_legacy_own", "barn_with_no_record"):
        other = f"sub_{uuid.uuid4().hex[:10]}"
        db.subscriptions.insert_one({"id": other, "stripe_subscription_id": other, "barn_id": account,
                                     "owner_user_id": buyer, "status": "active", "billing_provider": "stripe",
                                     "plan_tier_code": "starter_barn"})
    _delete(db, buyer)
    assert _support(client, db) == []


def test_a_plan_on_a_persons_own_account_row_is_still_ended_whatever_its_id(client, isolated_app_database, stripe):  # noqa: F811
    """An older own-account row carries an id that is not derived from the person's: the plan filed on it is still
    theirs, not a barn's, and is ended with their account."""
    db = isolated_app_database
    _plan(db)
    buyer = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": buyer, "email": f"{buyer}@example.com", "full_name": "Owner", "role": "horse_owner",
                         "workspace": "private", "minor_status": "adult", "barn_id": "acct_legacy_own"})
    db.barns.insert_one({"id": "acct_legacy_own", "account_type": "individual_owner", "owner_user_id": buyer,
                         "stripe_customer_id": "cus_barn"})
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, "acct_legacy_own", sid)).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "canceled"
    assert _support(client, db) == []
    # A plan already stored in force on that own-account row is not "stored on a barn": it is ended as well.
    stored = _sub(stripe)
    db.subscriptions.insert_one({"id": stored, "stripe_subscription_id": stored, "barn_id": "acct_legacy_own",
                                 "owner_user_id": buyer, "status": "active", "billing_provider": "stripe",
                                 "plan_tier_code": "starter_barn"})
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, "acct_legacy_own", stored)).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid, stored]
    assert db.subscriptions.find_one({"stripe_subscription_id": stored})["status"] == "canceled"


# --- part B1 (16 Nov 2026): what part A's reviews left in the handlers ------------------------------------------------
KEPT = "billing.subscription_kept_owner_deleted"
ENDED = "billing.subscription_cancelled_owner_deleted"


@pytest.mark.parametrize("how", ["its cancel was not confirmed and it has expired since", "it is stored as expired"])
def test_a_plan_that_expired_unpaid_is_ended_not_kept(client, isolated_app_database, stripe, how):  # noqa: F811
    """Stripe has two ended states: canceled and incomplete_expired (core.barn_plan.STAYS). The keep rule read only
    the first, so a deleted buyer's barn plan that expired unpaid was kept and the barn pointed at it; and the cancel
    helper read its expiry as a cancel that failed, so Stripe was asked to retry the event for good. It is ended:
    stored with Stripe's own status, never pointed at, and not recorded as cancelled by us (we did not cancel it).
    Its Checkout was never paid, so no payment is marked for support either."""
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe, status="incomplete")
    event = _paid_checkout(buyer, barn_id, sid)
    event["data"]["object"]["payment_status"] = "unpaid"        # a plan that expires unpaid was never paid for
    if how.startswith("its cancel"):
        stripe.cancel_outcomes = ["raise"]                     # the barn has no record yet: ended, and Stripe fails
        assert client.post(WEBHOOK, json=event).status_code == 502
        assert db.subscriptions.find_one({"stripe_subscription_id": sid})["owner_deleted_cancel_failed_at"]
    else:
        db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": barn_id, "owner_user_id": buyer,
                                     "status": "incomplete_expired", "billing_provider": "stripe",
                                     "plan_tier_code": "starter_barn", "stripe_customer_id": "cus_barn"})
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    stripe.subs[sid]["status"] = "incomplete_expired"
    stripe.cancel_outcomes = ["raise"]                         # Stripe refuses to cancel what has already expired
    assert client.post(WEBHOOK, json=event).status_code == 200     # answered: nothing is left to retry
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "incomplete_expired"
    assert not {"owner_deleted_cancel_failed_at", "owner_deleted_payment_at", "owner_deleted_amount_cents"} & set(row)
    assert (db.barns.find_one({"id": barn_id}) or {}).get("subscription_id") != sid
    assert db.audit_log.count_documents({"action": {"$in": [KEPT, ENDED]}, "resource_id": sid}) == 0
    assert _support(client, db) == []


@pytest.mark.parametrize("carrier", ["checkout", "customer.subscription.created", "customer.subscription.updated"])
def test_a_plan_kept_after_an_unconfirmed_cancel_is_stored_whole(client, isolated_app_database, stripe, carrier):  # noqa: F811
    """The failed cancel leaves a row holding only who, where and a status. When the retry keeps the plan (the barn's
    record exists by then) that row was all the barn's plan had: no cycle, period, price, plan or limits until some
    later event, and the cycle never. It is completed from Stripe at the moment it is kept, and the barn is pointed
    at it with its limits, whichever of the three events it is that Stripe retries."""
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    now = int(time.time())
    period = {"current_period_start": now - 3600, "current_period_end": now + 30 * 86400}
    stripe.subs[sid].update(**period, metadata={"billing_cycle": "monthly"})
    stripe.cancel_outcomes = ["raise"]
    if carrier == "checkout":
        event = _paid_checkout(buyer, barn_id, sid)
    else:
        event = _subscription_event(carrier, buyer, barn_id, sid)
        event["data"]["object"].update(period)                 # as Stripe's own event carries them
    assert client.post(WEBHOOK, json=event).status_code == 502
    half = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert "current_period_end" not in half and "entitlements_snapshot" not in half       # what the failure left
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["status"], row["barn_id"], row["owner_user_id"], row["plan_tier_code"]) == ("active", barn_id, buyer, "starter_barn")
    assert (row["billing_cycle"], row["stripe_price_id"], row["plan_id"]) == ("monthly", "price_starter", "starter_barn")
    assert row["current_period_start"] == datetime.fromtimestamp(now - 3600, timezone.utc).isoformat()
    assert row["current_period_end"] == datetime.fromtimestamp(now + 30 * 86400, timezone.utc).isoformat()
    assert (row["cancel_at_period_end"], row["trial_end"], row["entitlements_snapshot"]) == (False, None, {"horses": 10})
    assert not {"owner_deleted_cancel_failed_at", "owner_deleted_payment_at", "owner_deleted_amount_cents"} & set(row)
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})


@pytest.mark.parametrize("pointed, moves", [
    ("a living buyer's plan in force", False),
    ("a living buyer's plan with no status stored", False),        # read as in force, as the alerts read it
    ("a store plan in force, whoever its row names", False),       # only the store can end it: never displaced
    ("support's comp", True),                                       # any paid source may replace a comp, as for a living buyer
    ("the barn's free row", True),                                  # nor is a free row a plan to protect
    ("a row with a Stripe customer but no Stripe plan", True),      # no plan is behind it: nothing to protect
    ("a plan that has ended", True),
    ("a plan whose own buyer is deleted too", True)])
def test_a_kept_plan_does_not_take_the_pointer_from_a_living_buyers_plan(
        client, isolated_app_database, stripe, pointed, moves):  # noqa: F811
    """A living manager bought the barn a plan while the departed buyer's Checkout was still open. That session is
    then paid, and its plan is kept. It is stored and support is told; but the barn goes on pointing at the plan it
    has, with that plan's limits. The same for a store plan in force. Everything else is replaced, as a living
    buyer's paid plan would replace it (core.store_subscriptions.active_source_conflict: manual, comped and free
    rows never conflict, any source may replace them): a comp, the free tier, a plan that has ended, and a Stripe
    plan whose own buyer is deleted too."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    other, _ = _member(db, barn_id, "barn_manager")
    theirs = _stored_barn_plan(db, barn_id, other)
    if pointed == "a plan that has ended":
        db.subscriptions.update_one({"id": theirs}, {"$set": {"status": "canceled"}})
    elif pointed == "a plan whose own buyer is deleted too":
        _delete(db, other)
    elif pointed == "a living buyer's plan with no status stored":
        db.subscriptions.update_one({"id": theirs}, {"$unset": {"status": ""}})
    elif pointed == "support's comp":
        db.subscriptions.delete_one({"id": theirs})
        theirs = f"comp_{barn_id}"
        db.subscriptions.insert_one({"id": theirs, "barn_id": barn_id, "owner_user_id": other, "status": "active",
                                     "billing_provider": "comped", "plan_tier_code": "starter_barn"})
    elif pointed == "a store plan in force, whoever its row names":
        db.subscriptions.delete_one({"id": theirs})
        theirs = f"store_{barn_id}"                             # bought in the app by the person who has since left
        db.subscriptions.insert_one({"id": theirs, "barn_id": barn_id, "owner_user_id": buyer, "status": "active",
                                     "billing_provider": "apple", "plan_tier_code": "starter_barn"})
    elif pointed == "a row with a Stripe customer but no Stripe plan":
        # Not a row today's code writes for a barn to point at: a shape older code or a hand edit could have left.
        # A provider is inferred as Stripe from a customer id alone (core.store_subscriptions.subscription_provider).
        db.subscriptions.delete_one({"id": theirs})
        theirs = f"legacy_{barn_id}"
        db.subscriptions.insert_one({"id": theirs, "barn_id": barn_id, "owner_user_id": other, "status": "active",
                                     "stripe_customer_id": "cus_barn", "plan_tier_code": "free"})
    elif pointed == "the barn's free row":
        db.subscriptions.delete_one({"id": theirs})
        theirs = f"free_{barn_id}"                              # as routes/subscriptions.py finalises the free tier
        db.subscriptions.insert_one({"id": theirs, "barn_id": barn_id, "owner_user_id": other, "status": "active",
                                     "stripe_subscription_id": None, "plan_tier_code": "free", "amount_cents": 0})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": theirs, "subscription_entitlements": {"horses": 25}}})
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    kept = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (kept["status"], kept["barn_id"]) == ("active", barn_id) and stripe.cancels == []      # kept either way
    barn = db.barns.find_one({"id": barn_id})
    if moves:
        assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    else:
        assert (barn["subscription_id"], barn["subscription_entitlements"]) == (theirs, {"horses": 25})
        # A replay of the same event, and the plan's own first event, leave the pointer where it is too.
        assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
        created = _subscription_event("customer.subscription.created", buyer, barn_id, sid)
        assert client.post(WEBHOOK, json=created).status_code == 200
        assert db.barns.find_one({"id": barn_id})["subscription_id"] == theirs
    assert barn_id in [a["facility_id"] for a in _support(client, db)]       # support is told of the departed buyer's plan


def test_keeping_a_plan_is_audited_once(client, isolated_app_database, stripe):  # noqa: F811
    """Ending a deleted owner's plan writes an audit row; keeping one wrote nothing. The keep is recorded when the
    plan is first judged kept: who the departed buyer is and which barn keeps it. A replay and a renewal add none."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 200
    [kept] = list(db.audit_log.find({"action": KEPT, "resource_id": sid}))
    assert (kept["barn_id"], kept["resource_type"], kept["outcome"]) == (barn_id, "subscription", "success")
    assert kept["metadata"] == {"owner_user_id": buyer, "plan_tier_code": "starter_barn", "stripe_cancel": False}
    # Delivered again under a new event id (the same id is answered without running the handler at all).
    assert client.post(WEBHOOK, json={**event, "id": f"evt_{uuid.uuid4().hex[:12]}"}).status_code == 200
    renewal = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, created_ago=86400)
    assert client.post(WEBHOOK, json=renewal).status_code == 200
    assert db.audit_log.count_documents({"action": KEPT, "resource_id": sid}) == 1
    assert db.audit_log.count_documents({"action": ENDED, "resource_id": sid}) == 0


def test_a_keep_that_is_retried_is_still_audited_once(client, isolated_app_database, stripe, monkeypatch):  # noqa: F811
    """The event that first keeps the plan can fail after the keep and before the row is stored, and Stripe delivers
    it again: the plan is judged for the first time twice. One audit row all the same."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, sid)
    real = handlers._resolve_plan_for_snapshot

    async def fails_once(*args, **kwargs):
        monkeypatch.setattr(handlers, "_resolve_plan_for_snapshot", real)
        raise RuntimeError("the database blinked")
    monkeypatch.setattr(handlers, "_resolve_plan_for_snapshot", fails_once)
    assert client.post(WEBHOOK, json=event).status_code >= 500           # kept, audited, then the handler failed
    assert db.subscriptions.find_one({"stripe_subscription_id": sid}) is None
    assert db.audit_log.count_documents({"action": KEPT, "resource_id": sid}) == 1
    assert client.post(WEBHOOK, json=event).status_code == 200           # Stripe's redelivery
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "active"
    assert db.audit_log.count_documents({"action": KEPT, "resource_id": sid}) == 1


@pytest.mark.parametrize("kind", ["customer.subscription.created", "customer.subscription.updated"])
def test_a_kept_plans_first_subscription_event_does_not_take_the_pointer_either(
        client, isolated_app_database, stripe, kind):  # noqa: F811
    """Stripe does not order its events: the departed buyer's plan can first be seen through a subscription event,
    with no row yet. It is kept and stored, and the barn goes on pointing at the living buyer's plan in force."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    other, _ = _member(db, barn_id, "barn_manager")
    theirs = _stored_barn_plan(db, barn_id, other)
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_entitlements": {"horses": 25}}})
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_subscription_event(kind, buyer, barn_id, sid)).status_code == 200
    kept = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (kept["status"], kept["barn_id"], kept["owner_user_id"]) == ("active", barn_id, buyer) and stripe.cancels == []
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (theirs, {"horses": 25})



# --- the fourth review (a fresh money review of the whole change, and CodeRabbit on #1557; 17 Nov 2026) --------------

@pytest.mark.parametrize("kind", ["customer.subscription.created", "customer.subscription.updated"])
def test_a_delayed_event_never_rewrites_a_plan_stored_as_expired(client, isolated_app_database, stripe, kind):  # noqa: F811
    """Stripe does not order its events. A deleted buyer's plan that expired unpaid is stored as ended; then the
    plan's own earlier event arrives, from before the account was deleted, when it still awaited payment. The two
    "already ended" guards read only cancelled, so that stale event rewrote the ended row as awaiting payment, and
    the created handler pointed the barn at it with a paid plan's limits. An expired plan stays ended, as a
    cancelled one does: the row is not rewritten, the barn is not pointed at it, and Stripe is not asked anything."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe, status="incomplete_expired")
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": barn_id, "owner_user_id": buyer,
                                 "status": "incomplete_expired", "billing_provider": "stripe",
                                 "plan_tier_code": "starter_barn", "stripe_customer_id": "cus_barn"})
    stale = _subscription_event(kind, buyer, barn_id, sid, status="incomplete", created_ago=7200)   # before the deletion
    assert client.post(WEBHOOK, json=stale).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "incomplete_expired"
    barn = db.barns.find_one({"id": barn_id})
    assert barn.get("subscription_id") != sid and "subscription_entitlements" not in barn
    assert stripe.cancels == []


@pytest.mark.parametrize("fails_at", ["the pointer question", "the audit row"])
def test_a_keep_interrupted_part_way_is_finished_by_the_retry(
        client, isolated_app_database, stripe, monkeypatch, fails_at):  # noqa: F811
    """A plan kept after an unconfirmed cancel is completed, the barn is pointed at it, and the keep is audited. The
    "cancel failed" mark on its row is what sends a retried event back to do that. It was cleared FIRST, so a failure
    after it left the plan billing, the barn pointed at nothing and no audit row, and the retry found a whole,
    unmarked row and did none of it (on a subscription.updated event nothing else points a barn). The mark is
    cleared last: after the pointing, and after the audit row too."""
    from core import audit
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    stripe.cancel_outcomes = ["raise"]                         # the barn has no record yet: ended, and Stripe fails
    event = _subscription_event("customer.subscription.updated", buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 502
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["owner_deleted_cancel_failed_at"]
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    module, name = (handlers, "_kept_plan_takes_pointer") if fails_at == "the pointer question" else (audit, "record")
    real = getattr(module, name)

    async def fails_once(*args, **kwargs):
        monkeypatch.setattr(module, name, real)
        raise RuntimeError("the database blinked")
    monkeypatch.setattr(module, name, fails_once)
    assert client.post(WEBHOOK, json=event).status_code >= 500           # kept, then failed part way
    pointed = db.barns.find_one({"id": barn_id}).get("subscription_id") == sid
    assert pointed is (fails_at == "the audit row")                      # the barn is pointed before the audit row
    assert db.audit_log.count_documents({"action": KEPT, "resource_id": sid}) == 0
    assert client.post(WEBHOOK, json=event).status_code == 200           # Stripe's redelivery
    barn = db.barns.find_one({"id": barn_id})
    assert (barn.get("subscription_id"), barn.get("subscription_entitlements")) == (sid, {"horses": 10})
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "active" and "owner_deleted_cancel_failed_at" not in row
    assert db.audit_log.count_documents({"action": KEPT, "resource_id": sid}) == 1


def test_a_kept_plan_that_takes_the_pointer_at_a_replay_brings_its_limits(client, isolated_app_database, stripe):  # noqa: F811
    """A kept plan is stored while a living buyer's plan holds the barn's pointer. That plan then ends, and its own
    last event leaves the barn pointed at nothing, on the free limits. If the kept plan's Checkout event is then
    delivered again, the replay branch points the barn at the kept plan: it must bring that plan's limits, or the
    barn is on a paid plan with the free tier's limits. (A living buyer's replay is as it was.)"""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    other, _ = _member(db, barn_id, "barn_manager")
    theirs = _stored_barn_plan(db, barn_id, other)
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_entitlements": {"horses": 25}}})
    _delete(db, buyer)
    sid = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == theirs          # kept, and the pointer left alone
    # The living buyer's plan ends: what its last event leaves (_mirror_inactive_subscription_to_barn).
    db.subscriptions.update_one({"id": theirs}, {"$set": {"status": "canceled"}})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "subscription_entitlements": {"horses": 1}}})
    assert client.post(WEBHOOK, json={**event, "id": f"evt_{uuid.uuid4().hex[:12]}"}).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})


def test_a_plan_kept_after_an_unconfirmed_cancel_leaves_the_pointer_with_a_living_buyers_plan(
        client, isolated_app_database, stripe):  # noqa: F811
    """The keep that completes a row left by an unconfirmed cancel points the barn itself. It asks the same question
    as every other place that does: by the time the event is retried a living manager may have bought the barn a
    plan, and the barn stays on it. The kept plan is completed and stored all the same."""
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe)
    stripe.cancel_outcomes = ["raise"]
    event = _subscription_event("customer.subscription.updated", buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 502
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    other, _ = _member(db, barn_id, "barn_manager")
    theirs = _stored_barn_plan(db, barn_id, other)
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_entitlements": {"horses": 25}}})
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["status"], row["entitlements_snapshot"]) == ("active", {"horses": 10})
    assert "owner_deleted_cancel_failed_at" not in row
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (theirs, {"horses": 25})


def test_a_living_buyers_checkout_replay_repairs_the_pointer_and_leaves_the_limits(client, isolated_app_database, stripe):  # noqa: F811
    """What the replay branch did before this change, pinned: for a buyer whose account is not deleted it repairs the
    barn's pointer and writes no limits. Only a kept plan brings its limits there."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    sid = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, sid)
    assert client.post(WEBHOOK, json=event).status_code == 200
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "subscription_entitlements": {"horses": 99}}})
    assert client.post(WEBHOOK, json={**event, "id": f"evt_{uuid.uuid4().hex[:12]}"}).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 99})


# --- a kept plan that was denied the pointer takes it once the rule allows (lead's ruling, 17 Nov 2026) --------------

def _kept_beside_a_living_buyers_plan(client, db, stripe):  # noqa: F811
    """A barn pointed at a living manager's plan in force (limits of 25 horses), and a departed buyer's kept plan
    stored beside it, denied the pointer. Returns the barn, the departed buyer, the kept plan and the living one."""
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    other, _ = _member(db, barn_id, "barn_manager")
    theirs = _stored_barn_plan(db, barn_id, other)
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_entitlements": {"horses": 25}}})
    _delete(db, buyer)
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    assert db.barns.find_one({"id": barn_id})["subscription_id"] == theirs
    return barn_id, buyer, sid, theirs


def _the_living_buyers_plan_ends(db, barn_id, theirs):
    """What that plan's own last event leaves (_mirror_inactive_subscription_to_barn): no pointer, the free limits."""
    db.subscriptions.update_one({"id": theirs}, {"$set": {"status": "canceled"}})
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "subscription_entitlements": {"horses": 1}}})


def test_a_kept_plan_denied_the_pointer_takes_it_at_its_next_update_once_the_other_plan_has_ended(
        client, isolated_app_database, stripe):  # noqa: F811
    """The money review of 621ae2d0: a kept plan that was rightly denied the barn's pointer never got it. When the
    living buyer's plan ended the barn dropped to the free limits with no pointer, the departed buyer's card went on
    being billed, the barn read as unpaid, and its managers could not buy (a plan was in force on the account).
    Nothing repaired it: a renewal never pointed a barn. Now the kept plan's own next update takes the pointer, with
    its limits, once the rule allows; while the living buyer's plan is in force its updates change nothing."""
    db = isolated_app_database
    barn_id, buyer, sid, theirs = _kept_beside_a_living_buyers_plan(client, db, stripe)
    renewal = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, created_ago=86400)
    assert client.post(WEBHOOK, json=renewal).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (theirs, {"horses": 25})   # no change
    _the_living_buyers_plan_ends(db, barn_id, theirs)
    renewal = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, created_ago=86400)
    assert client.post(WEBHOOK, json=renewal).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    assert stripe.cancels == []


@pytest.mark.parametrize("status, takes", [("active", True), ("trialing", True), ("past_due", True),
                                           ("unpaid", False), ("paused", False), ("incomplete", False)])
def test_only_a_kept_plan_in_force_takes_a_free_pointer_at_its_update(client, isolated_app_database, stripe, status, takes):  # noqa: F811
    """The pointer goes to a kept plan the barn is being billed for and may use: active, on trial, or past due. A
    kept plan that is unpaid, paused or still awaiting its first payment gives the barn nothing to stand on."""
    db = isolated_app_database
    barn_id, buyer, sid, theirs = _kept_beside_a_living_buyers_plan(client, db, stripe)
    _the_living_buyers_plan_ends(db, barn_id, theirs)
    update = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, status=status, created_ago=86400)
    assert client.post(WEBHOOK, json=update).status_code == 200
    assert (db.barns.find_one({"id": barn_id})["subscription_id"] == sid) is takes


def test_a_deleted_persons_own_plan_on_the_facility_never_takes_the_pointer_at_its_update(
        client, isolated_app_database, stripe):  # noqa: F811
    """Only a BARN plan is the barn's. A departed manager's own plan that sits on the facility (from before personal
    plans were filed on a person's own account) is still theirs: its updates never point the facility at it."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    own = _sub(stripe)
    db.subscriptions.insert_one({"id": own, "stripe_subscription_id": own, "barn_id": barn_id, "owner_user_id": buyer,
                                 "status": "active", "billing_provider": "stripe", "plan_tier_code": "individual_owner",
                                 "stripe_customer_id": "cus_barn", "stripe_price_id": "price_owner"})
    _delete(db, buyer)
    update = _subscription_event("customer.subscription.updated", buyer, barn_id, own, created_ago=86400,
                                 tier="individual_owner")
    # The plan's own price, as stored: this update changes no price. (With a barn price on it the plan would read as
    # a barn's: the known limit of a personal plan switched to a barn price at Stripe.)
    update["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_owner"
    assert client.post(WEBHOOK, json=update).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": own})["status"] == "active" and stripe.cancels == []
    assert db.barns.find_one({"id": barn_id}).get("subscription_id") is None


def test_a_living_buyers_plan_never_takes_a_free_pointer_at_its_update(client, isolated_app_database, stripe):  # noqa: F811
    """No change for a buyer whose account is not deleted: an update of their plan does not point a barn, as before
    (their Checkout and first subscription events do)."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    sid = _stored_barn_plan(db, barn_id, buyer)
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active",
                        "items": {"data": [{"price": {"id": "price_starter", "unit_amount": 6999}}]}}
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "subscription_entitlements": {"horses": 1}}})
    update = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, created_ago=86400)
    assert client.post(WEBHOOK, json=update).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (None, {"horses": 1})


def test_a_kept_row_with_no_limits_stored_takes_the_pointer_at_a_replay_and_writes_none(
        client, isolated_app_database, stripe):  # noqa: F811
    """Every kept row the handlers write carries its limits. One that does not (an older shape, or a hand edit) still
    takes the pointer at a Checkout replay; the barn's limits are left as they are, and the event is answered."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    sid = _stored_barn_plan(db, barn_id, buyer)                         # no entitlements_snapshot on this row
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active",
                        "items": {"data": [{"price": {"id": "price_starter", "unit_amount": 6999}}]}}
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "subscription_entitlements": {"horses": 1}}})
    _delete(db, buyer)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 1})


@pytest.mark.parametrize("price, limits_after", [("price_made_by_hand", {"horses": 1}), ("price_starter", {"horses": 10})])
def test_a_kept_row_with_no_limits_stored_takes_a_free_pointer_at_its_update_and_writes_none(
        client, isolated_app_database, stripe, price, limits_after):  # noqa: F811
    """The same row at its own update: the pointer, and the barn's limits left as they are, where the row has none
    to give. That is a row whose price the catalog does not know (one made by hand at Stripe). A row whose price
    the catalog knows is first given that plan's limits (the price step's repair, the lead's ruling of 18 Nov
    2026), so the barn takes those with the pointer. (The row carries the price the event reports: an update that
    reports another price refreshes the limits from the plan, as it does for any plan the barn points at.)"""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    sid = _stored_barn_plan(db, barn_id, buyer, stripe_price_id=price)              # no entitlements_snapshot on it
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active",
                        "items": {"data": [{"price": {"id": price, "unit_amount": 6999}}]}}
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "subscription_entitlements": {"horses": 1}}})
    _delete(db, buyer)
    update = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, created_ago=86400)
    update["data"]["object"]["items"]["data"][0]["price"]["id"] = price
    assert client.post(WEBHOOK, json=update).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, limits_after)


def test_a_plan_kept_on_a_retried_update_while_it_awaits_payment_is_pointed_at_like_on_the_other_events(
        client, isolated_app_database, stripe):  # noqa: F811
    """Where the keep's own pointing is the only one. A plan kept after an unconfirmed cancel is pointed at by the
    keep itself. On a Checkout or a first subscription event the handler would point the barn anyway, and on an
    update of a PAYING plan the free-pointer rule would. A plan still awaiting its first payment, kept on a retried
    update, has only the keep: without it the barn would be pointed on two of the three events and not on the third.
    (A mutant that removed the keep's pointing survived until this test: the paying case hid it.)"""
    db = isolated_app_database
    _plan(db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(db, barn_id, "barn_manager")
    _delete(db, buyer)
    sid = _sub(stripe, status="incomplete")
    stripe.cancel_outcomes = ["raise"]                         # the barn has no record yet: ended, and Stripe fails
    event = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, status="incomplete")
    assert client.post(WEBHOOK, json=event).status_code == 502
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["owner_deleted_cancel_failed_at"]
    db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}}, upsert=True)
    assert client.post(WEBHOOK, json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "incomplete" and "owner_deleted_cancel_failed_at" not in row
    barn = db.barns.find_one({"id": barn_id})
    assert (barn.get("subscription_id"), barn.get("subscription_entitlements")) == (sid, {"horses": 10})


@pytest.mark.parametrize("switched_to, limits, takes", [
    ("individual_owner", {"horses": 2}, False),      # a person's own plan now: never the barn's
    ("advanced_barn", {"horses": 40}, True)])        # still a barn plan: the pointer, with the new plan's limits
def test_a_kept_plan_whose_price_changes_in_the_same_update_is_judged_by_its_new_kind(
        client, isolated_app_database, stripe, switched_to, limits, takes):  # noqa: F811
    """CodeRabbit on #1557. The update that would hand a kept plan the free pointer can also carry a new price. The
    pointer question was asked of the row as stored BEFORE the new plan kind was saved, so a kept barn plan switched
    to a person's own price was pointed at as the barn's, and the barn then took that personal plan's limits. The
    new kind is saved first, then the question is asked, then the limits are refreshed."""
    db = isolated_app_database
    barn_id, buyer, sid, theirs = _kept_beside_a_living_buyers_plan(client, db, stripe)
    db.plans.update_one({"tier_code": switched_to},
                        {"$set": {"tier_code": switched_to, "active": True, "stripe_price_id_monthly": "price_switched",
                                  "feature_limits": limits}}, upsert=True)
    _the_living_buyers_plan_ends(db, barn_id, theirs)
    update = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, created_ago=86400)
    update["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_switched"
    assert client.post(WEBHOOK, json=update).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["plan_tier_code"] == switched_to
    barn = db.barns.find_one({"id": barn_id})
    if takes:
        assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, limits)
    else:
        assert (barn["subscription_id"], barn["subscription_entitlements"]) == (None, {"horses": 1})


def test_a_failure_as_the_pointer_is_taken_does_not_lose_a_price_changes_limits(
        client, isolated_app_database, stripe, monkeypatch):  # noqa: F811
    """CodeRabbit on #1557. The pointer question sat between storing a price change's new plan kind and refreshing
    its limits. A failure there left the new kind stored with the old limits; the retried event saw no price change
    (the price is stored first), refreshed nothing, and pointed the barn with the old plan's limits. The limits are
    refreshed first, as they always were, and the pointer question comes after: a retry points with what is stored."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    barn_id, buyer, sid, theirs = _kept_beside_a_living_buyers_plan(client, db, stripe)
    db.plans.update_one({"tier_code": "advanced_barn"},
                        {"$set": {"tier_code": "advanced_barn", "active": True, "stripe_price_id_monthly": "price_switched",
                                  "feature_limits": {"horses": 40}}}, upsert=True)
    _the_living_buyers_plan_ends(db, barn_id, theirs)
    update = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, created_ago=86400)
    update["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_switched"
    real = handlers._kept_plan_takes_a_free_pointer

    async def fails_once(*args, **kwargs):
        monkeypatch.setattr(handlers, "_kept_plan_takes_a_free_pointer", real)
        raise RuntimeError("the database blinked")
    monkeypatch.setattr(handlers, "_kept_plan_takes_a_free_pointer", fails_once)
    assert client.post(WEBHOOK, json=update).status_code >= 500
    assert db.barns.find_one({"id": barn_id}).get("subscription_id") is None
    assert client.post(WEBHOOK, json=update).status_code == 200           # Stripe's redelivery
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert (row["plan_tier_code"], row["entitlements_snapshot"]) == ("advanced_barn", {"horses": 40})
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 40})
