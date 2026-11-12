"""FF-36-R005 slice B: who entered an expense, its review, and corrections that keep the original.

Writes are behind FINANCE_FEATURES=expense_corrections; reads are not, so a
corrected expense shows its first-recorded amount on every view that showed
the amount before (Expenses rows, the financial report rows, the accounting
CSV export and report exports). Real app and MongoDB.
"""
from __future__ import annotations

import html
import io
import json
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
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


_CURRENT = object()


def _patch(client, who, record_id, data, reason=None, seen=_CURRENT):
    """Correct the version the page shows now, as the page would, unless ``seen`` names another (``None``: none)."""
    if seen is _CURRENT:
        listed = client.get("/api/feature-modules/expenses", headers=who)
        rows = listed.json().get("records", []) if listed.status_code == 200 else []
        seen = next((row.get("updated_at") for row in rows if row.get("id") == record_id), None)
    return client.patch(f"{RECORDS}/{record_id}", headers=who,
                        json={"data": data, **({"reason": reason} if reason is not None else {}),
                              **({"seen_updated_at": seen} if seen is not None else {})})


def _stored(db, record_id):
    return db.expenses.find_one({"id": record_id}, {"_id": 0})


def _review(client, db, who, record_id, seen=None):
    """Review the version stored now, as the page would, unless ``seen`` names another one."""
    current = db.expenses.find_one({"id": record_id}, {"_id": 0}) or {}
    return client.post(f"{RECORDS}/{record_id}/review", headers=who,
                       json={"seen_updated_at": current.get("updated_at") if seen is None else seen})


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
    assert _review(client, db, people["manager"], made["id"]).status_code == 404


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
    assert _review(client, db, people["owner"], made["id"]).status_code == 200
    assert _stored(db, made["id"])["review_status"] == "reviewed"
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "late fee").status_code == 200
    assert _stored(db, made["id"])["review_status"] == "unreviewed"


# ---------------- review ----------------

def test_review_names_the_reviewer_and_the_version_reviewed(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "typo")
    reviewed = _review(client, db, people["owner"], made["id"])
    assert reviewed.status_code == 200, reviewed.text
    stored = _stored(db, made["id"])
    assert stored["reviewed_by"] == "exp_owner" and stored["reviewed_correction_count"] == 1
    audit = db.backlog_audit_events.find_one({"action": "expense_reviewed", "record_id": made["id"]})
    assert audit is not None


