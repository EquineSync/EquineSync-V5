"""FF-33-R003 PR 1 (item 8 on #1670): a package purchase records the fee schedule version it was priced with.

Barn, provider and agreement invoices already record the version of the fee schedule their checkout priced them with
(``pricing_version``). A package purchase recorded none: ``package_pricing`` reads core/platform_service_fee, but the
purchase row kept only the amounts. Now it keeps the version too, as evidence. Nothing about who pays, how much or
when changes:
- the version is not one of the purchase's checkout terms, so an open purchase is reused exactly as before, and a
  reused one keeps what it recorded (a purchase opened before this keeps none);
- the package's own stamp, and the package listing's answer, are unchanged.

The trainer-package harness (test_trainer_billing_packages): the fake database, the fake Stripe and the real routes.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from test_trainer_billing_packages import (  # noqa: E402
    _FakeStripeClient, _client, _owner, _package_row, _purchase_db, _trainer,
)
from core import platform_service_fee as psf  # noqa: E402
from routes.trainer_billing_packages import CHECKOUT_TERM_FIELDS, checkout_terms_key  # noqa: E402

SCHEDULE = "fd39-fee-inclusive"   # today's version of core/platform_service_fee


def _stripe(monkeypatch) -> List[Dict[str, Any]]:
    """Stripe reports the purchase's Session still open, so a second click inside the window reuses it."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_purchase_pricing_version")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client",
                        lambda api_key=None: _FakeStripeClient(calls, session_status="open"))
    return calls


def _buy(client):
    answer = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})
    assert answer.status_code == 200, answer.text
    return answer


def test_a_purchase_records_the_fee_schedule_version_it_was_priced_with(monkeypatch):
    calls = _stripe(monkeypatch)
    client, db = _client(_owner(), _purchase_db())
    _buy(client)
    purchase = db.trainer_package_purchases.rows[0]
    assert purchase.get("pricing_version") == psf.PRICING_VERSION == SCHEDULE
    # The amounts it was priced with are as before: $150 of proceeds, a 7% fee, one line.
    assert (purchase["trainer_proceeds_cents"], purchase["platform_service_fee_cents"],
            purchase["package_price_cents"]) == (15000, 1050, 16050)
    assert calls[0]["params"]["line_items"][0]["price_data"]["unit_amount"] == 16050


def test_the_version_is_not_a_checkout_term_so_an_open_purchase_is_reused_as_before(monkeypatch):
    """A purchase opened before this change carries no version. Its checkout terms read the same with or without one,
    so the next click reuses it, as it would have, and it keeps what it recorded."""
    assert "pricing_version" not in CHECKOUT_TERM_FIELDS
    doc = {field: f"value-{field}" for field in CHECKOUT_TERM_FIELDS}
    assert checkout_terms_key({**doc, "pricing_version": SCHEDULE}) == checkout_terms_key(doc)

    _stripe(monkeypatch)
    client, db = _client(_owner(), _purchase_db())
    _buy(client)
    first = db.trainer_package_purchases.rows[0]
    first.pop("pricing_version")                          # as a purchase opened before this change
    _buy(client)                                          # the same buyer, package and rider, inside the window
    assert len(db.trainer_package_purchases.rows) == 1
    assert "pricing_version" not in db.trainer_package_purchases.rows[0]


def test_the_package_and_its_listing_keep_their_own_stamp(monkeypatch):
    _stripe(monkeypatch)
    client, db = _client(_trainer(), None)
    body = {"name": "10-Lesson Package", "trainer_proceeds_cents": 50000, "lesson_credits": 10}
    created = client.post("/api/trainer/packages", json=body)
    assert created.status_code == 200, created.text
    package_stamp = "fd37-fee-inclusive"                   # FD-37's fee-inclusive model, as before
    assert db.trainer_packages.rows[0]["pricing_version"] == package_stamp
    assert created.json().get("pricing_version") == package_stamp
    listed = client.get("/api/trainer/packages").json()
    assert [row.get("pricing_version") for row in listed] == [package_stamp]
    assert _package_row().get("pricing_version") is None    # the harness's own legacy row is unchanged
