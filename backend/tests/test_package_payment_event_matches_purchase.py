"""FF-33-R005 (#1614): a package payment event changes a purchase only when it
is that purchase's own payment.

A signed Stripe event names the purchase in its metadata. That says which
purchase the payer meant, not which payment was made. Before this change any
paid Checkout Session naming a purchase issued its credits: a second event
refilled used credits, and a late event re-activated a purchase that had
already failed.

Now an event changes the purchase only when
- its Checkout Session is the one saved on the purchase,
- its integer amount and its currency are the purchase's, and
- the purchase is still pending (a bank transfer that is processing is
  still pending).

Anything else changes nothing and is recorded in the event ledger as failed,
with the reason. A repeat of the purchase's own payment, once it has been
applied, changes nothing and is recorded as ok.

Every purchase here is bought through the real purchase route, so the saved
Session and amount are the ones the app wrote. The fake Stripe and database
are those of test_package_purchase_retry_once.py.
"""
from __future__ import annotations

import copy
import itertools
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import stripe  # noqa: E402

from test_trainer_billing_packages import _FakeStripeObj, _admin, _client, _webhook_client  # noqa: E402
from test_package_purchase_retry_once import _buy, _rows, world  # noqa: E402,F401  (world is a fixture)
from routes import trainer_billing_packages as route  # noqa: E402

WEBHOOK = "/api/webhook/stripe-trainer-packages"
_event_ids = itertools.count(1)


