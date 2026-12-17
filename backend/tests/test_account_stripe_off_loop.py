"""#1587 (the lead on #2081, 17 Dec 2026): the deletion check and the deletion call Stripe off the event loop.

`_billing_from_stripe`, `_open_checkouts` and the deletion's other Stripe calls ran inside async code, and the client
waited up to 80 seconds by default: while one call waited, the process answered nobody else. "Your data" did this when
a person opened it, and with the Terms hold on every held person with a plan starts it just by landing on the screen.

So, in routes/account.py:
- each Stripe call runs in a worker thread (asyncio.to_thread), as the portal route does;
- the client these calls use has a bounded timeout;
- a timeout takes the path an unreadable Stripe takes: StripeReadFailed, the local rows, the same words;
- the deletion keeps its order and its idempotency keys, and an expiry that times out still refuses the deletion.

Real app and Mongo; Stripe is the deletion suite's fake, recording whether each call ran on the event loop.
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
import stripe as stripe_sdk

from routes import account as account_routes
from test_account_deletion_billing import _Stripe, _check, _delete, _deleted, _owner, _plan


def _on_loop() -> bool:
    """True when called on a thread running an event loop: a Stripe call made inline from async code."""
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


class _Recording(_Stripe):
    """The deletion suite's Stripe, with Checkout sessions and pending invoice items, recording each call and whether
    it ran on the event loop. ``hold`` makes the first subscription list wait until released."""

    def __init__(self):
        super().__init__()
        self.calls = []
        self.open_sessions, self.pending_items = [], []
        self.expire_error = None
        self.entered, self.release, self.hold = threading.Event(), threading.Event(), False
        outer = self

        class _Sessions:
            def list(self, params=None, options=None):
                outer.calls.append(("checkout.sessions.list", _on_loop()))
                return {"data": [{"id": s} for s in outer.open_sessions], "has_more": False}

            def expire(self, sid, params=None, options=None):
                outer.calls.append(("checkout.sessions.expire", _on_loop(), (options or {}).get("idempotency_key")))
                if outer.expire_error is not None:
                    raise outer.expire_error
                outer.open_sessions.remove(sid)
                return {"id": sid, "status": "expired"}

        class _Items:
            def list(self, params=None, options=None):
                outer.calls.append(("invoice_items.list", _on_loop()))
                return {"data": [{"id": i, "amount": 2500, "currency": "usd", "description": "fee"}
                                 for i in outer.pending_items], "has_more": False}

            def delete(self, iid, params=None, options=None):
                outer.calls.append(("invoice_items.delete", _on_loop()))
                outer.pending_items.remove(iid)
                return {"id": iid, "deleted": True}

        self.v1 = type("V1", (), {"subscriptions": self, "checkout": type("C", (), {"sessions": _Sessions()})(),
                                  "invoice_items": _Items()})()

    def list(self, params=None, options=None):
        self.calls.append(("subscriptions.list", _on_loop()))
        if self.hold:
            self.hold = False
            self.entered.set()
            self.release.wait(6)
        return super().list(params, options)

    def retrieve(self, sid, params=None, options=None):
        self.calls.append(("subscriptions.retrieve", _on_loop()))
        return super().retrieve(sid, params, options)

    def cancel(self, sid, params=None, options=None):
        self.calls.append(("subscriptions.cancel", _on_loop()))
        return super().cancel(sid, params, options)


@pytest.fixture
def stripe(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_account_off_loop")
    fake = _Recording()
    built, served = [], []

    def _client(*args, **kwargs):
        built.append(kwargs)
        return _Via(fake, kwargs.get("timeout"), served)

    monkeypatch.setattr("routes.account.stripe_client", _client)
    fake.built, fake.served = built, served
    return fake


class _Via:
    """The fake, as one built client serves it: each call is recorded with that client's timeout."""

    def __init__(self, target, timeout, served, path=""):
        self._target, self._timeout, self._served, self._path = target, timeout, served, path

    def __getattr__(self, name):
        attr = getattr(self._target, name)
        path = f"{self._path}.{name}" if self._path else name
        if callable(attr) and not isinstance(attr, type):
            def _call(*args, **kwargs):
                self._served.append((path.removeprefix("v1."), self._timeout))
                return attr(*args, **kwargs)
            return _call
        return _Via(attr, self._timeout, self._served, path)


def test_the_client_these_calls_use_has_a_bounded_timeout(client, isolated_app_database, stripe):
    user, headers = _owner(client)
    _plan(isolated_app_database, stripe, user)
    assert _check(client, headers)["decision"] == "allow"
    assert stripe.built, "the check built no Stripe client"
    for kwargs in stripe.built:
        assert kwargs.get("timeout") == account_routes.STRIPE_CALL_TIMEOUT_SECONDS
    assert 0 < account_routes.STRIPE_CALL_TIMEOUT_SECONDS <= 15


def test_the_check_calls_stripe_off_the_event_loop(client, isolated_app_database, stripe):
    user, headers = _owner(client)
    _plan(isolated_app_database, stripe, user)
    _plan(isolated_app_database, stripe, user, customer="cus_elsewhere", barn_id="barn_paid_by_this_person")
    stripe.open_sessions = ["cs_open"]
    assert _check(client, headers)["decision"] == "block"            # a barn plan the person pays for
    names = {c[0] for c in stripe.calls}
    assert {"checkout.sessions.list", "subscriptions.list", "subscriptions.retrieve"} <= names
    assert [c for c in stripe.calls if c[1]] == []


