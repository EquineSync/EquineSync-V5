from core.trainer_billing_authority import pricing_disclosure
from core.invoice_aging import project, setting_basis
"""Personal dashboard totals and privacy; no external services or effects."""
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.billing_summary import build_router, summarize_invoices

DAY = date(2026, 10, 13)


def invoice(**values):
    return {"owner_id": "payer", "barn_id": "barn", "status": "open", "total": 20,
            "due_date": "2026-10-13", **values}


class Collection:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []
        self.lengths = []

    def find(self, query, projection):
        self.queries.append(query)
        def matches(row, conditions):
            return all(any(matches(row, option) for option in value) if key == "$or"
                       else row.get(key) == value for key, value in conditions.items())
        rows = [row for row in self.rows if matches(row, query)]
        async def to_list(length):
            self.lengths.append(length)
            return rows[:length]
        cursor = SimpleNamespace(to_list=to_list)
        cursor.sort = lambda *_: cursor
        return cursor

    async def find_one(self, query, projection):
        return next((r for r in self.rows if all(r.get(k) == v for k, v in query.items())), None)


def client(user, rows):
    class Store(SimpleNamespace):
        def __getitem__(self, key):
            if not hasattr(self, key):
                setattr(self, key, Collection([]))
            return getattr(self, key)
    db = Store(provider_invoices=Collection([]), trainer_package_purchases=Collection([]), invoices=Collection(rows), barns=Collection([{"id": "barn", "name": "Test facility"}]), barn=Collection([]),
                         student_profiles=Collection([]), riders=Collection([]),
                         users=Collection([{"id": "trainer", "barn_id": "barn", "full_name": "Training program"}]))
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: user), prefix="/api")
    return TestClient(app), db


def test_totals_use_every_scoped_invoice_and_per_invoice_fee_not_aggregate_fee():
    user = {"id": "payer", "barn_id": "barn", "role": "horse_owner"}
    rows = [invoice(total=1) for _ in range(501)]
    rows += [invoice(owner_id="another"), invoice(barn_id="elsewhere"), invoice(status="draft", total=900)]
    c, db = client(user, rows)
    result = c.get("/api/billing/my-summary?as_of_date=2026-10-13")
    assert result.status_code == 200, result.text
    group = result.json()["groups"][0]
    assert group["invoice_count"] == 501
    assert group["service_amount_cents"] == 50100
    assert group["platform_fee_cents"] == 100200
    assert group["amount_due_cents"] == 150300
    assert db.invoices.lengths == [None]
    assert db.invoices.queries == [{"owner_id": "payer", "barn_id": "barn"}]


def test_overdue_calendar_day_and_program_groups():
    rows = [invoice(total=100, due_date="2026-10-12"), invoice(total=20, due_date="2026-10-13"),
            invoice(total=10, created_by_user_id="trainer", created_by_role="trainer", issuer_kind="trainer_program", accepted_pricing_disclosure=pricing_disclosure(1000,"USD"), trainer_program_id="trainer", financial_ledger={"version":"invoice-allocation-ledger-v1","currency":"USD","issued_cents":1000,"entries":[]}, due_date="2026-10-14")]
    rows = [{**row, "aging_projection": project(row, setting_basis("barn", {"timezone": "America/Chicago"}), report_day=DAY)} for row in rows]
    result = summarize_invoices(rows, barn_id="barn", as_of=DAY)
    facility, trainer = result["groups"]
    assert facility["amount_due_cents"] == 12700
    assert facility["overdue_cents"] == 10500
    assert facility["next_due_date"] == "2026-10-12"
    assert trainer["issuer_id"] == "trainer" and trainer["amount_due_cents"] == 1200
    assert trainer["overdue_cents"] is None and trainer["aging_status"] == "unavailable"


