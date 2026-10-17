from __future__ import annotations

from core.auth import create_token


BARN_ID = "barn_gate6_billing"


def _auth_headers(user_id: str, role: str, barn_id: str = BARN_ID):
    return {
        "Authorization": f"Bearer {create_token(user_id, role, barn_id)}",
        "Content-Type": "application/json",
    }


def _seed_billing_authority_fixture(db):
    db.barns.insert_one({"id": BARN_ID, "name": "Gate 6 Billing Barn", "status": "active"})
    db.users.insert_many([
        {
            "id": "billing_admin",
            "email": "billing_admin@example.test",
            "full_name": "Billing Admin",
            "role": "admin",
            "barn_id": BARN_ID,
            "email_verified": True,
            "account_status": "active",
            "role_status": "active",
        },
        {
            "id": "billing_manager",
            "email": "billing_manager@example.test",
            "full_name": "Billing Manager",
            "role": "barn_manager",
            "barn_id": BARN_ID,
            "email_verified": True,
            "account_status": "active",
            "role_status": "active",
        },
        {
            "id": "owner_one",
            "minor_status": "adult",
            "email": "owner_one@example.test",
            "full_name": "Owner One",
            "role": "horse_owner",
            "barn_id": BARN_ID,
            "email_verified": True,
            "account_status": "active",
            "role_status": "active",
        },
        {
            "id": "owner_two",
            "minor_status": "adult",
            "email": "owner_two@example.test",
            "full_name": "Owner Two",
            "role": "horse_owner",
            "barn_id": BARN_ID,
            "email_verified": True,
            "account_status": "active",
            "role_status": "active",
        },
    ])
    db.invoices.insert_many([
        {
            "id": "invoice-owner-one",
            "barn_id": BARN_ID,
            "owner_id": "owner_one",
            "items": [{"description": "Board", "amount": 1200}],
            "subtotal": 1200,
            "discount": 0,
            "tax_rate": 0,
            "tax_amount": 0,
            "total": 1200,
            "due_date": "2026-09-01",
            "status": "open",
        },
        {
            "id": "invoice-owner-two",
            "barn_id": BARN_ID,
            "owner_id": "owner_two",
            "items": [{"description": "Training", "amount": 900}],
            "subtotal": 900,
            "discount": 0,
            "tax_rate": 0,
            "tax_amount": 0,
            "total": 900,
            "due_date": "2026-09-05",
            "status": "open",
        },
        {
            "id": "invoice-manager",
            "barn_id": BARN_ID,
            "owner_id": "manager_account",
            "items": [{"description": "Farrier", "amount": 180}],
            "subtotal": 180,
            "discount": 0,
            "tax_rate": 0,
            "tax_amount": 0,
            "total": 180,
            "due_date": "2026-09-06",
            "status": "open",
        },
        {
            "id": "invoice-other-barn",
            "barn_id": "other_barn",
            "owner_id": "owner_one",
            "items": [{"description": "Hidden", "amount": 1}],
            "subtotal": 1,
            "discount": 0,
            "tax_rate": 0,
            "tax_amount": 0,
            "total": 1,
            "due_date": "2026-09-07",
            "status": "open",
        },
    ])


class _FakeRefunds:
    def __init__(self, calls):
        self.calls = calls

    def create(self, *, params, options=None):
        self.calls.append(params)
        return {"id": "re_test_refund", "status": "succeeded", "currency": "usd", "amount": params["amount"], "payment_intent": params.get("payment_intent"), "charge": params.get("charge")}


class _FakeStripeV1:
    def __init__(self, calls):
        self.refunds = _FakeRefunds(calls)


class _FakeStripeClient:
    def __init__(self, calls):
        self.v1 = _FakeStripeV1(calls)


def _patch_stripe_refunds(monkeypatch):
    calls = []

    def fake_stripe_client(api_key=None):
        return _FakeStripeClient(calls)

    monkeypatch.setattr("routes.billing.stripe_client", fake_stripe_client)
    return calls


