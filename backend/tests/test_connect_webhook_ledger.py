"""Unit tests for core/connect_webhook_ledger.py (F-25-5, 27 Sep 2026).

The three Connect webhook routers (trainer packages, provider payments, barn
invoices) share this claim/finalize record; the router-level behaviour is
tested beside each router. These tests pin the helper's own contract."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "equinesync_test")

from core import connect_webhook_ledger as ledger  # noqa: E402


class _Coll:
    def __init__(self):
        self.rows = []

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if all(row.get(k) == v for k, v in query.items()):
                return dict(row)
        return None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update):
        for row in self.rows:
            if all(row.get(k) == v for k, v in query.items()):
                row.update(update.get("$set", {}))
                for k, v in update.get("$inc", {}).items():
                    row[k] = (row.get(k) or 0) + v


class _DB(dict):
    def __missing__(self, key):
        self[key] = _Coll()
        return self[key]


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


EVENT = {"id": "evt_1", "type": "checkout.session.completed", "account": "acct_9", "livemode": False,
         "data": {"object": {"id": "cs_1", "object": "checkout.session"}}}


def test_claim_records_a_processing_row_with_account_and_object():
    db = _DB()
    assert _run(ledger.claim(db, "ledger", EVENT)) == ledger.CLAIM_NEW
    row = db["ledger"].rows[0]
    assert row["processing_status"] == "processing"
    assert row["account"] == "acct_9" and row["object_id"] == "cs_1" and row["object_type"] == "checkout.session"
    assert row["livemode"] is False and row["retry_count"] == 0 and row["received_at"]


def test_finalize_sets_status_summary_resource_and_error_class():
    db = _DB()
    _run(ledger.claim(db, "ledger", EVENT))
    _run(ledger.finalize(db, "ledger", EVENT, ledger.STATUS_OK, summary="x" * 300, resource_id="r1"))
    row = db["ledger"].rows[0]
    assert row["processing_status"] == "ok" and row["resource_id"] == "r1" and row["processed_at"]
    assert len(row["summary"]) == ledger.SUMMARY_MAX
    _run(ledger.finalize(db, "ledger", EVENT, ledger.STATUS_FAILED, summary="bad", error_class="RuntimeError"))
    assert row["processing_status"] == "failed" and row["last_error_class"] == "RuntimeError"


def test_second_claim_is_duplicate_after_ok_or_ignored_and_replay_after_failed():
    db = _DB()
    _run(ledger.claim(db, "ledger", EVENT))
    _run(ledger.finalize(db, "ledger", EVENT, ledger.STATUS_OK))
    assert _run(ledger.claim(db, "ledger", EVENT)) == ledger.CLAIM_DUPLICATE
    _run(ledger.finalize(db, "ledger", EVENT, ledger.STATUS_IGNORED))
    assert _run(ledger.claim(db, "ledger", EVENT)) == ledger.CLAIM_DUPLICATE
    _run(ledger.finalize(db, "ledger", EVENT, ledger.STATUS_FAILED, error_class="X"))
    assert _run(ledger.claim(db, "ledger", EVENT)) == ledger.CLAIM_REPLAY
    row = db["ledger"].rows[0]
    assert row["processing_status"] == "processing" and row["retry_count"] == 1
    assert len(db["ledger"].rows) == 1


def test_stuck_processing_row_is_reclaimed_as_replay():
    """A delivery that crashed before finalize leaves `processing`; Stripe's
    retry must run the handler again rather than be told it is a duplicate."""
    db = _DB()
    _run(ledger.claim(db, "ledger", EVENT))
    assert _run(ledger.claim(db, "ledger", EVENT)) == ledger.CLAIM_REPLAY
    assert db["ledger"].rows[0]["retry_count"] == 1


def test_event_without_id_is_processed_but_not_recorded():
    db = _DB()
    assert _run(ledger.claim(db, "ledger", {"type": "x"})) == ledger.CLAIM_NEW
    _run(ledger.finalize(db, "ledger", {"type": "x"}, ledger.STATUS_OK))
    assert db["ledger"].rows == []