@pytest.mark.parametrize("status", ["paid", "void", "refunded", "partially_refunded"])
def test_closed_bills_are_history_not_amount_due(status):
    result = summarize_invoices([invoice(status=status)], barn_id="barn", as_of=DAY)
    assert result["status"] == "ready" and result["has_invoices"] and result["groups"] == []


@pytest.mark.parametrize("change", [
    {"status": "credit", "total": -10}, {"status": "processing"}, {"currency": "EUR"},
    {"total": None}, {"total": "NaN"}, {"total": -1}, {"total": "1.005"},
    {"due_date": "2026-02-30"}, {"due_date": None}, {"paid_amount": 1}, {"payment_pending": True},
    {"settlement_status": "processing"}, {"settlement_status": "awaiting_authorization"},
    {"returned_payment_fee_due_cents": 2500},
    {"amount_remaining": 0}, {"amount_remaining": None}, {"currency": None}, {"currency": ""},
])
def test_unreconciled_state_does_not_masquerade_as_zero_or_partial_balance(change):
    result = summarize_invoices([invoice(), invoice(**change)], barn_id="barn", as_of=DAY)
    assert result["status"] == "review_required"
    assert result["groups"] == []


@pytest.mark.parametrize("role,minor", [(r, "adult") for r in ["rider", "groom", "trainer", "barn_manager", "admin"]]
                         + [(r, m) for r in ["horse_owner", "parent"] for m in ["minor_13_to_17", "under_13", "unknown"]])
def test_denied_identity_never_queries_invoices(role, minor):
    c, db = client({"id": "payer", "barn_id": "barn", "role": role, "minor_status": minor}, [invoice()])
    assert c.get("/api/billing/my-summary").status_code == 403
    assert db.invoices.queries == []


@pytest.mark.parametrize("collection", ["student_profiles", "riders"])
def test_linked_self_minor_record_blocks_stale_adult_before_invoice_read(collection):
    c, db = client({"id": "payer", "barn_id": "barn", "role": "horse_owner", "minor_status": "adult"}, [invoice()])
    db[collection].rows.append({"id": "self-profile", "user_id": "payer",
                                "minor_status": "adult", "birthdate": date(date.today().year - 14, 1, 1).isoformat()})
    assert c.get("/api/billing/my-summary").status_code == 403
    assert db[collection].queries
    assert db.invoices.queries == []


def test_parent_dependent_record_is_not_parent_age_evidence():
    c, db = client({"id": "payer", "barn_id": "barn", "role": "parent", "minor_status": "adult"}, [invoice()])
    db.student_profiles.rows.append({"id": "child", "guardian_user_id": "payer",
                                     "user_id": "child-account", "minor_status": "minor_13_to_17"})
    result = c.get("/api/billing/my-summary")
    assert result.status_code == 200
    assert result.json()["groups"][0]["invoice_count"] == 1


def test_parent_only_sees_assigned_bills_and_issuer_name():
    c, _ = client({"id": "payer", "barn_id": "barn", "role": "parent"}, [
        invoice(), invoice(owner_id="other-parent")])
    result = c.get("/api/billing/my-summary").json()
    assert result["groups"][0]["invoice_count"] == 1
    assert result["groups"][0]["issuer_name"] == "Test facility"


def test_no_bills_and_zero_balance_are_distinct_and_zero_has_no_fee():
    assert not summarize_invoices([invoice(status="draft")], barn_id="barn", as_of=DAY)["has_invoices"]
    zero = summarize_invoices([invoice(total=0)], barn_id="barn", as_of=DAY)
    assert zero["has_invoices"] and zero["groups"] == []


def test_facility_name_uses_canonical_legacy_profile_authority():
    c, db = client({"id": "payer", "barn_id": "barn", "role": "horse_owner"}, [invoice()])
    db.barn.rows.append({"id": "barn", "name": "Current facility name"})
    result = c.get("/api/billing/my-summary").json()
    assert result["facility_name"] == result["groups"][0]["issuer_name"] == "Current facility name"
