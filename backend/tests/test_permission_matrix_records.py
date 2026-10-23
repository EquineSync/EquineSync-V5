"""APG-01 permission matrix (records invariant): the D-02 / D-04 / D-05
reconciliation of the 77 D-08a routes, `docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv`,
must cover the code's inventories and keep the policy examples the companion
document states (Codex R-483-01 … 04). Records only: it reads the CSV, the
D-08a table and the two policy modules; it starts nothing."""
from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from core import audit_policy as ap
from core import privileged_session as ps

ROOT = Path(__file__).resolve().parents[2]
A = ROOT / "docs" / "admin_portal"
MATRIX = A / "APG-01_PERMISSION_MATRIX_D02_D05.csv"
TABLE = A / "decisions" / "founder_decisions_2026-10-18" / "audit_route_classifications_approved.csv"
ROLE = re.compile(r"\b(SA|PA|SUP|BA|AUD)\b")


@pytest.fixture(scope="module")
def rows():
    with MATRIX.open(encoding="utf-8", newline="") as fh:
        out = list(csv.DictReader(fh))
    assert out and len({(r["method"], r["path"]) for r in out}) == len(out), "unique method/path rows"
    return out


def _by(rows):
    return {(r["method"], r["path"]): r for r in rows}


def _exec(target: str) -> set:
    """The execution role set: the text before any parenthesised note; for an
    apply-only route (``dry run: …; apply: …``) the apply set."""
    head = target.split("(")[0]
    if "apply:" in head:
        head = head.split("apply:")[1]
    return set(ROLE.findall(head))


def test_matrix_covers_the_code_inventories_and_the_77_approved_rows(rows):
    keys = set(_by(rows))
    assert ap.ALL_CLASSIFIED <= keys, sorted(ap.ALL_CLASSIFIED - keys)
    assert (ps.STEP_UP_ACTIONS | ps.STEP_UP_ON_APPLY_ACTIONS) <= keys
    with TABLE.open(encoding="utf-8-sig", newline="") as fh:
        table = {(r["method"], r["path"]): r for r in csv.DictReader(fh)}
    assert len(table) == 77
    by = _by(rows)
    for key, t in table.items():
        assert key in by, key
        assert by[key]["permission_note_source"] == t["permission_gate_notes_for_matrix_reconciliation"].strip() \
            or by[key]["permission_note_source"].endswith(t["permission_gate_notes_for_matrix_reconciliation"].strip()), key
        assert by[key]["d08_audit_class"] == t["approved_audit_class"] + " (D-08a)", key


def test_critical_and_financial_policy_rows_are_super_admin_only_with_a_d05_procedure(rows):
    for r in rows:
        if r["d02_authority_class"] in ("critical_access_change", "critical_destructive", "critical_money_messaging_batch",
                                        "financial_policy", "cryptographic_custody"):
            assert _exec(r["d02_target_allowed"]) <= {"SA"}, (r["path"], r["d02_target_allowed"])
            assert r["d05_named_procedure"].startswith("yes"), r["path"]
    by = _by(rows)
    assert _exec(by[("POST", "/api/admin/retention/legal-holds")]["d02_target_allowed"]) == {"SA"}  # R-483-02


def test_money_and_financial_repair_rows_carry_d04_and_founder_only_execution(rows):
    by = _by(rows)
    for r in rows:
        if r["d02_authority_class"] in ("money_action", "financial_repair", "outside_router_financial_repair", "outside_router_platform_batch"):
            assert r["d04_execution_limit"] != "n/a", r["path"]
            assert "zero" in r["d04_execution_limit"] or "Founder" in r["d04_execution_limit"], r["path"]
    for path in ("/api/admin/billing/resync", "/api/admin/billing/subscriptions/{subscription_id}/resync",
                 "/api/admin/billing/payouts/backfill", "/api/admin/provider-invoices/run",
                 "/api/admin/billing/trainer-package-purchases/{purchase_id}/resync"):
        r = by[("POST", path)]
        assert _exec(r["d02_target_allowed"]) == {"SA"}, (path, r["d02_target_allowed"])  # R-483-01 / R-483-03
        assert "remove" in r["p01h_change_from_current"], path


def test_outside_router_rows_follow_d08b(rows):
    by = _by(rows)
    for path in ("/api/minor-contact-restrictions", "/api/minor-contact-restrictions/{restriction_id}/withdraw"):
        r = by[("POST", path)]
        assert "active guardian" in r["d02_target_allowed"] and "override" in r["d02_target_allowed"] and not _exec(r["d02_target_allowed"]), path
        assert "D-08b" in r["reconciliation"] and "SEPARATE_DOMAIN_REVIEW" not in r["d02_target_allowed"], path
    r = by[("PUT", "/api/pulse/visibility-policy")]
    assert "facility-manager" in r["d02_target_allowed"] and not _exec(r["d02_target_allowed"]), r["d02_target_allowed"]


def test_inventory_absence_is_recorded_as_a_coverage_gap_not_as_no_privilege(rows):
    for r in rows:
        key = (r["method"], r["path"])
        if key in ap.ALL_CLASSIFIED:
            continue
        platform_gated = bool(ROLE.findall(r["current_allowed"])) or "platform any" in r["current_allowed"] or "platform branch" in r["d08_audit_class"]
        if platform_gated:
            assert "not a privileged route" not in r["d08_audit_class"], (key, r["d08_audit_class"])  # R-483-04
            assert "F-PM-4" in r["d08_audit_class"] or "outside the P01-E wiring" in r["d08_audit_class"], key


def test_role_sets_are_normalised_and_change_descriptions_agree_with_the_sets(rows):
    for r in rows:
        cur, tgt, chg = r["current_allowed"], r["d02_target_allowed"], r["p01h_change_from_current"]
        c = set(ROLE.findall(cur.split("apply:")[1] if "apply:" in cur else cur)) if "platform any" not in cur else {"SA", "PA", "SUP", "BA", "AUD"}
        t = _exec(tgt)
        if c and t and not chg.startswith(("none", "as the list", "see")):
            for role in t - c:
                assert f"add" in chg and role in chg, (r["path"], chg)  # N-483-01
            for role in c - t:
                assert "remove" in chg and role in chg, (r["path"], chg)
            if c == t and "double gate" not in chg:
                assert chg.startswith("unchanged"), (r["path"], chg)