def test_only_finance_writers_review_and_another_barns_expense_is_not_found(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    assert _review(client, db, people["groom"], made["id"]).status_code == 403
    db.expenses.insert_one({"id": "elsewhere", "barn_id": "other_barn", "data": dict(EXPENSE), "created_at": _iso()})
    assert _review(client, db, people["manager"], "elsewhere", seen="x").status_code == 404
    assert _stored(db, made["id"])["review_status"] == "unreviewed"


def test_an_archived_expense_cannot_be_reviewed(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    assert _remove(client, people["manager"], made["id"]).status_code == 200
    assert _review(client, db, people["manager"], made["id"]).status_code == 404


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
    assert _review(client, db, people["owner"], made["id"]).status_code == 200
    monkeypatch.delenv("FINANCE_FEATURES")
    assert _report_row(client, people["manager"], made["id"])["original_amount_cents"] == 2500
    # An expense that carries the state keeps the rule with the switch off: a reason, a log entry,
    # and no stale "reviewed" beside an amount nobody reviewed.
    refused = _patch(client, people["manager"], made["id"], {"amount": 40})
    assert refused.status_code == 422 and _stored(db, made["id"])["data"]["amount"] == 30
    assert _patch(client, people["manager"], made["id"], {"amount": 40}, "late invoice").status_code == 200
    stored = _stored(db, made["id"])
    assert stored["original"]["amount"] == 25 and [c["reason"] for c in stored["corrections"]] == ["typo", "late invoice"]
    assert stored["review_status"] == "unreviewed"
    # ...and it can still be reviewed again, so the page's button keeps working after a rollback.
    assert _review(client, db, people["owner"], made["id"]).status_code == 200


def test_the_accounting_export_carries_the_original_only_when_something_was_corrected(client, barn, on):
    db, people = barn
    plain = _create(client, people["manager"], vendor="Plain")
    first = client.post("/api/integrations/quickbooks/export", headers=people["manager"], json={}).json()
    assert "original_amount" not in first["columns"]
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "typo")
    second = client.post("/api/integrations/quickbooks/export", headers=people["manager"], json={}).json()
    assert second["columns"][-4:] == ["original_amount", "original_currency", "original_basis", "correction_count"]
    row = next(r for r in second["rows"] if r["transaction_id"] == made["id"])
    assert row["amount"] == "30.00" and row["original_amount"] == "25.00" and row["correction_count"] == 1
    assert "original_amount" not in next(r for r in second["rows"] if r["transaction_id"] == plain["id"])
    assert [t for t in second["totals"] if t["transaction_type"] == "Expense"] == [
        {"transaction_type": "Expense", "currency": "USD", "amount_cents": 2500 + 3000}]


@pytest.mark.parametrize("raw", ["1e999999", "-1e999999", "1e4400", "-1e4400", "9.99e999990", "90071992547409.92"])
def test_an_absurd_original_amount_reads_unavailable_and_breaks_nothing(client, barn, on, raw):
    db, people = barn
    record_id = f"exp_{uuid.uuid4().hex}"
    db.expenses.insert_one({"id": record_id, "barn_id": BARN, "data": dict(EXPENSE), "created_at": _iso(),
                            "original": {"amount": raw, "currency": "USD"}, "corrections": [{}], "correction_count": 1})
    assert _report_row(client, people["manager"], record_id)["original_amount_cents"] is None
    assert client.get("/api/reports/backlog-dashboard", headers=people["manager"]).status_code == 200
    assert client.post("/api/integrations/quickbooks/export", headers=people["manager"], json={}).status_code == 200


# Stored outside the API (the API's finite check reads these as infinity and refuses them): Decimal(...) * 100 passes
# the context's largest exponent and raises decimal.Overflow, which is not an InvalidOperation.
@pytest.mark.parametrize("raw", ["1e999998", "1e999999", "-1e999999"])
def test_a_current_amount_past_the_decimal_range_is_held_and_breaks_nothing(client, barn, monkeypatch, raw):
    db, people = barn
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)   # report reads are not switched
    record_id = f"exp_{uuid.uuid4().hex}"
    db.expenses.insert_one({"id": record_id, "barn_id": BARN, "data": {**EXPENSE, "amount": raw}, "created_at": _iso()})
    listing = client.get("/api/feature-modules/expenses", headers=people["manager"])
    assert listing.status_code == 200, listing.text
    row = next(r for r in listing.json()["expense_report"]["expense_rows"] if r["id"] == record_id)
    assert row["amount_cents"] is None and row["collection_hold"] == "Expense amount or currency needs review."
    assert listing.json()["expense_report"]["status"] == "review_required"
    dashboard = client.get("/api/reports/backlog-dashboard", headers=people["manager"])
    assert dashboard.status_code == 200, dashboard.text
    financial = dashboard.json()["financial"]
    assert financial["status"] == "review_required"
    dash_row = next(r for r in financial["expense_rows"] if r["id"] == record_id)
    assert dash_row["amount_cents"] is None and dash_row["collection_hold"] == "Expense amount or currency needs review."
    held = client.post("/api/integrations/quickbooks/export", headers=people["manager"], json={})
    assert held.status_code == 409, held.text                               # a held expense blocks the export, as any hold does
    assert held.json()["detail"] == "Expense amounts need review before export."
    for path, body in EXPORTS:
        assert client.post(path, headers=people["manager"], json=body).status_code == 200, path


def test_an_unreadable_original_amount_is_unavailable_never_zero(client, barn, on):
    db, people = barn
    record_id = f"exp_{uuid.uuid4().hex}"
    db.expenses.insert_one({"id": record_id, "barn_id": BARN, "data": dict(EXPENSE), "created_at": _iso(),
                            "original": {"amount": "not a number", "currency": "USD"}, "corrections": [{}]})
    row = _report_row(client, people["manager"], record_id)
    assert row["original_amount_cents"] is None and row["correction_count"] == 1


# ---------------- review names the version it saw ----------------

def test_a_review_of_an_older_version_is_refused_and_writes_nothing(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    seen = _stored(db, made["id"])["updated_at"]
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "typo").status_code == 200
    before = _stored(db, made["id"])
    stale = _review(client, db, people["owner"], made["id"], seen=seen)
    assert stale.status_code == 409 and "changed" in stale.text
    assert _stored(db, made["id"]) == before


