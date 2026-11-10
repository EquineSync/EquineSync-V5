"""FD-2026-09-09-14 — native Excel and PDF report exports.

Founder decision, 9 Sep 2026: export formats for launch are manifest
download, native Excel, and PDF for customer-facing finance, provider,
horse, task, inventory, and compliance reports. These tests pin
core/report_exports.py (a real .xlsx package and a real PDF, verified by
reading them back) and routes/report_exports.py through the real router:
the six families, barn scoping, archived rows, filters, per-source read
capability, the manifest form, the custom-builder file download, the
audit entry, the wiring, and the page.

Fake DB (the KYC harness), no Mongo, no network.
"""
from __future__ import annotations

import io
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_provider_kyc_eligibility import _DB  # noqa: E402

from core import report_exports as rx  # noqa: E402
from routes.report_exports import build_router  # noqa: E402

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
ADMIN = {"id": "admin-1", "role": "admin", "barn_id": "barn-1", "email": "a@x.test", "full_name": "Ada"}
TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "t@x.test"}
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "o@x.test"}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _db() -> _DB:
    db = _DB()
    db.barns.rows.append({"id": "barn-1", "name": "Willow Barn"})
    db.invoices.rows += [
        {"id": "inv-1", "barn_id": "barn-1", "owner_id": "owner-1", "horse_id": "h-1", "status": "paid",
         "total": 450.0, "due_date": "2026-09-01", "created_at": "2026-08-01T00:00:00+00:00"},
        {"id": "inv-2", "barn_id": "barn-1", "owner_id": "owner-2", "status": "open", "total": 120.0,
         "created_at": "2026-08-15T00:00:00+00:00"},
        {"id": "inv-far", "barn_id": "barn-2", "owner_id": "owner-9", "status": "paid", "total": 999.0},
        {"id": "inv-old", "barn_id": "barn-1", "status": "void", "total": 1.0, "archived_at": "2026-01-01"},
    ]
    db.expenses.rows.append({"id": "exp-1", "barn_id": "barn-1", "created_at": "2026-08-02",
                             "data": {"vendor": "Hay Co", "category": "feed", "amount": 300, "notes": "x<y&z"}})
    db.provider_invoices.rows.append({"id": "pinv-1", "barn_id": "barn-1", "billed_by": "Willow Vet Group",
                                      "provider_name": "Dr. Vet", "horse_name": "Bella", "status": "paid",
                                      "total": 100.0, "stripe_payment_intent_id": "pi_1",
                                      "password_hash": "never"})
    db.horses.rows += [
        {"id": "h-1", "barn_id": "barn-1", "name": "Bella", "breed": "Warmblood", "owner_id": "owner-1",
         "lessee_user_ids": ["lee-1"]},
        {"id": "h-2", "barn_id": "barn-1", "name": "Duke", "owner_id": "owner-2"},
    ]
    db.health_reminders.rows.append({"id": "hr-1", "barn_id": "barn-1", "created_at": "2026-08-01",
                                     "data": {"horse_name": "Bella", "reminder_type": "coggins",
                                              "due_date": "2026-10-01", "status": "due"}})
    db.tasks.rows.append({"id": "t-1", "barn_id": "barn-1", "title": "Muck stalls", "category": "custom",
                          "status": "scheduled", "priority": "standard", "scheduled_at": "2026-09-10T07:00:00+00:00",
                          "payload": {"legacy_source": "staff_task_assignments"}})
    db.inventory.rows.append({"id": "i-1", "barn_id": "barn-1", "name": "Timothy hay", "category": "hay",
                              "quantity": 40, "unit": "bale", "reorder_at": 10, "status": "in_stock"})
    db.health_documents.rows.append({"id": "hd-1", "barn_id": "barn-1", "created_at": "2026-07-01",
                                     "data": {"horse_name": "Bella", "document_type": "coggins",
                                              "expires_at": "2027-07-01"}})
    return db