@pytest.fixture(autouse=True)
def _unsigned_webhook(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_CONNECT_WEBHOOK_SECRET", raising=False)


def _bought(db, monkeypatch=None, rail="card") -> Dict[str, Any]:
    """A pending purchase, made by the purchase route. Returns the stored row itself."""
    if rail == "bank_transfer":
        monkeypatch.setattr(route, "_bank_transfer_available", lambda: True)
    before = len(_rows(db))
    r = _buy(db, rail=rail)
    assert r.status_code == 200, r.text
    assert len(_rows(db)) == before + 1
    row = _rows(db)[-1]
    assert row["status"] == "pending" and row["stripe_checkout_session_id"] and row["amount_cents"] > 0
    return row


def _event(row, event_type="checkout.session.completed", **over) -> Dict[str, Any]:
    """What Stripe sends for the purchase's own paid Session, unless overridden."""
    obj = {"id": row["stripe_checkout_session_id"], "object": "checkout.session",
           "metadata": {"trainer_package_purchase_id": row["id"]}, "payment_intent": "pi_own",
           "payment_status": "paid", "amount_total": row["amount_cents"], "currency": "usd"}
    obj.update(over)
    for key in [k for k, v in obj.items() if v is _ABSENT]:
        del obj[key]
    return {"id": f"evt_{next(_event_ids)}", "type": event_type, "data": {"object": obj}}


_ABSENT = object()


def _post(db, event):
    r = _webhook_client(db).post(WEBHOOK, json=event)
    assert r.status_code == 200, r.text
    return next(e for e in db.trainer_package_billing_events.rows if e["id"] == event["id"])


def _notices(db, event_type):
    return [n for n in db.notifications.rows if n["event_type"] == event_type]


def _untouched(row):
    """Still as the purchase route left it: nothing issued, nothing recorded as paid, still reusable."""
    return (row["status"] == "pending" and row["lesson_credits_remaining"] == 0 and "activated_at" not in row
            and "stripe_payment_intent_id" not in row and "failed_at" not in row and bool(row["open_attempt_key"]))


# ---------------------------------------------------------------------------
# The purchase's own payment
# ---------------------------------------------------------------------------

def test_the_purchases_own_paid_session_issues_the_credits_once(world):
    db, _ = world
    row = _bought(db)
    ledger_row = _post(db, _event(row))
    assert row["status"] == "active" and row["lesson_credits_remaining"] == row["lesson_credits_total"] == 10
    assert row["stripe_payment_intent_id"] == "pi_own" and row["activated_at"]
    assert ledger_row["processing_status"] == "ok" and ledger_row["summary"] == f"purchase_activated {row['id']}"
    assert len(_notices(db, "trainer_package.purchased")) == 1


def test_the_currency_is_compared_without_regard_to_case(world):
    db, _ = world
    row = _bought(db)
    assert _post(db, _event(row, currency="USD"))["processing_status"] == "ok"
    assert row["status"] == "active"


# ---------------------------------------------------------------------------
# An authentic event that is not this purchase's payment
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded"])
@pytest.mark.parametrize("session_id", ["cs_test_someone_elses", _ABSENT], ids=["another-session", "no-session-id"])
def test_a_paid_session_that_is_not_the_purchases_own_issues_nothing(world, event_type, session_id):
    db, _ = world
    row = _bought(db)
    ledger_row = _post(db, _event(row, event_type, id=session_id))
    assert _untouched(row), row
    assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"session_mismatch {row['id']}"
    assert db.notifications.rows == []


@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded"])
@pytest.mark.parametrize("amount", ["one-cent-less", "one-cent-more", "absent", "as-text", "as-float", "true"])
def test_a_paid_session_for_another_amount_issues_nothing(world, event_type, amount):
    db, _ = world
    row = _bought(db)
    sent = {"one-cent-less": row["amount_cents"] - 1, "one-cent-more": row["amount_cents"] + 1, "absent": _ABSENT,
            "as-text": str(row["amount_cents"]), "as-float": float(row["amount_cents"]), "true": True}[amount]
    ledger_row = _post(db, _event(row, event_type, amount_total=sent))
    assert _untouched(row), row
    assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"amount_mismatch {row['id']}"
    assert db.notifications.rows == []


@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded"])
@pytest.mark.parametrize("currency", ["eur", "", _ABSENT], ids=["eur", "empty", "absent"])
def test_a_paid_session_in_another_currency_issues_nothing(world, event_type, currency):
    db, _ = world
    row = _bought(db)
    ledger_row = _post(db, _event(row, event_type, currency=currency))
    assert _untouched(row), row
    assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"currency_mismatch {row['id']}"
    assert db.notifications.rows == []


@pytest.mark.parametrize("payment_status", [_ABSENT, "", "requires_payment_method"], ids=["absent", "empty", "other"])
def test_a_completed_session_that_does_not_say_it_is_paid_issues_nothing(world, payment_status):
    db, _ = world
    row = _bought(db)
    ledger_row = _post(db, _event(row, payment_status=payment_status))
    assert _untouched(row), row
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == f"payment_status_unreadable {row['id']}"


def _bought_without_a_saved_session(db, fake):
    """Stripe's answer to the checkout request is lost, so the purchase holds no Session (the purchase
    route lets the Stripe failure through, as test_package_purchase_retry_once.py shows)."""
    fake.fail_next = stripe.APIConnectionError("network dropped")
    with pytest.raises(stripe.APIConnectionError):
        _buy(db)
    row = _rows(db)[-1]
    assert row["status"] == "pending" and not row.get("stripe_checkout_session_id") and row["open_attempt_key"]
    return row


@pytest.mark.parametrize("session_id", ["cs_test_any", _ABSENT, None], ids=["some-session", "no-session-id", "null-session-id"])
def test_a_purchase_with_no_saved_session_is_never_paid_by_an_event(world, session_id):
    """Nothing saved means nothing to match: not even an event that names no Session at all."""
    db, fake = world
    row = _bought_without_a_saved_session(db, fake)
    paid = {"id": session_id, "object": "checkout.session", "metadata": {"trainer_package_purchase_id": row["id"]},
            "payment_intent": "pi_x", "payment_status": "paid", "amount_total": row["amount_cents"], "currency": "usd"}
    if session_id is _ABSENT:
        del paid["id"]
    for number, event_type in enumerate(("checkout.session.completed", "checkout.session.async_payment_succeeded",
                                         "checkout.session.async_payment_failed", "checkout.session.expired")):
        event = {"id": f"evt_nosession_{number}", "type": event_type, "data": {"object": dict(paid)}}
        ledger_row = _post(db, event)
        if event_type != "checkout.session.expired":
            assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"session_mismatch {row['id']}"
        assert row["status"] == "pending" and row["lesson_credits_remaining"] == 0 and row["open_attempt_key"], event_type
    assert db.notifications.rows == []


def test_a_failed_row_is_replayed_when_stripe_sends_the_event_again(world):
    """A refused event stays replayable, as every failed ledger row is: the same event id is processed again."""
    db, _ = world
    row = _bought(db)
    event = _event(row, amount_total=row["amount_cents"] - 1)
    assert _post(db, event)["processing_status"] == "failed"
    r = _webhook_client(db).post(WEBHOOK, json=event)
    assert r.json() == {"ok": True}  # processed again, not answered as a duplicate
    assert _untouched(row)


# ---------------------------------------------------------------------------
# A purchase that already has its outcome
# ---------------------------------------------------------------------------

def test_a_second_event_for_the_same_payment_does_not_refill_used_credits(world):
    """Stripe (or an operator resync beside a late webhook) reports the same paid Session under another
    event id. The credits used since are the outcome being protected; they are lowered here directly, as
    a completed lesson would (the lesson routes need a real database)."""
    db, _ = world
    row = _bought(db)
    _post(db, _event(row))
    activated_at = row["activated_at"]
    row["lesson_credits_remaining"] = 7
    for event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        ledger_row = _post(db, _event(row, event_type))
        assert ledger_row["processing_status"] == "ok"
        assert ledger_row["summary"] == f"purchase_already_activated {row['id']}"
    assert row["lesson_credits_remaining"] == 7 and row["status"] == "active" and row["activated_at"] == activated_at
    assert len(_notices(db, "trainer_package.purchased")) == 1


@pytest.mark.parametrize("status", ["depleted", "refunded"])
@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded"])
def test_a_payment_reported_again_after_the_credits_were_used_up_or_refunded_issues_nothing(world, status, event_type):
    """Every status past pending except failed means the credits were issued. The status is set here as
    the lesson routes (the last credit used) and the refund route leave it; they need a real database and
    Stripe's refund calls."""
    db, _ = world
    row = _bought(db)
    _post(db, _event(row))
    row.update(status=status, lesson_credits_remaining=0)
    activated_at = row["activated_at"]
    ledger_row = _post(db, _event(row, event_type))
    assert ledger_row["processing_status"] == "ok"
    assert ledger_row["summary"] == f"purchase_already_activated {row['id']}"
    assert row["status"] == status and row["lesson_credits_remaining"] == 0 and row["activated_at"] == activated_at
    assert len(_notices(db, "trainer_package.purchased")) == 1


def test_the_acceptance_sequence_out_of_order_posts_one_capture(world, monkeypatch):
    """FF-33-R005's acceptance: one authentic capture sent twice, an older pending event, and variants in
    another currency and for another Session (another tenant's payment naming this purchase), all out of
    order. One capture posts; nothing regresses or is issued twice; the bad events change nothing."""
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    outcomes = [
        _post(db, _event(row, "checkout.session.async_payment_succeeded", currency="eur")),
        _post(db, _event(row, "checkout.session.async_payment_succeeded", id="cs_test_another_tenants")),
        _post(db, _event(row, "checkout.session.async_payment_succeeded")),                 # the capture
        _post(db, _event(row, payment_status="unpaid", payment_intent="pi_older")),         # the older pending event
        _post(db, _event(row, "checkout.session.async_payment_succeeded")),                 # the capture, sent again
        _post(db, _event(row, "checkout.session.async_payment_succeeded", amount_total=row["amount_cents"] + 100)),
        _post(db, _event(row, "checkout.session.async_payment_failed", id="cs_test_another_tenants", payment_status="unpaid")),
    ]
    assert [(o["processing_status"], o["summary"].split(" ")[0]) for o in outcomes] == [
        ("failed", "currency_mismatch"), ("failed", "session_mismatch"), ("ok", "purchase_activated"),
        ("ignored", "authorisation_after_outcome"), ("ok", "purchase_already_activated"),
        ("failed", "amount_mismatch"), ("failed", "session_mismatch")]
    assert row["status"] == "active" and row["settlement_status"] == "settled"
    assert row["lesson_credits_remaining"] == row["lesson_credits_total"] == 10
    assert row["stripe_payment_intent_id"] == "pi_own" and "authorized_at" not in row and "failed_at" not in row
    assert len(_notices(db, "trainer_package.purchased")) == 1 and len(db.notifications.rows) == 1
    assert len(db.trainer_package_billing_events.rows) == 7  # each event keeps its own ledger row


def test_another_paid_session_does_not_refill_an_active_purchase(world):
    db, _ = world
    row = _bought(db)
    _post(db, _event(row))
    row["lesson_credits_remaining"] = 7
    ledger_row = _post(db, _event(row, id="cs_test_someone_elses", payment_intent="pi_other"))
    assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"session_mismatch {row['id']}"
    assert row["lesson_credits_remaining"] == 7 and row["stripe_payment_intent_id"] == "pi_own"
    assert len(_notices(db, "trainer_package.purchased")) == 1


def test_a_late_success_never_revives_a_purchase_whose_bank_transfer_was_returned(world, monkeypatch):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    _post(db, _event(row, payment_status="unpaid"))
    assert _post(db, _event(row, "checkout.session.async_payment_failed", payment_status="unpaid"))["processing_status"] == "ok"
    assert row["status"] == "failed" and row["returned_payment_fee_due_cents"] == 2500
    ledger_row = _post(db, _event(row, "checkout.session.async_payment_succeeded"))
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == f"activation_after_failed {row['id']}"
    assert row["status"] == "failed" and row["lesson_credits_remaining"] == 0 and "activated_at" not in row
    assert _notices(db, "trainer_package.purchased") == []


def _deliver_first(db, monkeypatch, competing_event, when):
    """A real second delivery that lands between this delivery's read of the purchase and its write:
    the competing event is posted to the webhook just before the first write that `when` picks."""
    original = db.trainer_package_purchases.update_one
    state = {"delivered": False}

    async def racing(query, update, **kw):
        if not state["delivered"] and when((update or {}).get("$set", {})):
            state["delivered"] = True
            state["ledger_row"] = _post(db, competing_event)
            state["row"] = dict(_rows(db)[-1])
        return await original(query, update, **kw)

    monkeypatch.setattr(db.trainer_package_purchases, "update_one", racing)
    return state


def test_an_activation_that_loses_to_another_delivery_issues_nothing_twice(world, monkeypatch):
    """Two deliveries read the purchase as pending; the other one's write lands first. The loser's write
    matches nothing; it reads the purchase again and answers that the payment was already applied. The
    credits are issued once and the trainer is told once."""
    db, _ = world
    row = _bought(db)
    race = _deliver_first(db, monkeypatch, _event(row, "checkout.session.async_payment_succeeded", payment_intent="pi_winner"),
                          when=lambda sets: sets.get("status") == "active")
    loser = _post(db, _event(row, payment_intent="pi_loser"))
    assert race["delivered"] and race["ledger_row"]["summary"] == f"purchase_activated {row['id']}"
    assert loser["processing_status"] == "ok"
    assert loser["summary"] == f"purchase_already_activated {row['id']}"
    assert row["activated_at"] == race["row"]["activated_at"] and row["stripe_payment_intent_id"] == "pi_winner"
    assert len(_notices(db, "trainer_package.purchased")) == 1


def test_an_authorisation_that_loses_to_the_settlement_does_not_set_it_back(world, monkeypatch):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    race = _deliver_first(db, monkeypatch, _event(row, "checkout.session.async_payment_succeeded"),
                          when=lambda sets: sets.get("settlement_status") == "processing")
    loser = _post(db, _event(row, payment_status="unpaid", payment_intent="pi_older"))
    assert race["delivered"] and row["status"] == "active"
    assert row["settlement_status"] == "settled" and "authorized_at" not in row
    assert row["stripe_payment_intent_id"] == "pi_own"
    assert loser["processing_status"] == "ignored" and loser["summary"] == f"authorisation_after_outcome {row['id']}"


def test_an_authorisation_that_loses_to_another_delivery_of_it_keeps_the_first_authorisation(world, monkeypatch):
    """Two deliveries of the authorisation both read the purchase before either writes. The first write
    stands: its time and its PaymentIntent are kept, and the loser answers that the purchase is awaiting
    settlement (it is not an event after the outcome)."""
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    race = _deliver_first(db, monkeypatch, _event(row, payment_status="unpaid", payment_intent="pi_first"),
                          when=lambda sets: sets.get("settlement_status") == "processing")
    loser = _post(db, _event(row, payment_status="unpaid", payment_intent="pi_loser"))
    assert race["delivered"] and race["ledger_row"]["summary"] == f"purchase_awaiting_settlement {row['id']}"
    assert loser["processing_status"] == "ok" and loser["summary"] == f"purchase_awaiting_settlement {row['id']}"
    assert row["authorized_at"] == race["row"]["authorized_at"] and row["stripe_payment_intent_id"] == "pi_first"
    assert row["status"] == "pending" and row["settlement_status"] == "processing"


def test_a_failure_that_loses_to_another_delivery_of_it_tells_the_buyer_once(world, monkeypatch):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    _post(db, _event(row, payment_status="unpaid"))
    race = _deliver_first(db, monkeypatch, _event(row, "checkout.session.async_payment_failed", payment_status="unpaid"),
                          when=lambda sets: sets.get("status") == "failed")
    loser = _post(db, _event(row, "checkout.session.async_payment_failed", payment_status="unpaid"))
    assert race["delivered"] and race["ledger_row"]["summary"] == f"purchase_failed {row['id']}"
    assert loser["processing_status"] == "ok"
    assert loser["summary"] == f"purchase_already_failed {row['id']}"
    assert row["failed_at"] == race["row"]["failed_at"]
    assert len(_notices(db, "trainer_package.payment_returned")) == 1


def _notice_write_fails_once(db, monkeypatch):
    """The notice's write fails the first time it is tried (a database hiccup), then works."""
    original = db.notifications.update_one
    state = {"failed": 0}

    async def flaky(query, update, **kw):
        if not state["failed"]:
            state["failed"] += 1
            raise RuntimeError("database hiccup")
        return await original(query, update, **kw)

    monkeypatch.setattr(db.notifications, "update_one", flaky)
    return state


def test_a_trainers_notice_lost_after_the_credits_were_issued_arrives_on_the_redelivery(world, monkeypatch):
    """The credits are issued, then the notice's write fails: Stripe gets a 500 and sends the event again.
    The redelivery issues nothing again, and the trainer is still told, once."""
    db, _ = world
    row = _bought(db)
    lost = _notice_write_fails_once(db, monkeypatch)
    event = _event(row)
    first = _webhook_client(db).post(WEBHOOK, json=event)
    assert first.status_code == 500 and lost["failed"] == 1
    assert row["status"] == "active" and row["lesson_credits_remaining"] == 10
    assert _notices(db, "trainer_package.purchased") == []
    activated_at = row["activated_at"]
    row["lesson_credits_remaining"] = 9  # a lesson is taken before Stripe's retry (see the docstring above)
    again = _post(db, event)
    assert again["processing_status"] == "ok" and again["summary"] == f"purchase_already_activated {row['id']}"
    assert row["lesson_credits_remaining"] == 9 and row["activated_at"] == activated_at
    assert len(_notices(db, "trainer_package.purchased")) == 1
    _post(db, _event(row, "checkout.session.async_payment_succeeded"))  # and a third report adds no second notice
    assert len(_notices(db, "trainer_package.purchased")) == 1


def test_a_buyers_notice_lost_after_a_returned_transfer_arrives_on_the_redelivery(world, monkeypatch):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    _post(db, _event(row, payment_status="unpaid"))
    lost = _notice_write_fails_once(db, monkeypatch)
    event = _event(row, "checkout.session.async_payment_failed", payment_status="unpaid")
    first = _webhook_client(db).post(WEBHOOK, json=event)
    assert first.status_code == 500 and lost["failed"] == 1
    assert row["status"] == "failed" and row["returned_payment_fee_due_cents"] == 2500
    assert _notices(db, "trainer_package.payment_returned") == []
    failed_at = row["failed_at"]
    again = _post(db, event)
    assert again["processing_status"] == "ok" and again["summary"] == f"purchase_already_failed {row['id']}"
    assert row["failed_at"] == failed_at and len(_notices(db, "trainer_package.payment_returned")) == 1


# ---------------------------------------------------------------------------
# Bank transfer: authorised, then settled
# ---------------------------------------------------------------------------

def test_a_bank_transfer_is_authorised_then_settled_by_its_own_session(world, monkeypatch):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    authorised = _post(db, _event(row, payment_status="unpaid"))
    assert authorised["summary"] == f"purchase_awaiting_settlement {row['id']}" and authorised["processing_status"] == "ok"
    assert row["status"] == "pending" and row["settlement_status"] == "processing" and row["lesson_credits_remaining"] == 0
    settled = _post(db, _event(row, "checkout.session.async_payment_succeeded"))
    assert settled["processing_status"] == "ok" and settled["summary"] == f"purchase_activated {row['id']}"
    assert row["status"] == "active" and row["settlement_status"] == "settled" and row["lesson_credits_remaining"] == 10


@pytest.mark.parametrize("over, reason", [
    ({"id": "cs_test_someone_elses"}, "session_mismatch"),
    ({"amount_total": 1}, "amount_mismatch"),
    ({"currency": "eur"}, "currency_mismatch"),
], ids=["another-session", "another-amount", "another-currency"])
def test_an_authorisation_that_is_not_the_purchases_own_changes_nothing(world, monkeypatch, over, reason):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    ledger_row = _post(db, _event(row, payment_status="unpaid", **over))
    assert _untouched(row) and row["settlement_status"] == "awaiting_authorization" and "authorized_at" not in row
    assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"{reason} {row['id']}"


def test_an_authorisation_reported_twice_keeps_the_first_authorisations_time(world, monkeypatch):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    _post(db, _event(row, payment_status="unpaid", payment_intent="pi_first"))
    first_time = row["authorized_at"]
    assert first_time
    again = _post(db, _event(row, payment_status="unpaid", payment_intent="pi_again"))
    assert again["processing_status"] == "ok" and again["summary"] == f"purchase_awaiting_settlement {row['id']}"
    assert row["authorized_at"] == first_time and row["stripe_payment_intent_id"] == "pi_first"
    assert row["settlement_status"] == "processing" and row["status"] == "pending"


def test_an_older_authorisation_arriving_after_settlement_does_not_set_it_back(world, monkeypatch):
    """Out of order: the authorisation event (another event id) arrives after the transfer settled."""
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    _post(db, _event(row, "checkout.session.async_payment_succeeded"))
    assert row["settlement_status"] == "settled"
    settled_intent = row["stripe_payment_intent_id"]
    ledger_row = _post(db, _event(row, payment_status="unpaid", payment_intent="pi_older"))
    assert row["status"] == "active" and row["settlement_status"] == "settled" and "authorized_at" not in row
    assert row["stripe_payment_intent_id"] == settled_intent
    assert ledger_row["processing_status"] == "ignored"
    assert ledger_row["summary"] == f"authorisation_after_outcome {row['id']}"


# ---------------------------------------------------------------------------
# A returned bank transfer
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("over, reason", [
    ({"id": "cs_test_someone_elses"}, "session_mismatch"),
    ({"amount_total": 1}, "amount_mismatch"),
    ({"currency": "eur"}, "currency_mismatch"),
], ids=["another-session", "another-amount", "another-currency"])
def test_a_failure_that_is_not_the_purchases_own_cancels_nothing(world, monkeypatch, over, reason):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    ledger_row = _post(db, _event(row, "checkout.session.async_payment_failed", payment_status="unpaid", **over))
    assert _untouched(row) and "returned_payment_fee_due_cents" not in row
    assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"{reason} {row['id']}"
    assert db.notifications.rows == []


def test_a_returned_transfer_reported_twice_charges_one_fee_and_tells_the_buyer_once(world, monkeypatch):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    _post(db, _event(row, payment_status="unpaid"))
    first = _post(db, _event(row, "checkout.session.async_payment_failed", payment_status="unpaid"))
    failed_at = row["failed_at"]
    second = _post(db, _event(row, "checkout.session.async_payment_failed", payment_status="unpaid"))
    assert first["summary"] == f"purchase_failed {row['id']}" and first["processing_status"] == "ok"
    assert second["summary"] == f"purchase_already_failed {row['id']}" and second["processing_status"] == "ok"
    assert row["status"] == "failed" and row["failed_at"] == failed_at
    assert len(_notices(db, "trainer_package.payment_returned")) == 1


def test_a_failure_after_the_credits_were_used_up_is_flagged_not_voided(world):
    """Any purchase past pending keeps its outcome, not only one that reads active: here its credits are
    all used. The status is set as the lesson routes set it when the last credit goes (they need a real
    database)."""
    db, _ = world
    row = _bought(db)
    _post(db, _event(row))
    row.update(status="depleted", lesson_credits_remaining=0)
    ledger_row = _post(db, _event(row, "checkout.session.async_payment_failed", payment_status="unpaid"))
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == f"failure_after_activation {row['id']}"
    assert row["status"] == "depleted" and "failed_at" not in row and "returned_payment_fee_due_cents" not in row
    assert _notices(db, "trainer_package.payment_returned") == []


# ---------------------------------------------------------------------------
# The open attempt (FF-01-R010) is closed only by the purchase's own Session
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded",
                                        "checkout.session.async_payment_failed", "checkout.session.expired"])
