"""FF-36-R004 slice A: the manual accounting CSV names barn, created time and mapping version.

Behind FINANCE_FEATURES=export_provenance. Off, the export is exactly today's.
"""
from datetime import datetime, timezone

import pytest

from core import accounting_export_provenance as provenance
from test_backlog_financial_boundary import call, expense, invoice

PATH = "/integrations/quickbooks/export"
EXTRA = set(provenance.COLUMNS)


def rows_with(**extra):
    return {"barns": [{"id": "barn-a", "name": "Willow Barn"}, {"id": "barn-b", "name": "Other Barn"}],
            "expenses": [expense(created_at="2026-10-02T08:00:00+00:00"),
                         expense("blank", 40, data_category=None)],
            "invoices": [invoice(created_at="2026-10-03T09:00:00+00:00")], **extra}


def _blank_category(rows):
    for row in rows["expenses"]:
        if row["id"] == "blank":
            row.pop("data_category", None)
            row["data"] = {**row["data"], "category": "  "}
    return rows


def export(monkeypatch, on, rows=None):
    if on:
        monkeypatch.setenv("FINANCE_FEATURES", "export_provenance")
    else:
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    response, db = call(PATH, method="POST", body={}, rows=_blank_category(rows or rows_with()))
    assert response.status_code == 200, response.text
    return response.json(), db


def by_id(manifest, record_id):
    return next(row for row in manifest["rows"] if row["transaction_id"] == record_id)


def test_switch_off_keeps_todays_export_exactly(monkeypatch):
    manifest, _ = export(monkeypatch, on=False)
    assert not EXTRA & set(manifest["columns"])
    assert not any(EXTRA & set(row) for row in manifest["rows"])
    assert not {"mapping_version", "unmapped_items", "mapping_preview", "provenance_message"} & set(manifest)
    assert by_id(manifest, "blank")["account"] == "uncategorized"


def test_every_row_names_its_barn_created_time_and_mapping_version(monkeypatch):
    manifest, _ = export(monkeypatch, on=True)
    for row in manifest["rows"]:
        assert row["legal_entity_id"] == "barn-a" and row["legal_entity_name"] == "Willow Barn"
        assert row["mapping_version"] == provenance.MAPPING_VERSION
    assert by_id(manifest, "expense-a")["source_created_at"] == "2026-10-02T08:00:00+00:00"
    assert by_id(manifest, "invoice-a")["source_created_at"] == "2026-10-03T09:00:00+00:00"
    assert by_id(manifest, "expense-a")["transaction_date"] == "2026-10-01"
    assert manifest["mapping_version"] == provenance.MAPPING_VERSION


def test_columns_carry_provenance_after_the_transaction_date(monkeypatch):
    off, _ = export(monkeypatch, on=False)
    on, _ = export(monkeypatch, on=True)
    at = off["columns"].index("transaction_date") + 1
    assert on["columns"] == off["columns"][:at] + list(provenance.COLUMNS) + off["columns"][at:]


def test_an_expense_without_a_category_is_listed_not_guessed(monkeypatch):
    manifest, _ = export(monkeypatch, on=True)
    blank = by_id(manifest, "blank")
    assert blank["account"] == "" and blank["account_mapping"] == "unmapped"
    assert manifest["unmapped_items"] == [{"source": "expense", "transaction_id": "blank", "reason": provenance.UNMAPPED_REASON}]
    assert by_id(manifest, "expense-a")["account_mapping"] == "mapped" and by_id(manifest, "expense-a")["account"] == "feed"
    assert "uncategorized" not in str(manifest["rows"])


def test_provenance_never_changes_amounts_totals_or_row_count(monkeypatch):
    off, _ = export(monkeypatch, on=False)
    on, _ = export(monkeypatch, on=True)
    assert on["totals"] == off["totals"] and on["row_count"] == off["row_count"] == 3
    for row in off["rows"]:
        stamped = by_id(on, row["transaction_id"])
        assert {k: stamped[k] for k in row if k != "account"} == {k: v for k, v in row.items() if k != "account"}


def test_the_mapping_preview_lists_each_mapping_once(monkeypatch):
    rows = rows_with()
    rows["expenses"].append(expense("second-feed", 10))
    manifest, _ = export(monkeypatch, on=True, rows=rows)
    assert manifest["mapping_preview"] == [
        {"source": "expense", "from": "feed", "account": "feed"},
        {"source": "invoice", "from": "invoice", "account": "accounts receivable"},
    ]


def test_another_barns_name_is_never_used_and_a_missing_barn_is_blank(monkeypatch):
    rows = rows_with(barns=[{"id": "barn-b", "name": "Other Barn"}])
    manifest, _ = export(monkeypatch, on=True, rows=rows)
    assert {row["legal_entity_name"] for row in manifest["rows"]} == {""}
    assert "Other Barn" not in str(manifest)


@pytest.mark.parametrize("created,expected", [
    (datetime(2026, 10, 2, 8, tzinfo=timezone.utc), "2026-10-02T08:00:00+00:00"),
    (None, ""), (12345, ""), ({"$date": 1}, ""),
])
def test_an_unknown_created_time_is_blank_never_invented(monkeypatch, created, expected):
    rows = rows_with()
    rows["expenses"][0]["created_at"] = created
    manifest, _ = export(monkeypatch, on=True, rows=rows)
    assert by_id(manifest, "expense-a")["source_created_at"] == expected


def test_held_rows_still_refuse_the_export(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "export_provenance")
    response, db = call(PATH, method="POST", body={}, rows={"barns": [{"id": "barn-a", "name": "Willow Barn"}],
                                                            "expenses": [expense(amount="nan")]})
    assert response.status_code == 409 and not db.writes


def test_a_minor_is_refused_before_any_read(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "export_provenance")
    response, db = call(PATH, method="POST", body={}, age="minor_13_to_17", forbid_finance=True)
    assert response.status_code == 403 and "barns" not in db.reads