@pytest.mark.parametrize("body", [{}, {"seen_updated_at": ""}, {"seen_updated_at": None}])
def test_a_review_must_name_the_version_it_saw(client, barn, on, body):
    db, people = barn
    made = _create(client, people["manager"])
    refused = client.post(f"{RECORDS}/{made['id']}/review", headers=people["owner"], json=body)
    assert refused.status_code == 422
    assert _stored(db, made["id"])["review_status"] == "unreviewed"


# ---------------- an original kept from an earlier edit says so ----------------

def test_an_expense_edited_before_the_log_keeps_that_version_named_as_such(client, barn, monkeypatch):
    db, people = barn
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    made = _create(client, people["owner"])                      # entered at 25 by the owner
    assert _patch(client, people["manager"], made["id"], {"amount": 27}).status_code == 200   # unlogged edit
    edited = _stored(db, made["id"])
    monkeypatch.setenv("FINANCE_FEATURES", "expense_corrections")
    assert _patch(client, people["owner"], made["id"], {"amount": 30}, "typo").status_code == 200
    original = _stored(db, made["id"])["original"]
    assert original["amount"] == 27 and original["basis"] == "before_first_logged_correction"
    assert original["recorded_by"] == "exp_manager" and original["recorded_at"] == edited["updated_at"]
    assert _report_row(client, people["owner"], made["id"])["original_basis"] == "before_first_logged_correction"


def test_an_expense_never_edited_before_the_log_keeps_its_entry_as_entered(client, barn, on):
    db, people = barn
    made = _create(client, people["owner"])
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "typo").status_code == 200
    original = _stored(db, made["id"])["original"]
    assert original["basis"] == "as_entered" and original["recorded_by"] == "exp_owner"
    assert _report_row(client, people["owner"], made["id"])["original_basis"] == "as_entered"


# ---------------- the report export shows the original too ----------------

def _text(response):
    """Everything a released export says, as text: JSON, or every part of an XLSX."""
    body = response.content
    if body[:2] == b"PK":
        archive = zipfile.ZipFile(io.BytesIO(body))
        return html.unescape("\n".join(archive.read(n).decode("utf-8") for n in archive.namelist()))
    return body.decode("utf-8")


EXPORTS = [
    ("/api/reports/export", {"name": "R", "module_keys": ["expenses"], "format": "xlsx"}),
    ("/api/reports/families/finance/export", {"format": "manifest"}),
    ("/api/reports/export/file", {"name": "R", "module_keys": ["expenses"], "format": "xlsx"}),
]


def _export_row(response, path, record_id):
    """The record's released fields: the legacy manifest's data, or a family manifest row."""
    if path == "/api/reports/export":
        return next(r for r in response.json()["rows"] if r["id"] == record_id)["data"]
    return next(row for s in response.json()["sections"] for row in s["rows"] if row.get("id") == record_id)


_XL = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "p": "http://schemas.openxmlformats.org/package/2006/relationships"}


def _sheet_rows(body: bytes, name: str):
    """A worksheet's rows as dicts (header row -> values), read with the standard library: numbers stay numbers."""
    archive = zipfile.ZipFile(io.BytesIO(body))
    rid = next(s.get(f"{{{_XL['r']}}}id") for s in ET.fromstring(archive.read("xl/workbook.xml")).iter(f"{{{_XL['m']}}}sheet")
               if s.get("name") == name)
    target = next(r.get("Target") for r in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels")).iter(f"{{{_XL['p']}}}Relationship")
                  if r.get("Id") == rid)
    table = []
    for row in ET.fromstring(archive.read("xl/" + target.lstrip("/").removeprefix("xl/"))).iter(f"{{{_XL['m']}}}row"):
        cells = {}
        for cell in row.iter(f"{{{_XL['m']}}}c"):
            column = re.match(r"[A-Z]+", cell.get("r")).group()
            number = cell.find(f"{{{_XL['m']}}}v")
            if number is not None:
                cells[column] = float(number.text) if any(ch in number.text for ch in ".eE") else int(number.text)
            else:
                cells[column] = "".join(t.text or "" for t in cell.iter(f"{{{_XL['m']}}}t"))
        table.append(cells)
    header, *rows = table
    return [{header[col]: value for col, value in row.items() if col in header} for row in rows]