def test_another_sessions_event_does_not_close_the_purchases_open_attempt(world, event_type):
    """Closed, the attempt lets a second purchase start beside a Session that can still be paid."""
    db, fake = world
    row = _bought(db)
    _post(db, _event(row, event_type, id="cs_test_someone_elses"))
    assert row["open_attempt_key"]
    again = _buy(db)
    assert again.status_code == 200 and len(_rows(db)) == 1 and fake.sessions_made == 1


def test_the_purchases_own_expired_session_closes_its_attempt(world):
    db, _ = world
    row = _bought(db)
    _post(db, _event(row, "checkout.session.expired", payment_status="unpaid"))
    assert row["open_attempt_key"] is None and row["status"] == "pending"


# ---------------------------------------------------------------------------
# The operator resync reads the purchase's own Session from Stripe
# ---------------------------------------------------------------------------

class _ResyncStripe:
    """What the resync reads: the Checkout Session by id, then its PaymentIntent."""

    def __init__(self, session, intent_status="succeeded", intent_error=None):
        self.session, self.intent_status, self.intent_error = session, intent_status, intent_error
        self.v1 = self
        self.checkout = type("Checkout", (), {"sessions": type("Sessions", (), {"retrieve": self._session})()})()
        self.payment_intents = type("PaymentIntents", (), {"retrieve": self._intent})()

    def _session(self, session_id, params=None, options=None):
        assert session_id == self.session["id"]
        return _FakeStripeObj(self.session)

    def _intent(self, intent_id, params=None, options=None):
        return _FakeStripeObj({"id": intent_id, "status": self.intent_status,
                               **({"last_payment_error": self.intent_error} if self.intent_error else {})})


