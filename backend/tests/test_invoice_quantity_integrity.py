"""Invoice quantities: exact cents, complete lines, authoritative server totals.

Real API routes with fake persistence and provider adapters that fail if called.
DES-10 leaves the rounding policy unbound, so fractional-cent quantities hold.
"""
import asyncio

import pytest

import routes.billing as billing
from test_barn_invoice_payments import _admin, _billing_client, _FakeDB, _invoice_body, _owner


@pytest.fixture
def quantity_setup(monkeypatch):
    db = _FakeDB()

    async def audit(**kwargs):
        db.audit_log.rows.append({k: v for k, v in kwargs.items() if k not in {"_db", "request"}})

    async def no_provider(*args, **kwargs):
        raise AssertionError("Quantity entry must not send email or call a provider")

    monkeypatch.setattr(billing.audit, "record", audit)
    monkeypatch.setattr(billing, "mailer_send", no_provider)
    client, _ = _billing_client(_admin(), db)
    return db, client


def item(quantity=1, unit_amount=25, **kwargs):
    return {"description": "Training service", "quantity": quantity, "unit_amount": unit_amount, **kwargs}


def create(client, items, **kwargs):
    return client.post("/api/invoices", json=_invoice_body(status="draft", items=items, **kwargs))


def test_quantity_and_manual_lines_relist_with_authoritative_totals(quantity_setup):
    db, client = quantity_setup
    response = create(client, [item(2, 25, catalog_item_id="saved-service"), item(1, 45)], total=999)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [line["amount"] for line in body["items"]] == [50, 45]
    assert body["items"][0]["quantity"] == 2
    assert body["items"][0]["catalog_item_id"] == "saved-service"
    assert body["subtotal"] == body["total"] == 95
    listed = client.get("/api/invoices").json()[0]
    assert listed["items"] == body["items"] and listed["total"] == body["total"]
    assert db.invoices.rows[0]["total"] == 95
    assert _billing_client(_owner(), db)[0].get("/api/invoices").json() == []
    assert not db.notifications.rows


def test_fractional_quantity_and_decimal_sum_preserve_exact_cents(quantity_setup):
    _, client = quantity_setup
    response = create(client, [item(3, 0.1), item(1, 0.2), item(1.5, 20)])
    assert response.status_code == 200, response.text
    body = response.json()
    assert [line["amount"] for line in body["items"]] == [0.3, 0.2, 30]
    assert body["subtotal"] == body["total"] == 30.5


@pytest.mark.parametrize("invalid", [
    item(0), item(-1), item("NaN"), item("Infinity"), item("1e999"), item(""),
    item("0.123456789012345678901"), item(None), item(1, None),
    item(1, -1), item(1, "NaN"), item(1, "Infinity"), item(1, "1e999"),
    item(1, ""), item(1, "0.001"), item(1, "90071992547409.92"), item(1, "1e1000000"),
    item(description=""), item(description="   "),
])
def test_invalid_second_line_never_silently_saves_first_line(quantity_setup, invalid):
    db, client = quantity_setup
    response = create(client, [item(), invalid])
    assert response.status_code == 422, response.text
    assert not db.invoices.rows and not db.counters.rows and not db.notifications.rows


def test_fractional_cent_amount_waits_for_a_rounding_policy(quantity_setup):
    db, client = quantity_setup
    response = create(client, [item(1.25, 19.99)])
    assert response.status_code == 422, response.text
    assert "no rounding policy is configured" in response.json()["detail"]
    assert not db.invoices.rows and not db.counters.rows


def test_conflicting_client_amount_cannot_override_quantity_price(quantity_setup):
    db, client = quantity_setup
    response = create(client, [item(2, 25, amount=25)])
    assert response.status_code == 422, response.text
    assert not db.invoices.rows
    accepted = create(client, [item(2, 25, amount=50)])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["total"] == 50


def test_legacy_label_and_fixed_amount_remain_compatible(quantity_setup):
    _, client = quantity_setup
    response = create(client, [{"label": "Legacy service", "amount": 25}])
    assert response.status_code == 200, response.text
    assert response.json()["items"] == [{"label": "Legacy service", "description": "Legacy service",
                                         "quantity": 1, "unit_amount": 25, "amount": 25}]
    normalized = response.json()["items"][0]
    assert billing._normalize_line(billing.LineItem(**normalized)) == normalized


@pytest.mark.parametrize("partial", [{"quantity": 1, "amount": 25}, {"unit_amount": 25, "amount": 25}])
def test_incomplete_quantity_metadata_is_not_inferred_from_amount(quantity_setup, partial):
    db, client = quantity_setup
    response = create(client, [{"description": "Incomplete quantity price", **partial}])
    assert response.status_code == 422, response.text
    assert not db.invoices.rows


def test_discount_tax_and_credit_totals_keep_existing_contract(quantity_setup):
    _, client = quantity_setup
    response = create(client, [item(2, 500)], discount=100, tax_rate=10)
    assert response.status_code == 200, response.text
    assert {key: response.json()[key] for key in ("subtotal", "discount", "tax_amount", "total")} == {
        "subtotal": 1000, "discount": 100, "tax_amount": 90, "total": 990,
    }
    # Recurring board credits are already normalized signed adjustments, not
    # new negative service lines accepted by the invoice editor.
    assert billing.compute_money([{"amount": 100}, {"amount": -25}], 0, 0)[-1] == 75


def test_explicit_free_item_is_distinct_from_missing_price(quantity_setup):
    _, client = quantity_setup
    response = create(client, [item(2, 0)])
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["unit_amount"] == 0
    assert response.json()["total"] == 0


@pytest.mark.parametrize("field,value", [("discount", "NaN"), ("discount", "Infinity"),
                                         ("discount", -1), ("tax_rate", "NaN"),
                                         ("tax_rate", "Infinity"), ("tax_rate", -1)])
def test_nonfinite_or_negative_money_parameters_do_not_create_invoice(quantity_setup, field, value):
    db, client = quantity_setup
    response = create(client, [item()], **{field: value})
    assert response.status_code == 422, response.text
    assert not db.invoices.rows and not db.counters.rows


def test_catalog_refresh_reprices_quantity_without_stale_amount_override(quantity_setup):
    db, _ = quantity_setup
    db.invoice_quick_items.rows.append({"id": "catalog-1", "barn_id": "barn-1", "description": "Updated service",
                                       "unit_amount": 30, "active": True})
    lines = asyncio.run(billing.resolve_catalog_lines(db, _admin(), [item(2, 25, amount=50, catalog_item_id="catalog-1")]))
    assert lines[0]["description"] == "Updated service"
    assert lines[0]["quantity"] == 2
    assert lines[0]["unit_amount"] == 30
    assert lines[0]["amount"] == 60
    assert billing.compute_money(lines, 0, 0)[-1] == 60
