"""A Checkout session opened before an account is deleted and paid after it must never bill a deleted owner (lead,
12 Nov 2026; a promotion 78 prerequisite).
- The person's own deletion expires every open Checkout session on their personal customer before it reads their
  plans; a session that will not expire, or that Stripe cannot list, refuses the deletion.
- Another person's deletion refuses while a session is open: another person never changes someone's billing.
- If one is paid anyway, the checkout-completed webhook cancels the plan at once (no proration, no invoice), records
  why, and raises a support alert; the payment is left for support (refunding is the founder's call). A cancel Stripe
  does not confirm marks the row for support and the event is retried.
- Without a usable Stripe key the refusal sends the person to support, since retrying cannot fix it.
The real app over a real MongoDB; Stripe is a fake that keeps its own state.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
import uuid

import pytest

from _signup_fixtures import signup_fields
from core.auth import create_token, hash_pwd
from core.billing_workspace import personal_workspace_id
from privileged_session_support import establish_privileged_session


class _Missing(Exception):
    code, http_status = "resource_missing", 404


class _Stripe:
    """Stripe's subscriptions and Checkout sessions as Stripe holds them, with every call logged in order.
    ``cancel_outcomes`` answers each cancel in turn: "ok"; "raise" (fails, nothing changed); "lost" (cancelled with the
    call's comment, but the reply was lost); "already" (someone else had already cancelled it, so the call errors);
    "not_cancelled" (answers, but the plan is still active). ``items`` are pending invoice items by id."""

    def __init__(self):
        self.subs, self.sessions, self.items = {}, {}, {}
        self.calls, self.cancels, self.expires, self.retrieves, self.item_deletes = [], [], [], [], []
        self.expire_refuses = self.list_fails = self.item_delete_refuses = False
        self.items_vanish, self.items_refuse = set(), set()   # item ids: gone at delete time (404) / not deleted
        self.cancel_outcomes, self.missing_customers, self.page_size = [], set(), 100
        stripe = self

        def page(rows, params):
            rows = sorted(rows, key=lambda r: r["id"])
            if params.get("starting_after"):
                rows = rows[[r["id"] for r in rows].index(params["starting_after"]) + 1:]
            return {"data": rows[:stripe.page_size], "has_more": len(rows) > stripe.page_size}

        class _Subs:
            def list(self, params=None, options=None):
                stripe.calls.append("subscriptions.list")
                if params["customer"] in stripe.missing_customers:
                    raise _Missing("No such customer")
                return page([dict(s) for s in stripe.subs.values() if s["customer"] == params["customer"]], params)

            def retrieve(self, sid, params=None, options=None):
                stripe.calls.append("subscriptions.retrieve")
                stripe.retrieves.append(sid)
                if sid not in stripe.subs:
                    raise _Missing("No such subscription")
                return dict(stripe.subs[sid])

            def cancel(self, sid, params=None, options=None):
                stripe.calls.append("subscriptions.cancel")
                stripe.cancels.append({"id": sid, "params": params, "options": options})
                outcome = stripe.cancel_outcomes.pop(0) if stripe.cancel_outcomes else "ok"
                sub = stripe.subs.setdefault(sid, {"id": sid, "customer": "cus_x", "status": "active"})
                if outcome == "raise":
                    raise RuntimeError("connection reset")
                if outcome == "lost":
                    sub.update(status="canceled", canceled_at=int(time.time()),
                               cancellation_details=dict((params or {}).get("cancellation_details") or {}))
                    raise RuntimeError("connection reset after the cancel")
                if outcome == "already":
                    sub.update(status="canceled", canceled_at=int(time.time()) - 600, ended_at=int(time.time()) - 600)
                    raise RuntimeError("This subscription is already canceled")
                if outcome == "not_cancelled":
                    return {"id": sid, "status": "active"}
                sub.update(status="canceled", canceled_at=int(time.time()),
                           cancellation_details=dict((params or {}).get("cancellation_details") or {}))
                return dict(sub)

        class _Sessions:
            def list(self, params=None, options=None):
                stripe.calls.append("sessions.list")
                if stripe.list_fails:
                    raise RuntimeError("Stripe unreachable")
                if params["customer"] in stripe.missing_customers:
                    raise _Missing("No such customer")
                return page([dict(s) for s in stripe.sessions.values()
                             if s["customer"] == params["customer"] and s["status"] == params["status"]], params)

            def expire(self, sid, params=None, options=None):
                stripe.calls.append("sessions.expire")
                stripe.expires.append({"id": sid, "options": options})
                if not stripe.expire_refuses:
                    stripe.sessions[sid]["status"] = "expired"
                return dict(stripe.sessions[sid])

        class _Items:
            def list(self, params=None, options=None):
                stripe.calls.append("invoice_items.list")
                if params["customer"] in stripe.missing_customers:
                    raise _Missing("No such customer")
                return {"data": [dict(i) for i in stripe.items.values()
                                 if i["customer"] == params["customer"] and params.get("pending")][:params["limit"]],
                        "has_more": False}

            def delete(self, iid, params=None, options=None):
                stripe.calls.append("invoice_items.delete")
                stripe.item_deletes.append(iid)
                if iid in stripe.items_vanish:
                    stripe.items.pop(iid, None)
                    raise _Missing("No such invoiceitem")
                if stripe.item_delete_refuses or iid in stripe.items_refuse:
                    return {"id": iid, "deleted": False}
                stripe.items.pop(iid, None)
                return {"id": iid, "deleted": True}

        self.v1 = type("V1", (), {"subscriptions": _Subs(), "checkout": type("C", (), {"sessions": _Sessions()})(),
                                  "invoice_items": _Items()})()


@pytest.fixture
def stripe(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_checkout_after_deletion")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    fake = _Stripe()
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: fake)
    monkeypatch.setattr("routes.subscriptions_webhook_handlers.stripe_client", lambda *a, **k: fake)
    return fake


def _owner(client, db, customer="cus_personal"):
    r = client.post("/api/auth/signup", json={"email": f"co_{uuid.uuid4().hex[:10]}@example.com",
                                              "password": "securepass1", "full_name": "Cal Checkout",
                                              "role": "horse_owner", "tier": "individual_owner",
                                              **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    user = r.json()["user"]
    if customer:
        db.barns.update_one({"id": personal_workspace_id(user)}, {"$set": {"stripe_customer_id": customer}},
                            upsert=True)
    return user, {"Authorization": f"Bearer {r.json()['token']}"}


def _open_session(stripe, customer="cus_personal"):
    sid = f"cs_{uuid.uuid4().hex[:10]}"
    stripe.sessions[sid] = {"id": sid, "customer": customer, "status": "open"}
    return sid


def _deleted(db, user):
    return db.users.find_one({"id": user["id"]}, {"_id": 0, "account_status": 1}).get("account_status") == "deleted"


# --- at deletion -----------------------------------------------------------------------------------------------------

def test_the_persons_own_deletion_expires_every_open_checkout_first(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    sessions = [_open_session(stripe), _open_session(stripe)]
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 200, r.text
    assert sorted(e["id"] for e in stripe.expires) == sorted(sessions)
    assert all(e["options"] == {"idempotency_key": f"account-delete-expire:{user['id']}:{e['id']}"}
               for e in stripe.expires)
    assert {stripe.sessions[s]["status"] for s in sessions} == {"expired"} and _deleted(db, user)


def test_a_checkout_that_will_not_expire_stops_the_deletion(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    _open_session(stripe)
    stripe.expire_refuses = True
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unconfirmed"
    assert not _deleted(db, user)


def test_checkouts_stripe_cannot_list_stop_the_deletion(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    stripe.list_fails = True
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unconfirmed"
    assert not _deleted(db, user)


def test_the_page_check_reports_but_never_expires(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    _open_session(stripe)
    assert client.get("/api/account/deletion-check", headers=headers).json()["decision"] == "allow"
    assert stripe.expires == []


def test_another_persons_deletion_refuses_while_a_checkout_is_open(client, isolated_app_database, stripe):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    ids = {}
    for key, role in (("admin", "admin"), ("member", "horse_owner")):
        uid = f"{key}_{uuid.uuid4().hex[:8]}"
        db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": key, "role": role,
                             "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True,
                             "account_status": "active"})
        ids[key] = uid
    db.barns.update_one({"id": personal_workspace_id({"id": ids["member"]})},
                        {"$set": {"stripe_customer_id": "cus_member"}}, upsert=True)
    _open_session(stripe, customer="cus_member")
    admin = {"Authorization": f"Bearer {create_token(ids['admin'], 'admin', barn_id)}"}
    r = client.post(f"/api/account/{ids['member']}/delete", headers=admin, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "checkout_in_progress"
    assert "The account holder must finish or abandon it first" in r.json()["detail"]["message"]
    assert stripe.expires == []


# --- the two refusals the lead asked to pin -----------------------------------------------------------------------------

@pytest.mark.parametrize("key", [None, "pk_live_only", "not-a-key"])
def test_without_a_usable_key_a_customer_on_the_workspace_sends_the_person_to_support(
        client, isolated_app_database, stripe, monkeypatch, key):
    db = isolated_app_database
    user, headers = _owner(client, db)               # only a customer id, no subscription rows
    if key is None:
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    else:
        monkeypatch.setenv("STRIPE_API_KEY", key)
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unresolved"
    assert "Email support@equine-sync.com" in r.json()["detail"]["message"]
    assert "try again" not in r.json()["detail"]["message"].lower()
    assert not _deleted(db, user)


def test_under_a_live_key_a_missing_plan_with_no_recorded_mode_refuses(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client, db, customer=None)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "stripe_customer_id": "cus_old",
                                 "owner_user_id": user["id"], "barn_id": personal_workspace_id(user),
                                 "status": "active", "cancel_at_period_end": False})   # no provider_livemode
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    db.barns.update_one({"id": personal_workspace_id(user)}, {"$set": {"stripe_customer_id": "cus_old"}}, upsert=True)
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unresolved"
    assert sid in stripe.retrieves and not _deleted(db, user)


# --- paid after deletion ------------------------------------------------------------------------------------------------

def _completed(user, sid, amount=4900, *, opened=None, paid=None):
    """checkout.session.completed: the session opened at ``opened``, the event (the payment) at ``paid``."""
    return {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "checkout.session.completed", "created": paid or int(time.time()),
            "data": {"object": {"id": f"cs_{uuid.uuid4().hex[:8]}", "mode": "subscription", "subscription": sid,
                                "customer": "cus_personal", "amount_total": amount, "created": opened or int(time.time()),
                                "metadata": {"barn_id": personal_workspace_id(user), "owner_user_id": user["id"],
                                             "plan_tier_code": "individual_owner", "billing_cycle": "monthly"}}}}


def _deleted_owner(client, db, deleted_at="2026-01-01T00:00:00+00:00"):
    """Deleted at deleted_at: a session started now was paid after the deletion."""
    user, headers = _owner(client, db)
    db.users.update_one({"id": user["id"]}, {"$set": {"account_status": "deleted", "deleted_at": deleted_at}})
    return user


def test_a_plan_paid_after_its_owner_was_deleted_is_cancelled_recorded_and_alerted(client, isolated_app_database, stripe):
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    r = client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid))
    assert r.status_code == 200, r.text
    [call] = stripe.cancels
    assert call["params"]["invoice_now"] is False and call["params"]["prorate"] is False
    assert call["options"] is None        # a cancel is a DELETE: Stripe ignores idempotency keys there
    assert call["params"]["cancellation_details"] == {"comment": "The owner's account was deleted"}
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "owner_deleted_before_payment"
    assert row["owner_deleted_amount_cents"] == 4900 and row["owner_deleted_payment_at"]
    assert "owner_deleted_cancel_failed_at" not in row
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"})["refs"]["reason"] == \
        "owner_deleted_before_payment"
    assert db.audit_log.find_one({"action": "billing.subscription_cancelled_owner_deleted", "resource_id": sid})
    # The barn's plan pointer is never moved to it.
    barn = db.barns.find_one({"id": personal_workspace_id(user)}, {"_id": 0, "subscription_id": 1}) or {}
    assert barn.get("subscription_id") != sid
    # Support sees it (billing scope).
    admin_id = f"plat_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)
    alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
    items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
    mine = [a for a in items if a["key"] == "deleted_owner_payment"]
    assert len(mine) >= 1 and {a["severity"] for a in mine} == {"warning"}


def test_a_cancel_stripe_does_not_confirm_is_retried_and_marked_for_support(client, isolated_app_database, stripe):
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    stripe.cancel_outcomes = ["raise"]
    event = _completed(user, sid)
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 502
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["owner_deleted_cancel_failed_at"] and row["status"] == "active"
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"}) is None
    # Stripe retries the same event; this time the cancel goes through and the mark clears.
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and "owner_deleted_cancel_failed_at" not in row
    assert [c["id"] for c in stripe.cancels] == [sid, sid]
    assert db.subscription_payment_ledger.count_documents({"refs.stripe_subscription_id": sid}) == 1


def test_a_live_owners_checkout_is_untouched(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, _ = _owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid))
    assert stripe.cancels == []
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0}) or {}
    assert "owner_deleted_payment_at" not in row


# --- review round 1 (money review, 12 Nov 2026) ------------------------------------------------------------------------

def test_expiry_comes_before_the_plans_are_read_for_cancelling(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    _open_session(stripe)
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    last_expire = max(i for i, c in enumerate(stripe.calls) if c == "sessions.expire")
    assert "subscriptions.list" in stripe.calls[last_expire:]      # the plans are read again after the expiry


def test_every_page_of_open_checkouts_is_expired(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    sessions = [_open_session(stripe) for _ in range(3)]
    stripe.page_size = 1
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert sorted(e["id"] for e in stripe.expires) == sorted(sessions)


def test_a_missing_customer_for_checkouts_follows_the_mode_rule(client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client, db, customer="cus_gone")
    stripe.missing_customers.add("cus_gone")
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unresolved"   # test key
    assert stripe.calls == ["sessions.list"]     # refused at the checkout read itself, nothing else asked of Stripe
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert _deleted(db, user)


def test_a_refused_deletion_leaves_an_open_checkout_alone(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    sid = _open_session(stripe)
    db.subscriptions.insert_one({"id": "store_1", "owner_user_id": user["id"], "billing_provider": "apple",
                                 "store": "app_store", "status": "active", "cancel_at_period_end": False})
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "store_subscription_acknowledgement_required"
    assert stripe.expires == [] and stripe.sessions[sid]["status"] == "open"


def test_a_plan_the_subscription_event_reports_for_a_deleted_owner_is_ended_before_any_row_or_pointer(
        client, isolated_app_database, stripe):
    """customer.subscription.created can arrive before checkout.session.completed."""
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "customer.subscription.created", "created": int(time.time()),
             "data": {"object": {"id": sid, "status": "active", "customer": "cus_personal", "created": int(time.time()),
                                 "metadata": {"barn_id": personal_workspace_id(user), "owner_user_id": user["id"],
                                              "plan_tier_code": "individual_owner"},
                                 "items": {"data": [{"price": {"id": "price_x", "unit_amount": 4900}}]}}}}
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    assert db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})["status"] == "canceled"
    barn = db.barns.find_one({"id": personal_workspace_id(user)}, {"_id": 0, "subscription_id": 1}) or {}
    assert barn.get("subscription_id") != sid


def test_a_cancel_answered_but_not_done_is_read_back(client, isolated_app_database, stripe):
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    stripe.cancel_outcomes = ["not_cancelled"]
    assert client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid)).status_code == 502
    assert "subscriptions.retrieve" in stripe.calls
    assert db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})["owner_deleted_cancel_failed_at"]


def test_a_plan_stripe_had_already_cancelled_is_confirmed_not_claimed_and_never_written_active(
        client, isolated_app_database, stripe):
    """The deletion's own cancel (or support) got there first; the late event's cancel errors."""
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    stripe.cancel_outcomes = ["already"]
    assert client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid)).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and "canceled_reason" not in row and "owner_deleted_cancel_failed_at" not in row
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"}) is None
    assert db.audit_log.find_one({"action": "billing.subscription_cancelled_owner_deleted", "resource_id": sid}) is None


def test_a_plan_that_started_before_the_deletion_is_ended_without_the_paid_after_deletion_alert(
        client, isolated_app_database, stripe):
    db = isolated_app_database
    user = _deleted_owner(client, db, deleted_at="2099-01-01T00:00:00+00:00")   # paid before this, delivered late
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    assert client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid)).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    assert "owner_deleted_payment_at" not in row and "owner_deleted_amount_cents" not in row


def test_a_checkout_opened_before_the_deletion_and_paid_after_it_is_alerted(client, isolated_app_database, stripe):
    """The case the rule is about: opened at T0, account deleted at T1, paid at T2 (money review, 12 Nov 2026)."""
    db = isolated_app_database
    now = int(time.time())
    deleted = datetime.fromtimestamp(now - 3600, timezone.utc).isoformat()
    user = _deleted_owner(client, db, deleted_at=deleted)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    event = _completed(user, sid, amount=4900, opened=now - 7200, paid=now)
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "owner_deleted_before_payment"
    assert row["owner_deleted_payment_at"] and row["owner_deleted_amount_cents"] == 4900


@pytest.mark.parametrize("kind", ["customer.subscription.created", "customer.subscription.updated"])
def test_a_plan_that_began_before_the_deletion_is_left_to_its_renewal(client, isolated_app_database, stripe, kind):
    """A subscription event for an older plan of a deleted owner (a facility's plan bought by a manager since deleted,
    or a plan from before deletions read Stripe) changes nothing at Stripe, as before this change."""
    db = isolated_app_database
    now = int(time.time())
    user = _deleted_owner(client, db, deleted_at=datetime.fromtimestamp(now - 3600, timezone.utc).isoformat())
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": kind, "created": now,
             "data": {"object": {"id": sid, "status": "active", "customer": "cus_personal", "created": now - 30 * 86400,
                                 "metadata": {"barn_id": personal_workspace_id(user), "owner_user_id": user["id"],
                                              "plan_tier_code": "individual_owner"},
                                 "items": {"data": [{"price": {"id": "price_x", "unit_amount": 4900}}]}}}}
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert stripe.cancels == []
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0}) or {}
    assert "owner_deleted_payment_at" not in row and row.get("status") != "canceled"


def test_a_webhook_cancel_whose_reply_was_lost_is_recorded_as_ours(client, isolated_app_database, stripe):
    """The read-back finds the plan cancelled with this handler's own comment: ours, so reason, ledger fact and audit
    row are written (lead, 12 Nov 2026), and support is still alerted to the payment."""
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    stripe.cancel_outcomes = ["lost"]
    assert client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid)).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "owner_deleted_before_payment"
    assert row["owner_deleted_payment_at"] and "owner_deleted_cancel_failed_at" not in row
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"})
    assert db.audit_log.find_one({"action": "billing.subscription_cancelled_owner_deleted", "resource_id": sid})


def _item(stripe, customer="cus_personal"):
    iid = f"ii_{uuid.uuid4().hex[:10]}"
    stripe.items[iid] = {"id": iid, "customer": customer, "amount": 5000, "currency": "usd",
                         "description": "Reinstatement fee"}
    return iid


def test_pending_invoice_items_are_deleted_after_every_cancel_and_named_in_the_deletion_audit(
        client, isolated_app_database, stripe):
    """Stripe adds a customer's pending invoice items (the dunning reinstatement fee) to the next invoice it creates
    for that customer, so a Checkout paid late would collect them. Order (lead, 12 Nov 2026): expire checkouts, read
    and cancel plans, delete pending items, then delete the account; what was waived is in the deletion's audit row."""
    db = isolated_app_database
    user, headers = _owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    _open_session(stripe)
    fee, other_fee = _item(stripe), _item(stripe)
    elsewhere = _item(stripe, customer="cus_someone_else")
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert sorted(stripe.item_deletes) == sorted([fee, other_fee]) and elsewhere in stripe.items
    calls = stripe.calls
    assert max(i for i, c in enumerate(calls) if c == "sessions.expire") < \
        min(i for i, c in enumerate(calls) if c == "subscriptions.cancel") < \
        min(i for i, c in enumerate(calls) if c == "invoice_items.list")
    assert _deleted(db, user)
    done = db.audit_log.find_one({"action": "account.deletion_completed", "resource_id": user["id"]})
    assert done["metadata"]["pending_invoice_items_waived"] == [
        {"amount": 5000, "currency": "usd", "description": "Reinstatement fee"}] * 2


def test_an_account_with_no_pending_items_costs_one_list_call(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert [c for c in stripe.calls if c.startswith("invoice_items")] == ["invoice_items.list"]
    done = db.audit_log.find_one({"action": "account.deletion_completed", "resource_id": user["id"]})
    assert done["metadata"]["pending_invoice_items_waived"] == []


@pytest.mark.parametrize("with_plan", [False, True])
def test_a_pending_item_stripe_will_not_delete_stops_the_deletion_as_not_finished(
        client, isolated_app_database, stripe, with_plan):
    db = isolated_app_database
    user, headers = _owner(client, db)
    if with_plan:
        sid = f"sub_{uuid.uuid4().hex[:10]}"
        stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    _item(stripe)
    stripe.item_delete_refuses = True
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    detail = r.json()["detail"]
    assert r.status_code == 409 and detail["code"] == "account_deletion_incomplete"
    assert detail["plans_cancelled"] == int(with_plan)
    if with_plan:   # the same truthful words as a cancel that succeeded before a later step failed
        assert detail["message"].startswith("Your plan was cancelled, with no refund, but your account was not deleted")
    else:
        assert detail["message"].startswith("We could not finish deleting your account, so it was not deleted")
    assert len(stripe.item_deletes) == 1, "refused at the first delete Stripe does not confirm"
    assert not _deleted(db, user)


def test_an_assisted_deletion_never_touches_pending_items(client, isolated_app_database, stripe):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    ids = {}
    for key, role in (("admin", "admin"), ("member", "horse_owner")):
        uid = f"{key}_{uuid.uuid4().hex[:8]}"
        db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": key, "role": role,
                             "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True,
                             "account_status": "active"})
        ids[key] = uid
    db.barns.update_one({"id": personal_workspace_id({"id": ids["member"]})},
                        {"$set": {"stripe_customer_id": "cus_member"}}, upsert=True)
    iid = _item(stripe, customer="cus_member")
    admin = {"Authorization": f"Bearer {create_token(ids['admin'], 'admin', barn_id)}"}
    r = client.post(f"/api/account/{ids['member']}/delete", headers=admin, json={"confirm": True})
    assert r.status_code == 200, r.text            # the assisted deletion went through, not a refusal
    assert db.users.find_one({"id": ids["member"]})["account_status"] == "deleted"
    assert not [c for c in stripe.calls if c.startswith("invoice_items")] and iid in stripe.items


