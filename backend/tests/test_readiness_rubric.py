"""The readiness evaluation rubric (FD-2026-09-09-29): the rules, the line
items against the working tree, the committed report, and RF4's supersession.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import readiness_rubric as rubric  # noqa: E402
from core import rf4_feature_completion_certification as rf4  # noqa: E402

REPORT = ROOT / "docs" / "READINESS_EVALUATION_REPORT.md"
GUIDE = ROOT / "docs" / "READINESS_EVALUATION_RUBRIC.md"


def test_rubric_has_no_findings_against_the_working_tree():
    report = rubric.evaluate(ROOT)
    assert report["findings"] == [], report["findings"]
    assert report["rubric_valid"] is True
    assert report["item_count"] == len(rubric.LINE_ITEMS) >= 50
    assert report["counts"]["launch_ready"] >= 30
    # Honest by construction: gaps exist today, so the tree is not launch ready.
    assert report["launch_ready"] is False
    assert report["counts"]["not_ready"] >= 1 and report["counts"]["gated"] >= 1


def test_rubric_covers_every_area_and_every_rf_module():
    report = rubric.evaluate(ROOT)
    areas = {r["area"] for r in report["items"]}
    assert areas == set(rubric.AREAS)
    referenced = {p["reference"] for r in report["items"] for p in r["proofs"] if p["kind"] == rubric.KIND_MODULE}
    assert set(rubric.RF_MODULES) <= referenced


def test_rules_reject_unproven_claims_and_outline_less_gaps(tmp_path, monkeypatch):
    # The known-failure baseline only shrinks and has been empty since
    # FD-2026-09-14-02, so the test_not_in_baseline rule is proven against a
    # synthetic baseline that names a real, existing test.
    known = "backend/tests/test_readiness_rubric.py::test_committed_report_matches_the_rubric_and_names_every_gap"
    monkeypatch.setattr(rubric, "load_baseline_nodes", lambda root=ROOT: {known})
    items = (
        rubric.LineItem("no_test", rubric.AREAS[0], "claim", rubric.STATUS_LAUNCH_READY,
                        (rubric.D("docs/READINESS_EVALUATION_RUBRIC.md"),)),
        rubric.LineItem("missing_test", rubric.AREAS[0], "claim", rubric.STATUS_LAUNCH_READY,
                        (rubric.T("backend/tests/test_readiness_rubric.py::test_that_does_not_exist"),)),
        rubric.LineItem("baseline_test", rubric.AREAS[0], "claim", rubric.STATUS_LAUNCH_READY,
                        (rubric.T(known),)),
        rubric.LineItem("gap_without_outline", rubric.AREAS[0], "claim", rubric.STATUS_NOT_READY, ()),
        rubric.LineItem("ready_with_outline", rubric.AREAS[0], "claim", rubric.STATUS_LAUNCH_READY,
                        (rubric.T("backend/tests/test_readiness_rubric.py::"
                                  "test_rubric_has_no_findings_against_the_working_tree"),),
                        ("a step",)),
        rubric.LineItem("bad_decision", rubric.AREAS[0], "claim", rubric.STATUS_DEFERRED,
                        (rubric.FD("FD-1999-01-01-99"),), ("a step",)),
    )
    report = rubric.evaluate(ROOT, items)
    rules = {(f["item"], f["rule"]) for f in report["findings"]}
    assert ("no_test", "ready_needs_test") in rules
    assert ("missing_test", "test_exists") in rules
    assert ("baseline_test", "test_not_in_baseline") in rules
    assert ("gap_without_outline", "gap_needs_outline") in rules
    assert ("ready_with_outline", "ready_has_no_outline") in rules
    assert ("bad_decision", "decision_recorded") in rules
    assert ("(rubric)", "area_covered") in rules and ("(rubric)", "rf_module_referenced") in rules
    assert report["rubric_valid"] is False and report["launch_ready"] is False


def test_committed_report_matches_the_rubric_and_names_every_gap():
    report = rubric.evaluate(ROOT)
    rendered = rubric.render_markdown(report)
    assert REPORT.read_text(encoding="utf-8") == rendered, \
        "regenerate with backend/scripts/build_readiness_evaluation.py"
    for r in report["items"]:
        assert f"`{r['key']}`" in rendered
        if r["status"] != rubric.STATUS_LAUNCH_READY:
            assert r["outline"][0] in rendered
    assert "## What reaches launch-ready" in rendered
    assert "Launch ready overall: **not yet**" in rendered
    check = subprocess.run([sys.executable, "backend/scripts/build_readiness_evaluation.py", "--check"],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    assert check.returncode == 0, check.stdout + check.stderr


def test_rf4_is_marked_superseded_and_the_guide_says_so():
    assert rf4.SUPERSEDED_BY == "backend/core/readiness_rubric.py"
    assert rf4.SUPERSESSION_DECISION == rubric.DECISION
    report = rf4.build_rf4_certification()
    assert report["superseded_by"] == rf4.SUPERSEDED_BY
    guide = GUIDE.read_text(encoding="utf-8")
    for needle in ("supersedes RF4", "FD-2026-09-09-29", "at least as strict", "straightforward outline",
                   "known-failure baseline", "## 4. How to change the rubric", "does not approve launch"):
        assert needle in guide, needle
    decisions = (ROOT / "docs" / "FOUNDER_DECISIONS_2026-09-09.md").read_text(encoding="utf-8")
    assert "RF4 retired" in decisions or "RF4 is retired" in decisions