def _released_row(response, path, record_id):
    """The record's whole released row in any export format, as parsed values (never the response's text)."""
    if response.content[:2] == b"PK":
        return next(row for row in _sheet_rows(response.content, "Expenses") if row.get("id") == record_id)
    if path == "/api/reports/export":
        return next(r for r in response.json()["rows"] if r["id"] == record_id)
    return _export_row(response, path, record_id)


def _leaves(value):
    """Every scalar in a released value; a cell holding JSON text is read as the JSON it holds."""
    if isinstance(value, str) and value[:1] in "{[":
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _carries_amount(row, amount) -> bool:
    """Whether any field of the released row is exactly this amount (as a number or its text)."""
    return any(not isinstance(leaf, bool) and (leaf == amount or leaf == str(amount)) for leaf in _leaves(row))


def test_the_legacy_report_manifest_shows_what_the_screen_shows(client, barn, on):
    db, people = barn
    plain = _create(client, people["manager"], vendor="Plain")
    made = _create(client, people["owner"], vendor="Kept original vendor")
    _patch(client, people["manager"], made["id"], {"amount": 30, "vendor": "Corrected vendor"}, "Receipt said 30")
    response = client.post("/api/reports/export", headers=people["manager"], json=EXPORTS[0][1])
    assert response.status_code == 200, response.text
    data = _export_row(response, EXPORTS[0][0], made["id"])
    assert data["amount"] == 30 and data["vendor"] == "Corrected vendor"
    assert data["original"] == {"amount": 25, "currency": None, "basis": "as_entered"}
    assert data["correction_count"] == 1 and data["review_status"] == "unreviewed"
    assert "corrections" not in data and "entry_source" not in data
    assert not {"original", "correction_count"} & set(_export_row(response, EXPORTS[0][0], plain["id"]))
    text = response.text
    assert "Receipt said 30" not in text and "Kept original vendor" not in text   # not on any screen
    assert "exp_owner" not in text and "exp_manager" not in text and "recorded_by" not in text


@pytest.mark.parametrize("path,body", EXPORTS[1:])
def test_the_file_exports_show_what_the_screen_shows(client, barn, on, path, body):
    db, people = barn
    made = _create(client, people["owner"], vendor="Kept original vendor")
    _patch(client, people["manager"], made["id"], {"amount": 30, "vendor": "Corrected vendor"}, "Receipt said 30")
    response = client.post(path, headers=people["manager"], json=body)
    assert response.status_code == 200, response.text
    text = _text(response)
    # Words and account ids: a uuid4 is hex and hyphens and a timestamp is digits, T, Z, ":", "." and "+", so none collide.
    assert "Receipt said 30" not in text and "Kept original vendor" not in text
    assert "exp_owner" not in text and "exp_manager" not in text and "recorded_by" not in text
    row = _released_row(response, path, made["id"])
    assert row["vendor"] == "Corrected vendor" and row["amount"] == 30
    assert json.loads(row["original"]) == {"amount": 25, "currency": None, "basis": "as_entered"}
    assert row["correction_count"] == 1 and row["review_status"] == "unreviewed"


@pytest.mark.parametrize("path,body", EXPORTS)
def test_an_original_typed_into_data_never_passes_as_the_kept_one(client, barn, path, body, monkeypatch):
    db, people = barn
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    made = _create(client, people["manager"], original={"amount": 999, "currency": "FORGED-ORIGINAL"},
                   correction_count="FORGED-COUNT", review_status="FORGED-REVIEWED")
    assert _stored(db, made["id"])["data"]["original"]["currency"] == "FORGED-ORIGINAL"   # stored as typed data only
    response = client.post(path, headers=people["manager"], json=body)
    assert response.status_code == 200, response.text
    text = _text(response)
    for forgery in ("FORGED-ORIGINAL", "FORGED-COUNT", "FORGED-REVIEWED"):   # words no id or timestamp can contain
        assert forgery not in text, forgery
    # The forged amount by exact value over the record's own fields, never as a substring of the response:
    # a random id or a timestamp like 02:07:55.599928 contains "999" (the #1406 gate failure).
    row = _released_row(response, path, made["id"])
    assert not _carries_amount(row, 999), row
    assert row.get("amount", (row.get("data") or {}).get("amount")) == 25
    assert not {"original", "correction_count", "review_status"} & (set(row) | set(row.get("data") or {}))