def _resync(db, monkeypatch, row, **session_over):
    session = {"id": row["stripe_checkout_session_id"], "object": "checkout.session", "payment_status": "paid",
               "payment_intent": "pi_resync", "amount_total": row["amount_cents"], "currency": "usd",
               "metadata": {"trainer_package_purchase_id": row["id"]}, "livemode": False}
    session.update(session_over)
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _ResyncStripe(session))
    client, _ = _client(_admin(), db)
    return client.post(f"/api/admin/billing/trainer-package-purchases/{row['id']}/resync")


def test_a_resync_activates_from_the_purchases_own_session(world, monkeypatch):
    db, _ = world
    row = _bought(db)
    r = _resync(db, monkeypatch, row)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "activated"
    assert row["status"] == "active" and row["lesson_credits_remaining"] == 10
    assert db.trainer_package_billing_events.rows[-1]["processing_status"] == "ok"


def test_a_resync_that_loses_to_the_webhook_says_the_purchase_is_activated(world, monkeypatch):
    """The operator resync and a late webhook apply the same payment; the webhook's write lands first.
    The resync issues nothing again and does not answer "refused" for a purchase that is activated."""
    db, _ = world
    row = _bought(db)
    race = _deliver_first(db, monkeypatch, _event(row, payment_intent="pi_webhook"),
                          when=lambda sets: sets.get("status") == "active")
    r = _resync(db, monkeypatch, row)
    assert race["delivered"] and r.status_code == 200, r.text
    assert r.json()["applied"] == "activated" and "reason" not in r.json()
    assert row["stripe_payment_intent_id"] == "pi_webhook" and row["activated_at"] == race["row"]["activated_at"]
    assert db.trainer_package_billing_events.rows[-1]["summary"].startswith(f"purchase_already_activated {row['id']}")
    assert len(_notices(db, "trainer_package.purchased")) == 1


