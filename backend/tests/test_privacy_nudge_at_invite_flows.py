"""G1 close-out A4 (G0 Decision 7): the privacy warning and settings link
appear at every connected-user invite flow. Source pins, like the other
front-end wiring tests; the repository has no JavaScript test runner.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONT = ROOT / "frontend" / "src"


def _read(rel: str) -> str:
    return (FRONT / rel).read_text(encoding="utf-8")


def test_privacy_nudge_component_names_the_two_controls_and_the_decisions():
    src = _read("components/PrivacyNudge.jsx")
    assert 'to="/barn-locations"' in src and 'data-testid="privacy-nudge-locations"' in src
    assert 'to="/settings"' in src and 'data-testid="privacy-nudge-settings"' in src
    assert "FD-2026-09-09-24" in src and "FD-2026-09-09-27" in src
    assert 'role="note"' in src
    for context in ("invite", "leasee", "ledger"):
        assert f"{context}:" in src


def test_every_connected_user_invite_flow_shows_the_nudge_before_the_form_submits():
    staff = _read("components/onboarding/StaffStep.jsx")
    assert 'import PrivacyNudge from "../PrivacyNudge";' in staff
    assert staff.index('<PrivacyNudge context="invite"') < staff.index('<form onSubmit={submit}')

    leasee = _read("components/LeaseeGrantsPanel.jsx")
    assert 'import PrivacyNudge from "./PrivacyNudge";' in leasee
    assert leasee.index('data-testid="leasee-grant-form"') < leasee.index('<PrivacyNudge context="leasee"') < leasee.index('data-testid="leasee-grant-submit"')

    ledger = _read("components/HorseLedgerAccessPanel.jsx")
    assert 'import PrivacyNudge from "./PrivacyNudge";' in ledger
    assert ledger.index('data-testid="ledger-grant-form"') < ledger.index('<PrivacyNudge context="ledger"') < ledger.index('data-testid="ledger-grant-target"')
