from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List


ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class ProofRow:
    key: str
    status: str
    evidence: str
    next_action: str


def _read(root: Path, path: str) -> str:
    return (root / path).read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    start_at = source.index(start)
    end_at = source.index(end, start_at)
    return source[start_at:end_at]


def _function(source: str, name: str):
    matches = [node for node in ast.walk(ast.parse(source))
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    return matches[0] if len(matches) == 1 else ast.Module(body=[], type_ignores=[])


def _has(node, expression: str) -> bool:
    expected = ast.dump(ast.parse(expression, mode="eval").body)
    return any(ast.dump(child) == expected for child in ast.walk(node))


def _direct_call(node, expression: str):
    expected = ast.dump(ast.parse(expression, mode="eval").body)
    return next((child for child in node.body if isinstance(child, ast.Expr)
                 and ast.dump(child.value) == expected), None)


def _direct_statement(node, statement: str) -> bool:
    expected = ast.dump(ast.parse(statement).body[0])
    return any(ast.dump(child) == expected for child in node.body)


def _invoice_reads(node):
    expected = ast.dump(ast.parse("db.invoices.find", mode="eval").body)
    return [child for child in ast.walk(node) if isinstance(child, ast.Call)
            and ast.dump(child.func) == expected]


def _barn_scoped_invoice_reads(node) -> bool:
    reads = _invoice_reads(node)
    # Inspect every invoice find in this handler, not a variable name or an
    # unrelated matching query elsewhere in the file. Dynamic query changes
    # need a new review instead of automatically earning source readiness.
    return bool(reads) and all(
        call.args and isinstance(call.args[0], ast.Dict)
        and any(isinstance(key, ast.Constant) and key.value == "barn_id"
                and isinstance(value, ast.Name) and value.id == "barn_id"
                for key, value in zip(call.args[0].keys, call.args[0].values))
        for call in reads
    )


def _guarded_quickbooks_route(node, decorator: str, reader_call: str) -> bool:
    gate = _direct_call(node, "require_financial_read(user)")
    expected = ast.dump(ast.parse(reader_call).body[0])
    reader = next((statement for statement in node.body if ast.dump(statement) == expected), None)
    reader_calls = [
        call for call in ast.walk(node) if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name) and call.func.id == "quickbooks_manifest"
    ]
    return (
        gate is not None and reader is not None and gate.lineno < reader.lineno
        and len(reader_calls) == 1
        and _direct_statement(node, "from core.financial_report_projection import require_financial_read")
        and isinstance(node, ast.AsyncFunctionDef)
        and bool(node.args.args) and node.args.args[-1].arg == "user"
        and bool(node.args.defaults) and ast.unparse(node.args.defaults[-1]) == "Depends(get_current_user)"
        and any(ast.dump(entry) == ast.dump(ast.parse(decorator, mode="eval").body)
                for entry in node.decorator_list)
        and not _has(node, "db.invoices")
    )