@pytest.mark.parametrize("path,body", EXPORTS)
def test_a_copy_typed_in_with_a_correction_never_stands_in_for_the_kept_one(client, barn, on, path, body):
    db, people = barn
    made = _create(client, people["manager"])
    forged = {"original": {"amount": 999, "currency": "FORGED-ORIGINAL", "recorded_by": "FORGED-ACCOUNT"},
              "review_status": "FORGED-REVIEWED", "correction_count": "FORGED-COUNT",
              "corrections": [{"reason": "FORGED-REASON"}]}
    assert _patch(client, people["manager"], made["id"], {"amount": 30, **forged}, "real reason").status_code == 200
    response = client.post(path, headers=people["manager"], json=body)
    assert response.status_code == 200, response.text
    text = _text(response)
    for forgery in ("FORGED-ORIGINAL", "FORGED-ACCOUNT", "FORGED-REVIEWED", "FORGED-COUNT", "FORGED-REASON"):
        assert forgery not in text, forgery
    assert "real reason" not in text                                   # corrections are not on a screen
    row = _released_row(response, path, made["id"])
    fields = row.get("data") or row                                    # the legacy manifest nests them in data
    assert not _carries_amount(row, 999), row                          # the kept original is the real one
    original = fields["original"] if isinstance(fields["original"], dict) else json.loads(fields["original"])
    assert original == {"amount": 25, "currency": None, "basis": "as_entered"}
    assert fields["correction_count"] == 1 and fields["review_status"] == "unreviewed"


def test_a_correction_stores_its_count(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "first")
    _patch(client, people["manager"], made["id"], {"amount": 31}, "second")
    stored = _stored(db, made["id"])
    assert stored["correction_count"] == 2 == len(stored["corrections"])


def test_with_export_provenance_on_too_a_corrected_expense_carries_both(client, barn, monkeypatch):
    """#1378 (export provenance) and this PR both add to the accounting CSV's expense rows; together they do not clash."""
    db, people = barn
    monkeypatch.setenv("FINANCE_FEATURES", "expense_corrections,export_provenance")
    made = _create(client, people["manager"])
    _patch(client, people["manager"], made["id"], {"amount": 30}, "typo")
    manifest = client.post("/api/integrations/quickbooks/export", headers=people["manager"], json={}).json()
    columns = manifest["columns"]
    at = columns.index("transaction_date") + 1
    assert columns[at:at + 5] == ["legal_entity_id", "legal_entity_name", "source_created_at", "mapping_version",
                                  "account_mapping"]
    assert columns[-4:] == ["original_amount", "original_currency", "original_basis", "correction_count"]
    row = next(r for r in manifest["rows"] if r["transaction_id"] == made["id"])
    assert row["amount"] == "30.00" and row["original_amount"] == "25.00" and row["correction_count"] == 1
    assert row["legal_entity_id"] == BARN and row["account_mapping"] == "mapped" and row["source_created_at"]
    assert not any(key.startswith("_") for r in manifest["rows"] for key in r)


def test_an_original_amount_at_the_report_limit_still_reads():
    from core.expense_corrections import MAX_CENTS, original_amount_cents
    assert original_amount_cents({"original": {"amount": "90071992547409.91"}}) == MAX_CENTS
    assert original_amount_cents({"original": {"amount": "90071992547409.92"}}) is None
    assert original_amount_cents({"original": {"amount": "-90071992547409.91"}}) == -MAX_CENTS


# ---------------- slice C: a correction names the version it was made from ----------------

def test_a_correction_from_an_older_version_is_refused_and_writes_nothing(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    opened = _stored(db, made["id"])["updated_at"]          # both people open the same version
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "typo", seen=opened).status_code == 200
    before = _stored(db, made["id"])
    stale = _patch(client, people["owner"], made["id"], {"amount": 31}, "receipt says 31", seen=opened)
    assert stale.status_code == 409
    assert stale.json()["detail"] == "This expense changed since you opened it. Reload and correct the current version."
    assert _stored(db, made["id"]) == before                # no second correction stacked on the first
    assert len(before["corrections"]) == 1 and before["data"]["amount"] == 30


@pytest.mark.parametrize("seen", [None, ""])
def test_a_correction_must_name_the_version_it_was_made_from(client, barn, on, seen):
    db, people = barn
    made = _create(client, people["manager"])
    before = _stored(db, made["id"])
    body = {"data": {"amount": 30}, "reason": "typo", **({} if seen is None else {"seen_updated_at": seen})}
    refused = client.patch(f"{RECORDS}/{made['id']}", headers=people["manager"], json=body)
    assert refused.status_code == 422
    assert _stored(db, made["id"]) == before


