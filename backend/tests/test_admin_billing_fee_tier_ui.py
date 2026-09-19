"""G1 close-out A5: the admin billing page carries a fee-tier assignment tab
wired to the PR #40 endpoints. Source pins; the repository has no
JavaScript test runner.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend" / "src" / "pages" / "admin" / "AdminBilling.jsx"


def test_fee_tier_tab_reads_the_schedule_and_roster_and_writes_through_the_audited_endpoint():
    src = PAGE.read_text(encoding="utf-8")
    assert '{ key: "tiers", label: "Fee tiers", Icon: Percent }' in src
    assert 'api.get("/admin/billing/fee-tiers")' in src
    assert 'api.get("/admin/billing/kyc/accounts")' in src
    assert "api.get(`/admin/billing/providers/${selected}/fee-tier`)" in src
    assert "api.put(`/admin/billing/providers/${selected}/fee-tier`, body)" in src
    assert 'data-testid="admin-billing-fee-tier-reason"' in src  # reason is required and audited
    assert 'data-testid="admin-billing-fee-tier-override"' in src  # enterprise-only negotiated bps
    assert 'active === "tiers" ? <FeeTiersTab />' in src


def test_fee_tier_form_requires_a_reason_and_only_sends_an_override_for_enterprise():
    src = PAGE.read_text(encoding="utf-8")
    assert 'if (!selected || !form.tier || !form.reason.trim())' in src
    assert 'override_bps: needsOverride && form.override_bps !== "" ? Number(form.override_bps) : null' in src
