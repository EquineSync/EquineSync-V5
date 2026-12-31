"""FF-36-R004 slice A: the manual accounting CSV names barn, created time and mapping version.

Behind FINANCE_FEATURES=export_provenance. Off, the export is exactly today's.
"""
import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
from bson.int64 import Int64
from fastapi import FastAPI

from core import accounting_export_provenance as provenance
from routes.backlog import build_router
from test_backlog_financial_boundary import DB, call, expense, invoice

PATH = "/integrations/quickbooks/export"
EXTRA = set(provenance.COLUMNS)


def uncategorized(identity="blank", category=None, **extra):
    row = expense(identity, 40, **extra)
    row["data"] = {**row["data"], "category": category}
    if category is ...:
        row["data"].pop("category")
    return row


def rows_with(**extra):
    return {"barns": [{"id": "barn-a", "name": "Willow Barn"}, {"id": "barn-b", "name": "Other Barn"}],
            "expenses": [expense(created_at="2026-10-02T08:00:00+00:00"), uncategorized()],
            "invoices": [invoice(created_at="2026-10-03T09:00:00+00:00")], **extra}


def switch(monkeypatch, on):
    if on:
        monkeypatch.setenv("FINANCE_FEATURES", "export_provenance")
    else:
        monkeypatch.delenv("FINANCE_FEATURES", raising=False)


def export(monkeypatch, on, rows=None):
    switch(monkeypatch, on)
    response, db = call(PATH, method="POST", body={}, rows=rows or rows_with())
    assert response.status_code == 200, response.text
    return response.json(), db


def by_id(manifest, record_id):
    return next(row for row in manifest["rows"] if row["transaction_id"] == record_id)


def test_switch_off_keeps_todays_export_exactly(monkeypatch):
    manifest, db = export(monkeypatch, on=False)
    assert not EXTRA & set(manifest["columns"])
    assert not any(EXTRA & set(row) for row in manifest["rows"])
    assert not any(key.startswith("_") for row in manifest["rows"] for key in row)
    assert not {"mapping_version", "unmapped_items", "mapping_preview", "provenance_message"} & set(manifest)
    assert by_id(manifest, "blank")["account"] == "uncategorized"
    [(collection, audit)] = db.writes
    assert collection == "backlog_audit_events" and audit["metadata"]["row_count"] == 3
    assert audit["metadata"]["totals"] == manifest["totals"]


def test_switch_off_does_no_provenance_work_or_reads(monkeypatch):
    stamp = provenance.stamp
    def refuse(*a, **k):
        raise AssertionError("provenance ran with the switch off")
    monkeypatch.setattr(provenance, "stamp", refuse)
    _, off_db = export(monkeypatch, on=False)
    monkeypatch.setattr(provenance, "stamp", stamp)
    _, on_db = export(monkeypatch, on=True)
    assert on_db.reads == off_db.reads + ["barns"]  # the barn's name is the only extra read, and only when on


@pytest.mark.parametrize("bad_id", [["a", "list"], {"a": "dict"}, 7])
def test_switch_off_keeps_todays_answer_for_an_odd_expense_id(monkeypatch, bad_id):
    # Main exported these as-is; the provenance maps must not turn that into a 500.
    rows = rows_with(expenses=[expense(bad_id)])
    switch(monkeypatch, False)
    response, _ = call(PATH, method="POST", body={}, rows=rows)
    assert response.status_code == 200, response.text
    switch(monkeypatch, True)
    response, _ = call(PATH, method="POST", body={}, rows=rows)
    assert response.status_code == 200, response.text
    row = next(r for r in response.json()["rows"] if r["source"] == "expense")
    # The row's own category and created time are used: an odd id changes nothing about them.
    assert row["account"] == "feed" and row["account_mapping"] == "mapped" and row["transaction_id"] == bad_id
    assert response.json()["unmapped_items"] == []


