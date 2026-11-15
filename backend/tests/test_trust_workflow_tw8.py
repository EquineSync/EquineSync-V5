"""TW-8 provider access and visit workflow guardrails."""
from __future__ import annotations

import csv
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs" / "trust_workflow"
FRONTEND = ROOT / "frontend" / "src"

GATE_DOC = DOCS / "TW8_PROVIDER_ACCESS_VISIT_WORKFLOW_GATE.md"
PROVIDER_REGISTRY = DOCS / "PROVIDER_ACCESS_REGISTRY.csv"
PROVIDER_LIB = FRONTEND / "lib" / "providerAccessWorkflow.js"
PROVIDER_PANEL = FRONTEND / "components" / "ProviderAccessPanel.jsx"
PROVIDER_DASHBOARD = FRONTEND / "features" / "dashboards" / "ServiceProviderDashboard.jsx"

EXPECTED_SIGNALS = {
    "invite_scope",
    "visit_packet",
    "revocation",
    "reviewed_notes",
    "document_boundary",
    "communication_boundary",
    "billing_handoff",
    "emergency_mode",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_tw8_gate_doc_declares_scope_and_boundaries():
    text = _read(GATE_DOC)

    for phrase in [
        "Status: TW-8 FOUNDER APPROVED",
        "Founder approval recorded: 2026-08-30",
        "Provider Access Contract",
        "does not authorize production launch",
        "No new backend provider grant lifecycle persistence",
        # Ledger access grants for providers were built after this gate (#80, 10 Sep 2026). The gate document
        # keeps its two approved lines and records, beside each and dated, what has been built since.
        'Built since: under founder decision FD-2026-09-09-27, headed "Horse-ledger access grants"',
        "#80 added the route named here, on main since 2026-09-10. `POST /horses/{horse_id}/ledger-access` in",
        "stores a grant that gives a provider access to a horse's ledger, and needs no feature switch to be on. "
        "Note added 2026-11-15.",
        "No live provider invite creation",
        "No live provider revocation controls",
        'Built since, on the server: under founder decision FD-2026-09-09-27, headed "Horse-ledger access grants"',
        "`POST /horses/{horse_id}/ledger-access/{grant_id}/revoke` in `backend/routes/horse_ledger_grants.py`",
        "ends a grant that gave a provider access to a horse's ledger, and needs no feature switch to be on. "
        "Note added 2026-11-15.",
        "No live emergency provider access",
        "No provider document upload or document-signature activation",
        "No external SMS, push, email, or broad messaging delivery",
        "No provider payment processing or invoice collection",
        "No multi-facility switching",
        # Switching between barns went live on 6 Oct 2026 (promotion 64). The gate document keeps its approved
        # line and records, beside it and dated, that it has been built since.
        'Built since: the founder approved one sign-in across several barns on 2026-10-05 (FD-2026-10-05-50: '
        '"Build for sign across multiple barns approved"',
        "it went live in promotion 64 on 2026-10-06",
        "Note added 2026-11-15.",
    ]:
        assert phrase in text


def test_provider_access_registry_matches_shared_source():
    rows = _csv_rows(PROVIDER_REGISTRY)
    lib = _read(PROVIDER_LIB)

    assert len(rows) == len(EXPECTED_SIGNALS)
    assert {row["signal"] for row in rows} == EXPECTED_SIGNALS
    assert "export const PROVIDER_ACCESS_SIGNALS = [" in lib

    for row in rows:
        assert row["label"]
        # "available" (lead, 15 Nov 2026): a card may say what a provider can do today.
        assert row["status"] in {"available", "gated", "planned", "review_needed", "provider_required"}
        assert row["meaning"]
        assert row["surface"] == "frontend/src/features/dashboards/ServiceProviderDashboard.jsx"
        assert row["next_gate"] == "TW-8"
        assert row["signal"] in lib
        assert row["label"] in lib


def test_provider_access_source_names_required_visit_and_access_boundaries():
    text = _read(PROVIDER_LIB)

    # Every line is true of the product today, whichever provider switches are on or off (lead, 15 Nov 2026): access
    # comes from the owner, the assigned trainer or the barn (FD-2026-09-09-27), with an optional end date; visit
    # notes are read by those with access to the horse's records; documents, messages and invoices are available on
    # the plans that include them; there is no urgent access and no signing for providers.
    for phrase in [
        "A horse's owner, its assigned trainer, or its barn's admin or manager can give you access to that horse's records, with a purpose and, if they choose, an end date.",
        "If an end date was set, access also stops on that date.",
        "Visit notes you save on a horse can be read by the people who have access to that horse's records.",
        "reaches the wider care record only if they choose to share it.",
        "Signing documents through EquineSync is not available to providers.",
        "Messages stay in EquineSync, where the barn's admin and managers can read them. Nothing is sent by email or text.",
        "You can send invoices through EquineSync for your work on a horse you have access to.",
        "There is no urgent or emergency access for providers.",
        "It is not a barn, trainer, owner or admin account.",
        "Urgent access, signing documents, and messages sent by email or text are not available to providers.",
    ]:
        assert phrase in text


def test_provider_access_panel_renders_contract_markers():
    panel = _read(PROVIDER_PANEL)

    assert "PROVIDER_ACCESS_SIGNALS" in panel
    assert "PROVIDER_ACCESS_STATUS" in panel
    assert "PROVIDER_ACCESS_STOP_RULES" in panel
    assert "What you can see" in panel
    assert 'data-testid={`provider-access-${item.id}`}' in panel
    assert 'data-testid="provider-access-stop-rules"' in panel


def test_service_provider_dashboard_wires_provider_access_panel_without_forbidden_actions():
    text = _read(PROVIDER_DASHBOARD)

    assert "ProviderAccessPanel" in text
    assert "<ProviderAccessPanel />" in text
    assert "TrustWorkflowPanel" in text
    assert "Grant-scoped horses, care records, and visit-note context" in text

    forbidden_links = [
        'to="/admin',
        'to="/staff"',
        'to="/billing"',
        'to="/forms-signatures"',
        'to="/checkout"',
        'to="/subscriptions"',
        'to="/emergency-workflows"',
    ]
    for phrase in forbidden_links:
        assert phrase not in text


def test_tw8_does_not_claim_expanded_activation():
    changed = "\n".join(
        _read(path)
        for path in [
            GATE_DOC,
            PROVIDER_LIB,
            PROVIDER_PANEL,
            PROVIDER_DASHBOARD,
        ]
    )

    forbidden_claims = [
        "provider invites are live",
        "provider revocation is live",
        "emergency provider access is live",
        "provider document upload is live",
        "payments are live",
        "signatures are live",
        "SMS is live",
        "push is live",
        "AI mutation is live",
        "multi-facility switching is live",
    ]
    for phrase in forbidden_claims:
        assert phrase not in changed
