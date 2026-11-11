"""FF-36-R005 slice B: who entered an expense, its review, and corrections that keep the original.

Writes are behind FINANCE_FEATURES=expense_corrections; reads are not, so a
corrected expense shows its first-recorded amount on every view that showed
the amount before (Expenses rows, the financial report rows, the accounting
CSV export and report exports). Real app and MongoDB.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_expense_corrections"
RECORDS = "/api/feature-modules/expenses/records"
EXPENSE = {"vendor": "Hay store", "category": "feed", "amount": 25, "spent_at": "2026-10-01"}


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _person(db, uid: str, role: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult", "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def barn(client, app_database):   # after the client, which clears the database: seeds made here stay
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Expense Corrections Barn", "status": "active"})
    people = {name: _person(db, f"exp_{name}", role) for name, role in (
        ("owner", "barn_owner"), ("manager", "barn_manager"), ("groom", "groom"))}
    return db, people


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "expense_corrections")


def _create(client, who, **data):
    made = client.post(RECORDS, headers=who, json={"data": {**EXPENSE, **data}})
    assert made.status_code == 200, made.text
    return made.json()


def _patch(client, who, record_id, data, reason=None):
    return client.patch(f"{RECORDS}/{record_id}", headers=who,
                        json={"data": data, **({"reason": reason} if reason is not None else {})})


def _stored(db, record_id):
    return db.expenses.find_one({"id": record_id}, {"_id": 0})


def _report_row(client, who, record_id):
    body = client.get("/api/feature-modules/expenses", headers=who).json()
    return next(row for row in body["expense_report"]["expense_rows"] if row["id"] == record_id)


# ---------------- switch off: today's behaviour ----------------

def test_switch_off_creates_and_edits_as_before(client, barn, monkeypatch):
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    db, people = barn
    made = _create(client, people["manager"])
    assert not {"entered_by", "entry_source", "review_status"} & set(made)
    assert _patch(client, people["manager"], made["id"], {"amount": 30}).status_code == 200
    stored = _stored(db, made["id"])
    assert stored["data"]["amount"] == 30 and "original" not in stored and "corrections" not in stored
    assert "correction_count" not in _report_row(client, people["manager"], made["id"])
    assert client.post(f"{RECORDS}/{made['id']}/review", headers=people["manager"]).status_code == 404


# ---------------- who entered it ----------------

def test_a_new_expense_says_who_entered_it_how_and_that_it_is_unreviewed(client, barn, on):
    db, people = barn
    made = _create(client, people["owner"])
    stored = _stored(db, made["id"])
    assert stored["entered_by"] == "exp_owner" and stored["entry_source"] == "entered"
    assert stored["review_status"] == "unreviewed"


def test_provenance_cannot_be_supplied_by_the_caller(client, barn, on):
    db, people = barn
    made = client.post(RECORDS, headers=people["manager"],
                       json={"data": {**EXPENSE}, "entered_by": "someone_else", "review_status": "reviewed"})
    assert made.status_code == 200
    stored = _stored(db, made.json()["id"])
    assert stored["entered_by"] == "exp_manager" and stored["review_status"] == "unreviewed"


# ---------------- corrections ----------------

def test_a_correction_needs_a_reason_and_writes_nothing_without_one(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    for reason in (None, "", "   "):
        refused = _patch(client, people["manager"], made["id"], {"amount": 30}, reason)
        assert refused.status_code == 422 and "why" in refused.text
    assert _stored(db, made["id"])["data"]["amount"] == 25 and "original" not in _stored(db, made["id"])


def test_a_correction_keeps_the_original_and_logs_before_after_who_and_why(client, barn, on):
    db, people = barn
    made = _create(client, people["owner"])
    response = _patch(client, people["manager"], made["id"], {"amount": 30, "vendor": "Feed barn"}, "Receipt said 30")
    assert response.status_code == 200, response.text
    stored = _stored(db, made["id"])
    assert stored["data"]["amount"] == 30
    assert stored["original"]["amount"] == 25 and stored["original"]["vendor"] == "Hay store"
    assert stored["original"]["recorded_by"] == "exp_owner" and stored["original"]["recorded_at"] == made["created_at"]
    [entry] = stored["corrections"]
    assert entry["by"] == "exp_manager" and entry["reason"] == "Receipt said 30"
    assert entry["fields"] == ["amount", "vendor"]
    assert entry["before"] == {"amount": 25, "vendor": "Hay store"} and entry["after"] == {"amount": 30, "vendor": "Feed barn"}


def test_a_second_correction_never_moves_the_original_or_drops_the_first(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "first").status_code == 200
    assert _patch(client, people["manager"], made["id"], {"amount": 31}, "second").status_code == 200
    stored = _stored(db, made["id"])
    assert stored["original"]["amount"] == 25
    assert [c["reason"] for c in stored["corrections"]] == ["first", "second"]
    assert [c["before"]["amount"] for c in stored["corrections"]] == [25, 30]


@pytest.mark.parametrize("attempt", [
    {"original": {"amount": 1}}, {"corrections": []}, {"original_amount": 1},
])
def test_a_correction_cannot_erase_the_original(client, barn, on, attempt):
    db, people = barn
    made = _create(client, people["manager"])
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "typo").status_code == 200
    # Anything a caller can send lands in data; the kept original and the log are server fields.
    client.patch(f"{RECORDS}/{made['id']}", headers=people["manager"], json={"data": attempt, "reason": "try", **attempt})
    stored = _stored(db, made["id"])
    assert stored["original"]["amount"] == 25 and len(stored["corrections"]) >= 1
    assert stored["corrections"][0]["before"] == {"amount": 25}


def test_an_unchanged_save_writes_nothing_and_needs_no_reason(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    before = _stored(db, made["id"])
    assert _patch(client, people["manager"], made["id"], {"amount": 25}).status_code == 200
    assert _stored(db, made["id"]) == before


def test_a_correction_makes_a_reviewed_expense_unreviewed_again(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    assert client.post(f"{RECORDS}/{made['id']}/review", headers=people["owner"]).status_code == 200
    assert _stored(db, made["id"])["review_status"] == "reviewed"
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "late fee").status_code == 200
    assert _stored(db, made["id"])["review_status"] == "unreviewed"


# ---------------- review ----------------

def test_review_names_the_reviewer_and_the_version_reviewed(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "typo")
    reviewed = client.post(f"{RECORDS}/{made['id']}/review", headers=people["owner"])
    assert reviewed.status_code == 200, reviewed.text
    stored = _stored(db, made["id"])
    assert stored["reviewed_by"] == "exp_owner" and stored["reviewed_correction_count"] == 1
    audit = db.backlog_audit_events.find_one({"action": "expense_reviewed", "record_id": made["id"]})
    assert audit is not None


def test_only_finance_writers_review_and_another_barns_expense_is_not_found(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    assert client.post(f"{RECORDS}/{made['id']}/review", headers=people["groom"]).status_code == 403
    db.expenses.insert_one({"id": "elsewhere", "barn_id": "other_barn", "data": dict(EXPENSE), "created_at": _iso()})
    assert client.post(f"{RECORDS}/elsewhere/review", headers=people["manager"]).status_code == 404
    assert _stored(db, made["id"])["review_status"] == "unreviewed"


def test_an_archived_expense_cannot_be_reviewed(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    assert client.request("DELETE", f"{RECORDS}/{made['id']}", headers=people["manager"]).status_code == 200
    assert client.post(f"{RECORDS}/{made['id']}/review", headers=people["manager"]).status_code == 404


# ---------------- the original stays readable ----------------

def test_the_report_rows_show_the_original_amount(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "typo")
    row = _report_row(client, people["manager"], made["id"])
    assert row["amount_cents"] == 3000 and row["original_amount_cents"] == 2500
    assert row["original_currency"] == "USD" and row["correction_count"] == 1
    dashboard = client.get("/api/reports/backlog-dashboard", headers=people["manager"]).json()
    dash_row = next(r for r in dashboard["financial"]["expense_rows"] if r["id"] == made["id"])
    assert dash_row["original_amount_cents"] == 2500


def test_the_original_stays_readable_after_the_switch_is_turned_off(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "typo")
    monkeypatch.delenv("FINANCE_FEATURES")
    assert _report_row(client, people["manager"], made["id"])["original_amount_cents"] == 2500
    # An edit with the switch off changes the current amount but cannot touch what was kept.
    assert _patch(client, people["manager"], made["id"], {"amount": 40}).status_code == 200
    stored = _stored(db, made["id"])
    assert stored["original"]["amount"] == 25 and len(stored["corrections"]) == 1


def test_the_accounting_export_carries_the_original_only_when_something_was_corrected(client, barn, on):
    db, people = barn
    plain = _create(client, people["manager"], vendor="Plain")
    first = client.post("/api/integrations/quickbooks/export", headers=people["manager"], json={}).json()
    assert "original_amount" not in first["columns"]
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "typo")
    second = client.post("/api/integrations/quickbooks/export", headers=people["manager"], json={}).json()
    assert second["columns"][-3:] == ["original_amount", "original_currency", "correction_count"]
    row = next(r for r in second["rows"] if r["transaction_id"] == made["id"])
    assert row["amount"] == "30.00" and row["original_amount"] == "25.00" and row["correction_count"] == 1
    assert "original_amount" not in next(r for r in second["rows"] if r["transaction_id"] == plain["id"])
    assert [t for t in second["totals"] if t["transaction_type"] == "Expense"] == [
        {"transaction_type": "Expense", "currency": "USD", "amount_cents": 2500 + 3000}]


def test_an_unreadable_original_amount_is_unavailable_never_zero(client, barn, on):
    db, people = barn
    record_id = f"exp_{uuid.uuid4().hex}"
    db.expenses.insert_one({"id": record_id, "barn_id": BARN, "data": dict(EXPENSE), "created_at": _iso(),
                            "original": {"amount": "not a number", "currency": "USD"}, "corrections": [{}]})
    row = _report_row(client, people["manager"], record_id)
    assert row["original_amount_cents"] is None and row["correction_count"] == 1