def test_the_check_and_a_refused_deletion_leave_pending_items_alone(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    iid = _item(stripe)
    assert client.get("/api/account/deletion-check", headers=headers).status_code == 200
    db.subscriptions.insert_one({"id": "store_2", "owner_user_id": user["id"], "billing_provider": "apple",
                                 "store": "app_store", "status": "active", "cancel_at_period_end": False})
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "store_subscription_acknowledgement_required"
    assert stripe.item_deletes == [] and iid in stripe.items


def test_a_stale_subscription_event_after_the_checkout_changes_nothing(client, isolated_app_database, stripe):
    """Stripe does not order events: checkout.session.completed ends the plan and records the amount; a later
    customer.subscription.updated with a stale "active" snapshot must not rewrite it or audit it again."""
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    assert client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid, amount=4900)).status_code == 200
    before = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    for kind in ("customer.subscription.updated", "customer.subscription.created"):
        event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": kind, "created": int(time.time()),
                 "data": {"object": {"id": sid, "status": "active", "customer": "cus_personal",
                                     "created": int(time.time()),
                                     "metadata": {"barn_id": personal_workspace_id(user), "owner_user_id": user["id"],
                                                  "plan_tier_code": "individual_owner"},
                                     "items": {"data": [{"price": {"id": "price_x", "unit_amount": 4900}}]}}}}
        assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    after = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert after["owner_deleted_amount_cents"] == 4900 and after["canceled_at"] == before["canceled_at"]
    assert len(stripe.cancels) == 1
    assert db.audit_log.count_documents({"action": "billing.subscription_cancelled_owner_deleted",
                                         "resource_id": sid}) == 1