def _sheet_cells(xlsx: bytes, sheet_index: int = 1) -> List[List[str]]:
    zf = zipfile.ZipFile(io.BytesIO(xlsx))
    root = ET.fromstring(zf.read(f"xl/worksheets/sheet{sheet_index}.xml"))
    out = []
    for row in root.find("m:sheetData", NS):
        cells = []
        for c in row:
            t = c.find("m:is/m:t", NS)
            v = c.find("m:v", NS)
            cells.append(t.text if t is not None else (v.text if v is not None else ""))
        out.append(cells)
    return out


def _sheet_names(xlsx: bytes) -> List[str]:
    zf = zipfile.ZipFile(io.BytesIO(xlsx))
    root = ET.fromstring(zf.read("xl/workbook.xml"))
    return [s.get("name") for s in root.find("m:sheets", NS)]


def _pdf_text(pdf: bytes) -> str:
    import pymupdf
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    return "\n".join(page.get_text() for page in doc)


# ---------------------------------------------------------------------------
# The generators
# ---------------------------------------------------------------------------

def test_records_flatten_into_a_table_with_secrets_dropped_and_preferred_columns_first():
    sheet = rx.sheet_from_records("Invoices", [
        {"id": "a", "barn_id": "b", "total": 1.5, "data": {"vendor": "Hay Co", "amount": 3}, "password_hash": "x",
         "api_key": "k", "reset_token": "t", "_id": "oid", "tags": ["x", "y"], "meta": {"k": 1}, "ok": True},
        {"id": "b", "total": 0, "status": "open"},
    ], ("id", "status", "total"))
    assert sheet.columns == ["id", "status", "total", "amount", "barn_id", "meta", "ok", "tags", "vendor"]
    assert sheet.rows[0] == ["a", "", 1.5, 3, "b", '{"k": 1}', "yes", "x; y", "Hay Co"]
    assert sheet.rows[1] == ["b", "open", 0, "", "", "", "", "", ""]
    for secret in ("password_hash", "api_key", "reset_token"):
        assert secret not in sheet.columns


def test_xlsx_is_a_real_spreadsheetml_package_that_reads_back():
    sheet = rx.sheet_from_records("Owner invoices", [
        {"id": "inv-1", "status": "paid", "total": 450.0, "data": {"notes": "x<y&z"}},
        {"id": "inv-2", "status": "open", "total": 120},
    ], ("id", "status", "total"))
    xlsx = rx.write_xlsx([sheet, rx.Sheet("Payments", ["id"], []), rx.Sheet("Owner invoices", ["id"], [])],
                         title="Finance")
    zf = zipfile.ZipFile(io.BytesIO(xlsx))
    assert zf.testzip() is None
    names = zf.namelist()
    for part in ("[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels",
                 "xl/styles.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml", "docProps/core.xml"):
        assert part in names, part
    for part in names:
        ET.fromstring(zf.read(part))  # every part is well-formed XML
    assert _sheet_names(xlsx) == ["Owner invoices", "Payments", "Owner invoices (2)"]  # duplicate titles disambiguated
    cells = _sheet_cells(xlsx)
    assert cells[0] == ["id", "status", "total", "notes"]
    assert cells[1] == ["inv-1", "paid", "450.0", "x<y&z"]  # numbers as numeric cells, text escaped and restored
    assert cells[2] == ["inv-2", "open", "120"]
    ws = zf.read("xl/worksheets/sheet1.xml").decode()
    assert '<c r="C2"><v>450.0</v></c>' in ws and 't="inlineStr"' in ws and "x&lt;y&amp;z" in ws
    assert "<dc:title>Finance</dc:title>" in zf.read("docProps/core.xml").decode()
    assert rx.write_xlsx([]) and _sheet_names(rx.write_xlsx([])) == ["Report"]


def test_pdf_is_a_real_document_with_title_sections_rows_and_page_numbers():
    sheet = rx.sheet_from_records("Owner invoices", [
        {"id": "inv-1", "status": "paid", "total": 450.0, "notes": "Late fee waived after the owner called"},
    ], ("id", "status", "total"))
    big = rx.Sheet("Tasks", ["id", "title"], [[i, f"Task number {i}"] for i in range(150)])
    pdf = rx.write_pdf("Finance report", [sheet, big], subtitle="Owner invoices and tasks", barn_name="Willow Barn")
    assert pdf.startswith(b"%PDF")
    text = _pdf_text(pdf)
    assert "Finance report" in text and "Willow Barn" in text and "Owner invoices (1 rows)" in text
    assert "inv-1" in text and "paid" in text and "Task number 149" in text
    assert "page 1" in text and "page 2" in text  # rows spill onto further pages, each with its own header row
    assert text.count("title") >= 2