def test_an_expense_carrying_corrections_keeps_the_version_rule_with_the_switch_off(client, barn, on, monkeypatch):
    db, people = barn
    made = _create(client, people["manager"])
    opened = _stored(db, made["id"])["updated_at"]
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, "typo", seen=opened).status_code == 200
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    before = _stored(db, made["id"])
    assert _patch(client, people["owner"], made["id"], {"amount": 31}, "again", seen=opened).status_code == 409
    assert _patch(client, people["owner"], made["id"], {"amount": 31}, "again", seen=None).status_code == 422
    assert _stored(db, made["id"]) == before
    assert _patch(client, people["owner"], made["id"], {"amount": 31}, "receipt says 31").status_code == 200


def test_switch_off_an_uncorrected_expense_ignores_the_version(client, barn, monkeypatch):
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    db, people = barn
    made = _create(client, people["manager"])
    assert _patch(client, people["manager"], made["id"], {"amount": 30}, seen="an older version").status_code == 200
    stored = _stored(db, made["id"])
    assert stored["data"]["amount"] == 30 and "seen_updated_at" not in stored and "corrections" not in stored


def test_other_modules_ignore_the_version_field(client, barn, on):
    db, people = barn
    made = client.post("/api/feature-modules/competitions/records", headers=people["manager"],
                       json={"data": {"show_name": "Autumn Classic", "entry_status": "planning"}})
    assert made.status_code == 200, made.text
    changed = client.patch(f"/api/feature-modules/competitions/records/{made.json()['id']}", headers=people["manager"],
                           json={"data": {"entry_status": "submitted"}, "seen_updated_at": "an older version"})
    assert changed.status_code == 200, changed.text
    stored = db.show_entries.find_one({"id": made.json()["id"]}, {"_id": 0})
    assert stored["data"]["entry_status"] == "submitted"
    assert not {"seen_updated_at", "corrections", "original", "review_status"} & set(stored)


def test_the_expense_list_says_corrections_are_on_only_when_they_are(client, barn, monkeypatch):
    db, people = barn
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    off = client.get("/api/feature-modules/expenses", headers=people["manager"]).json()
    assert "corrections_enabled" not in off
    monkeypatch.setenv("FINANCE_FEATURES", "expense_corrections")
    assert client.get("/api/feature-modules/expenses", headers=people["manager"]).json()["corrections_enabled"] is True


# "sNaN" passes the shared finite check (float() cannot read it), so only the cents reader refuses it; "25.999" and
# "1e20" are finite numbers the expense report still holds (a fraction of a cent; past the exact-integer limit).
@pytest.mark.parametrize("amount", ["$30", "30,00", "abc", True, "NaN", "sNaN", "25.999", 25.999, "1e20"])
def test_a_corrected_amount_the_reports_cannot_read_is_refused_and_writes_nothing(client, barn, on, amount):
    db, people = barn
    made = _create(client, people["manager"])
    before = _stored(db, made["id"])
    refused = _patch(client, people["manager"], made["id"], {"amount": amount}, "receipt")
    assert refused.status_code == 422 and "must be a number" in refused.text
    assert _stored(db, made["id"]) == before


@pytest.mark.parametrize("raw", [float("nan"), "NaN", "-NaN", "sNaN", float("inf"), "-Infinity", "25.999", "1e20", True, None, "", "$30"])
def test_the_cents_reader_holds_what_the_report_holds_and_never_raises(raw):
    # A quiet NaN (a stored original, say) must read as unavailable: comparing it to the limit would raise.
    from core.expense_corrections import amount_cents
    assert amount_cents(raw) is None


_PARITY = [25, "25.99", -4.5, 0, "1e-9", "90071992547409.91", "90071992547409.92", "25.999", 25.999, "1e20", "1e4400",
           "1e999998", "-1e999999", float("nan"), "NaN", "sNaN", float("inf"), "-Infinity", True, False, None, "", " ",
           "$30", "30,00", "abc", [], {}]


@pytest.mark.parametrize("raw", _PARITY, ids=repr)
def test_the_correction_check_and_the_expense_report_read_amounts_by_one_rule(raw):
    # Two copies of the rule (the report's inline reader and amount_cents): if either changes alone, this fails,
    # before a correction can save an amount that puts the whole barn's totals on review.
    from core.expense_corrections import amount_cents
    from routes.backlog import _expense_report_rows
    row = _expense_report_rows([{"id": "e1", "data": {"amount": raw, "currency": "USD"}}])[0]
    assert row["amount_cents"] == amount_cents(raw)
    assert (row["collection_hold"] is None) == (amount_cents(raw) is not None)


