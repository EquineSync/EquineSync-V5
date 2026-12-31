from __future__ import annotations

from pathlib import Path

import pytest

from core import rf1_data_fences_capability_gates_proof as proof
from core.rf1_data_fences_capability_gates_proof import build_rf1_proof, financial_source_fences, render_rf1_report


ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    start_at = source.index(start)
    end_at = source.index(end, start_at)
    return source[start_at:end_at]


def test_rf1_quickbooks_and_dashboard_invoice_reads_are_barn_scoped():
    backlog = _read("backend/routes/backlog.py")

    assert 'db.invoices.find({},' not in backlog
    fences = financial_source_fences(ROOT)
    assert fences["quickbooks_invoice_export_scope"]
    assert fences["reporting_dashboard_revenue_scope"]


def test_rf1_owner_portal_access_does_not_use_display_name_fallbacks():
    backlog = _read("backend/routes/backlog.py")
    owner_portal = _section(
        backlog,
        '@router.get("/owner-portal/media-updates")',
        '@router.get("/owner-portal/announcements")',
    )

    forbidden = [
        "_owner_ids_for_name",
        "_horse_names_for_owner",
        '"owner_name": owner_name',
        '"data.owner_name"',
        '"data.recipient_name"',
        '"data.horse_name"',
        '"data.shared_with"',
        '"data.person_name"',
        '"data.primary_contact"',
    ]
    for token in forbidden:
        assert token not in owner_portal

    assert "_owner_link_ids_for_user" in owner_portal
    assert "_owned_horse_ids_for_user" in owner_portal
    assert "_owner_account_clauses" in owner_portal
    assert "_owner_horse_context_clauses" in owner_portal
    assert 'legacy_training_q: Dict[str, Any] = {"barn_id": barn_id}' in owner_portal


def test_rf1_owner_portal_billing_is_barn_and_identity_scoped():
    backlog = _read("backend/routes/backlog.py")
    billing = _section(
        backlog,
        '@router.get("/owner-portal/billing")',
        '@router.get("/owner-portal/announcements")',
    )

    assert 'invoice_q: Dict[str, Any] = {"barn_id": barn_id}' in billing
    assert 'invoice_q: Dict[str, Any] = {"id": invoice_id, "barn_id": barn_id}' in billing
    assert 'invoice_q["$or"] = invoice_clauses' in billing
    assert 'payment_q["$or"] = invoice_clauses' in billing
    assert 'recurring_q["$or"] = invoice_clauses' in billing
    assert "_owner_ids_for_name" not in billing
    assert "_owned_horse_ids_for_user" not in billing
    assert "_owner_horse_context_clauses" not in billing
    assert "_owner_account_clauses" in billing
    assert '"owner_name"' not in billing


def test_rf1_forms_signing_uses_account_recipient_scope_not_horse_only_scope():
    backlog = _read("backend/routes/backlog.py")
    forms = _section(
        backlog,
        '@router.get("/owner-portal/forms")',
        '@router.get("/owner-portal/health-documents")',
    )

    assert "_owner_account_clauses" in forms
    assert "_owner_horse_context_clauses" not in forms
    assert "_owned_horse_ids_for_user" not in forms


def test_rf1_owner_safe_horse_endpoint_uses_stable_relationships():
    ledger = _read("backend/routes/horse_ledger.py")

    assert '@router.get("/owner/horses")' in ledger
    assert '@router.get("/owner-portal/horses")' in ledger
    assert "role not in {\"horse_owner\", \"parent\", \"rider\"}" in ledger
    assert '"barn_id": resolve_barn_id(user)' in ledger
    for field in [
        "primary_owner_id",
        "secondary_owner_ids",
        "guardian_user_ids",
        "rider_user_ids",
    ]:
        assert field in ledger


def test_rf1_owner_update_reads_include_primary_and_secondary_owner_ids():
    owner_updates = _read("backend/routes/owner_updates.py")
    owner_reader = _section(
        owner_updates,
        "async def _owner_horse_ids",
        "# ---------------- Create (staff) ----------------",
    )

    assert "primary_owner_id" in owner_reader
    assert "secondary_owner_ids" in owner_reader
    assert "owner_user_ids" in owner_reader
    assert 'barn_filter(' in owner_reader


def test_rf1_sensitive_routes_have_backend_capability_gates():
    backlog = _read("backend/routes/backlog.py")
    permissions = _read("backend/core/permissions.py")

    assert financial_source_fences(ROOT)["sensitive_route_capability_gates"]
    assert 'require_permission(user, "reporting:read")' in backlog
    assert 'require_permission(user, "reporting:write")' in backlog
    assert "def require_permission" in permissions
    assert "raise HTTPException(status_code=403" in permissions


def test_rf1_proof_report_renders_ready_rows():
    report = build_rf1_proof(ROOT)
    rendered = render_rf1_report(report)

    assert report["overall_status"] == "ready"
    assert report["status_counts"]["ready"] >= 7
    assert "RF1 Data Fences And Capability Gates Report" in rendered
    assert "## Founder Decision Rows" in rendered
    assert "legacy name-only records" in rendered