@pytest.mark.parametrize("bad_id", [["a", "list"], 7])
def test_an_unmapped_entry_names_the_rows_own_id(monkeypatch, bad_id):
    rows = rows_with(expenses=[uncategorized(category=None, created_at="2026-10-04T00:00:00+00:00")])
    rows["expenses"][0]["id"] = bad_id
    manifest, _ = export(monkeypatch, on=True, rows=rows)
    [row] = [r for r in manifest["rows"] if r["source"] == "expense"]
    assert manifest["unmapped_items"] == [{"source": "expense", "transaction_id": bad_id, "reason": provenance.UNMAPPED_REASON}]
    assert row["source_created_at"] == "2026-10-04T00:00:00+00:00"
    assert not any(key.startswith("_") for r in manifest["rows"] for key in r)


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


@pytest.mark.parametrize("category", [None, ..., "", "   ", "_", "__", "_ _"])
def test_an_expense_without_a_usable_category_is_listed_not_guessed(monkeypatch, category):
    rows = rows_with(expenses=[expense(created_at="2026-10-02T08:00:00+00:00"), uncategorized(category=category)])
    manifest, _ = export(monkeypatch, on=True, rows=rows)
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


def test_mapping_read_identifies_unmapped_expense_before_download(monkeypatch):
    switch(monkeypatch, True)
    rows = rows_with(expenses=[expense("feed-a"), expense("feed-b"), uncategorized("missing-category")],
                     invoices=[])
    # Proposed route spelling; use the original writer's read endpoint when adopted.
    response, db = call(PATH + "/preview", method="GET", rows=rows)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert "attachment" not in response.headers.get("content-disposition", "").lower()
    preview = response.json()
    assert preview["mapping_version"] == "manual-csv-v1"
    assert preview["mapping_preview"] == [{"source": "expense", "from": "feed", "account": "feed"}]
    assert preview["unmapped_items"] == [{
        "source": "expense", "transaction_id": "missing-category", "reason": provenance.UNMAPPED_REASON,
    }]
    assert all(row.get("action") != "quickbooks_export_requested" for _, row in db.writes)


@pytest.mark.parametrize("enabled,age,status", [(False, "adult", 404), (True, "minor_13_to_17", 403)])
def test_preview_refused_before_financial_records(monkeypatch, enabled, age, status):
    switch(monkeypatch, enabled)
    response, db = call(PATH + "/preview", age=age, forbid_finance=True)
    assert response.status_code == status
    if not enabled:
        assert response.json()["detail"] == {
            "code": "accounting_mapping_unavailable",
            "message": "Accounting mappings are unavailable. Refresh before exporting.",
        }
    assert db.writes == []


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


def test_a_category_literally_named_uncategorized_is_the_users_choice(monkeypatch):
    rows = rows_with(expenses=[uncategorized("chosen", category="uncategorized")])
    manifest, _ = export(monkeypatch, on=True, rows=rows)
    assert by_id(manifest, "chosen")["account_mapping"] == "mapped" and manifest["unmapped_items"] == []


@pytest.mark.parametrize("held", [
    {"expenses": [expense(amount="nan")]},
    {"invoices": [invoice(financial_ledger={"bad": "ledger"})]},
    {"invoices": [invoice(), invoice()]},
    {"expenses": [expense(str(i)) for i in range(1001)]},
])
def test_held_rows_still_refuse_the_export(monkeypatch, held):
    monkeypatch.setenv("FINANCE_FEATURES", "export_provenance")
    response, db = call(PATH, method="POST", body={}, rows={"barns": [{"id": "barn-a", "name": "Willow Barn"}], **held})
    assert response.status_code == 409 and not db.writes


def test_a_minor_is_refused_before_any_read(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "export_provenance")
    response, db = call(PATH, method="POST", body={}, age="minor_13_to_17", forbid_finance=True)
    assert response.status_code == 403 and "barns" not in db.reads