@pytest.mark.parametrize("raw,cents", [(25, 2500), ("25.99", 2599), (-4.5, -450), ("90071992547409.91", 9007199254740991)])
def test_the_cents_reader_reads_whole_cents_up_to_the_limit(raw, cents):
    from core.expense_corrections import amount_cents
    assert amount_cents(raw) == cents


@pytest.mark.parametrize("amount,cents", [(30.5, 3050), ("31", 3100), ("25.99", 2599)])
def test_a_readable_corrected_amount_is_kept_and_counted(client, barn, on, amount, cents):
    db, people = barn
    made = _create(client, people["manager"])
    assert _patch(client, people["manager"], made["id"], {"amount": amount}, "receipt").status_code == 200
    row = _report_row(client, people["manager"], made["id"])
    assert row["amount_cents"] == cents and not row["collection_hold"] and row["original_amount_cents"] == 2500


# ---------------- removing an expense: a reason is optional, and kept when given (slice D) ----------------
# Founder, 12 Nov 2026 (shortly before 05:08Z), FF-36-R005 item 3f: "Explanation for removing an expense is optional,
# but it is recommended to support transparency principal".

def _listed_version(client, who, record_id):
    listed = client.get("/api/feature-modules/expenses", headers=who)
    rows = listed.json().get("records", []) if listed.status_code == 200 else []
    return next((row.get("updated_at") for row in rows if row.get("id") == record_id), None)


def _remove(client, who, record_id, body=None, seen=_CURRENT):
    """Archive the version the page shows now, as the sheet would, unless ``seen`` names another (``None``: none).

    With no body and no version nothing is sent, as the one-tap Archive (switch off) sends."""
    if seen is _CURRENT:
        seen = _listed_version(client, who, record_id)
    sent = {**(body or {}), **({"seen_updated_at": seen} if seen is not None else {})}
    return client.request("DELETE", f"{RECORDS}/{record_id}", headers=who,
                          **({"json": sent} if body is not None or seen is not None else {}))


def _removal_audit(db, record_id):
    rows = list(db.backlog_audit_events.find({"action": "record_archived", "record_id": record_id}, {"_id": 0}))
    assert len(rows) == 1, rows
    return rows[0]


def _nothing_removed(db, record_id):
    stored = _stored(db, record_id)
    assert "archived_at" not in stored and "archive_reason" not in stored, stored
    assert db.backlog_audit_events.count_documents({"action": "record_archived", "record_id": record_id}) == 0
    return stored


