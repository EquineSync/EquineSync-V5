"""R2 (lead, 13 Nov 2026): the Stripe subscription webhook's processing lock, in process.

The lock tests in ``test_subscriptions_15b.py`` are on ``live_test_allowlist.txt``, so the gate has never run them in
V5. These call ``routes.subscriptions_webhook_handlers.process_event`` directly on the in-memory fake, with the
module's clock pinned (no real clock is read, so nothing here ages out):

* a claim younger than the stale limit answers 409 and changes nothing (the limit itself is still active);
* a claim older than the limit, one with no time, or one whose time can't be read is reclaimed, not a crash;
* an event already settled (ok, unknown, permanent miss) is acknowledged again without a second attempt;
* a retryable status is replayed and its retry count goes up;
* the stored summary never exceeds its cap.
"""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone

import pytest

from routes import subscriptions_webhook_handlers as handlers
from test_owner_sees_everything import _RichDB

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
LIMIT = handlers.DEFAULT_STALE_LOCK_SECONDS


@pytest.fixture(autouse=True)
def _pinned(monkeypatch):
    monkeypatch.setattr(handlers, "_now", lambda: NOW)
    monkeypatch.delenv("BILLING_EVENTS_STALE_LOCK_SECONDS", raising=False)


def _claim(db, event_id, status, processed_at, **extra):
    row = {"id": event_id, "stripe_event_id": event_id, "event_type": "invoice.voided", "processing_status": status,
           "processed_at": processed_at, "retry_count": 1, "summary": "", "created_at": "x", "updated_at": "x", **extra}
    db.billing_events.rows.append(row)
    return row


def _event(event_id, event_type="invoice.voided"):
    return {"id": event_id, "type": event_type, "created": 1780000000, "data": {"object": {"id": "in_x"}}}


def _process(db, event):
    return asyncio.run(handlers.process_event(db, event))


def _row(db, event_id):
    return next(r for r in db.billing_events.rows if r["stripe_event_id"] == event_id)


@pytest.mark.parametrize("age_seconds", [0, 30, LIMIT])
def test_a_claim_younger_than_the_limit_is_in_flight_and_left_alone(age_seconds):
    db = _RichDB()
    before = copy.deepcopy(_claim(db, "evt_busy", "processing", (NOW - timedelta(seconds=age_seconds)).isoformat()))
    status, body = _process(db, _event("evt_busy", "customer.subscription.updated"))
    assert (status, body["in_flight"], body["handled"]) == (409, True, False)
    assert _row(db, "evt_busy") == before


@pytest.mark.parametrize("processed_at", [(NOW - timedelta(seconds=LIMIT + 1)).isoformat(), None, "not-a-time"],
                         ids=["past_the_limit", "no_time", "unreadable_time"])
def test_a_stale_missing_or_unreadable_claim_is_reclaimed(processed_at):
    db = _RichDB()
    _claim(db, "evt_stale", "processing", processed_at)
    status, body = _process(db, _event("evt_stale"))          # an unhandled type: reclaimed, then closed as unknown
    assert status == 200 and body["status"] == handlers.STATUS_UNKNOWN_EVENT
    row = _row(db, "evt_stale")
    assert row["processing_status"] == handlers.STATUS_UNKNOWN_EVENT and row["processed_at"] == NOW.isoformat()
    assert row["retry_count"] == 1                             # a reclaim is not a retry


@pytest.mark.parametrize("status", sorted(handlers.SHORT_CIRCUIT_STATUSES))
def test_a_settled_event_is_acknowledged_again_without_a_second_attempt(status):
    db = _RichDB()
    before = copy.deepcopy(_claim(db, "evt_done", status, (NOW - timedelta(days=3)).isoformat()))
    code, body = _process(db, _event("evt_done", "customer.subscription.updated"))
    assert (code, body["idempotent"], body["status"]) == (200, True, status)
    assert _row(db, "evt_done") == before


@pytest.mark.parametrize("status", sorted(handlers.REPLAY_STATUSES))
def test_a_retryable_event_is_replayed_and_counted(status):
    db = _RichDB()
    _claim(db, "evt_retry", status, (NOW - timedelta(seconds=5)).isoformat())
    code, body = _process(db, _event("evt_retry"))
    assert code == 200 and body["status"] == handlers.STATUS_UNKNOWN_EVENT
    row = _row(db, "evt_retry")
    assert row["retry_count"] == 2 and row["processing_status"] == handlers.STATUS_UNKNOWN_EVENT


def test_a_first_delivery_is_claimed_once_and_its_summary_is_capped():
    db = _RichDB()
    long_type = "x." + "y" * (handlers.SUMMARY_MAX_CHARS + 100)
    code, body = _process(db, _event("evt_new", long_type))
    assert code == 200 and body["status"] == handlers.STATUS_UNKNOWN_EVENT
    rows = [r for r in db.billing_events.rows if r["stripe_event_id"] == "evt_new"]
    assert len(rows) == 1 and rows[0]["retry_count"] == 0
    assert 0 < len(rows[0]["summary"]) <= handlers.SUMMARY_MAX_CHARS == 500
    again = _process(db, _event("evt_new", long_type))
    assert again[0] == 200 and again[1]["idempotent"] is True and len(db.billing_events.rows) == 1