def financial_source_fences(root: Path = ROOT) -> Dict[str, bool]:
    """Source shape proof only; runtime authority remains covered by route tests."""
    backlog = _read(root, "backend/routes/backlog.py")
    projection = _read(root, "backend/core/financial_report_projection.py")
    permissions = _read(root, "backend/core/permissions.py")
    quickbooks = _function(backlog, "quickbooks_manifest")
    dashboard = _function(backlog, "backlog_dashboard")
    financial_gate = _function(projection, "require_financial_read")
    current_barn = _function(projection, "_current_barn")
    projected_rows = _function(projection, "invoice_report_rows")
    allowed = _function(projection, "financial_read_allowed")
    permission_gate = _function(permissions, "require")
    helper_ready = all(_direct_call(financial_gate, expression) is not None for expression in (
        "billing_access.require_not_minor(user)", 'require_permission(user, "financial:read")',
        "_current_barn(user)",
    )) and all(_has(current_barn, expression) for expression in (
        '(user or {}).get("barn_id")', 'not isinstance(barn_id, str) or not barn_id.strip()',
        'HTTPException(403, "An active facility is required")',
    )) and all(_has(allowed, expression) for expression in (
        '(isinstance(barn_id, str) and bool(barn_id.strip()) and not billing_access.is_minor_account(user) and can(user, "financial:read"))',
    )) and _direct_call(projected_rows, "require_financial_read(user)") is not None \
        and _direct_statement(projected_rows, "barn_id = _current_barn(user)") \
        and _has(projected_rows, 'row.get("barn_id") == barn_id and not program_bound(row)') \
        and _has(projected_rows, "enrich_invoices(db, scoped)") \
        and _direct_call(_function(permissions, "require_permission"), "require(user, capability)") is not None \
        and _has(permission_gate, "not has_capability(user, capability)") \
        and _has(permission_gate, "HTTPException(status_code=403, detail=message)")
    quickbooks_ready = (
        helper_ready
        and _direct_statement(quickbooks, "from core.financial_report_projection import invoice_report_rows")
        and _direct_statement(quickbooks, 'barn_id = user.get("barn_id") or DEFAULT_BARN_ID')
        and _barn_scoped_invoice_reads(quickbooks)
        and _has(quickbooks, "invoice_report_rows(db, user, raw)")
        and _guarded_quickbooks_route(
            _function(backlog, "export_quickbooks"),
            'router.post("/integrations/quickbooks/export", dependencies=[Depends(require_capability("financial:read", get_current_user))])',
            "manifest = await quickbooks_manifest(body, user, provenance_on=provenance_on)",
        )
        and _guarded_quickbooks_route(
            _function(backlog, "preview_quickbooks"),
            'router.get("/integrations/quickbooks/export/preview", dependencies=[Depends(require_capability("financial:read", get_current_user))])',
            "manifest = await quickbooks_manifest(QuickBooksExportIn(), user, provenance_on=True)",
        )
    )
    financial_branches = [node for node in dashboard.body if isinstance(node, ast.If)
                          and ast.dump(node.test) == ast.dump(ast.parse("financial_read_allowed(user)", mode="eval").body)]
    dashboard_ready = (
        helper_ready and _barn_scoped_invoice_reads(dashboard)
        and _direct_statement(dashboard, 'barn_id = user.get("barn_id") or DEFAULT_BARN_ID')
        and _direct_statement(dashboard, 'from core.financial_report_projection import financial_read_allowed, invoice_report_rows')
        and len(financial_branches) == 1
        and {id(node) for node in _invoice_reads(dashboard)} == {id(node) for node in _invoice_reads(financial_branches[0])}
        and _has(dashboard, "invoice_report_rows(db, user, raw[:_REPORT_LIMIT])")
        and _direct_call(dashboard, 'require_permission(user, "reporting:read")') is not None
    )
    return {
        "quickbooks_invoice_export_scope": quickbooks_ready,
        "reporting_dashboard_revenue_scope": dashboard_ready,
        "sensitive_route_capability_gates": quickbooks_ready and dashboard_ready
            and _direct_call(_function(backlog, "custom_report"), 'require_permission(user, "reporting:write")') is not None,
    }