# #1655 (the lead's condition, 29 Nov 2026): the resync records a returned-payment fee only when Stripe shows a bank
# transfer that was actually returned: the buyer completed the Checkout (Session "complete", so the transfer was
# authorised), and the PaymentIntent's own payment then failed (requires_payment_method with its last_payment_error),
# which is what Stripe's checkout.session.async_payment_failed reports. Everything else that is not a payment is
# answered "unchanged": nothing is written to the purchase, no fee is recorded and nobody is told a transfer was
# returned. A Checkout never authorised, abandoned, expired, or authorised and then cancelled was never returned.
RETURNED = {"code": "insufficient_funds", "type": "invalid_request_error",
                 "message": "The customer's account has insufficient funds to cover this payment."}
# A bank account added by hand is verified with microdeposits before any debit is made. If that fails, Stripe reports
# the same Session event and intent state as a return, with one of these codes: no transfer was made, so none returned.
MICRODEPOSIT = {code: {"code": code, "type": "invalid_request_error"} for code in (
    "payment_method_microdeposit_failed", "payment_method_microdeposit_verification_attempts_exceeded",
    "payment_method_microdeposit_verification_timeout")}


def _bank_resync(db, monkeypatch, row, session_status, intent_status, intent_error=None):
    session = {"id": row["stripe_checkout_session_id"], "object": "checkout.session", "status": session_status,
               "payment_status": "unpaid", "payment_intent": "pi_resync" if intent_status else None,
               "amount_total": row["amount_cents"], "currency": "usd",
               "metadata": {"trainer_package_purchase_id": row["id"]}, "livemode": False}
    if session_status is None:
        del session["status"]
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client",
                        lambda api_key=None: _ResyncStripe(session, intent_status=intent_status, intent_error=intent_error))
    client, _ = _client(_admin(), db)
    return client.post(f"/api/admin/billing/trainer-package-purchases/{row['id']}/resync")


