"""A recorded review of a payee's payout account is a legal record: kept seven years from the day it was recorded, with
the copy of its note in the billing ledger, and longer while a legal hold covers it (core/retention.py; lead,
15 Dec 2026).

The rows are the ones the review route writes, aged, on a real MongoDB: the job selects by comparing ``created_at``
with a string, and MongoDB never matches a value of another type.
"""
from __future__ import annotations

import copy
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_provider_kyc_eligibility as K  # noqa: E402
from core import retention  # noqa: E402
from idempotency_test_support import auto_keyed  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_router  # noqa: E402
from test_care_editor_recovery import run_db  # noqa: E402

REVIEWS, LEDGER = "provider_kyc_reviews", "billing_actions"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
WINDOW = timedelta(days=retention.LEGAL_RECORD_RETENTION_DAYS)
SUPER = {"id": "u-super", "email": "ops@example.test", "role": "admin", "platform_role": "super_admin"}


@pytest.fixture
def filed(monkeypatch):
    """One review's two rows, as the route writes them."""
    K._capture_audit(monkeypatch)
    db = K._DB()
    db.users.rows.append({**K.VET, "stripe_connect_account_id": "acct_1"})
    r = auto_keyed(K._client(build_admin_router, K.BILLING_ADMIN, db)).post(
        "/api/admin/billing/kyc/accounts/individual/vet-1/review",
        json={"outcome": "needs_follow_up", "note": "Asked for a clearer copy"})
    assert r.status_code == 200, r.text
    (review,), (entry,) = db[REVIEWS].rows, db[LEDGER].rows
    return review, entry


def _aged(filed, name, *, over: bool, **fields):
    """The two rows under new ids, recorded a minute past the seven-year window, or a minute inside it."""
    at = (NOW - WINDOW + timedelta(minutes=-1 if over else 1)).isoformat()
    return tuple({**copy.deepcopy(row), "_id": f"{name}-{kind}", "id": f"{name}-{kind}", "created_at": at, **fields}
                 for kind, row in zip(("review", "entry"), filed))


def test_the_route_dates_both_copies_alike_in_the_form_the_job_compares(filed):
    review, entry = filed
    assert review["note"] == entry["reason"] == "Asked for a clearer copy"
    assert review["user_id"] == "vet-1"   # what a hold naming the person finds it by
    assert review["created_at"] == entry["created_at"] and isinstance(review["created_at"], str)
    stamp = datetime.fromisoformat(review["created_at"])
    assert stamp.utcoffset() == timedelta(0) and retention.iso(stamp) == review["created_at"]


@pytest.mark.requires_mongo
def test_a_review_goes_seven_years_after_it_was_recorded_unless_a_legal_hold_covers_it(_require_mongo, filed):
    async def check(db):
        rows = {
            "over": _aged(filed, "over", over=True),
            "inside": _aged(filed, "inside", over=False),
            "held-record": _aged(filed, "held-record", over=True),
            "held-person": _aged(filed, "held-person", over=True, user_id="vet-held"),
        }
        for review, entry in rows.values():
            await db[REVIEWS].insert_one(review)
            await db[LEDGER].insert_one(entry)
        for scope in ({"collection": REVIEWS, "record_id": "held-record-review"}, {"user_id": "vet-held"}):
            await retention.place_legal_hold(db, reference="Notice 1", reason="Records asked for", scope=scope,
                                             placed_by=SUPER)

        async def left(name):
            return {row["id"].rsplit("-", 1)[0] for row in await db[name].find({}, {"_id": 0, "id": 1}).to_list(None)}
        dry = await retention.run_retention_job(db, now=NOW, apply=False, actor=SUPER)
        assert await left(REVIEWS) == set(rows)
        run = await retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER)
        assert await left(REVIEWS) == {"inside", "held-record", "held-person"}
        for report, purged in ((dry, 1), (run, 1)):
            stats = report["phases"]["legal_records_expired"]["collections"][REVIEWS]
            assert (stats["candidates"], stats["held"], stats["purged"]) == (1, 2, purged)
        # the ledger's copy of the note goes with it
        assert "over" not in await left(LEDGER) and "inside" in await left(LEDGER)
    run_db(check)