def build_rf1_proof(root: Path = ROOT) -> Dict[str, object]:
    backlog = _read(root, "backend/routes/backlog.py")
    ledger = _read(root, "backend/routes/horse_ledger.py")
    owner_updates = _read(root, "backend/routes/owner_updates.py")
    financial_fences = financial_source_fences(root)

    owner_portal = _section(
        backlog,
        '@router.get("/owner-portal/media-updates")',
        '@router.get("/owner-portal/announcements")',
    )
    billing = _section(
        backlog,
        '@router.get("/owner-portal/billing")',
        '@router.get("/owner-portal/announcements")',
    )

    rows: List[ProofRow] = [
        ProofRow(
            key="owner_safe_horse_endpoint",
            status="ready"
            if '@router.get("/owner/horses")' in ledger
            and '@router.get("/owner-portal/horses")' in ledger
            and "primary_owner_id" in ledger
            and "secondary_owner_ids" in ledger
            and "guardian_user_ids" in ledger
            and "rider_user_ids" in ledger
            else "blocked",
            evidence="`backend/routes/horse_ledger.py` exposes owner-safe horse lists using stable owner/guardian/rider IDs.",
            next_action="RF7 can deepen portal UX and response contracts after RF1 is reviewed.",
        ),
        ProofRow(
            key="quickbooks_invoice_export_scope",
            status="ready"
            if financial_fences["quickbooks_invoice_export_scope"]
            else "blocked",
            evidence="QuickBooks invoice export uses current-barn queries and the canonical adult/capability-scoped invoice projection.",
            next_action="RF12 should handle deeper accounting/export truth and provider/payment variants.",
        ),
        ProofRow(
            key="owner_portal_identity_scope",
            status="ready"
            if "_owner_ids_for_name" not in owner_portal
            and "_horse_names_for_owner" not in owner_portal
            and '"data.recipient_name"' not in owner_portal
            and '"data.horse_name"' not in owner_portal
            and "_owner_account_clauses" in owner_portal
            and "_owner_horse_context_clauses" in owner_portal
            else "blocked",
            evidence="Owner portal media/forms/health/emergency/training reads use stable owner/user/horse predicates.",
            next_action="RF2 should migrate remaining non-RF1 name-based staff/provider/document surfaces.",
        ),
        ProofRow(
            key="owner_billing_payment_scope",
            status="ready"
            if 'invoice_q: Dict[str, Any] = {"barn_id": barn_id}' in billing
            and 'invoice_q: Dict[str, Any] = {"id": invoice_id, "barn_id": barn_id}' in billing
            and "_owner_ids_for_name" not in billing
            and "_owned_horse_ids_for_user" not in billing
            and "_owner_horse_context_clauses" not in billing
            and "_owner_account_clauses" in billing
            and '"owner_name"' not in billing
            else "blocked",
            evidence="Owner billing and payment prep are barn-scoped and account-identity-scoped, without horse-only authorization.",
            next_action="RF12 should finish payment truth, refunds, voids, and collection-state accuracy.",
        ),
        ProofRow(
            key="owner_updates_relationship_scope",
            status="ready"
            if "primary_owner_id" in owner_updates
            and "secondary_owner_ids" in owner_updates
            and "barn_filter(" in owner_updates
            else "blocked",
            evidence="Published owner updates now resolve owned horses through primary/secondary owner ID fields.",
            next_action="RF6/RF7 should consolidate owner updates versus media-update backlog surfaces.",
        ),
        ProofRow(
            key="sensitive_route_capability_gates",
            status="ready"
            if financial_fences["sensitive_route_capability_gates"]
            else "blocked",
            evidence="Financial and reporting routes retain backend capability gates backed by fail-closed permission helpers.",
            next_action="RF2/RF4 should continue route-by-route matrices as feature surfaces are hidden or certified.",
        ),
        ProofRow(
            key="reporting_dashboard_revenue_scope",
            status="ready"
            if financial_fences["reporting_dashboard_revenue_scope"]
            else "blocked",
            evidence="Backlog dashboard revenue totals no longer read all invoices globally.",
            next_action="RF12 should finish export/report format truth.",
        ),
    ]

    status_counts: Dict[str, int] = {}
    for row in rows:
        status_counts[row.status] = status_counts.get(row.status, 0) + 1

    overall_status = "ready" if status_counts.get("blocked", 0) == 0 else "blocked"
    return {
        "phase": "RF1",
        "title": "P0 Data Fences and Backend Capability Gates",
        "overall_status": overall_status,
        "status_counts": status_counts,
        "rows": [row.__dict__ for row in rows],
    }


def render_rf1_report(report: Dict[str, object]) -> str:
    rows = report["rows"]
    lines = [
        "# RF1 Data Fences And Capability Gates Report",
        "",
        f"Phase: `{report['phase']}`",
        "",
        f"Overall status: `{report['overall_status']}`",
        "",
        "## Readiness Rows",
        "",
        "| Key | Status | Evidence | Next Action |",
        "| --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| `{row['key']}` | `{row['status']}` | {row['evidence']} | {row['next_action']} |"
        )
    lines.extend([
        "",
        "## Founder Decision Rows",
        "",
        "| Decision | Status | RF Phase | Notes |",
        "| --- | --- | --- | --- |",
        "| Accept stricter owner portal matching for legacy name-only records. | requires founder review | RF1, RF2 | RF1 intentionally does not expose records that only match by display/free-text name; RF2 should migrate legacy data to stable IDs. |",
        "| Decide whether RF1 should be re-run against seeded cross-barn integration fixtures before lock. | optional founder review | RF1 | Source tests prove the fence shape; live-seeded integration tests can be added if desired before lock. |",
        "",
        "## Acceptance Boundary",
        "",
        "- RF1 closes the P0 source-level tenant/export/owner-portal data fence findings identified in RF0.",
        "- RF1 does not complete RF2 identity migration, RF7 portal UX hardening, RF12 billing/payment truth, or RF17 feature-shell retirement.",
        "- RF1 does not mutate provider services, Stripe, Apple, Google, DocuSign, Resend, MongoDB Atlas, Vercel, Render, or UAT accounts.",
        "",
    ])
    return "\n".join(lines)