def test_a_reason_given_for_removing_an_expense_is_kept_with_it_and_in_the_audit_entry(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    removed = _remove(client, people["manager"], made["id"], {"reason": "  Entered twice; the March feed bill.  "})
    assert removed.status_code == 200, removed.text
    stored = _stored(db, made["id"])
    assert stored["archived_at"] and stored["archive_reason"] == "Entered twice; the March feed bill."
    assert _removal_audit(db, made["id"])["after"]["archive_reason"] == "Entered twice; the March feed bill."


@pytest.mark.parametrize("body", [{}, {"reason": None}, {"reason": ""}, {"reason": "   "}],
                         ids=["no reason", "null", "empty", "spaces"])
def test_an_expense_is_removed_without_a_reason_and_none_is_recorded(client, barn, on, body):
    db, people = barn
    made = _create(client, people["manager"])
    removed = _remove(client, people["manager"], made["id"], body)
    assert removed.status_code == 200, removed.text
    stored = _stored(db, made["id"])
    assert stored["archived_at"] and "archive_reason" not in stored
    assert "archive_reason" not in _removal_audit(db, made["id"])["after"]


# Slice D2 (lead, 12 Nov 2026): an archive names the version it was made from, as a correction does.
@pytest.mark.parametrize("body", [None, {"reason": "Entered twice"}], ids=["no body", "a reason"])
def test_with_the_switch_on_an_archive_that_names_no_version_is_refused_and_nothing_is_removed(client, barn, on, body):
    db, people = barn
    made = _create(client, people["manager"])
    refused = _remove(client, people["manager"], made["id"], body, seen=None)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "Say which version you are archiving (seen_updated_at)."
    _nothing_removed(db, made["id"])


def test_an_archive_made_from_a_version_someone_has_since_corrected_is_refused_and_the_correction_stands(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    seen_by_a = _listed_version(client, people["manager"], made["id"])   # manager A opens the sheet on 25
    assert _patch(client, people["owner"], made["id"], {"amount": 250}, "Receipt says 250").status_code == 200
    refused = _remove(client, people["manager"], made["id"], {"reason": "Entered twice"}, seen=seen_by_a)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "This expense changed since you opened it. Reload and archive the current version."
    stored = _nothing_removed(db, made["id"])
    assert stored["data"]["amount"] == 250 and len(stored["corrections"]) == 1
    removed = _remove(client, people["manager"], made["id"], {"reason": "Entered twice"})   # the current version
    assert removed.status_code == 200, removed.text
    assert _stored(db, made["id"])["archive_reason"] == "Entered twice"


def test_with_the_switch_off_a_reason_is_refused_rather_than_dropped_and_one_tap_is_unchanged(client, barn, monkeypatch):
    db, people = barn
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    made = _create(client, people["manager"])
    refused = _remove(client, people["manager"], made["id"], {"reason": "Entered twice"})
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == {"code": "reason_not_kept",
                                        "message": "A reason can't be kept with this expense right now, so it was not "
                                                   "archived. Reload, then archive it again."}
    _nothing_removed(db, made["id"])
    removed = _remove(client, people["manager"], made["id"], seen=None)   # the one-tap Archive sends nothing
    assert removed.status_code == 200, removed.text
    stored = _stored(db, made["id"])
    assert stored["archived_at"] and "archive_reason" not in stored


@pytest.mark.parametrize("body", [{"reason": "   "}, {}], ids=["blank reason", "no reason"])
def test_with_the_switch_off_a_blank_reason_or_an_old_version_does_not_stop_an_archive(client, barn, monkeypatch, body):
    db, people = barn
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    made = _create(client, people["manager"])
    removed = _remove(client, people["manager"], made["id"], body, seen="2020-01-01T00:00:00+00:00")
    assert removed.status_code == 200, removed.text
    stored = _stored(db, made["id"])
    assert stored["archived_at"] and "archive_reason" not in stored


def test_a_removal_reason_over_500_characters_is_refused_and_nothing_is_removed(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    refused = _remove(client, people["manager"], made["id"], {"reason": "x" * 501})
    assert refused.status_code == 422, refused.text
    _nothing_removed(db, made["id"])
    assert _remove(client, people["manager"], made["id"], {"reason": "x" * 500}).status_code == 200
    assert _stored(db, made["id"])["archive_reason"] == "x" * 500


@pytest.mark.parametrize("reason", [123, {"text": "Entered twice"}, ["Entered twice"]], ids=["number", "object", "list"])
def test_a_removal_reason_that_is_not_text_is_refused_and_nothing_is_removed(client, barn, on, reason):
    db, people = barn
    made = _create(client, people["manager"])
    refused = _remove(client, people["manager"], made["id"], {"reason": reason})
    assert refused.status_code == 422, refused.text
    _nothing_removed(db, made["id"])


def test_someone_without_expense_write_who_sends_a_reason_is_refused_and_nothing_is_kept(client, barn, on):
    db, people = barn
    made = _create(client, people["manager"])
    refused = _remove(client, people["groom"], made["id"], {"reason": "Entered twice"},
                      seen=_listed_version(client, people["manager"], made["id"]))
    assert refused.status_code == 403, refused.text
    _nothing_removed(db, made["id"])


@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_removal_reason_on_another_module_is_not_kept_or_refused(client, barn, monkeypatch, switch):
    db, people = barn
    if switch == "on":
        monkeypatch.setenv("FINANCE_FEATURES", "expense_corrections")
    else:
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    made = client.post("/api/feature-modules/competitions/records", headers=people["manager"],
                       json={"data": {"show_name": "Autumn show"}})
    assert made.status_code == 200, made.text
    record_id = made.json()["id"]
    removed = client.request("DELETE", f"/api/feature-modules/competitions/records/{record_id}",
                             headers=people["manager"], json={"reason": "Cancelled"})
    assert removed.status_code == 200, removed.text
    assert "archive_reason" not in db.show_entries.find_one({"id": record_id}, {"_id": 0})