@pytest.mark.parametrize("handler,blocked", [
    ("quickbooks_manifest", "quickbooks_invoice_export_scope"),
    ("backlog_dashboard", "reporting_dashboard_revenue_scope"),
])
@pytest.mark.parametrize("mutation", ["remove_barn", "extra_unscoped_read"])
def test_rf1_source_proof_rejects_any_unscoped_invoice_read(monkeypatch, handler, blocked, mutation):
    source = _read("backend/routes/backlog.py")
    node = proof._function(source, handler)
    lines = source.splitlines(keepends=True)
    section = "".join(lines[node.lineno - 1:node.end_lineno])
    if mutation == "remove_barn":
        changed = section.replace('db.invoices.find({"barn_id": barn_id,', 'db.invoices.find({', 1)
    else:
        changed = section + '\n        await db.invoices.find({}).to_list(1)\n'
    assert section != changed
    changed_source = source.replace(section, changed, 1)
    original_read = proof._read
    monkeypatch.setattr(proof, "_read", lambda root, path: changed_source if path == "backend/routes/backlog.py" else original_read(root, path))
    report = build_rf1_proof(ROOT)
    rows = {row["key"]: row["status"] for row in report["rows"]}
    assert report["overall_status"] == "blocked"
    assert rows[blocked] == "blocked"
    assert rows["sensitive_route_capability_gates"] == "blocked"


@pytest.mark.parametrize("path,old,new", [
    ("backend/core/financial_report_projection.py", '    require_permission(user, "financial:read")\n', ''),
    ("backend/core/financial_report_projection.py", '    billing_access.require_not_minor(user)\n', ''),
    ("backend/core/financial_report_projection.py", '    _current_barn(user)\n', ''),
    ("backend/core/financial_report_projection.py", 'barn_id = _current_barn(user)', 'barn_id = "foreign"'),
    ("backend/core/financial_report_projection.py", 'not isinstance(barn_id, str) or not barn_id.strip()', 'False'),
    ("backend/core/financial_report_projection.py", ' and not billing_access.is_minor_account(user)', ''),
    ("backend/core/financial_report_projection.py", ' and can(user, "financial:read")', ''),
    ("backend/core/financial_report_projection.py", 'row.get("barn_id") == barn_id and not program_bound(row)', 'True'),
    ("backend/core/financial_report_projection.py", 'await enrich_invoices(db, scoped)', 'rows'),
    ("backend/routes/backlog.py", '        require_financial_read(user)\n', ''),
    ("backend/routes/backlog.py", 'barn_id = user.get("barn_id") or DEFAULT_BARN_ID', 'barn_id = "foreign"'),
    ("backend/routes/backlog.py", 'from core.financial_report_projection import financial_read_allowed, invoice_report_rows', 'from unreviewed_helper import financial_read_allowed, invoice_report_rows'),
    ("backend/routes/backlog.py", '        if financial_read_allowed(user):\n', '        if True:\n'),
    ("backend/routes/backlog.py", '        require_permission(user, "reporting:read")\n', ''),
    ("backend/routes/backlog.py", '        require_permission(user, "reporting:write")\n', ''),
    ("backend/core/permissions.py", '    require(user, capability)\n', ''),
    ("backend/core/permissions.py", 'raise HTTPException(status_code=403, detail=message)', 'return None'),
])
def test_rf1_source_proof_requires_canonical_helper_and_call_site_guards(monkeypatch, path, old, new):
    source = _read(path)
    assert old in source
    changed_source = source.replace(old, new)
    original_read = proof._read
    monkeypatch.setattr(proof, "_read", lambda root, name: changed_source if name == path else original_read(root, name))
    assert not financial_source_fences(ROOT)["sensitive_route_capability_gates"]
    assert build_rf1_proof(ROOT)["overall_status"] == "blocked"


@pytest.mark.parametrize("handler,reader_args", [
    ("export_quickbooks", "body, user"),
    ("preview_quickbooks", "QuickBooksExportIn(), user"),
])
@pytest.mark.parametrize("check", ["gate", "principal", "projection"])
def test_rf1_quickbooks_routes_require_same_authorized_principal_at_shared_reader(
    monkeypatch, handler, reader_args, check
):
    source = _read("backend/routes/backlog.py")
    node = proof._function(source, handler)
    section = "".join(source.splitlines(keepends=True)[node.lineno - 1:node.end_lineno])
    if check == "gate":
        revised = section.replace("        require_financial_read(user)\n", "", 1)
    elif check == "principal":
        revised = section.replace(reader_args, reader_args.replace("user", "other_principal"), 1)
    else:
        revised = section.replace("await quickbooks_manifest(", "await unreviewed_projection(", 1)
    assert section != revised
    original_read = proof._read
    monkeypatch.setattr(
        proof, "_read", lambda root, path: source.replace(section, revised, 1)
        if path == "backend/routes/backlog.py" else original_read(root, path),
    )
    fences = financial_source_fences(ROOT)
    assert not fences["quickbooks_invoice_export_scope"]
    assert not fences["sensitive_route_capability_gates"]
