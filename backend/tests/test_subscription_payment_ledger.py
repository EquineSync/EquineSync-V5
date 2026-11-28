"""Subscription payment facts and the 60-day retained-payment check
(FF-27-R006, founder row B19). Real Mongo, private database per test."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

from core import subscription_payment_ledger as ledger
from core.store_subscription_events import StoreEvent
from routes import store_subscriptions_webhook as store_hook
from routes import subscriptions_webhook_handlers as H

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_real_stripe(monkeypatch):
    """A dispute that isn't a subscription's reads its payment intent for a reinstatement fee (#960): no network here."""
    monkeypatch.setattr(H, "_read_fee_payment_intent", lambda pi_id: {"id": pi_id, "metadata": {}})


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ledger_{uuid.uuid4().hex[:8]}"]
        try:
            await callback(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


async def _sub(db, account="barn_a", **extra):
    await db.subscriptions.insert_one({"id": f"sub_{account}", "barn_id": account, "stripe_subscription_id": f"sub_{account}",
                                       "stripe_customer_id": f"cus_{account}", "status": "active", **extra})


async def _fact(db, kind, days, account="barn_a"):
    await ledger.record(db, key=f"t:{uuid.uuid4().hex}", account_id=account, source=ledger.SOURCE_STRIPE, kind=kind, at=_ago(days))


def test_sixty_days_of_continuous_paid_membership():
    async def check(db):
        await _sub(db)
        await _fact(db, ledger.KIND_PAID, 70)
        await _fact(db, ledger.KIND_PAID, 40)
        result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
        assert result["eligible"] and result["settled_since"] == _ago(70) and not result["reversed"]
        assert result["source"] == ledger.SOURCE_STRIPE
        assert not (await ledger.retained_payment(db, account_id="barn_a", min_days=90, now=NOW))["eligible"]
        assert not (await ledger.retained_payment(db, account_id="barn_b", now=NOW))["eligible"]
    _scenario(check)


def test_a_refund_dispute_or_cancellation_restarts_the_clock():
    for kind in (ledger.KIND_REFUNDED, ledger.KIND_DISPUTED, ledger.KIND_CANCELED):
        async def check(db, kind=kind):
            await _sub(db)
            await _fact(db, ledger.KIND_PAID, 100)
            await _fact(db, kind, 20)
            result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
            assert not result["eligible"] and result["reversed"] and result["settled_since"] == _ago(20)
            await _fact(db, ledger.KIND_PAID, 10)
            result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
            assert result["settled_since"] == _ago(20) and not result["eligible"]
        _scenario(check)


def test_a_fee_payment_is_no_disruption():
    """#960: a reinstatement fee isn't membership, so paying one leaves the run as it was, whatever its refs say."""
    async def check(db):
        await _sub(db)
        await _fact(db, ledger.KIND_PAID, 70)
        await _fact(db, ledger.KIND_FEE_PAID, 10)
        result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
        assert result["eligible"] and result["settled_since"] == _ago(70) and not result["reversed"]
    _scenario(check)


def test_two_tabs_share_one_stripe_customer_on_real_mongo():
    """#960 round 14: the stamp's own query, where a fake can't prove it: a missing field and a null both take it."""
    import threading
    from types import SimpleNamespace

    from routes.subscriptions import _ensure_stripe_customer

    async def check(db):
        for name, field in (("barn_missing", {}), ("barn_null", {"stripe_customer_id": None})):
            await db.barns.insert_one({"id": name, **field})
            both, made, deleted, lock = threading.Barrier(2, timeout=5), [], [], threading.Lock()

            def create(params):
                both.wait()
                # The barrier lets both calls go at once; the lock gives each its own id. Without it one call could
                # append and then read the other's id, both would return the same one, and nothing would be deleted.
                with lock:
                    customer_id = f"cus_{len(made) + 1}"
                    made.append(customer_id)
                return {"id": customer_id}

            client = SimpleNamespace(v1=SimpleNamespace(customers=SimpleNamespace(create=create, delete=deleted.append)))
            ids = await asyncio.gather(*[_ensure_stripe_customer(db, {"id": "owner-1"}, {"id": name}, client=client)
                                         for _ in range(2)])
            stored = (await db.barns.find_one({"id": name}))["stripe_customer_id"]
            assert ids == [stored, stored] and len(deleted) == 1 and deleted[0] != stored
    _scenario(check)


def test_an_old_disruption_before_a_fresh_sixty_day_run_is_fine():
    async def check(db):
        await _sub(db)
        await _fact(db, ledger.KIND_PAID, 200)
        await _fact(db, ledger.KIND_REFUNDED, 150)
        await _fact(db, ledger.KIND_PAID, 65)
        result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
        # the membership carried on after the refund, so the run starts there
        assert result["eligible"] and result["settled_since"] == _ago(150) and not result["reversed"]
    _scenario(check)


def test_a_prepaid_plan_restarts_at_the_disruption_not_its_next_renewal():
    async def check(db):
        await _sub(db)
        await _fact(db, ledger.KIND_PAID, 90)        # an annual payment
        await _fact(db, ledger.KIND_CANCELED, 70)    # cancelled, then undone; no new payment until renewal
        result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
        assert result["eligible"] and result["settled_since"] == _ago(70)
    _scenario(check)


def test_a_run_restarts_at_the_first_payment_after_the_subscription_ended():
    async def check(db):
        await _sub(db)
        await _fact(db, ledger.KIND_PAID, 200)
        await ledger.record(db, key="t:end", account_id="barn_a", source=ledger.SOURCE_STRIPE, kind=ledger.KIND_CANCELED,
                            at=_ago(100), refs={"terminal": True})
        assert (await ledger.retained_payment(db, account_id="barn_a", now=NOW))["settled_since"] is None
        await _fact(db, ledger.KIND_PAID, 30)
        result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
        assert result["settled_since"] == _ago(30) and not result["eligible"]
    _scenario(check)


def test_membership_must_be_active_and_not_ending():
    for extra in ({"status": "past_due"}, {"status": "trialing"}, {"cancel_at_period_end": True}, {"status": "canceled"}):
        async def check(db, extra=extra):
            await _sub(db, **extra)
            await _fact(db, ledger.KIND_PAID, 90)
            assert not (await ledger.retained_payment(db, account_id="barn_a", now=NOW))["eligible"]
        _scenario(check)


def _event(etype, obj, created=None):
    return {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": etype, "created": int((created or NOW).timestamp()),
            "data": {"object": obj}}


def test_stripe_paid_link_refund_and_dispute_are_recorded_once():
    async def check(db):
        await _sub(db)
        invoice = {"id": "in_1", "customer": "cus_barn_a", "amount_paid": 4999, "amount_due": 4999, "status": "paid",
                   "status_transitions": {"paid_at": int((NOW - timedelta(days=61)).timestamp())}}
        paid = _event("invoice.paid", invoice)
        assert (await H.process_event(db, paid))[0] == 200
        link = _event("invoice_payment.paid", {"invoice": "in_1", "amount_paid": 4999, "payment": {"type": "payment_intent", "payment_intent": "pi_1"}})
        assert (await H.process_event(db, link))[0] == 200
        assert (await db.payments.find_one({"stripe_payment_intent_id": "pi_1"}))["barn_id"] == "barn_a"
        assert (await ledger.retained_payment(db, account_id="barn_a", now=NOW))["eligible"]

        refund = _event("charge.refunded", {"id": "ch_1", "payment_intent": "pi_1", "amount_refunded": 4999})
        assert (await H.process_event(db, refund))[0] == 200
        assert (await H.process_event(db, {**refund, "id": f"evt_{uuid.uuid4().hex[:12]}"}))[0] == 200  # a second delivery
        dispute = _event("charge.dispute.created", {"id": "dp_1", "payment_intent": "pi_1", "amount": 4999, "status": "needs_response"})
        assert (await H.process_event(db, dispute))[0] == 200
        kinds = sorted(r["kind"] for r in await db[ledger.COLLECTION].find({"account_id": "barn_a"}).to_list(None))
        assert kinds == ["disputed", "paid", "refunded"]
        result = await ledger.retained_payment(db, account_id="barn_a", now=NOW)
        assert not result["eligible"] and result["reversed"]
        assert (await db.payments.find_one({"stripe_payment_intent_id": "pi_1"}))["stripe_dispute_status"] == "needs_response"
    _scenario(check)


def test_a_late_payment_intent_event_keeps_the_invoice_link_for_refunds():
    async def check(db):
        await _sub(db)
        invoice = {"id": "in_2", "customer": "cus_barn_a", "amount_paid": 4999, "amount_due": 4999, "status": "paid"}
        assert (await H.process_event(db, _event("invoice.paid", invoice)))[0] == 200
        link = _event("invoice_payment.paid", {"invoice": "in_2", "amount_paid": 4999, "payment": {"payment_intent": "pi_2"}})
        assert (await H.process_event(db, link))[0] == 200
        late = _event("payment_intent.succeeded", {"id": "pi_2", "customer": "cus_barn_a", "amount": 4999, "currency": "usd"})
        assert (await H.process_event(db, late))[0] == 200
        assert (await db.payments.find_one({"stripe_payment_intent_id": "pi_2"}))["stripe_invoice_id"] == "in_2"
        await db.payments.update_one({"stripe_payment_intent_id": "pi_2"}, {"$set": {"refunded_amount_cents": 1000}})
        refund = _event("charge.refunded", {"id": "ch_2", "payment_intent": "pi_2", "amount_refunded": 1000})
        assert (await H.process_event(db, refund))[0] == 200
        assert await db[ledger.COLLECTION].count_documents({"kind": ledger.KIND_REFUNDED}) == 1
        row = await db.payments.find_one({"stripe_payment_intent_id": "pi_2"})
        assert row["refunded_amount_cents"] == 1000 and row["stripe_amount_refunded_cents"] == 1000  # the admin total is untouched
    _scenario(check)


def test_charges_that_did_not_pay_a_subscription_are_ignored():
    async def check(db):
        await db.payments.insert_one({"stripe_payment_intent_id": "pi_pkg", "barn_id": "barn_a", "subscription_id": None})
        for etype, obj in [("charge.refunded", {"id": "ch_pkg", "payment_intent": "pi_pkg", "amount_refunded": 100}),
                           ("charge.dispute.created", {"id": "dp_x", "payment_intent": "pi_other", "amount": 100})]:
            status, body = await H.process_event(db, _event(etype, obj))
            assert status == 200 and body["status"] == H.STATUS_NOT_SUBSCRIPTION
        assert await db[ledger.COLLECTION].count_documents({}) == 0
    _scenario(check)


def test_a_free_invoice_is_not_a_payment_and_an_unsynced_link_retries():
    async def check(db):
        await _sub(db)
        free = _event("invoice.paid", {"id": "in_trial", "customer": "cus_barn_a", "amount_paid": 0, "amount_due": 0, "status": "paid"})
        assert (await H.process_event(db, free))[0] == 200
        assert await db[ledger.COLLECTION].count_documents({}) == 0
        early = _event("invoice_payment.paid", {"invoice": "in_unknown", "payment": {"payment_intent": "pi_9"}})
        try:
            await H.process_event(db, early)
            raise AssertionError("expected a retry")
        except H.HTTPException as exc:
            assert exc.status_code == 503
    _scenario(check)


def test_cancellations_are_one_fact_per_date():
    async def check(db):
        obj = {"id": "sub_barn_a", "status": "active", "cancel_at_period_end": True,
               "cancel_at": int((NOW + timedelta(days=20)).timestamp()), "canceled_at": int(NOW.timestamp())}
        await H._record_cancellation(db, "barn_a", "sub_barn_a", obj)
        await H._record_cancellation(db, "barn_a", "sub_barn_a", obj)
        await H._record_cancellation(db, "barn_a", "sub_barn_a", {"id": "sub_barn_a", "status": "active"})
        assert await db[ledger.COLLECTION].count_documents({"kind": ledger.KIND_CANCELED}) == 1
    _scenario(check)


def _store(event_type, *, period="NORMAL", cancel_reason=None, event_id=None):
    return StoreEvent(event_id=event_id or uuid.uuid4().hex, event_type=event_type, app_user_id="u1", candidate_user_ids=("u1",),
                      store="app_store", raw_store="APP_STORE", environment="production", product_id="p", new_product_id=None,
                      period_type=period, event_at=_ago(5), event_at_ms=None, purchased_at=None, expiration_at=None,
                      cancel_reason=cancel_reason, expiration_reason=None, transaction_id=None, original_transaction_id=None)


def test_a_store_refund_ends_the_run_so_a_resubscription_starts_fresh():
    async def check(db):
        await _sub(db, account="acct_r")
        await ledger.record(db, key="t:p0", account_id="acct_r", source=ledger.SOURCE_STORE, kind=ledger.KIND_PAID, at=_ago(70))
        refund = _store("CANCELLATION", cancel_reason="CUSTOMER_SUPPORT")
        refund = refund.__class__(**{**refund.__dict__, "event_at": _ago(60)})
        await store_hook._record_ledger_fact(db, refund, account_id="acct_r")
        await ledger.record(db, key="t:p1", account_id="acct_r", source=ledger.SOURCE_STORE, kind=ledger.KIND_PAID, at=_ago(20))
        result = await ledger.retained_payment(db, account_id="acct_r", now=NOW)
        assert result["settled_since"] == _ago(20) and not result["eligible"]
    _scenario(check)


def test_unpaid_or_paused_stripe_subscription_is_a_lapse():
    async def check(db):
        await H._record_cancellation(db, "barn_a", "sub_barn_a", {"id": "sub_barn_a", "status": "unpaid", "current_period_start": 1})
        await H._record_cancellation(db, "barn_a", "sub_barn_a", {"id": "sub_barn_a", "status": "unpaid", "current_period_start": 1})
        rows = await db[ledger.COLLECTION].find({"kind": ledger.KIND_CANCELED}).to_list(None)
        assert len(rows) == 1 and rows[0]["refs"]["terminal"] is True
    _scenario(check)


def test_store_events_become_payment_facts():
    async def check(db):
        renewal = _store("RENEWAL", event_id="rc_1")
        for event in (renewal, renewal, _store("INITIAL_PURCHASE", period="TRIAL"), _store("RENEWAL", period="PROMOTIONAL"),
                      _store("CANCELLATION", cancel_reason="CUSTOMER_SUPPORT"), _store("CANCELLATION", cancel_reason="UNSUBSCRIBE"),
                      _store("EXPIRATION"), _store("BILLING_ISSUE"), _store("UNCANCELLATION")):
            await store_hook._record_ledger_fact(db, event, account_id="acct_t")
        kinds = sorted(r["kind"] for r in await db[ledger.COLLECTION].find({"account_id": "acct_t"}).to_list(None))
        assert kinds == ["canceled", "canceled", "paid", "payment_failed", "refunded"]
        await store_hook._record_ledger_fact(db, _store("SUBSCRIPTION_PAUSED"), account_id="acct_t")
        paused = await db[ledger.COLLECTION].find_one({"refs.event_type": "SUBSCRIPTION_PAUSED"})
        assert paused["kind"] == ledger.KIND_CANCELED and paused["refs"]["terminal"] is True
        assert all(r["source"] == ledger.SOURCE_STORE for r in await db[ledger.COLLECTION].find().to_list(None))
    _scenario(check)
