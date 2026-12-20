"""FF-01-R010 item 3 (lead, 9 Nov 2026): a retry never repeats a write, for the
trainer package purchase.

A double click, a network retry or a second tab reuses the one open pending
purchase for the same buyer, package and rider, and its one Checkout Session.
Stripe gets an idempotency key built from the stored purchase id, with
parameters built only from the stored purchase. A completed, authorised, failed
or expired attempt, or changed terms (the payment rail is one), starts a fresh
purchase, and the earlier Session is expired so an old tab can no longer pay
for it. Only Stripe's own Session status decides that a Session is expired.
Two buyers never share a key.

The fake Stripe follows Stripe's idempotency rules: the same key with the same
parameters returns the same Session; the same key with other parameters is a
400 IdempotencyError; a key still in flight is a 409 idempotency_key_in_use
(stripe 15 raises it as APIError). The fake database enforces the unique
open-attempt index the app creates at startup.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
import stripe
from pymongo.errors import DuplicateKeyError

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_trainer_billing_packages import (  # noqa: E402
    _Collection, _FakeDB, _FakeStripeObj, _client, _matches, _owner, _package_row, _paid_session_of, _trainer,
    _webhook_client,
)
from routes import trainer_billing_packages as route  # noqa: E402


def _in_flight():
    return stripe.APIError("A request with this idempotency key is already in progress",
                           http_status=409, code="idempotency_key_in_use")


class _IdempotentStripe:
    """Stripe's idempotency rules, for Checkout Session create and expire."""

    def __init__(self):
        self.calls: List[Dict[str, Any]] = []
        self.expired: List[str] = []
        self.expire_attempts: List[str] = []
        self.retrieved: List[str] = []
        self.by_key: Dict[str, Dict[str, Any]] = {}
        self.sessions_made = 0
        self.fail_next: Exception | None = None
        self.session_status: Dict[str, str] = {}  # id -> open / expired / complete
        self.on_create = None  # side effect run before answering (the other request finishing)
        # #1775: the PaymentIntent a failed bank payment names, as Stripe answers it: a return unless a test says
        # otherwise. intent_read_error makes the next read raise (Stripe unreachable).
        self.intents: Dict[str, Dict[str, Any]] = {}
        self.intents_read: List[str] = []
        self.intent_read_error: Exception | None = None
        self.payment_intents = type("PaymentIntents", (), {"retrieve": self._intent})()
        self.v1 = self
        self.checkout = type("Checkout", (), {"sessions": type("Sessions", (), {
            "create": self._create, "expire": self._expire, "retrieve": self._retrieve})()})()

    def _create(self, params, options=None):
        key = (options or {}).get("idempotency_key")
        self.calls.append({"params": copy.deepcopy(params), "key": key})
        if self.on_create:
            hook, self.on_create = self.on_create, None
            hook()
        if self.fail_next is not None:
            exc, self.fail_next = self.fail_next, None
            raise exc
        if key in self.by_key:
            stored = self.by_key[key]
            if stored["params"] != params:
                raise stripe.IdempotencyError("Keys for idempotent requests can only be used with the same parameters",
                                              http_status=400)
            return _FakeStripeObj(stored["session"])
        self.sessions_made += 1
        session = {"id": f"cs_test_{self.sessions_made}", "url": f"https://checkout.stripe.com/c/s{self.sessions_made}"}
        if key:
            self.by_key[key] = {"params": copy.deepcopy(params), "session": session}
        return _FakeStripeObj(session)

    def _expire(self, session_id, params=None, options=None):
        self.expire_attempts.append(session_id)
        if self.session_status.get(session_id, "open") != "open":
            raise stripe.InvalidRequestError("Only Checkout Sessions with a status of open can be expired.", None,
                                             http_status=400)
        self.expired.append(session_id)
        self.session_status[session_id] = "expired"
        return _FakeStripeObj({"id": session_id, "status": "expired"})

    def _intent(self, intent_id, params=None, options=None):
        self.intents_read.append(intent_id)
        if self.intent_read_error is not None:
            exc, self.intent_read_error = self.intent_read_error, None
            raise exc
        return _FakeStripeObj(copy.deepcopy(self.intents.get(intent_id) or {
            "id": intent_id, "status": "requires_payment_method", "last_payment_error": {"code": "insufficient_funds"}}))

    def _retrieve(self, session_id, params=None, options=None):
        self.retrieved.append(session_id)
        return _FakeStripeObj({"id": session_id, "status": self.session_status.get(session_id, "open")})


