"""FF-01-R010 item 3 (lead, 9 Nov 2026): a retry never repeats a write, for the
trainer package purchase.

A double click, a network retry or a second tab reuses the one open pending
purchase for the same buyer, package, rider and rail, and its one Checkout
Session. Stripe gets an idempotency key built from the stored purchase id, with
parameters built only from the stored purchase. A completed, failed or expired
attempt, or a changed price, starts a fresh purchase. Two buyers never share a
key.

The fake Stripe behaves like Stripe's idempotency layer: the same key with the
same parameters returns the same Session, the same key with different
parameters is an error, and a key still in flight can answer IdempotencyError.
The fake database enforces the unique open-attempt index the app creates at
startup.
"""
from __future__ import annotations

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
    _Collection, _FakeDB, _FakeStripeObj, _client, _owner, _package_row, _trainer,
)
from routes import trainer_billing_packages as route  # noqa: E402


class _IdempotentStripe:
    """Stripe's idempotency rules, for Checkout Session create only."""

    def __init__(self):
        self.calls: List[Dict[str, Any]] = []
        self.by_key: Dict[str, Dict[str, Any]] = {}
        self.sessions_made = 0
        self.fail_next: Exception | None = None
        self.on_create = None  # side effect run before answering (the other request finishing)
        self.v1 = self
        self.checkout = type("Checkout", (), {"sessions": type("Sessions", (), {"create": self._create})()})()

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
                raise stripe.IdempotencyError("Keys for idempotent requests can only be used with the same parameters")
            return _FakeStripeObj(stored["session"])
        self.sessions_made += 1
        session = {"id": f"cs_test_{self.sessions_made}", "url": f"https://checkout.stripe.com/c/s{self.sessions_made}"}
        if key:
            self.by_key[key] = {"params": copy.deepcopy(params), "session": session}
        return _FakeStripeObj(session)


class _UniqueOpenAttempts(_Collection):
    """The startup index: one row per non-null open_attempt_key."""

    async def insert_one(self, doc, **kwargs):
        key = doc.get("open_attempt_key")
        if isinstance(key, str) and any(r.get("open_attempt_key") == key for r in self.rows):
            raise DuplicateKeyError("E11000 duplicate key error collection: trainer_package_purchases")
        return await super().insert_one(doc, **kwargs)


RIDER = {"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult",
         "account_user_id": "owner-1"}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    fake = _IdempotentStripe()
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: fake)
    monkeypatch.setattr(route.asyncio, "sleep", _no_sleep)
    db = _FakeDB()
    db._collections["trainer_package_purchases"] = _UniqueOpenAttempts([])
    db.trainer_packages.rows.append(_package_row())
    db.riders.rows.append(dict(RIDER))
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    return db, fake


async def _no_sleep(*_a, **_k):
    return None


def _buy(db, user=None, rider_id="rider-1", rail="card"):
    client, _ = _client(user or _owner(), db)
    return client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": rider_id, "payment_rail": rail})


def _rows(db):
    return db.trainer_package_purchases.rows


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
    fake.fail_next = stripe.IdempotencyError("A request with this key is already in progress")
    waiter = _buy(db)
    assert waiter.status_code == 200, waiter.text
    assert waiter.json()["url"] == url and fake.sessions_made == 1 and len(_rows(db)) == 1


@pytest.mark.parametrize("finish", [
    lambda row: row.update(status="active"),
    lambda row: row.update(status="failed"),
    lambda row: row.update(checkout_open_until=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()),
], ids=["completed", "failed", "expired"])
def test_a_new_attempt_after_completion_failure_or_expiry_is_fresh(world, finish):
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


def test_a_changed_price_starts_a_fresh_purchase(world):
    db, fake = world
    assert _buy(db).status_code == 200
    db.trainer_packages.rows[0]["price"] = db.trainer_packages.rows[0]["price"] + 100
    again = _buy(db)
    assert again.status_code == 200, again.text
    assert len(_rows(db)) == 2 and fake.sessions_made == 2
    assert _rows(db)[0]["open_attempt_key"] is None


def test_another_rail_or_rider_is_its_own_attempt(world, monkeypatch):
    db, fake = world
    monkeypatch.setattr(route, "_bank_transfer_available", lambda: True, raising=False)
    db.riders.rows.append({**RIDER, "id": "rider-2", "full_name": "Kim Rider"})
    assert _buy(db).status_code == 200
    assert _buy(db, rider_id="rider-2").status_code == 200
    assert len({r["open_attempt_key"] for r in _rows(db)}) == 2


def test_two_buyers_never_share_a_key():
    a = route.purchase_attempt_key("owner-1", "tpkg-1", "rider-1", "card")
    b = route.purchase_attempt_key("owner-2", "tpkg-1", "rider-1", "card")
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


def test_the_unique_open_attempt_index_is_created_at_startup():
    lifespan = (_HERE.parent / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert "trainer_package_purchases.create_index" in lifespan and '"open_attempt_key"' in lifespan
    assert "partialFilterExpression" in lifespan