@pytest.mark.parametrize("session_status, intent_status, intent_error", [
    ("open", None, None),
    ("open", "requires_payment_method", None),
    ("expired", "canceled", None),
    ("expired", "requires_payment_method", None),
    ("complete", "canceled", None),
    ("complete", "requires_payment_method", None),
    (None, "requires_payment_method", RETURNED),
    ("open", "requires_payment_method", RETURNED),
    ("expired", "requires_payment_method", RETURNED),
    ("complete", "canceled", RETURNED),
    ("complete", "requires_action", RETURNED),
    ("complete", "processing", RETURNED),
], ids=["never-authorised-no-intent-yet", "never-authorised", "abandoned-then-expired",
        "expired-before-a-payment-method", "authorised-then-cancelled-not-returned",
        "authorised-intent-reports-no-failure", "session-status-unreadable",
        "a-failed-attempt-then-abandoned", "a-failed-attempt-then-expired", "cancelled-after-a-failed-attempt",
        "microdeposits-awaiting-verification-after-a-failed-attempt", "transfer-still-processing-after-a-failed-attempt"])
def test_a_resync_records_no_fee_unless_stripe_shows_a_returned_transfer(world, monkeypatch, session_status,
                                                                        intent_status, intent_error):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    assert row["settlement_status"] == "awaiting_authorization"
    r = _bank_resync(db, monkeypatch, row, session_status, intent_status, intent_error)
    assert r.status_code == 200, r.text
    answer = r.json()
    assert answer["applied"] == "unchanged" and "reason" not in answer
    assert (answer["session_status"], answer["intent_status"]) == (session_status, intent_status)
    assert _untouched(row) and "returned_payment_fee_due_cents" not in row
    assert row["settlement_status"] == "awaiting_authorization"
    assert db.notifications.rows == []
    ledger_row = db.trainer_package_billing_events.rows[-1]
    assert ledger_row["type"] == "operator.resync" and ledger_row["processing_status"] == "ignored"


@pytest.mark.parametrize("settlement, failure", [
    ("awaiting_authorization", RETURNED),
    ("processing", RETURNED),
    ("processing", {"type": "invalid_request_error"}),
], ids=["completion-event-lost", "transfer-was-processing", "a-failure-with-no-code-is-still-a-return"])
def test_a_resync_of_a_returned_transfer_fails_it_with_the_fee_once(world, monkeypatch, settlement, failure):
    """The buyer completed the Checkout and the transfer was then returned: the resync applies what
    async_payment_failed would have. The purchase fails, the fee is due and the buyer is told, once."""
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    if settlement == "processing":
        # The completion event arrived: the transfer was authorised and is processing.
        assert _post(db, _event(row, payment_status="unpaid"))["processing_status"] == "ok"
    assert row["settlement_status"] == settlement
    r = _bank_resync(db, monkeypatch, row, "complete", "requires_payment_method", failure)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "failed" and r.json()["session_status"] == "complete"
    assert row["status"] == "failed" and row["settlement_status"] == "returned"
    assert row["returned_payment_fee_due_cents"] == 2500
    assert db.trainer_package_billing_events.rows[-1]["processing_status"] == "ok"
    assert len(_notices(db, "trainer_package.payment_returned")) == 1
    # A second resync of the same returned transfer changes nothing: no second fee, nobody told again.
    failed = copy.deepcopy(row)
    again = _bank_resync(db, monkeypatch, row, "complete", "requires_payment_method", failure)
    assert again.status_code == 200, again.text
    assert again.json()["applied"] == "unchanged"
    assert row == failed and len(_notices(db, "trainer_package.payment_returned")) == 1



# #1775 (the lead's ruling, 29 Nov 2026): a bank account that fails microdeposit verification was never debited. The
# purchase is failed, with settlement_status "verification_failed", no returned-payment fee, and the buyer is told the
# account could not be verified. The webhook and the resync decide "return or failed verification" by one classifier.
# If the PaymentIntent cannot be read when the event arrives, the delivery fails and is retried; nothing is recorded,
# and the fee is never the fallback. A return (any other failure) is unchanged.
NOT_VERIFIED_TEXT = ("Your bank account could not be verified, so no payment was taken and no lesson credits were "
                     "issued. No fee applies. You can buy the package again with a card or another bank account.")


def _authorised(db, monkeypatch):
    """A bank-transfer purchase made by the purchase route, whose Checkout was completed (authorised)."""
    row = _bought(db, monkeypatch, rail="bank_transfer")
    assert _post(db, _event(row, payment_status="unpaid"))["processing_status"] == "ok"
    assert row["settlement_status"] == "processing"
    return row


def _failed_event(row, **over):
    return _event(row, "checkout.session.async_payment_failed", payment_status="unpaid", **over)


def _no_fee_and_told_not_verified(db, row):
    assert row["status"] == "failed" and row["settlement_status"] == "verification_failed"
    assert row["lesson_credits_remaining"] == 0 and "activated_at" not in row
    assert "returned_payment_fee_due_cents" not in row and "returned_payment_fee_status" not in row
    assert _notices(db, "trainer_package.payment_returned") == []
    [notice] = _notices(db, "trainer_package.bank_verification_failed")
    assert notice["title"] == f"Bank account not verified for {row['package_name']}"
    assert notice["summary"] == NOT_VERIFIED_TEXT
    assert notice["user_id"] == row["purchased_by_user_id"]