def test_the_deletion_calls_stripe_off_the_event_loop_in_its_order_with_its_keys(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    stripe.open_sessions = ["cs_open"]
    stripe.pending_items = ["ii_fee"]
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert _deleted(db, user)
    order = [c[0] for c in stripe.calls]
    assert [c for c in stripe.calls if c[1]] == []
    # The order it always had: a read as the check reads, then every open checkout expired before the plans are read
    # again, every cancel confirmed before the pending items go, and the pending list read again until it is empty.
    assert order == ["checkout.sessions.list", "subscriptions.list",
                     "checkout.sessions.list", "checkout.sessions.expire", "subscriptions.list", "subscriptions.cancel",
                     "invoice_items.list", "invoice_items.delete", "invoice_items.list"]
    [expire] = [c for c in stripe.calls if c[0] == "checkout.sessions.expire"]
    assert expire[2] == f"account-delete-expire:{user['id']}:cs_open"
    assert [c["id"] for c in stripe.cancels] == [sid] and stripe.pending_items == []


def test_a_check_that_times_out_reads_as_stripe_unreadable(client, isolated_app_database, stripe):
    user, headers = _owner(client)
    _plan(isolated_app_database, stripe, user)
    stripe_sdk_timeout = stripe_sdk.APIConnectionError("Request timed out")

    def _timed_out(params=None, options=None):
        stripe.calls.append(("subscriptions.list", _on_loop()))
        raise stripe_sdk_timeout
    stripe.list = _timed_out
    check = _check(client, headers)
    assert (check["decision"], check["reason_code"]) == ("block", account_routes.REASON_STRIPE_UNREAD)
    assert check["message"] == account_routes.STRIPE_UNREAD_CHECK_MESSAGE
    assert [p["plan_tier_code"] for p in check["plans_to_cancel"]] == ["individual_owner"]   # the local rows


def test_an_expiry_that_times_out_still_refuses_the_deletion(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user)
    stripe.open_sessions = ["cs_open"]
    stripe.expire_error = stripe_sdk.APIConnectionError("Request timed out")
    r = _delete(client, headers)
    assert r.status_code in (409, 503), r.text
    assert not _deleted(db, user)
    assert stripe.cancels == []                                        # nothing cancelled after a failed expiry


def test_another_request_is_answered_while_a_stripe_read_waits(client, isolated_app_database, stripe):
    user, headers = _owner(client)
    _plan(isolated_app_database, stripe, user)
    stripe.hold = True
    answered = {}

    def _slow_check():
        answered["check"] = client.get("/api/account/deletion-check", headers=headers)

    worker = threading.Thread(target=_slow_check)
    worker.start()
    try:
        assert stripe.entered.wait(5), "the check never reached Stripe"
        started = time.monotonic()
        health = client.get("/api/health/live")      # touches nothing but the process
        elapsed = time.monotonic() - started
        still_waiting = not stripe.release.is_set() and worker.is_alive()
        assert health.status_code == 200, health.text
        assert still_waiting and elapsed < 3, f"answered after {elapsed:.2f}s, while the read waited: {still_waiting}"
    finally:
        stripe.release.set()
        worker.join(10)
    assert answered["check"].status_code == 200


def test_a_lost_cancel_reply_is_read_back_off_the_event_loop(client, isolated_app_database, stripe):
    """Stripe cancelled the plan but its reply was lost: the read-back that finds our own cancellation is a Stripe call
    too."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    stripe.outcomes = ["lost"]
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    order = [c[0] for c in stripe.calls]
    assert order[order.index("subscriptions.cancel") + 1] == "subscriptions.retrieve"
    assert [c for c in stripe.calls if c[1]] == []
    assert _deleted(db, user) and [c["id"] for c in stripe.cancels] == [sid]


def test_the_pending_item_read_before_any_write_is_off_the_event_loop(client, isolated_app_database, stripe,
                                                                      monkeypatch):
    """Under a live key with the self-service switch off, a customer with nothing but a pending item is read once
    before any write, and the deletion is refused."""
    from core.billing_workspace import personal_workspace_id
    db = isolated_app_database
    user, headers = _owner(client)
    db.barns.update_one({"id": personal_workspace_id(user)}, {"$set": {"stripe_customer_id": "cus_personal"}},
                        upsert=True)
    stripe.pending_items = ["ii_fee"]
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_off_loop")
    monkeypatch.delenv("STRIPE_LIVE_PORTAL_ENABLED", raising=False)
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == account_routes.REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE
    assert ("invoice_items.list", False) in stripe.calls
    assert [c for c in stripe.calls if c[1]] == []
    assert not _deleted(db, user) and stripe.pending_items == ["ii_fee"]


def test_the_irreversible_writes_keep_the_client_they_had_and_every_read_is_bounded(
        client, isolated_app_database, stripe):
    """A cancel and a pending item's delete change Stripe for good, and a reply that comes after a cut-off would be
    read as a failure: a deleted fee would then go unrecorded as waived. So those two keep the client they had (its
    own wait and retries), still off the event loop; every read, and the expiry, has the bound."""
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user)
    stripe.open_sessions = ["cs_open"]
    stripe.pending_items = ["ii_fee"]
    assert _delete(client, headers).status_code == 200
    bound = account_routes.STRIPE_CALL_TIMEOUT_SECONDS
    writes = {"subscriptions.cancel", "invoice_items.delete"}
    assert {name for name, _ in stripe.served} >= writes | {"subscriptions.list", "checkout.sessions.expire",
                                                             "invoice_items.list"}
    for name, timeout in stripe.served:
        assert timeout == (None if name in writes else bound), (name, timeout)
