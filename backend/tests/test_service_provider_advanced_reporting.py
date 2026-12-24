"""Service Provider Premium — advanced reporting, the second verified
capability (core/provider_reports.py, routes/service_provider_center.py).

QA evidence for the founder's launch constraint: route gate, UI gate, audit
coverage, and these tests. Fake DB from the Premium entitlements harness; no
network, no mocked Motor calls.
"""
from __future__ import annotations

import io
import pytest
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_service_provider_premium_entitlements import (  # noqa: E402
    FREE, PREMIUM, _DB, _capture_audit, _grant, _sub_row,
)
from test_service_provider_premium_readiness import _Coll, _center_client, _provider  # noqa: E402

from core import provider_entitlements as pe  # noqa: E402
from core import provider_reports as pr  # noqa: E402


class _ReportDB(_DB):
    def __init__(self):
        super().__init__()
        self.provider_invoices = _Coll()
        self.horses.rows.append({"id": "horse-2", "barn_id": "barn-1", "name": "Nimbus", "breed": "Welsh"})
        self.horses.rows.append({"id": "horse-9", "barn_id": "barn-1", "name": "Secret", "breed": "Arab"})
        self.vet_records.rows.append({"id": "vr-9", "horse_id": "horse-9", "barn_id": "barn-1",
                                      "date": "2026-09-02", "title": "Not yours"})
        self.farrier_history.rows.append({"id": "fh-1", "horse_id": "horse-1", "barn_id": "barn-1",
                                          "date": "2026-08-20", "farrier_name": "Fern", "shoes_on": ["front"]})
        self.provider_visit_notes.rows += [
            {"id": "note-mine", "horse_id": "horse-1", "barn_id": "barn-1", "provider_user_id": "prov-1",
             "category": "vet", "title": "Spring check", "visit_date": "2026-08-30",
             "created_at": "2026-08-30T10:00:00+00:00", "body": "private narrative"},
            {"id": "note-theirs", "horse_id": "horse-1", "barn_id": "barn-1", "provider_user_id": "prov-2",
             "category": "vet", "title": "Other provider", "visit_date": "2026-08-31",
             "created_at": "2026-08-31T10:00:00+00:00"},
        ]
        self.provider_invoices.rows += [
            {"id": "pinv_1", "provider_user_id": "prov-1", "barn_id": "barn-1", "horse_id": "horse-1",
             "horse_name": "Comet", "owner_id": "owner-1", "status": "paid", "subtotal": 100.0, "total": 108.0,
             "tax_rate": 8.0, "tax_amount": 8.0, "discount": 0.0, "items": [{"description": "Exam"}],
             "created_at": "2026-09-01T12:00:00+00:00", "paid_at": "2026-09-03T09:00:00+00:00",
             "stripe_checkout_session_id": "cs_test_secret", "notes": "owner phone 555"},
            {"id": "pinv_2", "provider_user_id": "prov-1", "barn_id": "barn-1", "horse_id": "horse-2",
             "horse_name": "Nimbus", "owner_id": "owner-2", "status": "open", "total": 50.0,
             "items": [], "created_at": "2026-07-15T12:00:00+00:00"},
            {"id": "pinv_other", "provider_user_id": "prov-2", "barn_id": "barn-1", "horse_id": "horse-1",
             "status": "open", "total": 999.0, "created_at": "2026-09-02T12:00:00+00:00"},
        ]


def _premium_db() -> _ReportDB:
    db = _ReportDB()
    db.subscriptions.rows.append(_sub_row("active"))
    _grant(db)
    return db


def _premium_user() -> Dict[str, Any]:
    return _provider(PREMIUM, subscription_status="active", full_name="Dr. Vale")


def _xlsx_sheets(content: bytes) -> Dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        names = [n for n in zf.namelist() if n.startswith("xl/worksheets/")]
        return {n: zf.read(n).decode("utf-8") for n in names}