@pytest.mark.parametrize("code", sorted(MICRODEPOSIT))
def test_a_failed_microdeposit_verification_fails_the_purchase_with_no_fee(world, monkeypatch, code):
    db, fake = world
    row = _authorised(db, monkeypatch)
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method", "last_payment_error": MICRODEPOSIT[code]}
    event = _failed_event(row)
    assert _post(db, event)["processing_status"] == "ok"
    assert fake.intents_read == ["pi_own"]
    _no_fee_and_told_not_verified(db, row)
    # Stripe sends the event again: nothing changes and nobody is told twice.
    before = copy.deepcopy(row)
    _post(db, event)
    assert row == before and len(_notices(db, "trainer_package.bank_verification_failed")) == 1
    # Another failure event for the same purchase reaches the already-failed answer: it says so, with the
    # not-verified notice (written once), never the return notice and never a fee.
    again = _post(db, _failed_event(row))
    assert again["processing_status"] == "ok" and again["summary"] == f"purchase_already_failed {row['id']}"
    assert row == before and _notices(db, "trainer_package.payment_returned") == []
    assert len(_notices(db, "trainer_package.bank_verification_failed")) == 1


def test_a_returned_transfer_is_still_failed_with_the_fee(world, monkeypatch):
    db, fake = world
    row = _authorised(db, monkeypatch)
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method", "last_payment_error": RETURNED}
    assert _post(db, _failed_event(row))["processing_status"] == "ok"
    assert row["status"] == "failed" and row["settlement_status"] == "returned"
    assert row["returned_payment_fee_due_cents"] == 2500
    assert len(_notices(db, "trainer_package.payment_returned")) == 1
    assert _notices(db, "trainer_package.bank_verification_failed") == []


@pytest.mark.parametrize("cause", ["network", "authentication", "no-api-key"])
def test_an_unreadable_payment_intent_fails_the_delivery_and_records_nothing_until_the_retry(world, monkeypatch, cause):
    db, fake = world
    row = _authorised(db, monkeypatch)
    before = copy.deepcopy(row)
    if cause == "network":
        fake.intent_read_error = stripe.APIConnectionError("network dropped")
    elif cause == "authentication":
        fake.intent_read_error = stripe.AuthenticationError("Invalid API Key provided")
    else:
        # The real client refuses to start without a key (core.stripe_client raises ValueError).
        from core.stripe_client import stripe_client as real_stripe_client
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
        monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", real_stripe_client)
    event = _failed_event(row)
    r = _webhook_client(db).post(WEBHOOK, json=event)
    assert r.status_code == 500, r.text
    assert row == before
    assert _notices(db, "trainer_package.payment_returned") == []
    assert _notices(db, "trainer_package.bank_verification_failed") == []
    ledger_row = next(e for e in db.trainer_package_billing_events.rows if e["id"] == event["id"])
    assert ledger_row["processing_status"] == "failed"
    # Stripe retries the same event; the PaymentIntent is read this time and decides it.
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: fake)
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method",
                              "last_payment_error": MICRODEPOSIT["payment_method_microdeposit_verification_timeout"]}
    assert _post(db, event)["processing_status"] == "ok"
    _no_fee_and_told_not_verified(db, row)


def test_a_failure_event_that_names_no_payment_intent_records_nothing(world, monkeypatch):
    """Nothing to read means nothing to decide by: the delivery fails, as an unreadable intent does, and the
    purchase is left as it was. Never the fee by default."""
    db, fake = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    before = copy.deepcopy(row)
    event = _failed_event(row, payment_intent=_ABSENT)
    r = _webhook_client(db).post(WEBHOOK, json=event)
    assert r.status_code == 500, r.text
    assert row == before and fake.intents_read == []
    assert _notices(db, "trainer_package.payment_returned") == []


def test_a_failure_event_without_its_intent_id_reads_the_one_the_purchase_recorded(world, monkeypatch):
    db, fake = world
    row = _authorised(db, monkeypatch)
    assert row["stripe_payment_intent_id"] == "pi_own"
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method",
                              "last_payment_error": MICRODEPOSIT["payment_method_microdeposit_failed"]}
    assert _post(db, _failed_event(row, payment_intent=_ABSENT))["processing_status"] == "ok"
    assert fake.intents_read == ["pi_own"]
    _no_fee_and_told_not_verified(db, row)


def test_a_late_success_never_activates_a_purchase_whose_verification_failed(world, monkeypatch):
    db, fake = world
    row = _authorised(db, monkeypatch)
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method",
                              "last_payment_error": MICRODEPOSIT["payment_method_microdeposit_verification_attempts_exceeded"]}
    _post(db, _failed_event(row))
    ledger_row = _post(db, _event(row, "checkout.session.async_payment_succeeded"))
    assert ledger_row["processing_status"] == "failed" and ledger_row["summary"] == f"activation_after_failed {row['id']}"
    assert row["status"] == "failed" and row["lesson_credits_remaining"] == 0
    assert _notices(db, "trainer_package.purchased") == []


@pytest.mark.parametrize("code", sorted(MICRODEPOSIT))
def test_a_resync_of_a_failed_microdeposit_verification_fails_it_with_no_fee(world, monkeypatch, code):
    """The resync decides by the same classifier as the webhook (#1775)."""
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    r = _bank_resync(db, monkeypatch, row, "complete", "requires_payment_method", MICRODEPOSIT[code])
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "failed" and r.json()["session_status"] == "complete"
    _no_fee_and_told_not_verified(db, row)
    assert db.trainer_package_billing_events.rows[-1]["processing_status"] == "ok"


