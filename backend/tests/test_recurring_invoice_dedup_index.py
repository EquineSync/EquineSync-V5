"""Phase 9B-2 — does the recurring-invoice unique index actually work end to end?

Motivating question (asked before this file was written, not after): the
materializer's dedup guard in routes/recurring_charges.py is two layers --
a find-then-insert application check (the ordinary path, exercised by
test_recurring_charges.py's existing idempotency test), and a unique index
on invoices as the backstop for a genuine concurrent-run race, caught via
`except DuplicateKeyError: skipped += 1; continue`. Nothing in this repo has
ever exercised that second layer -- the existing idempotency test only ever
calls the materializer sequentially, so the find-then-check always wins and
the except clause is dead code as far as any test can tell.

Two tests here, deliberately different in what they can promise:

1. test_duplicate_recurring_invoice_raises_duplicate_key_error -- fully
   deterministic, no timing involved. Inserts one recurring-invoice-shaped
   document directly, then attempts a second with the identical
   (barn_id, recurring_charge_id, period_key, source="recurring") tuple and
   asserts the real index raises pymongo.errors.DuplicateKeyError -- the
   exact exception class routes/recurring_charges.py imports and catches.
   This proves the index exists with the right key/partial-filter shape and
   that a real duplicate-key violation surfaces as the type the app's
   `except` clause is written to catch. Needs a real, reachable MongoDB
   (requires_mongo via the `client`/`isolated_app_database` fixture chain);
   skips in the sandbox, fails the CI run if Mongo is unreachable there.

2. test_concurrent_materializer_runs_never_produce_duplicate_invoices --
   fires two genuinely concurrent HTTP requests (via a real OS thread pool,
   not asyncio.gather on a single call stack) at the real in-process ASGI
   app for the same barn+period across several recurring charges at once,
   to maximize the chance that two requests are mid-flight on the shared
   event loop at the same moment. This is real concurrency against a real
   database -- nothing here is mocked. What it proves reliably: the
   invariant that matters (never more than one recurring invoice per
   charge+period, even under concurrent requests) always holds. What it
   does NOT prove: that any given run specifically routed through the
   `except DuplicateKeyError` branch rather than the ordinary find-then-check
   branch -- the two are indistinguishable from outside the process, since
   that except clause does no logging and the API response does not
   distinguish "skipped: already existed" from "skipped: lost a race".
   Whether the race actually fires on a given CI run depends on real
   thread/event-loop scheduling and is not something this test controls or
   guarantees.

A third approach was considered and rejected: monkeypatching Motor's
find_one to force the exact race window deterministically. Rejected because
`AsyncIOMotorDatabase.__getitem__` constructs a brand-new
AsyncIOMotorCollection wrapper on every attribute access (confirmed by
reading Motor's source, not assumed) -- so patching a specific collection
instance's find_one is silently ineffective, and the only patch surface
that would actually take effect is the AsyncIOMotorCollection *class*
method, which affects every find_one call across the whole request (auth
lookups, barn lookups, everything) for the duration of the test. Shipping
that blind, with no live Mongo in this sandbox to verify it doesn't collide
with something else mid-request, was judged too risky for a first attempt.
"""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

import pymongo
import pytest

from core.auth import create_token

BARN_ID = "barn_9b2_dedup_test"
PERIOD = "2026-09"


def _auth_headers(user_id: str, role: str = "admin", barn_id: str = BARN_ID):
    return {
        "Authorization": f"Bearer {create_token(user_id, role, barn_id)}",
        "Content-Type": "application/json",
    }


def _recurring_charge_doc(rc_id: str, barn_id: str = BARN_ID) -> dict:
    return {
        "id": rc_id,
        "barn_id": barn_id,
        "owner_id": f"owner-{rc_id}",  # current verified adult fixture below
        "horse_id": None,
        "rider_id": None,
        "student_profile_id": None,
        "billing_agreement_id": None,
        # compute_money() (routes/billing.py) requires each item to already
        # carry a pre-computed "amount" -- normally done by _normalize_line()
        # when a charge is created through the API's own POST endpoint. This
        # test seeds recurring_charges directly, bypassing that normalization,
        # so it must supply "amount" itself (quantity * unit_amount here).
        "items": [{"description": "Board", "quantity": 1, "unit_amount": 1000, "amount": 1000}],
        "discount": 0,
        "tax_rate": 0,
        "day_of_month": 1,
        "due_days": 14,
        "description": "dedup-index test charge",
        "active": True,
        "cadence": "monthly",
        "start_date": "2026-01-01",
        "end_date": None,
        "last_run_period": None,
        "guardian_guard_scope_reference": None,
        "guardian_guard_policy_version": None,
    }


def test_duplicate_recurring_invoice_raises_duplicate_key_error(client, isolated_app_database):
    """Deterministic: proves the index + exception type, no timing involved."""
    rc_id = f"rc-dedup-{uuid.uuid4().hex[:8]}"
    key = {
        "barn_id": BARN_ID,
        "recurring_charge_id": rc_id,
        "period_key": PERIOD,
        "source": "recurring",
    }
    isolated_app_database.invoices.insert_one({**key, "id": f"inv-{uuid.uuid4().hex[:8]}"})

    with pytest.raises(pymongo.errors.DuplicateKeyError):
        isolated_app_database.invoices.insert_one({**key, "id": f"inv-{uuid.uuid4().hex[:8]}"})


def test_concurrent_materializer_runs_never_produce_duplicate_invoices(client, isolated_app_database):
    """Best-effort real concurrency: proves the invariant, not the specific branch.

    See the module docstring for exactly what this test can and cannot claim.
    """
    admin_id = "admin-9b2-dedup"
    isolated_app_database.users.insert_one({
        "id": admin_id,
        "email": "admin-9b2-dedup@example.test",
        "full_name": "9B-2 Dedup Test Admin",
        "role": "admin",
        "barn_id": BARN_ID,
        "email_verified": True,
        "account_status": "active",
        "role_status": "active",
    })
    headers = _auth_headers(admin_id)
    rc_ids = [f"rc-dedup-{uuid.uuid4().hex[:8]}" for _ in range(8)]
    isolated_app_database.users.insert_many([
        {"id": f"owner-{rc_id}", "role": "horse_owner", "barn_id": BARN_ID,
         "minor_status": "adult", "account_status": "active"}
        for rc_id in rc_ids
    ])
    isolated_app_database.recurring_charges.insert_many(
        [_recurring_charge_doc(rc_id) for rc_id in rc_ids]
    )

    def _run():
        return client.post(
            "/api/admin/recurring-charges/run",
            headers=headers,
            json={"period": PERIOD},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run)
        f2 = pool.submit(_run)
        r1, r2 = f1.result(), f2.result()

    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text

    for rc_id in rc_ids:
        count = isolated_app_database.invoices.count_documents(
            {"recurring_charge_id": rc_id, "period_key": PERIOD, "source": "recurring"}
        )
        assert count == 1, (
            f"recurring charge {rc_id} has {count} invoices for {PERIOD} after two "
            "concurrent materializer runs -- the dedup guard (application check "
            "and/or unique-index backstop) failed to prevent a duplicate."
        )