class _UniqueOpenAttempts(_Collection):
    """The startup index: one row per non-null open_attempt_key."""

    async def insert_one(self, doc, **kwargs):
        key = doc.get("open_attempt_key")
        if isinstance(key, str) and any(r.get("open_attempt_key") == key for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key error collection: trainer_package_purchases")
        return await super().insert_one(doc, **kwargs)

    async def delete_one(self, query, **kwargs):
        for i, row in enumerate(self.rows):
            if _matches(row, query or {}):
                del self.rows[i]
                return type("DeleteResult", (), {"deleted_count": 1})()
        return type("DeleteResult", (), {"deleted_count": 0})()


RIDER = {"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult",
         "account_user_id": "owner-1"}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    fake = _IdempotentStripe()
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: fake)
    # The route's own pause only: the shared asyncio stays real, so the app's other sleepers (the notifications
    # dispatcher's poll) keep their waits.
    monkeypatch.setattr(route, "asyncio", _OwnAsyncio(_no_sleep))
    audits: List[Dict[str, Any]] = []

    async def record(**kwargs):
        audits.append(kwargs)

    monkeypatch.setattr(route.audit, "record", record)
    db = _FakeDB()
    db._collections["trainer_package_purchases"] = _UniqueOpenAttempts([])
    db.trainer_packages.rows.append(_package_row())
    db.riders.rows.append(dict(RIDER))
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    fake.audits = audits
    return db, fake


async def _no_sleep(*_a, **_k):
    return None