def test_manifest_keeps_the_same_tables_as_json():
    sheet = rx.sheet_from_records("Inventory", [{"id": "i-1", "name": "Hay", "quantity": 40}], ("id", "name"))
    m = rx.manifest("Inventory report", [sheet], family="inventory", filters={"status": "in_stock"})
    assert m["status"] == "export_manifest_ready" and m["format"] == "manifest" and m["family"] == "inventory"
    assert m["sections"][0]["rows"] == [{"id": "i-1", "name": "Hay", "quantity": 40}]
    assert m["row_count"] == 1 and m["native_formats"] == ["xlsx", "pdf"] and m["filters"] == {"status": "in_stock"}
    assert rx.filename_for("Monthly Barn Performance!", "pdf").endswith(".pdf")
    assert rx.filename_for("Monthly Barn Performance!", "pdf").startswith("monthly-barn-performance-")


def test_the_six_families_are_the_decided_ones_with_readable_sources():
    assert rx.FAMILY_KEYS == ("finance", "provider", "horse", "task", "inventory", "compliance")
    for fam in rx.FAMILIES.values():
        assert fam.sources and fam.description
        for src in fam.sources:
            assert src.read_capability.endswith(":read") and src.preferred_columns[0] == "id"
    assert rx.FORMATS == ("xlsx", "pdf", "manifest")
    assert rx.CONTENT_TYPES["xlsx"].endswith("spreadsheetml.sheet") and rx.CONTENT_TYPES["pdf"] == "application/pdf"


# ---------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------