@pytest.mark.parametrize("status", ["incomplete", "trialing", "past_due"])
def test_a_plan_with_no_payment_is_ended_without_a_payment_alert(client, isolated_app_database, stripe, status):
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": status}
    event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "customer.subscription.created", "created": int(time.time()),
             "data": {"object": {"id": sid, "status": status, "customer": "cus_personal", "created": int(time.time()),
                                 "metadata": {"barn_id": personal_workspace_id(user), "owner_user_id": user["id"],
                                              "plan_tier_code": "individual_owner"},
                                 "items": {"data": [{"price": {"id": "price_x", "unit_amount": 4900}}]}}}}
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    assert "owner_deleted_payment_at" not in row


@pytest.mark.parametrize("payment_status", ["no_payment_required", "paid"])
def test_a_checkout_that_took_no_payment_is_ended_without_a_payment_alert(client, isolated_app_database, stripe,
                                                                          payment_status):
    """A free trial's $0 first invoice can still report "paid" (review, 12 Nov 2026): no money, no payment alert."""
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "trialing"}
    event = _completed(user, sid, amount=0)
    event["data"]["object"]["payment_status"] = payment_status
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and "owner_deleted_payment_at" not in row


def test_an_unconfirmed_cancel_is_alerted_even_beyond_the_cap(client, isolated_app_database, stripe):
    """Unconfirmed cancels sort first, so 500 older alerts never push one out (review, 12 Nov 2026)."""
    db = isolated_app_database
    db.subscriptions.insert_many([{"id": f"old_{i}", "stripe_subscription_id": f"sub_old_{i}", "barn_id": "b",
                                   "status": "canceled", "owner_deleted_payment_at": f"2026-01-01T00:{i // 60:02d}:"
                                                                                     f"{i % 60:02d}+00:00"}
                                  for i in range(500)])
    db.subscriptions.insert_one({"id": "stuck", "stripe_subscription_id": "sub_stuck", "barn_id": "b",
                                 "status": "active", "owner_deleted_cancel_failed_at": "2026-01-01T00:00:00+00:00"})
    admin_id = f"plat_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)
    alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
    items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
    assert "critical" in {a["severity"] for a in items if a["key"] == "deleted_owner_payment"}