class _OwnAsyncio:
    """A stand-in for the route module's ``asyncio``: its own ``sleep``, and the real module for everything else."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(asyncio, name)


def test_the_route_is_given_a_pause_of_its_own_and_the_shared_asyncio_is_left_alone(world):
    """The app this session runs has other sleepers (the notifications dispatcher polls every NOTIFY_POLL_SECONDS, and
    startup's background loops wait between passes). A no-op sleep on the shared module would make them loop without
    waiting while these tests run."""
    assert route.asyncio.sleep is _no_sleep
    assert asyncio.sleep is not _no_sleep


def _buy(db, user=None, rider_id="rider-1", rail="card"):
    client, _ = _client(user or _owner(), db)
    # What the shop sends: the expiry terms it showed for the package (none unless credit expiry is on).
    seen = (db.trainer_packages.rows[0].get("credit_expiry") if db.trainer_packages.rows else None)
    return client.post("/api/trainer-packages/tpkg-1/purchase",
                       json={"rider_id": rider_id, "payment_rail": rail, "credit_expiry_seen": seen})


def _rows(db):
    return db.trainer_package_purchases.rows


def _checkouts(fake):
    return [a for a in fake.audits if a.get("action") == "trainer_package.checkout_created"]


def test_a_double_click_makes_one_pending_purchase_and_one_session(world):
    db, fake = world
    first, second = _buy(db), _buy(db)
    assert first.status_code == 200 and second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    assert len(_rows(db)) == 1 and fake.sessions_made == 1
    purchase_id = _rows(db)[0]["id"]
    # The first click asked Stripe once; the second answered from the stored Session.
    assert [c["key"] for c in fake.calls] == [route.checkout_idempotency_key(purchase_id)]
    assert _rows(db)[0]["stripe_checkout_url"] == first.json()["url"]
    assert len(_checkouts(fake)) == 1


def test_a_retry_after_a_lost_stripe_answer_reuses_the_purchase_and_its_key(world):
    db, fake = world
    fake.fail_next = stripe.APIConnectionError("network dropped")
    with pytest.raises(stripe.APIConnectionError):  # the route lets a Stripe failure through, as before
        _buy(db)
    assert len(_rows(db)) == 1 and not _rows(db)[0].get("stripe_checkout_session_id")

    retry = _buy(db)
    assert retry.status_code == 200, retry.text
    assert len(_rows(db)) == 1 and fake.sessions_made == 1
    key = route.checkout_idempotency_key(_rows(db)[0]["id"])
    assert [c["key"] for c in fake.calls] == [key, key]
    # Same key, same request: Stripe would refuse a key reused with other parameters.
    assert fake.calls[0]["params"] == fake.calls[1]["params"]
    # The retry stored the Session, so it records the checkout.
    assert len(_checkouts(fake)) == 1 and _checkouts(fake)[0]["resource_id"] == _rows(db)[0]["id"]


@pytest.mark.parametrize("failure", [
    stripe.APIError("Stripe had a problem", http_status=500),
    stripe.InvalidRequestError("bad request", None, http_status=400),
    stripe.IdempotencyError("Keys can only be used with the same parameters", http_status=400),
], ids=["stripe-500", "invalid-request", "key-mismatch"])
def test_a_failure_stripe_stores_against_the_key_removes_the_purchase_so_the_next_click_is_fresh(world, failure):
    db, fake = world
    fake.fail_next = failure
    with pytest.raises(type(failure)):
        _buy(db)
    assert _rows(db) == []  # no Session-less pending purchase left behind
    again = _buy(db)
    assert again.status_code == 200, again.text
    assert len(_rows(db)) == 1 and fake.calls[0]["key"] != fake.calls[1]["key"]


def test_two_clicks_that_race_the_insert_share_one_purchase(world, monkeypatch):
    db, fake = world
    first = _buy(db)
    assert first.status_code == 200
    coll = db.trainer_package_purchases
    real_find_one = coll.find_one
    hidden = {"once": True}

    async def find_one(query, projection=None, **kw):
        # The second request read before the first one's insert landed.
        if "open_attempt_key" in (query or {}) and hidden["once"]:
            hidden["once"] = False
            return None
        return await real_find_one(query, projection, **kw)

    monkeypatch.setattr(coll, "find_one", find_one)
    second = _buy(db)
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert len(_rows(db)) == 1 and fake.sessions_made == 1


def test_a_request_while_the_key_is_in_flight_waits_for_the_stored_session(world):
    db, fake = world
    key_holder = _buy(db)  # creates the row and its Session
    assert key_holder.status_code == 200
    row = _rows(db)[0]
    session_id, url = row.pop("stripe_checkout_session_id"), row.pop("stripe_checkout_url")

    def other_request_finishes():
        row["stripe_checkout_session_id"], row["stripe_checkout_url"] = session_id, url

    fake.on_create = other_request_finishes
    fake.fail_next = _in_flight()
    waiter = _buy(db)
    assert waiter.status_code == 200, waiter.text
    assert waiter.json()["url"] == url and fake.sessions_made == 1 and len(_rows(db)) == 1
    assert _rows(db)  # the in-flight answer never removes the purchase


@pytest.mark.parametrize("finish", [
    lambda row: row.update(status="active"),
    lambda row: row.update(status="failed"),
    lambda row: row.update(settlement_status="processing", authorized_at="2026-11-09T12:00:00+00:00"),
    lambda row: row.update(checkout_open_until=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()),
], ids=["completed", "failed", "bank-transfer-authorised", "expired"])
def test_a_new_attempt_after_completion_authorisation_failure_or_expiry_is_fresh(world, finish):
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    finish(old)
    again = _buy(db)
    assert again.status_code == 200, again.text
    assert len(_rows(db)) == 2 and fake.sessions_made == 2
    new = _rows(db)[1]
    assert new["id"] != old["id"] and old["open_attempt_key"] is None
    assert fake.calls[-1]["key"] == route.checkout_idempotency_key(new["id"])


@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded",
                                        "checkout.session.async_payment_failed", "checkout.session.expired"])
def test_the_webhook_closes_the_attempt(world, monkeypatch, event_type):
    db, fake = world
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    assert _buy(db).status_code == 200
    row = _rows(db)[0]
    payment_status = "unpaid" if event_type == "checkout.session.completed" else "paid"
    r = _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={
        "id": f"evt_{event_type}", "type": event_type,
        # FF-33-R005 (#1614): the purchase's own Session, as Stripe reports it; only that closes the attempt.
        "data": {"object": {**_paid_session_of(row), "metadata": {"trainer_package_purchase_id": row["id"]},
                            "payment_intent": "pi_1", "payment_status": payment_status}},
    })
    assert r.status_code == 200, r.text
    assert row["open_attempt_key"] is None
    again = _buy(db)
    assert again.status_code == 200 and len(_rows(db)) == 2


@pytest.mark.parametrize("change", [
    lambda pkg: pkg.update(price=pkg["price"] + 100),
    lambda pkg: pkg.update(lesson_credits=pkg["lesson_credits"] + 2),
    lambda pkg: pkg.update(credit_expiry={"expires": True, "expires_after_days": 90, "at_expiry": "forfeit",
                                          "refund_form": None, "terms_version": 1}),
    lambda pkg: pkg.update(name="12-Lesson Package"),
], ids=["price", "credits", "expiry", "name"])
def test_changed_terms_start_a_fresh_purchase_and_expire_the_old_session(world, change, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages,credit_expiry")  # expiry terms reach a purchase only then
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    change(db.trainer_packages.rows[0])
    again = _buy(db)
    assert again.status_code == 200, again.text
    assert len(_rows(db)) == 2 and fake.sessions_made == 2
    assert old["open_attempt_key"] is None
    assert fake.expired == [old["stripe_checkout_session_id"]]  # the old tab can no longer pay


def test_an_old_session_that_was_just_paid_starts_nothing_new(world):
    db, fake = world
    assert _buy(db).status_code == 200
    db.trainer_packages.rows[0]["price"] += 100
    fake.session_status[_rows(db)[0]["stripe_checkout_session_id"]] = "complete"  # paid, webhook not in yet
    r = _buy(db)
    assert r.status_code == 409 and "may have just gone through" in r.json()["detail"]
    assert len(_rows(db)) == 1 and fake.sessions_made == 1 and _rows(db)[0]["open_attempt_key"]


# Inside the reuse window, a click asks Stripe whether the stored Session is still open
# (Stripe sandbox check of #1316, 9 Nov: an early expiry with no webhook handed back a dead link).

def test_a_session_expired_early_inside_the_reuse_window_starts_fresh_without_its_webhook(world):
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    fake.session_status[old["stripe_checkout_session_id"]] = "expired"  # expired from the dashboard; no webhook
    r = _buy(db)
    assert r.status_code == 200, r.text
    assert r.json()["stripe_checkout_session_id"] != old["stripe_checkout_session_id"]
    assert len(_rows(db)) == 2 and old["open_attempt_key"] is None and fake.sessions_made == 2
    assert fake.expire_attempts == []  # already expired: nothing to expire


def test_a_session_stripe_cannot_find_inside_the_reuse_window_starts_fresh(world):
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]

    def missing(session_id, params=None, options=None):
        raise stripe.InvalidRequestError("No such checkout.session", "session", code="resource_missing",
                                         http_status=404)

    fake.checkout.sessions.retrieve = missing
    r = _buy(db)
    assert r.status_code == 200, r.text
    assert len(_rows(db)) == 2 and old["open_attempt_key"] is None and fake.sessions_made == 2


def test_a_session_paid_inside_the_reuse_window_is_never_handed_back_or_doubled(world):
    """Paid, webhook not in yet: neither the paid Session's link nor a second payable Session."""
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    fake.session_status[old["stripe_checkout_session_id"]] = "complete"
    r = _buy(db)
    assert r.status_code == 409 and "may have just gone through" in r.json()["detail"]
    assert len(_rows(db)) == 1 and fake.sessions_made == 1 and old["open_attempt_key"]


def test_an_open_session_is_reused_after_one_status_read(world):
    db, fake = world
    first = _buy(db)
    second = _buy(db)
    assert first.json() == second.json() and fake.sessions_made == 1
    assert fake.retrieved == [_rows(db)[0]["stripe_checkout_session_id"]]  # the first click read nothing


def test_when_stripe_cannot_answer_the_open_session_is_reused_as_before(world):
    db, fake = world
    first = _buy(db)

    def unreachable(session_id, params=None, options=None):
        raise stripe.APIConnectionError("Network error")

    fake.checkout.sessions.retrieve = unreachable
    second = _buy(db)
    assert second.status_code == 200 and second.json() == first.json()
    assert len(_rows(db)) == 1 and fake.sessions_made == 1 and fake.expire_attempts == []


def test_a_buyer_back_after_the_session_expired_buys_afresh(world):
    """The abandoned Session expired on Stripe; no webhook closed the row. A day later
    the next click must start a new purchase, not answer 409 for ever."""
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    old["checkout_open_until"] = past.isoformat()
    old["checkout_expires_at"] = int(past.timestamp())
    fake.session_status[old["stripe_checkout_session_id"]] = "expired"
    for _ in range(2):  # and again: it stays unblocked
        r = _buy(db)
        assert r.status_code == 200, r.text
    assert len(_rows(db)) == 2 and old["open_attempt_key"] is None
    assert fake.expire_attempts == []  # Stripe reports it expired, so there is nothing to expire


def test_a_session_paid_before_expiry_whose_webhook_never_came_never_allows_a_second_payment(world):
    """Past expires_at the clock says nothing: a Session paid before its expiry stays
    complete. With its webhook late or lost, buying again must not open a second
    payable Session (two charges once the late event lands)."""
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    past = datetime.now(timezone.utc) - timedelta(hours=2)
    old["checkout_open_until"] = past.isoformat()
    old["checkout_expires_at"] = int(past.timestamp())
    fake.session_status[old["stripe_checkout_session_id"]] = "complete"
    r = _buy(db)
    assert r.status_code == 409 and "may have just gone through" in r.json()["detail"]
    assert len(_rows(db)) == 1 and fake.sessions_made == 1 and old["open_attempt_key"]


def test_an_expire_refused_because_stripe_already_expired_it_starts_fresh(world):
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    old["checkout_open_until"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    fake.session_status[old["stripe_checkout_session_id"]] = "expired"  # expired early on Stripe's side
    r = _buy(db)
    assert r.status_code == 200, r.text
    assert len(_rows(db)) == 2 and old["open_attempt_key"] is None


def test_a_double_click_after_a_terms_change_shares_the_new_purchase(world):
    db, fake = world
    assert _buy(db).status_code == 200
    db.trainer_packages.rows[0]["price"] += 100
    first, second = _buy(db), _buy(db)
    assert first.status_code == 200 and second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json() and len(_rows(db)) == 2 and fake.sessions_made == 2


def test_a_raced_click_started_on_other_terms_is_not_reused(world, monkeypatch):
    db, fake = world
    assert _buy(db).status_code == 200
    db.trainer_packages.rows[0]["price"] += 100  # this click sees the new price
    coll = db.trainer_package_purchases
    real_find_one = coll.find_one
    hidden = {"once": True}

    async def find_one(query, projection=None, **kw):
        # Read before the other click's row (old terms) was visible, so no close happens.
        if "open_attempt_key" in (query or {}) and hidden["once"]:
            hidden["once"] = False
            return None
        return await real_find_one(query, projection, **kw)

    monkeypatch.setattr(coll, "find_one", find_one)
    r = _buy(db)
    assert r.status_code == 409, r.text
    assert len(_rows(db)) == 1 and fake.sessions_made == 1


def test_a_url_is_never_returned_for_a_purchase_another_request_removed(world):
    db, fake = world

    def other_request_removes_the_row():
        db.trainer_package_purchases.rows.clear()

    fake.on_create = other_request_removes_the_row
    r = _buy(db)
    assert r.status_code == 409 and "url" not in r.json()


def test_switching_rail_supersedes_the_card_checkout_and_another_rider_is_its_own(world, monkeypatch):
    db, fake = world
    monkeypatch.setattr(route, "_bank_transfer_available", lambda: True)
    db.riders.rows.append({**RIDER, "id": "rider-2", "full_name": "Kim Rider"})
    assert _buy(db).status_code == 200
    card = _rows(db)[0]
    bank = _buy(db, rail="bank_transfer")
    assert bank.status_code == 200, bank.text
    # One way to pay at a time: the card Checkout is expired and its attempt closed.
    assert fake.expired == [card["stripe_checkout_session_id"]] and card["open_attempt_key"] is None
    assert _buy(db, rider_id="rider-2").status_code == 200
    open_keys = {r["open_attempt_key"] for r in _rows(db) if r["open_attempt_key"]}
    assert len(open_keys) == 2 and fake.sessions_made == 3


def test_two_buyers_never_share_a_key():
    a = route.purchase_attempt_key("owner-1", "tpkg-1", "rider-1")
    b = route.purchase_attempt_key("owner-2", "tpkg-1", "rider-1")
    assert a != b and a.startswith("tpa_") and "owner" not in a
    assert route.checkout_idempotency_key("tpp_1") != route.checkout_idempotency_key("tpp_2")


def test_two_buyers_get_their_own_purchases(world):
    db, fake = world
    other = _owner(id="owner-2", email="owner2@example.com")
    db.users.rows.append(other)
    db.riders.rows.append({**RIDER, "id": "rider-9", "account_user_id": "owner-2"})
    a = _buy(db)
    b = _buy(db, user=other, rider_id="rider-9")
    assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
    assert a.json()["url"] != b.json()["url"] and len(_rows(db)) == 2
    assert len({c["key"] for c in fake.calls}) == 2


def test_the_session_expires_after_the_reuse_window_and_both_are_stored(world):
    db, fake = world
    assert _buy(db).status_code == 200
    row = _rows(db)[0]
    created = datetime.fromisoformat(row["created_at"])
    assert datetime.fromisoformat(row["checkout_open_until"]) == created + route.CHECKOUT_REUSE_WINDOW
    assert row["checkout_expires_at"] == int((created + route.CHECKOUT_SESSION_LIFETIME).timestamp())
    assert fake.calls[0]["params"]["expires_at"] == row["checkout_expires_at"]
    assert route.CHECKOUT_SESSION_LIFETIME - route.CHECKOUT_REUSE_WINDOW >= timedelta(minutes=30)
    assert route.CHECKOUT_SESSION_LIFETIME <= timedelta(hours=24)


def test_stripe_error_classification():
    assert route.stripe_key_in_flight(_in_flight())
    assert not route.stripe_key_in_flight(stripe.IdempotencyError("mismatch", http_status=400))
    assert route.stripe_error_is_transient(stripe.APIConnectionError("down"))
    assert route.stripe_error_is_transient(stripe.RateLimitError("slow down", http_status=429))
    assert not route.stripe_error_is_transient(stripe.APIError("boom", http_status=500))


def test_the_unique_open_attempt_index_is_created_at_startup():
    lifespan = (_HERE.parent / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert "trainer_package_purchases.create_index" in lifespan and '"open_attempt_key"' in lifespan
    assert "partialFilterExpression" in lifespan


def test_a_session_stripe_cannot_find_does_not_block_for_ever(world):
    """After a key or mode change Stripe answers resource_missing: nothing is payable there."""
    db, fake = world
    assert _buy(db).status_code == 200
    old = _rows(db)[0]
    old["checkout_open_until"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()

    def missing(session_id, params=None, options=None):
        raise stripe.InvalidRequestError("No such checkout.session", "session", code="resource_missing",
                                         http_status=404)

    fake.checkout.sessions.retrieve = missing
    r = _buy(db)
    assert r.status_code == 200, r.text
    assert len(_rows(db)) == 2 and old["open_attempt_key"] is None


def test_a_session_made_for_an_attempt_closed_meanwhile_is_expired_not_returned(world):
    """Terms changed while this request was creating its Session: another click closed the
    attempt. The late Session is neither stored nor handed back, and is expired on Stripe."""
    db, fake = world

    def another_click_closes_the_attempt():
        _rows(db)[0]["open_attempt_key"] = None

    fake.on_create = another_click_closes_the_attempt
    r = _buy(db)
    assert r.status_code == 409 and "url" not in r.json()
    assert not _rows(db)[0].get("stripe_checkout_session_id")
    assert fake.expired == ["cs_test_1"]


def test_the_webhook_keeps_the_attempt_open_when_applying_the_event_fails(world, monkeypatch):
    db, fake = world
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    assert _buy(db).status_code == 200
    row = _rows(db)[0]
    original_update = db.trainer_package_purchases.update_one

    async def failing_update(query, update, **kw):
        if (update or {}).get("$set", {}).get("status") == "active":
            raise RuntimeError("database hiccup")
        return await original_update(query, update, **kw)

    monkeypatch.setattr(db.trainer_package_purchases, "update_one", failing_update)
    r = _webhook_client(db).post("/api/webhook/stripe-trainer-packages", json={
        "id": "evt_fail", "type": "checkout.session.completed",
        "data": {"object": {**_paid_session_of(row), "metadata": {"trainer_package_purchase_id": row["id"]},
                            "payment_intent": "pi_1"}},
    })
    assert r.status_code == 500
    assert row["open_attempt_key"]  # still open: the next click refuses rather than starting fresh


def test_a_click_on_other_terms_acting_on_a_stale_read_never_leaves_two_payable_sessions(world, monkeypatch):
    """Click A's row is read by click B before A stored its Session. B must not close A's
    attempt on that stale copy (skipping the expire) and start a second payable Checkout."""
    db, fake = world
    assert _buy(db).status_code == 200  # A: row X with Session S_X
    x = _rows(db)[0]
    stale = {k: v for k, v in x.items() if k not in ("stripe_checkout_session_id", "stripe_checkout_url")}
    db.trainer_packages.rows[0]["price"] += 100  # B buys on other terms
    coll = db.trainer_package_purchases
    real_find_one = coll.find_one
    served = {"once": True}

    async def find_one(query, projection=None, **kw):
        if "open_attempt_key" in (query or {}) and served["once"]:
            served["once"] = False
            return dict(stale)  # B's read, taken before A's store landed
        return await real_find_one(query, projection, **kw)

    monkeypatch.setattr(coll, "find_one", find_one)
    r = _buy(db)
    assert r.status_code == 409, r.text
    assert fake.sessions_made == 1 and len(_rows(db)) == 1 and x["open_attempt_key"]
    assert fake.expired == []  # S_X stays the one payable Session; nothing new was opened beside it