def test_second_client_change_requires_fresh_accounting_review(monkeypatch):
    switch(monkeypatch, True)
    db = DB(rows_with(expenses=[expense("feed-a")], invoices=[]))

    async def user():
        return {"id": "actor", "barn_id": "barn-a", "role": "barn_manager", "minor_status": "adult"}

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=user, new_id=lambda: "audit-one"), prefix="/api")

    async def check():
        path = f"/api{PATH}"
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://isolated") as manager:
            async with httpx.AsyncClient(transport=transport, base_url="http://isolated") as other_session:
                original = await manager.get(path + "/preview")
                assert original.status_code == 200
                assert original.json()["unmapped_items"] == []
                db.rows["expenses"].append(uncategorized("added-by-other-session"))
                latest = await other_session.get(path + "/preview")
                assert latest.status_code == 200
                refused = await manager.post(path, json={"reviewed_mapping": original.json()})
                assert refused.status_code == 409
                assert refused.json()["detail"] == {"code": "accounting_mapping_changed", "preview": latest.json()}
                assert latest.json()["unmapped_items"] == [{
                    "source": "expense", "transaction_id": "added-by-other-session", "reason": provenance.UNMAPPED_REASON,
                }]
                assert db.writes == []
                exported = await manager.post(path, json={"reviewed_mapping": latest.json()})
                assert exported.status_code == 200
                assert by_id(exported.json(), "added-by-other-session")["account_mapping"] == "unmapped"
                assert [event["action"] for _, event in db.writes] == ["quickbooks_export_requested"]

    asyncio.run(check())


def test_current_expenses_client_must_preview_if_provenance_was_enabled_after_load(monkeypatch):
    switch(monkeypatch, True)
    rows = rows_with(expenses=[uncategorized("newly-visible")], invoices=[])
    response, db = call(PATH, method="POST", body={"reviewed_mapping": None}, rows=rows)
    assert response.status_code == 409
    current = response.json()["detail"]
    assert current["code"] == "accounting_mapping_changed"
    assert current["preview"]["unmapped_items"][0]["transaction_id"] == "newly-visible"
    assert db.writes == []
    # Older API clients omit the field and retain their ordinary export.
    legacy, legacy_db = call(PATH, method="POST", body={}, rows=rows)
    assert legacy.status_code == 200
    assert [row["action"] for _, row in legacy_db.writes] == ["quickbooks_export_requested"]


@pytest.mark.parametrize("identity,encoded", [(7.0, "7.0"), (Int64(9007199254740993), "9007199254740993")])
def test_review_uses_lossless_text_for_legacy_numeric_expense_ids(monkeypatch, identity, encoded):
    switch(monkeypatch, True)
    rows = rows_with(expenses=[uncategorized(identity)], invoices=[])
    response, preview_db = call(PATH + "/preview", rows=rows)
    assert response.status_code == 200
    preview = json.loads(response.text)
    assert preview["unmapped_items"] == [{
        "source": "expense", "transaction_id": encoded, "transaction_id_encoding": "json",
        "reason": provenance.UNMAPPED_REASON,
    }]
    assert preview_db.writes == []
    exported, db = call(PATH, method="POST", body={"reviewed_mapping": preview}, rows=rows)
    assert exported.status_code == 200
    [row] = exported.json()["rows"]
    assert row["transaction_id"] == identity
    assert type(row["transaction_id"]) is (float if isinstance(identity, float) else int)
    assert row["transaction_id_text"] == encoded
    legacy, _ = call(PATH, method="POST", body={}, rows=rows)
    assert "transaction_id_text" not in legacy.json()["rows"][0]
    assert [row["action"] for _, row in db.writes] == ["quickbooks_export_requested"]


def test_disabling_provenance_requires_refresh_before_audited_export(monkeypatch):
    switch(monkeypatch, True)
    rows = rows_with()
    preview, _ = call(PATH + "/preview", rows=rows)
    assert preview.status_code == 200
    switch(monkeypatch, False)
    response, db = call(PATH, method="POST", body={"reviewed_mapping": preview.json()}, rows=rows)
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "accounting_mapping_unavailable",
        "message": "Accounting mappings are unavailable. Refresh before exporting.",
    }
    assert db.writes == []
    export_after_refresh, refreshed_db = call(PATH, method="POST", body={"reviewed_mapping": None}, rows=rows)
    assert export_after_refresh.status_code == 200
    assert [row["action"] for _, row in refreshed_db.writes] == ["quickbooks_export_requested"]