def test_a_signed_failure_event_for_a_failed_verification_fails_the_purchase_with_no_fee(world, monkeypatch):
    """The same decision through the webhook's signature check, as Stripe sends it (the rest of this file posts
    unsigned events, with the secrets unset)."""
    import json
    from test_trainer_billing_packages import _stripe_signature
    db, fake = world
    row = _authorised(db, monkeypatch)
    monkeypatch.setenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", "whsec_platform_endpoint")
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method",
                              "last_payment_error": MICRODEPOSIT["payment_method_microdeposit_verification_timeout"]}
    payload = json.dumps({**_failed_event(row), "object": "event"}).encode()
    unsigned = _webhook_client(db).post(WEBHOOK, content=payload, headers={"Content-Type": "application/json"})
    assert unsigned.status_code == 400 and row["status"] == "pending"
    r = _webhook_client(db).post(WEBHOOK, content=payload, headers={
        "Stripe-Signature": _stripe_signature(payload, "whsec_platform_endpoint"), "Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    _no_fee_and_told_not_verified(db, row)


@pytest.mark.parametrize("intent, expected", [
    (None, "returned"),
    ({}, "returned"),
    ({"last_payment_error": None}, "returned"),
    ({"last_payment_error": "a string, not an object"}, "returned"),
    ({"last_payment_error": {}}, "returned"),
    ({"last_payment_error": {"code": None}}, "returned"),
    ({"last_payment_error": {"code": "insufficient_funds"}}, "returned"),
    ({"last_payment_error": {"code": "payment_method_microdeposit"}}, "returned"),
    ({"last_payment_error": {"code": "payment_method_microdeposit_failed"}}, "verification_failed"),
    ({"last_payment_error": {"code": "payment_method_microdeposit_verification_attempts_exceeded"}}, "verification_failed"),
    ({"last_payment_error": {"code": "payment_method_microdeposit_verification_timeout"}}, "verification_failed"),
], ids=["no-intent", "empty-intent", "no-failure", "failure-not-an-object", "failure-with-nothing", "code-null",
        "a-return", "lookalike-without-the-trailing-underscore", "deposits-not-sent", "attempts-exceeded", "timeout"])
def test_the_one_classifier_names_only_a_microdeposit_code_a_failed_verification(intent, expected):
    from core.trainer_billing_packages import failed_bank_payment_settlement
    assert failed_bank_payment_settlement(intent) == expected


def test_a_verification_failed_purchase_whose_notice_was_lost_gets_it_on_the_next_failure_event(world, monkeypatch):
    """The already-failed answer writes the buyer's notice if an earlier delivery failed before it: the
    not-verified one, by the stored settlement, never the return notice."""
    db, fake = world
    row = _authorised(db, monkeypatch)
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method",
                              "last_payment_error": MICRODEPOSIT["payment_method_microdeposit_failed"]}
    _post(db, _failed_event(row))
    db.notifications.rows[:] = [n for n in db.notifications.rows if n["event_type"] != "trainer_package.bank_verification_failed"]
    reads = len(fake.intents_read)
    again = _post(db, _failed_event(row))
    assert again["summary"] == f"purchase_already_failed {row['id']}"
    assert len(_notices(db, "trainer_package.bank_verification_failed")) == 1
    assert _notices(db, "trainer_package.payment_returned") == []
    assert "returned_payment_fee_due_cents" not in row
    assert len(fake.intents_read) == reads  # an already-failed purchase is not read from Stripe again


def test_a_verification_failure_that_loses_to_another_delivery_of_it_tells_the_buyer_once(world, monkeypatch):
    db, fake = world
    row = _authorised(db, monkeypatch)
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method",
                              "last_payment_error": MICRODEPOSIT["payment_method_microdeposit_verification_attempts_exceeded"]}
    race = _deliver_first(db, monkeypatch, _failed_event(row), when=lambda sets: sets.get("status") == "failed")
    loser = _post(db, _failed_event(row))
    assert race["delivered"] and race["ledger_row"]["summary"] == f"purchase_verification_failed {row['id']}"
    assert loser["processing_status"] == "ok" and loser["summary"] == f"purchase_already_failed {row['id']}"
    _no_fee_and_told_not_verified(db, row)


def test_a_resync_of_a_verification_failed_purchase_records_nothing_and_charges_no_fee(world, monkeypatch):
    """Not a test of C8 (the settlement guard refuses "verification_failed" too): a resync after the failure is
    answered unchanged, with no fee and nobody told again."""
    db, fake = world
    row = _authorised(db, monkeypatch)
    fake.intents["pi_own"] = {"id": "pi_own", "status": "requires_payment_method",
                              "last_payment_error": MICRODEPOSIT["payment_method_microdeposit_failed"]}
    _post(db, _failed_event(row))
    before = copy.deepcopy(row)
    r = _bank_resync(db, monkeypatch, row, "complete", "requires_payment_method", MICRODEPOSIT["payment_method_microdeposit_failed"])
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "unchanged"
    assert row == before and len(_notices(db, "trainer_package.bank_verification_failed")) == 1
    assert _notices(db, "trainer_package.payment_returned") == []


@pytest.mark.parametrize("over, reason", [
    ({"amount_total": 1}, "amount_mismatch"),
    ({"currency": "eur"}, "currency_mismatch"),
], ids=["another-amount", "another-currency"])
def test_a_resync_of_a_returned_transfer_whose_session_does_not_match_cancels_nothing_and_says_so(world, monkeypatch, over, reason):
    db, _ = world
    row = _bought(db, monkeypatch, rail="bank_transfer")
    session = {"id": row["stripe_checkout_session_id"], "object": "checkout.session", "status": "complete",
               "payment_status": "unpaid", "payment_intent": "pi_resync", "amount_total": row["amount_cents"],
               "currency": "usd", "metadata": {"trainer_package_purchase_id": row["id"]}, "livemode": False, **over}
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client",
                        lambda api_key=None: _ResyncStripe(session, intent_status="requires_payment_method",
                                                           intent_error=RETURNED))
    client, _ = _client(_admin(), db)
    r = client.post(f"/api/admin/billing/trainer-package-purchases/{row['id']}/resync")
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "refused" and r.json()["reason"] == f"{reason} {row['id']}"
    assert _untouched(row) and "returned_payment_fee_due_cents" not in row
    assert db.trainer_package_billing_events.rows[-1]["processing_status"] == "failed"
    assert db.notifications.rows == []


@pytest.mark.parametrize("over, reason", [
    ({"amount_total": 1}, "amount_mismatch"),
    ({"currency": "eur"}, "currency_mismatch"),
], ids=["another-amount", "another-currency"])
def test_a_resync_whose_session_does_not_match_the_purchase_applies_nothing_and_says_so(world, monkeypatch, over, reason):
    db, _ = world
    row = _bought(db)
    r = _resync(db, monkeypatch, row, **over)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "refused" and r.json()["reason"] == f"{reason} {row['id']}"
    assert _untouched(row)
    ledger_row = db.trainer_package_billing_events.rows[-1]
    assert ledger_row["type"] == "operator.resync" and ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"].startswith(f"{reason} {row['id']} (operator resync by ")
