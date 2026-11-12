"""TW-9 business, marketing, and portability guardrails."""
from __future__ import annotations

import csv
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs" / "trust_workflow"
FRONTEND = ROOT / "frontend" / "src"

GATE_DOC = DOCS / "TW9_BUSINESS_MARKETING_PORTABILITY_GATE.md"
BUSINESS_REGISTRY = DOCS / "BUSINESS_MARKETING_REGISTRY.csv"
BUSINESS_LIB = FRONTEND / "lib" / "businessWorkflow.js"
BUSINESS_PANEL = FRONTEND / "components" / "BusinessReadinessPanel.jsx"
LANDING = FRONTEND / "pages" / "Landing.jsx"
SUBSCRIPTION = FRONTEND / "pages" / "SubscriptionBilling.jsx"
ADVANCED_REPORTS = FRONTEND / "pages" / "AdvancedReports.jsx"

EXPECTED_SIGNALS = {
    "plan_fit",
    "billing_clarity",
    "activation_metrics",
    "capability_matrix",
    "portability",
    "public_proof",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _rendered_text(path: Path) -> str:
    return " ".join(_read(path).split())


def test_tw9_gate_doc_declares_scope_and_boundaries():
    text = _read(GATE_DOC)

    for phrase in [
        "Status: TW-9 FOUNDER APPROVED",
        "Founder approval recorded: 2026-08-30",
        "Business Proof Contract",
        "Public Capability Contract",
        "does not authorize production launch",
        "No payment provider activation or new checkout behavior",
        "No live data export or account portability workflow",
        # The founder made the account-data download and account deletion live on 12 Nov 2026; the gate
        # document keeps its approved line and records the change beside it.
        'Superseded on 2026-11-12 by the founder: "Yes, downloads and account cancelation should be functional"',
        "No document signature activation",
        "No provider lifecycle activation",
        "No external SMS, push, email, or broad messaging delivery",
        "No multi-facility switching",
        "horse ledger/passport story implies automatic ownership transfer",
    ]:
        assert phrase in text


def test_business_registry_matches_shared_source():
    rows = _csv_rows(BUSINESS_REGISTRY)
    lib = _read(BUSINESS_LIB)

    assert len(rows) == len(EXPECTED_SIGNALS)
    assert {row["signal"] for row in rows} == EXPECTED_SIGNALS
    assert "export const BUSINESS_PROOF_SIGNALS = [" in lib

    for row in rows:
        assert row["label"]
        assert row["status"] in {"visible_now", "provider_required", "gated", "planned"}
        assert row["meaning"]
        assert row["surface"].startswith("frontend/src/")
        assert row["next_gate"] == "TW-9"
        assert row["signal"] in lib
        assert row["label"] in lib


def test_business_source_declares_capability_and_portability_posture():
    text = _read(BUSINESS_LIB)

    for phrase in [
        "What each plan includes, so you can see which one fits your barn.",
        "Your billing details, payment method and subscription are kept separate from one another.",
        "How far your setup has got, and who has accepted their invitation.",
        # Founder, 12 Nov 2026: downloads are live. The signal names where the download is and, in the same
        # sentence, its scope; the former pin was "...is planned".
        "You can download your account data from Settings, Your data: your account details and the records about you in your current barn.",
        "Anything we show publicly reflects what the platform actually does.",
        "Horse Ledger & Passport",
        "Provider Access",
        "Payments",
        "Data Export & Portability",
        "Multi-Facility",
        "Unavailable",
    ]:
        assert phrase in text


def test_business_readiness_panel_renders_contract_markers():
    text = _read(BUSINESS_PANEL)

    assert "BUSINESS_PROOF_SIGNALS" in text
    assert "BUSINESS_STATUS" in text
    assert "Your plan" in text
    assert 'data-testid={`business-proof-${item.id}`}' in text
    assert "Your plan, what it includes, and anything that still needs setting up before it works." in text


def test_tw9_surfaces_are_wired_into_subscription_reports_and_landing():
    subscription = _read(SUBSCRIPTION)
    reports = _read(ADVANCED_REPORTS)
    landing = _read(LANDING)

    assert "BusinessReadinessPanel" in subscription
    assert 'testid="subscription-business-readiness"' in subscription
    assert "Plan and billing status" in subscription

    assert "BusinessReadinessPanel" in reports
    assert 'testid="reports-business-readiness"' in reports
    assert "Reports and your data" in reports

    assert "PUBLIC_CAPABILITY_MATRIX" in landing
    assert 'data-testid="landing-capability-matrix"' in landing
    assert "What you can use today" in landing
    assert "Straight answers about what's ready now, and what still needs setting up." in landing


def test_landing_capability_matrix_keeps_horse_passport_and_gated_claims_visible():
    text = _rendered_text(LANDING) + " " + _rendered_text(BUSINESS_LIB)

    for phrase in [
        "horse ledger and horse passport",
        "Horse Ledger & Passport",
        "What you can use today",
        "We would rather tell you plainly what EquineSync does today than promise what it might do later.",
        # The matrix must keep naming a capability that is not switched on yet;
        # "Needs setup" is the customer-facing wording for provider_required.
        "Needs setup",
        "Moving between two barns in one account is not available yet.",
    ]:
        assert phrase in text


def test_tw9_does_not_claim_expanded_activation():
    changed = "\n".join(
        _read(path)
        for path in [
            GATE_DOC,
            BUSINESS_LIB,
            BUSINESS_PANEL,
            LANDING,
            SUBSCRIPTION,
            ADVANCED_REPORTS,
        ]
    )

    forbidden_claims = [
        "production launch is live",
        "payment activation is live",
        "payments are live",
        "invoice collection is live",
        "data export is live",
        "account portability is live",
        "passport transfer is live",
        "buyer transfer is live",
        "ownership transfer is live",
        "signatures are live",
        "provider lifecycle is live",
        "SMS is live",
        "push is live",
        "AI mutation is live",
        "multi-facility switching is live",
    ]
    for phrase in forbidden_claims:
        assert phrase not in changed