def test_family_export_downloads_a_real_xlsx_scoped_to_the_barn_without_archived_rows(_quiet_audit):
    db = _db()
    r = _client(db, ADMIN).post("/api/reports/families/finance/export", json={"format": "xlsx"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith(rx.CONTENT_TYPES["xlsx"])
    assert r.headers["content-disposition"].startswith('attachment; filename="finance-report-')
    assert r.headers["content-disposition"].endswith('.xlsx"')
    assert r.headers["x-equinesync-row-count"] == "4"
    assert "x-equinesync-skipped-sources" not in r.headers
    assert _sheet_names(r.content) == ["Owner invoices", "Payments", "Expenses", "Provider invoices", "Report context"]
    invoices = _sheet_cells(r.content, 1)
    assert invoices[0][:4] == ["id", "owner_id", "horse_id", "status"]
    ids = [row[0] for row in invoices[1:]]
    assert sorted(ids) == ["inv-1", "inv-2"]  # barn-2 and the archived row are absent
    expenses = _sheet_cells(r.content, 3)
    assert "vendor" in expenses[0] and expenses[1][expenses[0].index("vendor")] == "Hay Co"
    provider = _sheet_cells(r.content, 4)
    assert "billed_by" in provider[0] and "password_hash" not in provider[0]
    entry = _quiet_audit[-1]
    assert entry["action"] == "report_export.generated" and entry["metadata"]["family"] == "finance"
    assert entry["metadata"]["format"] == "xlsx" and entry["metadata"]["row_count"] == 4
    assert entry["metadata"]["kind"] == "family" and "rows" not in entry["metadata"]["sections"][0].keys() - {"rows"}
    assert all(set(section) == {"title", "rows"} for section in entry["metadata"]["sections"])


def test_family_export_pdf_and_manifest_carry_the_same_rows(_quiet_audit):
    db = _db()
    r = _client(db, ADMIN).post("/api/reports/families/horse/export", json={"format": "pdf", "name": "Horse roster"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/pdf")
    assert r.headers["content-disposition"].startswith('attachment; filename="horse-roster-')
    text = _pdf_text(r.content)
    assert "Horse roster" in text and "Willow Barn" in text and "Bella" in text and "Duke" in text
    assert "coggins" in text and "Vaccines & Coggins" in text
    m = _client(db, ADMIN).post("/api/reports/families/horse/export", json={"format": "manifest"}).json()
    assert m["status"] == "export_manifest_ready" and m["family"] == "horse" and m["filename"].endswith(".json")
    titles = {s["title"]: s["row_count"] for s in m["sections"]}
    assert titles == {"Horses": 2, "Vaccines & Coggins": 1, "Farrier history": 0, "Medication logs": 0,
                      "Injury & lameness": 0}
    assert m["sections"][0]["rows"][0]["name"] in ("Bella", "Duke") and m["skipped_sources"] == []
    assert _quiet_audit[-1]["metadata"]["format"] == "manifest"


def test_filters_narrow_every_source_the_same_way_as_the_custom_builder():
    db = _db()
    m = _client(db, ADMIN).post("/api/reports/families/finance/export",
                                json={"format": "manifest", "filters": {"status": "paid"}}).json()
    by_title = {s["title"]: [r["id"] for r in s["rows"]] for s in m["sections"]}
    assert by_title["Owner invoices"] == ["inv-1"] and by_title["Provider invoices"] == ["pinv-1"]
    assert by_title["Expenses"] == []
    assert m["filters"] == {"status": "paid"}


def test_sources_the_caller_may_not_read_are_skipped_and_named(_quiet_audit):
    db = _db()
    # A trainer has reporting:read and operations/health:read, not financial:read.
    r = _client(db, TRAINER).post("/api/reports/families/provider/export", json={"format": "xlsx"})
    assert r.status_code == 200, r.text
    assert r.headers["x-equinesync-skipped-sources"] == "provider_invoices"
    assert _sheet_names(r.content) == ["Service providers", "Horse assignments", "Service requests", "Report context"]
    assert _quiet_audit[-1]["metadata"]["skipped_sources"] == ["provider_invoices"]
    # Nothing readable at all in the family: refused, nothing generated.
    r = _client(db, TRAINER).post("/api/reports/families/finance/export", json={"format": "pdf"})
    assert r.status_code == 403
    # No reporting:read at all: the route gate refuses before anything runs.
    assert _client(db, OWNER).post("/api/reports/families/horse/export", json={"format": "xlsx"}).status_code == 403
    assert _client(db, OWNER).get("/api/reports/families").status_code == 403


def test_unknown_family_and_format_are_refused():
    db = _db()
    c = _client(db, ADMIN)
    assert c.post("/api/reports/families/payroll/export", json={"format": "xlsx"}).status_code == 404
    assert c.post("/api/reports/families/finance/export", json={"format": "csv"}).status_code == 422
    assert c.post("/api/reports/export/file", json={"name": "x", "module_keys": ["expenses"],
                                                    "format": "manifest"}).status_code == 422
    empty = c.post("/api/reports/export/file", json={"name": "x", "module_keys": [], "format": "xlsx"})
    assert empty.status_code == 422
    assert c.post("/api/reports/export/file", json={"name": "x", "module_keys": ["nope"],
                                                    "format": "xlsx"}).status_code == 404


def test_families_listing_tells_the_page_what_each_caller_can_export():
    db = _db()
    body = _client(db, ADMIN).get("/api/reports/families").json()
    assert [f["key"] for f in body["items"]] == list(rx.FAMILY_KEYS)
    assert body["formats"] == ["xlsx", "pdf", "manifest"] and body["content_types"]["pdf"] == "application/pdf"
    assert all(f["readable"] for f in body["items"])
    trainer = _client(db, TRAINER).get("/api/reports/families").json()
    finance = next(f for f in trainer["items"] if f["key"] == "finance")
    assert finance["readable"] is False and all(s["readable"] is False for s in finance["sources"])
    provider = next(f for f in trainer["items"] if f["key"] == "provider")
    assert provider["readable"] is True
    assert {s["key"]: s["readable"] for s in provider["sources"]}["provider_invoices"] is False


def test_custom_builder_selection_downloads_as_a_real_file(_quiet_audit):
    db = _db()
    r = _client(db, ADMIN).post("/api/reports/export/file", json={
        "name": "Monthly barn performance", "module_keys": ["expenses", "health-reminders"], "format": "xlsx"})
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"].startswith('attachment; filename="monthly-barn-performance-')
    assert _sheet_names(r.content) == ["Expenses", "Vaccines & Coggins", "Report context"]
    expenses = _sheet_cells(r.content, 1)
    assert expenses[0][:3] == ["id", "vendor", "category"]  # the module's declared fields lead
    assert expenses[1][:3] == ["exp-1", "Hay Co", "feed"]
    reminders = _sheet_cells(r.content, 2)
    assert reminders[1][reminders[0].index("horse_name")] == "Bella"
    assert _quiet_audit[-1]["metadata"] == {**_quiet_audit[-1]["metadata"], "kind": "custom",
                                            "module_keys": ["expenses", "health-reminders"], "row_count": 2}
    r = _client(db, ADMIN).post("/api/reports/export/file", json={
        "name": "Monthly barn performance", "module_keys": ["expenses"], "format": "pdf",
        "filters": {"category": "feed"}})
    assert r.status_code == 200 and "Hay Co" in _pdf_text(r.content)
    # The module's own read permission still applies: an owner cannot pull the payments module.
    assert _client(db, OWNER).post("/api/reports/export/file", json={
        "name": "x", "module_keys": ["payments"], "format": "xlsx"}).status_code == 403


# ---------------------------------------------------------------------------
# Wiring, page, docs
# ---------------------------------------------------------------------------

def test_server_registers_the_router_behind_the_facility_gate_and_the_manifest_endpoint_stays():
    server = (BACKEND / "server.py").read_text(encoding="utf-8")
    assert "from routes.report_exports import build_router as build_report_exports_router" in server
    block = server.split("# FD-2026-09-09-14", 1)[1].split("\n\n", 1)[0]
    assert "build_report_exports_router(" in block and "dependencies=PRODUCT_FACILITY_DEPS)" in block
    backlog = (BACKEND / "routes" / "backlog.py").read_text(encoding="utf-8")
    assert '@router.post(\n        "/reports/export",' in backlog and '"status": "export_manifest_ready"' in backlog


def test_advanced_reports_page_downloads_native_files_and_keeps_the_manifest():
    page = (ROOT / "frontend" / "src" / "pages" / "AdvancedReports.jsx").read_text(encoding="utf-8")
    assert 'api.get("/reports/families")' in page
    assert 'responseType: "blob"' in page
    assert "/reports/export/file" in page and "/reports/families/${" in page
    for testid in ("advanced-reports-download-xlsx", "advanced-reports-download-pdf", "advanced-reports-export-xlsx",
                   "advanced-reports-export-pdf", "report-family-"):
        assert testid in page, testid
    assert "Excel manifest" in page and "PDF manifest" in page  # RF4/RF17 truth labels stay
    assert "Excel file" in page and "PDF file" in page
    doc = (ROOT / "docs" / "REPORT_EXPORTS.md").read_text(encoding="utf-8")
    for needle in ("FD-2026-09-09-14", "/reports/families/{family}/export", "/reports/export/file",
                   "report_export.generated", "SpreadsheetML", "PyMuPDF"):
        assert needle in doc, needle
    rf12 = (BACKEND / "core" / "rf12_billing_payments_exports_financial_truth.py").read_text(encoding="utf-8")
    assert "native_excel_pdf_exports" in rf12 and "core/report_exports.py" in rf12


@pytest.fixture(autouse=True)
def _native_report_cursor_protocol(monkeypatch):
    from report_cursor_fixture import install
    from test_provider_kyc_eligibility import _Cursor
    install(monkeypatch, _Cursor)


@pytest.mark.parametrize("fmt", ["xlsx", "pdf", "manifest"])
def test_a_family_export_is_never_cached(_quiet_audit, fmt):
    """FF-31-R006: an export carries barn records, so no browser, proxy or shared cache keeps a copy."""
    r = _client(_db(), ADMIN).post("/api/reports/families/horse/export", json={"format": fmt})
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store, private"


@pytest.mark.parametrize("fmt", ["xlsx", "pdf"])
def test_a_custom_file_export_is_never_cached(_quiet_audit, fmt):
    r = _client(_db(), ADMIN).post("/api/reports/export/file",
                                   json={"name": "Hay", "module_keys": ["expenses"], "format": fmt})
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store, private"