# ---------------------------------------------------------------------------
# Route gate
# ---------------------------------------------------------------------------

def test_free_provider_sees_the_locked_family_list_and_is_refused_on_export(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _ReportDB()
    _grant(db)
    client = _center_client(_provider(FREE), db)

    listing = client.get("/api/service-provider/reports")
    assert listing.status_code == 200
    assert listing.json()["state"] == "locked" and listing.json()["premium"] is False
    assert [f["key"] for f in listing.json()["items"]] == ["invoices", "visits", "care", "horses"]
    assert listing.json()["formats"] == ["xlsx", "pdf", "manifest"]

    refused = client.post("/api/service-provider/reports/invoices/export", json={"format": "xlsx"})
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "premium_required"
    assert refused.json()["detail"]["capability"] == "advanced_reporting"
    assert refused.json()["detail"]["state"] == "locked"
    denial = captured[-1]
    assert denial["action"] == "provider.capability_denied" and denial["resource_type"] == "provider_report"
    assert denial["resource_id"] == "invoices"
    assert not any(c["action"] == "report_export.generated" for c in captured)


def test_non_providers_are_refused_and_unknown_families_and_formats_are_rejected(monkeypatch):
    _capture_audit(monkeypatch)
    db = _premium_db()
    owner = _center_client({"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1"}, db)
    assert owner.get("/api/service-provider/reports").status_code == 403
    assert owner.post("/api/service-provider/reports/invoices/export", json={}).status_code == 403

    client = _center_client(_premium_user(), db)
    assert client.post("/api/service-provider/reports/payroll/export", json={}).status_code == 404
    bad = client.post("/api/service-provider/reports/invoices/export", json={"format": "docx"})
    assert bad.status_code == 422


# ---------------------------------------------------------------------------
# Scope: own invoices, own notes, granted horses only
# ---------------------------------------------------------------------------

def test_premium_export_is_scoped_to_the_provider_and_audited_without_rows(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _premium_db()
    client = _center_client(_premium_user(), db)

    manifest = client.post("/api/service-provider/reports/invoices/export", json={"format": "manifest"})
    assert manifest.status_code == 200
    body = manifest.json()
    assert body["family"] == "provider:invoices" and body["capability"] == "advanced_reporting"
    assert body["row_count"] == 2
    ids = [r["id"] for r in body["sections"][0]["rows"]]
    assert ids == ["pinv_1", "pinv_2"]  # newest first; the other provider's invoice is absent
    first = body["sections"][0]["rows"][0]
    assert first["line_items"] == 1 and first["total"] == 108.0 and first["horse_name"] == "Comet"
    assert "stripe_checkout_session_id" not in first and "notes" not in first
    assert body["filename"].startswith("invoices-report-") and body["filename"].endswith(".json")

    generated = [c for c in captured if c["action"] == "report_export.generated"]
    assert len(generated) == 1
    meta = generated[0]["metadata"]
    assert meta["kind"] == "provider_family" and meta["family"] == "invoices" and meta["format"] == "manifest"
    assert meta["row_count"] == 2 and meta["capability"] == "advanced_reporting"
    assert meta["scope_basis"] == "own_provider" and "active_grants" not in meta and "granted_horses" not in meta
    assert "rows" not in meta and "Comet" not in json.dumps(meta)

    # Date filters compare on the family's date field.
    filtered = client.post("/api/service-provider/reports/invoices/export",
                           json={"format": "manifest", "filters": {"start_date": "2026-08-01"}})
    assert [r["id"] for r in filtered.json()["sections"][0]["rows"]] == ["pinv_1"]
    assert filtered.json()["filters"] == {"start_date": "2026-08-01"}


def test_notes_care_and_horses_never_exceed_the_grants(monkeypatch):
    _capture_audit(monkeypatch)
    db = _premium_db()
    client = _center_client(_premium_user(), db)

    visits = client.post("/api/service-provider/reports/visits/export", json={"format": "manifest"}).json()
    rows = visits["sections"][0]["rows"]
    assert [r["id"] for r in rows] == ["note-mine"]  # the other provider's note is excluded
    assert "body" not in rows[0]

    care = client.post("/api/service-provider/reports/care/export", json={"format": "manifest"}).json()
    assert [s["title"] for s in care["sections"]] == ["Vet records", "Farrier records"]
    assert [r["id"] for r in care["sections"][0]["rows"]] == ["vr-1"]  # horse-9 is not granted
    assert [r["id"] for r in care["sections"][1]["rows"]] == ["fh-1"]
    assert care["sections"][1]["rows"][0]["shoes_on"] == "front"

    horses = client.post("/api/service-provider/reports/horses/export", json={"format": "manifest"}).json()
    assert [r["name"] for r in horses["sections"][0]["rows"]] == ["Comet"]
    assert horses["sections"][1]["rows"][0]["category"] == "vet"
    assert horses["sections"][1]["rows"][0]["is_primary_for_horse"] == "no"

    # Premium without a grant: empty sheets, not a wider query.
    db.horse_provider_assignments.rows.clear()
    empty = client.post("/api/service-provider/reports/care/export", json={"format": "manifest"}).json()
    assert empty["row_count"] == 0
    still_mine = client.post("/api/service-provider/reports/invoices/export", json={"format": "manifest"}).json()
    assert still_mine["row_count"] == 2


# ---------------------------------------------------------------------------
# Native files
# ---------------------------------------------------------------------------

def test_xlsx_and_pdf_downloads_carry_the_filename_and_row_count(monkeypatch):
    _capture_audit(monkeypatch)
    db = _premium_db()
    client = _center_client(_premium_user(), db)

    xlsx = client.post("/api/service-provider/reports/invoices/export", json={"format": "xlsx", "name": "My invoices"})
    assert xlsx.status_code == 200
    assert xlsx.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")
    assert re.fullmatch(r'attachment; filename="my-invoices-\d{4}-\d{2}-\d{2}\.xlsx"',
                        xlsx.headers["content-disposition"])
    assert xlsx.headers["x-equinesync-row-count"] == "2"
    sheets = _xlsx_sheets(xlsx.content)
    assert len(sheets) == 2  # business data + separately labelled context, row_count still2
    text = next(iter(sheets.values()))
    assert "pinv_1" in text and "pinv_2" in text and "pinv_other" not in text and "cs_test_secret" not in text

    pdf = client.post("/api/service-provider/reports/care/export", json={"format": "pdf"})
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF") and pdf.headers["x-equinesync-row-count"] == "2"


# ---------------------------------------------------------------------------
# The constraint, as code
# ---------------------------------------------------------------------------

def test_advanced_reporting_is_verified_with_route_ui_and_audit_gates():
    assert "advanced_reporting" in pe.VERIFIED_CAPABILITIES
    assert pe.PREMIUM_CAPABILITIES["advanced_reporting"].startswith("Provider reporting")
    route_src = (BACKEND / "routes" / "service_provider_center.py").read_text(encoding="utf-8")
    assert re.search(r'require_provider_capability\([^)]*"advanced_reporting"', route_src)
    assert 'action="report_export.generated"' in route_src
    ui_src = (ROOT / "frontend" / "src" / "features" / "dashboards" / "ServiceProviderDashboard.jsx").read_text(
        encoding="utf-8")
    assert "capabilities.advanced_reporting" in ui_src
    for needle in ("/service-provider/reports", "provider-reports-locked",
                   "Provider reports are part of the Provider plan.",
                   "not yet available", 'responseType: "blob"', "Excel file", "PDF file"):
        assert needle in ui_src, needle
    doc = (ROOT / "docs" / "SERVICE_PROVIDER_PREMIUM_READINESS.md").read_text(encoding="utf-8")
    assert "`advanced_reporting`" in doc and "core/provider_reports.py" in doc


def test_family_catalogue_matches_the_safe_columns():
    assert pr.FAMILY_KEYS == ("invoices", "visits", "care", "horses")
    for fam in pr.FAMILIES.values():
        view = pr.family_view(fam)
        assert view["formats"] == ["xlsx", "pdf", "manifest"] and view["sources"]
    # No secret-looking column can ever be picked.
    columns: List[str] = list(pr.INVOICE_COLUMNS + pr.VISIT_COLUMNS + pr.CARE_COLUMNS + pr.HORSE_COLUMNS
                              + pr.GRANT_COLUMNS)
    from core.report_exports import SECRET_KEY_PATTERN
    assert not [c for c in columns if SECRET_KEY_PATTERN.search(c)]
    assert pr.date_filter([{"d": "2026-09-05"}, {"d": None}], "d", {"end_date": "2026-09-04"}) == []
    assert pr.date_filter([{"d": "2026-09-05T10:00:00+00:00"}], "d", {"start_date": "2026-09-05"}) == [
        {"d": "2026-09-05T10:00:00+00:00"}]


@pytest.fixture(autouse=True)
def _native_report_cursor_protocol(monkeypatch):
    from report_cursor_fixture import install
    from test_service_provider_premium_readiness import _Cursor
    install(monkeypatch, _Cursor)


def test_provider_older_date_match_after_2000_newer_out_of_range_rows(monkeypatch):
    _capture_audit(monkeypatch);db=_premium_db()
    db.provider_invoices.rows=[{'id':f'new-{i}','provider_user_id':'prov-1','created_at':'2026-09-01'} for i in range(2000)]+[{'id':'older-only','provider_user_id':'prov-1','created_at':'2026-01-01'}]
    response=_center_client(_premium_user(),db).post('/api/service-provider/reports/invoices/export',json={'format':'manifest','filters':{'start_date':'2026-01-01','end_date':'2026-01-01'}})
    assert response.status_code==200
    assert [row['id'] for row in response.json()['sections'][0]['rows']]==['older-only']
    assert response.json()['context']['sources'][0]['coverage']['exhaustive'] is True


def test_own_provider_invoices_never_depend_on_grant_resolution(monkeypatch):
    _capture_audit(monkeypatch);db=_premium_db()
    async def forbidden(*args,**kwargs):raise AssertionError('Own invoices must not read grants')
    monkeypatch.setattr(pr,'covered_provider_grants',forbidden)
    response=_center_client(_premium_user(),db).post('/api/service-provider/reports/invoices/export',json={'format':'manifest'})
    assert response.status_code==200 and response.json()['row_count']==2


@pytest.mark.parametrize('source,limit',[('service_providers',500),('horse_provider_assignments',1000),('horse_access_grants',500)])
def test_upstream_scope_overflow_is_held_without_counts_or_files(monkeypatch,source,limit):
    _capture_audit(monkeypatch);db=_premium_db()
    if source=='service_providers':rows=[{'id':str(i),'provider_user_id':'prov-1'} for i in range(limit+1)]
    elif source=='horse_provider_assignments':rows=[{'id':str(i),'provider_user_id':'prov-1','horse_id':'horse-1','barn_id':'barn-1','status':'active'} for i in range(limit+1)]
    else:
        from core import horse_ledger_grants as hlg
        rows=[{'id':str(i),'grant_type':hlg.GRANT_TYPE,'grantee_user_id':'prov-1','status':hlg.STATUS_ACTIVE} for i in range(limit+1)]
    setattr(db,source,_Coll(rows))
    response=_center_client(_premium_user(),db).post('/api/service-provider/reports/horses/export',json={'format':'manifest'})
    assert response.status_code==409 and 'row_count' not in response.json() and 'x-equinesync-row-count' not in response.headers


def test_provider_disabled_lookup_failure_holds_current_scope(monkeypatch):
    _capture_audit(monkeypatch);db=_premium_db()
    def unavailable(*args,**kwargs):raise RuntimeError('controlled scope source loss')
    monkeypatch.setattr(db.barns,'find',unavailable)
    response=_center_client(_premium_user(),db).post('/api/service-provider/reports/horses/export',json={'format':'manifest'})
    assert response.status_code==409 and 'row_count' not in response.json()


def test_provider_grant_revocation_during_render_never_releases_file(monkeypatch):
    audit=_capture_audit(monkeypatch);db=_premium_db();original=pr.render
    def render(*args,**kwargs):
        result=original(*args,**kwargs);db.horse_provider_assignments.rows[0]['status']='revoked';return result
    monkeypatch.setattr(pr,'render',render)
    response=_center_client(_premium_user(),db).post('/api/service-provider/reports/horses/export',json={'format':'xlsx'})
    assert response.status_code==403 and 'x-equinesync-row-count' not in response.headers
    assert not any(row['action']=='report_export.generated' for row in audit)


def test_provider_nonstandard_private_date_description_never_leaks_into_manifest(monkeypatch):
    _capture_audit(monkeypatch);db=_premium_db()
    response=_center_client(_premium_user(),db).post('/api/service-provider/reports/invoices/export',json={'format':'manifest','filters':{'start_date':{'token':'FORBIDDEN'}}})
    assert response.status_code==200 and 'FORBIDDEN' not in response.text
    assert response.json()['context']['criteria']['withheld_filter_count']==1


@pytest.mark.parametrize('source,limit',[('service_providers',500),('horse_provider_assignments',1000)])
def test_exact_upstream_resolver_bound_is_not_assumed_overflow(monkeypatch,source,limit):
    _capture_audit(monkeypatch);db=_premium_db()
    if source=='service_providers':rows=[{'id':str(i),'provider_user_id':'prov-1'} for i in range(limit)]
    else:rows=[{'id':str(i),'provider_user_id':'prov-1','horse_id':'horse-1','barn_id':'barn-1','status':'active','category':'vet'} for i in range(limit)]
    setattr(db,source,_Coll(rows))
    response=_center_client(_premium_user(),db).post('/api/service-provider/reports/horses/export',json={'format':'manifest'})
    assert response.status_code==200 and response.json()['context']['coverage_state']=='complete_for_selection'


@pytest.mark.parametrize('filters',[{}, {'start_date':'2026-01-01','end_date':'2026-12-31'}])
@pytest.mark.parametrize('family,expected',[
    ('invoices',[('provider_invoices','created_at')]),
    ('visits',[('provider_visit_notes','visit_date')]),
    ('care',[('vet_records','date'),('farrier_history','date')]),
    ('horses',[('horses',None),('horse_provider_assignments','last_service_date')]),
])
def test_provider_manifest_context_identifies_each_real_section_source(monkeypatch,family,expected,filters):
    _capture_audit(monkeypatch);db=_premium_db()
    response=_center_client(_premium_user(),db).post(f'/api/service-provider/reports/{family}/export',json={'format':'manifest','filters':filters})
    assert response.status_code==200
    payload=response.json();sources=payload['context']['sources']
    assert [(source['source_key'],source['date_basis']['field']) for source in sources]==expected
    assert [section['source_key'] for section in payload['sections']]==[source['source_key'] for source in sources]
    assert payload['context']['criteria']['visible']==filters


@pytest.mark.parametrize("fmt", ["xlsx", "pdf", "manifest"])
def test_a_provider_export_is_never_cached(monkeypatch, fmt):
    """FF-31-R006: a provider's export carries invoice and visit rows, so nothing may store it, as for the barn's."""
    _capture_audit(monkeypatch)
    client = _center_client(_premium_user(), _premium_db())
    r = client.post("/api/service-provider/reports/invoices/export", json={"format": fmt})
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store, private"