def test_gate6_owner_cannot_mark_own_invoice_paid(client, isolated_app_database):
    _seed_billing_authority_fixture(isolated_app_database)

    response = client.post(
        "/api/invoices/invoice-owner-one/pay",
        headers=_auth_headers("owner_one", "horse_owner"),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Financial role required"
    assert isolated_app_database.invoices.find_one({"id": "invoice-owner-one"})["status"] == "open"


def test_gate6_owner_cannot_mark_another_owner_invoice_paid(client, isolated_app_database):
    _seed_billing_authority_fixture(isolated_app_database)

    response = client.post(
        "/api/invoices/invoice-owner-two/pay",
        headers=_auth_headers("owner_one", "horse_owner"),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Financial role required"
    assert isolated_app_database.invoices.find_one({"id": "invoice-owner-two"})["status"] == "open"


def test_gate6_cross_barn_invoice_pay_still_404_without_mutation(client, isolated_app_database):
    _seed_billing_authority_fixture(isolated_app_database)

    response = client.post(
        "/api/invoices/invoice-other-barn/pay",
        headers=_auth_headers("owner_one", "horse_owner"),
    )

    assert response.status_code == 404
    assert isolated_app_database.invoices.find_one({"id": "invoice-other-barn"})["status"] == "open"


def test_gate6_admin_and_manager_must_use_reviewed_payment_evidence(client, isolated_app_database):
    _seed_billing_authority_fixture(isolated_app_database)

    admin_response = client.post(
        "/api/invoices/invoice-owner-one/pay",
        headers=_auth_headers("billing_admin", "admin"),
    )
    manager_response = client.post(
        "/api/invoices/invoice-manager/pay",
        headers=_auth_headers("billing_manager", "barn_manager"),
    )

    assert admin_response.status_code == 409, admin_response.text
    assert manager_response.status_code == 409, manager_response.text
    for invoice_id in ("invoice-owner-one", "invoice-manager"):
        row = isolated_app_database.invoices.find_one({"id": invoice_id})
        assert row["status"] == "open" and not row.get("paid_at") and not row.get("financial_command")


def test_invoice_create_writes_minimal_audit_record(client, isolated_app_database):
    _seed_billing_authority_fixture(isolated_app_database)
    basis = client.get(
        "/api/billing/aging-basis",
        headers=_auth_headers("billing_admin", "admin"),
    )
    assert basis.status_code == 200, basis.text
    basis_version = basis.json()["basis_version"]
    assert isinstance(basis_version, str) and len(basis_version) == 64
    assert set(basis_version) <= set("0123456789abcdef")

    response = client.post(
        "/api/invoices",
        headers=_auth_headers("billing_admin", "admin"),
        json={
            "owner_id": "owner_one",
            "items": [
                {"description": "Board", "quantity": 2, "unit_amount": 600},
                {"description": "Farrier", "amount": 150},
            ],
            "discount": 50,
            "tax_rate": 10,
            "total": 99999,
            "due_date": "2026-09-30",
            "aging_basis_version": basis_version,
        },
    )

    assert response.status_code == 200, response.text
    invoice = response.json()
    row = isolated_app_database.audit_log.find_one(
        {"action": "invoice.created", "resource_id": invoice["id"]},
        {"_id": 0},
    )
    assert row is not None
    assert row["resource_type"] == "invoice"
    assert row["barn_id"] == BARN_ID
    assert row["actor_user_id"] == "billing_admin"
    assert row["metadata"] == {
        "amount": 1430.0,
        "status": "open",
        "line_item_count": 2,
        # Founder notes 30 Sep 2026 (F-27-4): the per-barn number is what
        # people quote, so the creation record carries it.
        "invoice_number": invoice["invoice_number"],
    }
    assert invoice["invoice_number"].startswith("INV-")


def test_gate6_owner_invoice_reads_remain_owner_scoped(client, isolated_app_database):
    _seed_billing_authority_fixture(isolated_app_database)

    response = client.get("/api/invoices", headers=_auth_headers("owner_one", "horse_owner"))

    assert response.status_code == 200, response.text
    ids = {invoice["id"] for invoice in response.json()}
    assert ids == {"invoice-owner-one"}


def test_gate6_admin_can_refund_stripe_linked_invoice(
    client, isolated_app_database, monkeypatch
):
    _seed_billing_authority_fixture(isolated_app_database)
    calls = _patch_stripe_refunds(monkeypatch)
    isolated_app_database.invoices.update_one(
        {"id": "invoice-owner-one"},
        {"$set": {"status": "paid", "stripe_payment_intent_id": "pi_gate6_refund"}},
    )

    response = client.post(
        "/api/invoices/invoice-owner-one/stripe-refund",
        headers=_auth_headers("billing_admin", "admin"),
        json={"amount": 45, "reason": "requested_by_customer"},
    )

    assert response.status_code == 200, response.text
    assert calls == [
        {
            "amount": 4500,
            "metadata": {"equinesync_invoice_id": "invoice-owner-one"},
            "payment_intent": "pi_gate6_refund",
            "reason": "requested_by_customer",
        }
    ]
    body = response.json()
    assert body["status"] == "partially_refunded"
    assert body["refunded_amount"] == 45.0
    assert body["refunds"][0]["id"] == "re_test_refund"
    audit = isolated_app_database.audit_log.find_one(
        {"action": "invoice.refunded", "resource_id": "invoice-owner-one"},
        {"_id": 0},
    )
    assert audit["resource_type"] == "invoice"
    assert audit["metadata"] == {
        "amount": 45.0,
        "currency": "usd",
        "refund_status": "partially_refunded",
        "stripe_refund_id": "re_test_refund",
        "payment_reference_type": "payment_intent",
        "reason": "requested_by_customer",
    }


def test_gate6_refund_requires_financial_role(client, isolated_app_database, monkeypatch):
    _seed_billing_authority_fixture(isolated_app_database)
    calls = _patch_stripe_refunds(monkeypatch)
    isolated_app_database.invoices.update_one(
        {"id": "invoice-owner-one"},
        {"$set": {"status": "paid", "stripe_payment_intent_id": "pi_gate6_refund"}},
    )

    response = client.post(
        "/api/invoices/invoice-owner-one/stripe-refund",
        headers=_auth_headers("owner_one", "horse_owner"),
        json={"amount": 45},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Financial role required"
    assert calls == []


def test_gate6_refund_cross_barn_invoice_still_404_without_stripe_call(
    client, isolated_app_database, monkeypatch
):
    _seed_billing_authority_fixture(isolated_app_database)
    calls = _patch_stripe_refunds(monkeypatch)
    isolated_app_database.invoices.update_one(
        {"id": "invoice-other-barn"},
        {"$set": {"status": "paid", "stripe_payment_intent_id": "pi_other_barn"}},
    )

    response = client.post(
        "/api/invoices/invoice-other-barn/stripe-refund",
        headers=_auth_headers("billing_admin", "admin"),
        json={"amount": 1},
    )

    assert response.status_code == 404
    assert calls == []


def test_gate6_refund_requires_stripe_linked_paid_balance(
    client, isolated_app_database, monkeypatch
):
    _seed_billing_authority_fixture(isolated_app_database)
    calls = _patch_stripe_refunds(monkeypatch)
    isolated_app_database.invoices.update_one(
        {"id": "invoice-owner-one"},
        {"$set": {"status": "paid"}},
    )

    missing_link = client.post(
        "/api/invoices/invoice-owner-one/stripe-refund",
        headers=_auth_headers("billing_admin", "admin"),
        json={"amount": 45},
    )
    assert missing_link.status_code == 409
    assert missing_link.json()["detail"] == "Invoice is not linked to a refundable Stripe payment"

    isolated_app_database.invoices.update_one(
        {"id": "invoice-owner-one"},
        {"$set": {"stripe_charge_id": "ch_gate6_refund", "refunded_amount": 1200}},
    )
    exhausted = client.post(
        "/api/invoices/invoice-owner-one/stripe-refund",
        headers=_auth_headers("billing_admin", "admin"),
        json={"amount": 1},
    )
    assert exhausted.status_code == 409
    assert exhausted.json()["detail"] == "Invoice has already been fully refunded"
    assert calls == []
