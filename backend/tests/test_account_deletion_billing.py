"""Deleting an account never leaves a plan that can still charge (lead, 12 Nov 2026), and cancels the person's card plan
on the founder's terms (12 Nov 2026: "No refund to be issues for early cancelation, but they will not be billed for the
next subscription cycle."): at once at Stripe, no refund, no proration, then the deletion. If Stripe does not confirm
the cancellation, nothing is deleted. An App Store or Google Play subscription is not cancelled here; the person must
acknowledge that it keeps charging. The real app over a real MongoDB; Stripe is a fake that records each call.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from _signup_fixtures import signup_fields
from core.billing_workspace import personal_workspace_id


class _FakeSubscriptions:
    def __init__(self, cancel_status="canceled", cancel_raises=False, retrieve_status=None):
        self.cancel_status, self.cancel_raises, self.retrieve_status = cancel_status, cancel_raises, retrieve_status
        self.cancels, self.retrieves = [], []

    def cancel(self, sid, params=None, options=None):
        self.cancels.append({"id": sid, "params": params, "options": options})
        if self.cancel_raises:
            raise RuntimeError("connection reset")
        return {"id": sid, "status": self.cancel_status}

    def retrieve(self, sid, params=None, options=None):
        self.retrieves.append(sid)
        if self.retrieve_status is None:
            raise RuntimeError("still unreachable")
        return {"id": sid, "status": self.retrieve_status}


class _FakeStripe:
    def __init__(self, subs):
        self.v1 = type("V1", (), {"subscriptions": subs})()


@pytest.fixture
def stripe_fake(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_account_deletion")
    holder = {"subs": _FakeSubscriptions()}
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: _FakeStripe(holder["subs"]))
    return holder


def _owner(client):
    email = f"leaver_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Lee Leaver",
                                              "role": "horse_owner", "tier": "individual_owner",
                                              **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["user"], {"Authorization": f"Bearer {body['token']}"}


def _iso(days=0):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _plan(db, user, *, status="active", provider=None, cancel_at_period_end=False, cancel_at=None, owner=None):
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    row = {"id": sid, "barn_id": personal_workspace_id(user), "owner_user_id": owner or user["id"], "status": status,
           "plan_tier_code": "individual_owner", "current_period_start": _iso(-10), "current_period_end": _iso(20),
           "cancel_at_period_end": cancel_at_period_end, "cancel_at": cancel_at}
    if provider in ("apple", "google"):
        row.update({"billing_provider": provider, "store": "app_store" if provider == "apple" else "play_store"})
    else:
        row.update({"stripe_subscription_id": sid, "stripe_customer_id": "cus_x"})
    db.subscriptions.insert_one(row)
    return sid


def _delete(client, headers, **extra):
    return client.post("/api/account/delete", headers=headers, json={"confirm": True, **extra})


def _deleted(db, user):
    return db.users.find_one({"id": user["id"]}, {"_id": 0, "account_status": 1}).get("account_status") == "deleted"


@pytest.mark.parametrize("status", ["active", "trialing", "past_due"])
def test_a_plan_that_can_still_charge_is_cancelled_at_stripe_then_the_account_is_deleted(
        client, isolated_app_database, stripe_fake, status):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user, status=status)
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert r.json()["plans_cancelled"] == 1
    [call] = stripe_fake["subs"].cancels
    assert call["id"] == sid
    assert call["params"]["invoice_now"] is False and call["params"]["prorate"] is False      # no refund, no proration
    # The key is built from the user and the subscription (lead, 12 Nov 2026), so a retry never cancels twice.
    assert call["options"] == {"idempotency_key": f"account-delete-cancel:{user['id']}:{sid}"}
    assert _deleted(db, user)
    row = db.subscriptions.find_one({"id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    fact = db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"})
    assert fact["kind"] == "canceled" and fact["refs"]["reason"] == "account_deleted"
    audit_row = db.audit_log.find_one({"action": "account.subscription_cancelled_for_deletion", "resource_id": sid})
    assert audit_row is not None


def test_a_past_due_plan_set_to_end_is_still_cancelled_because_its_unpaid_invoice_is_retried(
        client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user, status="past_due", cancel_at_period_end=True)
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe_fake["subs"].cancels] == [sid]


def test_a_plan_already_set_to_end_at_the_period_close_needs_no_cancel(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, cancel_at_period_end=True, cancel_at=_iso(20))
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert stripe_fake["subs"].cancels == [] and r.json()["plans_cancelled"] == 0
    assert _deleted(db, user)


def test_a_cancel_date_after_the_period_end_still_bills_so_it_is_cancelled(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user, cancel_at_period_end=True, cancel_at=_iso(90))
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe_fake["subs"].cancels] == [sid]


def test_an_ended_plan_or_someone_elses_plan_is_left_alone(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, status="canceled")
    _plan(db, user, owner="someone-else")
    assert _delete(client, headers).status_code == 200
    assert stripe_fake["subs"].cancels == []


@pytest.mark.parametrize("subs", [
    _FakeSubscriptions(cancel_raises=True, retrieve_status="active"),     # failed: Stripe still has it active
    _FakeSubscriptions(cancel_raises=True, retrieve_status=None),         # unknown: Stripe cannot be read either
    _FakeSubscriptions(cancel_status="active"),                           # answered, but not cancelled
], ids=["failed", "unknown", "not_cancelled"])
def test_nothing_is_deleted_unless_stripe_confirms_the_cancellation(client, isolated_app_database, stripe_fake, subs):
    db = isolated_app_database
    stripe_fake["subs"] = subs
    user, headers = _owner(client)
    sid = _plan(db, user)
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "subscription_cancel_failed"
    assert "Cancel your plan in Billing first" in r.json()["detail"]["message"]
    assert not _deleted(db, user)
    assert db.subscriptions.find_one({"id": sid}, {"_id": 0})["status"] == "active"
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"}) is None
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_an_unknown_outcome_that_stripe_reads_back_as_cancelled_completes(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    stripe_fake["subs"] = _FakeSubscriptions(cancel_raises=True, retrieve_status="canceled")
    user, headers = _owner(client)
    _plan(db, user)
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user)


def test_a_live_key_without_the_self_service_switch_cancels_nothing_and_deletes_nothing(
        client, isolated_app_database, stripe_fake, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_not_ready")
    monkeypatch.delenv("STRIPE_LIVE_PORTAL_ENABLED", raising=False)
    check = client.get("/api/account/deletion-check", headers=headers).json()
    assert check["decision"] == "block" and check["reason_code"] == "subscription_cancel_unavailable"
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_cancel_unavailable"
    # Nobody can cancel in the app here, so the words send the person to support, not to Billing.
    assert r.json()["detail"]["message"] == ("Your plan can't be cancelled in the app right now, so your account was "
                                             "not deleted. Email support@equine-sync.com to cancel your plan and delete "
                                             "your account.")
    assert stripe_fake["subs"].cancels == []
    assert not _deleted(db, user)


@pytest.mark.parametrize("provider", ["apple", "google"])
def test_a_store_subscription_needs_the_acknowledgement_and_is_not_cancelled_here(
        client, isolated_app_database, stripe_fake, provider):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, provider=provider)
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "store_subscription_acknowledgement_required"
    assert not _deleted(db, user)
    r = _delete(client, headers, acknowledge_store_subscription=True)
    assert r.status_code == 200, r.text
    assert _deleted(db, user) and stripe_fake["subs"].cancels == []


def test_a_store_subscription_that_will_not_renew_needs_no_acknowledgement(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, provider="apple", cancel_at_period_end=True)
    assert _delete(client, headers).status_code == 200


def test_the_check_tells_the_page_what_deleting_would_do(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    assert client.get("/api/account/deletion-check", headers=headers).json() == {
        "decision": "allow", "reason_code": "ok", "message": None, "plans_to_cancel": [], "store_subscriptions": []}
    _plan(db, user)
    _plan(db, user, provider="google")
    body = client.get("/api/account/deletion-check", headers=headers).json()
    assert [p["plan_tier_code"] for p in body["plans_to_cancel"]] == ["individual_owner"]
    assert body["store_subscriptions"] == [{"plan_tier_code": "individual_owner", "manage_through": "Google Play"}]
    assert stripe_fake["subs"].cancels == []                    # reading the check changes nothing


def test_a_second_delete_after_the_first_cancels_and_deletes_nothing_more(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user)
    assert _delete(client, headers).status_code == 200
    assert _delete(client, headers).status_code == 401
    assert len(stripe_fake["subs"].cancels) == 1
