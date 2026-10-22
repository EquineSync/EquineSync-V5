"""tests/test_horse_ledger_1h.py - HorseOps-1H mobile field readiness.

1H is a frontend-first hardening phase. These tests pin the source-level
contracts that matter most for review: local drafts are field-only, mobile
drawers keep safe action areas, and the admin horse directory remains
summary-only while gaining mobile cards.
"""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _without_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//.*", "", src)


def test_horseops_draft_helper_is_local_field_only():
    src = _read("frontend/src/lib/horseOpsDrafts.js")
    assert "localStorage" in src
    assert "equinesync:horseops:draft:v1" in src
    assert "token" not in src.lower()
    assert "authorization" not in src.lower()
    assert "cookie" not in src.lower()
    assert "password" not in src.lower()


def test_staff_daily_check_uses_authorized_private_recovery_before_queue_handoff():
    src = _read("frontend/src/pages/CareLedgerTab.jsx")
    assert 'adapter: "care_daily_check"' in src
    assert "subjectId: horseId" in src and "sourceVersion:" in src
    assert "await recovery.preserve(" in src
    assert "submission: command" in src
    assert "await recovery.complete()" in src
    assert "<RecoveryStatus recovery={recovery}" in src
    assert "saveHorseOpsDraft" not in src and "clearHorseOpsDraft" not in src


def test_owner_request_uses_private_recovery_and_reconciles_unknown_submission():
    src = _read("frontend/src/pages/OwnerCareLedger.jsx")
    assert 'adapter: "owner_request"' in src
    assert "subjectId: horseId" in src
    assert "await recovery.preserve(" in src
    assert "await recovery.complete()" in src
    assert "owner-service-requests/create-receipts/" in src
    assert "<RecoveryStatus recovery={recovery}" in src
    assert "saveHorseOpsDraft" not in src and "clearHorseOpsDraft" not in src


def test_mobile_drawers_have_safe_height_sticky_actions_and_tap_targets():
    care_src = _read("frontend/src/pages/CareLedgerTab.jsx")
    owner_src = _read("frontend/src/pages/OwnerCareLedger.jsx")
    admin_src = _read("frontend/src/pages/admin/AdminHorses.jsx")
    for src in (care_src, owner_src, admin_src):
        assert "max-h-dvh" in src
        assert "env(safe-area-inset-bottom)" in src
        assert "min-h-11" in src


def test_admin_horse_directory_has_mobile_cards_and_keeps_desktop_table():
    src = _read("frontend/src/pages/admin/AdminHorses.jsx")
    assert 'data-testid="admin-horses-mobile-cards"' in src
    assert "admin-horses-card-" in src
    assert 'className="hidden md:table w-full text-[13px]"' in src
    assert "summary-only drawer" in src


def test_owner_surface_source_does_not_render_private_ledger_terms():
    from core.source_boundary_checks import own_request_note_is_bounded
    original = _without_comments(_read("frontend/src/pages/OwnerCareLedger.jsx"))
    assert own_request_note_is_bounded(original)  # FD-28: only the returned own-request note
    src = original.lower()
    forbidden = [
        "source_check_id",
        "staff notes",
        "raw check",
        "audit_log",
        "alert internals",
        "triggers",
    ]
    for token in forbidden:
        assert token not in src


def test_admin_horses_uses_approved_palette_only():
    src = _read("frontend/src/pages/admin/AdminHorses.jsx")
    forbidden = re.compile(
        r"\b(?:bg|text|border)-(?:red|amber|green|yellow|blue|indigo|violet|"
        r"purple|pink|rose|teal|cyan|emerald|lime|orange|sky|fuchsia)-\d+"
    )
    assert not forbidden.search(src)