def test_a_checkout_arriving_after_its_subscription_event_adds_the_amount_once(client, isolated_app_database, stripe):
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    created = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "customer.subscription.created", "created": int(time.time()),
               "data": {"object": {"id": sid, "status": "active", "customer": "cus_personal", "created": int(time.time()),
                                   "metadata": {"barn_id": personal_workspace_id(user), "owner_user_id": user["id"],
                                                "plan_tier_code": "individual_owner"},
                                   "items": {"data": [{"price": {"id": "price_x", "unit_amount": 4900}}]}}}}
    assert client.post("/api/webhook/stripe-subscriptions", json=created).status_code == 200
    assert "owner_deleted_amount_cents" not in db.subscriptions.find_one({"stripe_subscription_id": sid})
    assert client.post("/api/webhook/stripe-subscriptions", json=_completed(user, sid, amount=4900)).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["owner_deleted_amount_cents"] == 4900 and row["canceled_reason"] == "owner_deleted_before_payment"
    assert row["owner_deleted_payment_at"] and len(stripe.cancels) == 1
    assert db.audit_log.count_documents({"action": "billing.subscription_cancelled_owner_deleted",
                                         "resource_id": sid}) == 1


def test_an_item_already_gone_does_not_skip_the_customers_other_items(client, isolated_app_database, stripe,
                                                                      monkeypatch):
    """A delete that says "no such invoice item" is that item gone, not the customer missing: under a live key the
    rest of the customer's pending items are still deleted (review, 12 Nov 2026)."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    monkeypatch.setenv("STRIPE_LIVE_PORTAL_ENABLED", "true")
    db = isolated_app_database
    user, headers = _owner(client, db)
    gone, fee = sorted([_item(stripe), _item(stripe)])
    stripe.items_vanish.add(gone)
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert fee in stripe.item_deletes and fee not in stripe.items and stripe.items == {}


def test_a_partial_failure_still_names_what_was_waived(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client, db)
    first, second = _item(stripe), _item(stripe)    # the fake lists items in insertion order
    stripe.items_refuse.add(second)
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "account_deletion_incomplete"
    blocked = db.audit_log.find_one({"action": "account.deletion_blocked", "resource_id": user["id"],
                                     "metadata.step": "pending_invoice_items"})
    assert blocked["metadata"]["pending_invoice_items_waived"] == [
        {"amount": 5000, "currency": "usd", "description": "Reinstatement fee"}]
    assert not _deleted(db, user)


def test_an_account_step_failing_after_a_fee_was_waived_says_not_finished_and_names_it(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client, db)
    _item(stripe)
    import routes.account as account_routes

    async def fails(*args, **kwargs):
        raise RuntimeError("database hiccup")
    monkeypatch.setattr(account_routes, "anonymize_and_deactivate_user", fails)
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    detail = r.json()["detail"]
    assert r.status_code == 409 and detail["code"] == "account_deletion_incomplete" and detail["plans_cancelled"] == 0
    assert detail["message"].startswith("We could not finish deleting your account")
    blocked = db.audit_log.find_one({"action": "account.deletion_blocked", "resource_id": user["id"],
                                     "metadata.step": "account"})
    assert len(blocked["metadata"]["pending_invoice_items_waived"]) == 1


@pytest.mark.parametrize("kind", ["customer.subscription.created", "customer.subscription.updated"])
def test_a_stale_active_event_for_a_plan_the_deletion_cancelled_changes_nothing(
        client, isolated_app_database, stripe, kind):
    """The deletion cancelled a plan that began before it; a stale "active" snapshot arriving later must not write it
    active again or repoint the barn: a cancelled Stripe plan is final (review, 12 Nov 2026)."""
    db = isolated_app_database
    now = int(time.time())
    user = _deleted_owner(client, db, deleted_at=datetime.fromtimestamp(now - 3600, timezone.utc).isoformat())
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    workspace = personal_workspace_id(user)
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "barn_id": workspace,
                                 "owner_user_id": user["id"], "status": "canceled", "canceled_reason": "account_deleted",
                                 "plan_tier_code": "individual_owner", "billing_provider": "stripe"})
    event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": kind, "created": now - 7200,
             "data": {"object": {"id": sid, "status": "active", "customer": "cus_personal", "created": now - 30 * 86400,
                                 "metadata": {"barn_id": workspace, "owner_user_id": user["id"],
                                              "plan_tier_code": "individual_owner"},
                                 "items": {"data": [{"price": {"id": "price_x", "unit_amount": 4900}}]}}}}
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "canceled"
    barn = db.barns.find_one({"id": workspace}, {"_id": 0, "subscription_id": 1}) or {}
    assert barn.get("subscription_id") != sid and stripe.cancels == []


def test_a_paid_event_that_completes_a_failed_cancel_still_marks_the_payment(client, isolated_app_database, stripe):
    """An unpaid (incomplete) event's cancel fails and inserts the row with no payment marker; the active event that
    later completes the cancel must mark the payment (review, 12 Nov 2026)."""
    db = isolated_app_database
    user = _deleted_owner(client, db)
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "incomplete"}

    def event(status):
        return {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "customer.subscription.updated", "created": int(time.time()),
                "data": {"object": {"id": sid, "status": status, "customer": "cus_personal",
                                    "created": int(time.time()),
                                    "metadata": {"barn_id": personal_workspace_id(user), "owner_user_id": user["id"],
                                                 "plan_tier_code": "individual_owner"},
                                    "items": {"data": [{"price": {"id": "price_x", "unit_amount": 4900}}]}}}}
    stripe.cancel_outcomes = ["raise"]
    assert client.post("/api/webhook/stripe-subscriptions", json=event("incomplete")).status_code == 502
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["owner_deleted_cancel_failed_at"] and "owner_deleted_payment_at" not in row
    stripe.subs[sid]["status"] = "active"
    assert client.post("/api/webhook/stripe-subscriptions", json=event("active")).status_code == 200
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "owner_deleted_before_payment"
    assert row["owner_deleted_payment_at"] and "owner_deleted_cancel_failed_at" not in row


def test_a_token_revoke_failing_after_the_account_is_deleted_still_reports_it_deleted(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client, db)
    _item(stripe)
    import routes.account as account_routes

    async def fails(*args, **kwargs):
        raise RuntimeError("database hiccup")
    monkeypatch.setattr(account_routes, "revoke_all_user_refresh_tokens", fails)
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 200, r.text
    assert _deleted(db, user)
    done = db.audit_log.find_one({"action": "account.deletion_completed", "resource_id": user["id"]})
    assert done["metadata"]["sessions_ended"] is False and len(done["metadata"]["pending_invoice_items_waived"]) == 1
    assert not db.audit_log.find_one({"action": "account.deletion_blocked", "resource_id": user["id"]})


def test_a_failure_after_the_account_is_deleted_is_never_reported_as_not_deleted(
        client, isolated_app_database, stripe, monkeypatch):
    """With a fee waived, a failure writing the completed row (after the account is anonymised) surfaces as an error,
    never as a 409 "not deleted" or a "blocked" row (review, 12 Nov 2026)."""
    db = isolated_app_database
    user, headers = _owner(client, db)
    _item(stripe)
    import routes.account as account_routes
    real = account_routes.audit.record

    async def completed_fails(*args, **kwargs):
        if kwargs.get("action") == "account.deletion_completed":
            raise RuntimeError("audit store down")
        return await real(*args, **kwargs)
    monkeypatch.setattr(account_routes.audit, "record", completed_fails)
    try:
        r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
        assert r.status_code == 500, r.text
    except RuntimeError:
        pass   # the test client re-raises the server error
    assert _deleted(db, user)
    assert not db.audit_log.find_one({"action": "account.deletion_blocked", "resource_id": user["id"]})


# --- lead's money review, 12 Nov 2026 -----------------------------------------------------------------------------------

def test_a_barns_customer_on_a_re_pointed_row_is_never_read_as_the_persons(client, isolated_app_database, stripe):
    """A plan re-pointed to the buyer's personal workspace (billing_barn_for) carries the facility's customer: the
    deletion cancels that row's own plan and touches nothing else on the facility's customer."""
    db = isolated_app_database
    user, headers = _owner(client, db, customer=None)
    db.barns.insert_one({"id": "barn_fac", "name": "Facility", "stripe_customer_id": "cus_barn"})
    mine, theirs = f"sub_{uuid.uuid4().hex[:10]}", f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[mine] = {"id": mine, "customer": "cus_barn", "status": "active"}
    stripe.subs[theirs] = {"id": theirs, "customer": "cus_barn", "status": "active"}
    db.subscriptions.insert_one({"id": mine, "stripe_subscription_id": mine, "owner_user_id": user["id"],
                                 "barn_id": personal_workspace_id(user), "stripe_customer_id": "cus_barn",
                                 "status": "active", "billing_provider": "stripe", "plan_tier_code": "individual_owner"})
    session = _open_session(stripe, customer="cus_barn")
    item = _item(stripe, customer="cus_barn")
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [mine]
    assert stripe.subs[theirs]["status"] == "active" and stripe.sessions[session]["status"] == "open"
    assert item in stripe.items and stripe.item_deletes == [] and stripe.expires == []
    assert "subscriptions.list" not in stripe.calls and "sessions.list" not in stripe.calls


def test_a_barn_plan_paid_before_its_buyer_was_deleted_and_delivered_late_is_ended_and_alerted(
        client, isolated_app_database, stripe):
    """A manager pays for the barn's plan, the webhook is delayed, the manager deletes their account (which never saw
    the plan), then the event arrives: cancelled, and support is told whatever the timing (lead, 12 Nov 2026)."""
    db = isolated_app_database
    now = int(time.time())
    user = _deleted_owner(client, db, deleted_at=datetime.fromtimestamp(now - 3600, timezone.utc).isoformat())
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active"}
    event = _completed(user, sid, amount=9900, opened=now - 7300, paid=now - 7200)
    event["data"]["object"]["metadata"]["barn_id"] = "barn_fac"
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    assert row["barn_id"] == "barn_fac" and row["owner_deleted_payment_at"] and row["owner_deleted_amount_cents"] == 9900


@pytest.mark.parametrize("kind", ["customer.subscription.created", "customer.subscription.updated"])
def test_a_barn_plan_the_webhook_never_recorded_is_ended_and_alerted_from_a_subscription_event(
        client, isolated_app_database, stripe, kind):
    db = isolated_app_database
    now = int(time.time())
    user = _deleted_owner(client, db, deleted_at=datetime.fromtimestamp(now - 3600, timezone.utc).isoformat())
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active"}
    event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": kind, "created": now,
             "data": {"object": {"id": sid, "status": "active", "customer": "cus_barn", "created": now - 7200,
                                 "metadata": {"barn_id": "barn_fac", "owner_user_id": user["id"],
                                              "plan_tier_code": "barn_basic"},
                                 "items": {"data": [{"price": {"id": "price_x", "unit_amount": 9900}}]}}}}
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]
    row = db.subscriptions.find_one({"stripe_subscription_id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["barn_id"] == "barn_fac" and row["owner_deleted_payment_at"]
    barn = db.barns.find_one({"id": "barn_fac"}, {"_id": 0, "subscription_id": 1}) or {}
    assert barn.get("subscription_id") != sid


@pytest.mark.parametrize("kind", ["customer.subscription.created", "customer.subscription.updated"])
def test_a_recorded_barn_plan_renewing_after_its_buyer_was_deleted_keeps_mains_path(client, isolated_app_database, stripe,
                                                                                      kind):
    db = isolated_app_database
    now = int(time.time())
    user = _deleted_owner(client, db, deleted_at=datetime.fromtimestamp(now - 3600, timezone.utc).isoformat())
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active"}
    db.subscriptions.insert_one({"id": sid, "stripe_subscription_id": sid, "owner_user_id": user["id"],
                                 "barn_id": "barn_fac", "status": "active", "billing_provider": "stripe",
                                 "plan_tier_code": "barn_basic"})
    event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": kind, "created": now,
             "data": {"object": {"id": sid, "status": "active", "customer": "cus_barn", "created": now - 90 * 86400,
                                 "metadata": {"barn_id": "barn_fac", "owner_user_id": user["id"],
                                              "plan_tier_code": "barn_basic"},
                                 "items": {"data": [{"price": {"id": "price_x", "unit_amount": 9900}}]}}}}
    # Main's own handling of this synthetic plan is not what is tested here (it may answer 502 for the unknown
    # price); what is: the deleted-owner check leaves a recorded barn plan to it, with no cancel and no payment mark.
    client.post("/api/webhook/stripe-subscriptions", json=event)
    assert stripe.cancels == []
    assert "owner_deleted_payment_at" not in db.subscriptions.find_one({"stripe_subscription_id": sid})


@pytest.mark.parametrize("what", ["checkout", "plan", "item"])
def test_a_live_key_with_the_switch_off_refuses_before_any_stripe_write(
        client, isolated_app_database, stripe, monkeypatch, what):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    monkeypatch.delenv("STRIPE_LIVE_PORTAL_ENABLED", raising=False)
    db = isolated_app_database
    user, headers = _owner(client, db)
    if what == "checkout":
        _open_session(stripe)
    elif what == "plan":
        sid = f"sub_{uuid.uuid4().hex[:10]}"
        stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active"}
    else:
        _item(stripe)
    r = client.post("/api/account/delete", headers=headers, json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_cancel_unavailable"
    assert stripe.expires == [] and stripe.cancels == [] and stripe.item_deletes == []
    assert not _deleted(db, user)


def test_a_live_key_with_the_switch_off_and_nothing_at_stripe_deletes(client, isolated_app_database, stripe,
                                                                      monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    monkeypatch.delenv("STRIPE_LIVE_PORTAL_ENABLED", raising=False)
    db = isolated_app_database
    user, headers = _owner(client, db)
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert _deleted(db, user)


@pytest.mark.parametrize("status", ["deleted", "disabled"])
def test_a_refresh_token_of_an_ended_account_never_mints_a_session(client, isolated_app_database, status):
    """A refresh token a deletion could not revoke is refused at /auth/refresh (money review, 12 Nov 2026)."""
    db = isolated_app_database
    email = f"rf_{uuid.uuid4().hex[:8]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Rae Refresh",
                                              "role": "horse_owner", "tier": "individual_owner",
                                              **signup_fields("horse_owner")})
    refresh = r.json()["refresh_token"]
    db.users.update_one({"id": r.json()["user"]["id"]}, {"$set": {"account_status": status}})
    assert client.post("/api/auth/refresh", json={"refresh_token": refresh}).status_code == 401


def test_a_pending_item_whose_delete_answers_missing_is_named_as_not_confirmed_by_stripe(
        client, isolated_app_database, stripe):
    """The lead on #2086 (17 Dec): when a delete's first reply is lost, the library tries again and Stripe answers
    "missing". The fee is gone, so the deletion's record names it, with its amount, marked as not confirmed by Stripe;
    an item deleted with Stripe's own confirmation is named as before. Each item is named once, however often listed."""
    db = isolated_app_database
    user, headers = _owner(client, db)
    gone, fee = sorted([_item(stripe), _item(stripe)])
    stripe.items_vanish.add(gone)
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    assert _deleted(db, user)
    done = db.audit_log.find_one({"action": "account.deletion_completed", "resource_id": user["id"]})
    assert sorted(done["metadata"]["pending_invoice_items_waived"], key=str) == sorted([
        {"amount": 5000, "currency": "usd", "description": "Reinstatement fee", "stripe_confirmed": False},
        {"amount": 5000, "currency": "usd", "description": "Reinstatement fee"},
    ], key=str)


def test_an_item_found_missing_on_a_later_pass_is_named_once(client, isolated_app_database, stripe):
    """Stripe can still list an item for a moment after it is gone; the second pass that finds it missing again does
    not name it twice."""
    db = isolated_app_database
    user, headers = _owner(client, db)
    gone = _item(stripe)
    stripe.items_vanish.add(gone)
    real_list = stripe.v1.invoice_items.list
    passes = []

    def _list_twice(params=None, options=None):
        passes.append(1)
        if len(passes) == 2:                            # still listed once more after it is gone
            row = {"id": gone, "customer": "cus_personal", "amount": 5000, "currency": "usd",
                   "description": "Reinstatement fee"}
            return {"data": [row], "has_more": False}
        return real_list(params, options)
    stripe.v1.invoice_items.list = _list_twice
    assert client.post("/api/account/delete", headers=headers, json={"confirm": True}).status_code == 200
    done = db.audit_log.find_one({"action": "account.deletion_completed", "resource_id": user["id"]})
    assert done["metadata"]["pending_invoice_items_waived"] == [
        {"amount": 5000, "currency": "usd", "description": "Reinstatement fee", "stripe_confirmed": False}]
