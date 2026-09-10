"""The eight proof rows the 9 Sep register did not cover: seven closed
(FD-2026-09-09-27 to -33; six by founder decision on 10 Sep, FD-32 by the
accepted default), one (RF19) open by design until the rehearsal captures
evidence.

Pins the proof modules and docs/FOUNDER_DECISIONS_2026-09-09.md against each
other so neither can drift.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import rf4_feature_completion_certification as rf4  # noqa: E402
from core import rf5_web_enrollment_account_health as rf5  # noqa: E402
from core import rf7_owner_client_portal_hardening as rf7  # noqa: E402
from core import rf9_trainer_operating_center as rf9  # noqa: E402
from core import rf10_service_provider_care_partner as rf10  # noqa: E402
from core import rf14_documents_signatures_storage_consolidation as rf14  # noqa: E402
from core import rf19_staging_uat_evidence_capture as rf19  # noqa: E402

DECISIONS = ROOT / "docs" / "FOUNDER_DECISIONS_2026-09-09.md"

CLOSED = {
    "FD-2026-09-09-27": (rf10.FOUNDER_DECISIONS, "Decide provider grant authority."),
    "FD-2026-09-09-28": (rf14.FOUNDER_DECISIONS, "Confirm provider/trainer document scope."),
    "FD-2026-09-09-29": (rf4.FOUNDER_DECISIONS, "Accept RF4 classifications as the current feature truth for review."),
    "FD-2026-09-09-30": (rf5.FOUNDER_DECISIONS, "Accept the first public enrollment path order and labels."),
    "FD-2026-09-09-31": (rf5.FOUNDER_DECISIONS, "Accept admin account-health inventory as RF5 opening evidence only."),
    "FD-2026-09-09-32": (rf7.FOUNDER_DECISIONS, "Accept the legacy concierge service request workflow for staff/admin "
                                                "preview users while horse owners submit through owner-care-ledger "
                                                "requests."),
    "FD-2026-09-09-33": (rf9.FOUNDER_DECISIONS, "Decide first-client trainer UAT scenarios."),
}


def _row(rows: List[Dict[str, str]], decision: str) -> Dict[str, str]:
    return next(r for r in rows if r["decision"] == decision)


def test_seven_rows_are_decided_and_cite_their_fd_ids():
    for fd_id, (rows, decision) in CLOSED.items():
        row = _row(rows, decision)
        assert fd_id in row["notes"], fd_id
        if fd_id == "FD-2026-09-09-32":
            assert row["status"] == "decided 2026-09-09", fd_id
            assert "Accepted by proceeding with the recommended default on 9 Sep 2026" in row["notes"], fd_id
        else:
            assert row["status"] == "decided 2026-09-10", (fd_id, row["status"])
            assert "Founder decision, 10 Sep 2026" in row["notes"], fd_id
            assert "Accepted by proceeding" not in row["notes"], fd_id


def test_revised_decisions_carry_their_substance():
    ledger = _row(rf10.FOUNDER_DECISIONS, "Decide provider grant authority.")["notes"]
    for needle in ("owners and trainers grant", "listed for sale or lease", "redact", "no user may remove or hide",
                   "foundering", "Barn owners and barn managers may also grant", "remove any party",
                   "not retroactive", "state the reason", "transfer of care"):
        assert needle in ledger, needle
    owner = _row(rf14.FOUNDER_DECISIONS, "Confirm provider/trainer document scope.")["notes"]
    assert "owner always has access to every document, event, and item" in owner
    rubric = _row(rf4.FOUNDER_DECISIONS, "Accept RF4 classifications as the current feature truth for review.")["notes"]
    assert "RF4 is retired" in rubric and "straightforward outline" in rubric
    signup = _row(rf5.FOUNDER_DECISIONS, "Accept the first public enrollment path order and labels.")["notes"]
    for needle in ("Horse Trainer with Rider Lesson Program", "Equine Facility Owner", "Bodyworker",
                   "Prospective Horse Owner", "Parent / Guardian of Rider", "limited-trial posture",
                   "facility point of contact"):
        assert needle in signup, needle
    admin = _row(rf5.FOUNDER_DECISIONS, "Accept admin account-health inventory as RF5 opening evidence only.")["notes"]
    assert "'Admin' means an EquineSync employee" in admin and "'Barn Admin' means a client" in admin
    uat = _row(rf9.FOUNDER_DECISIONS, "Decide first-client trainer UAT scenarios.")["notes"]
    assert "four required scenarios" in uat and "required manual UAT step" in uat


def test_rf19_acceptance_stays_open_until_the_rehearsal_captures_evidence():
    row = _row(list(rf19.FOUNDER_DECISION_ROWS),
               "Accept, fail, defer, or rerun each RF19 UAT row after evidence is captured.")
    assert row["status"] == "requires founder review"
    assert "acceptance depends on staging rehearsal evidence capture and Founder review" in row["notes"]
    assert "STAGING_REHEARSAL_RUNBOOK" in row["notes"]


def test_no_other_founder_review_rows_remain_in_the_seven_modules():
    remaining = []
    for module in (rf4, rf5, rf7, rf9, rf10, rf14):
        for row in module.FOUNDER_DECISIONS:
            if row["status"] == "requires founder review":
                remaining.append((module.__name__, row["decision"]))
    assert remaining == []
    # RF19 keeps the founder-action rows (roster reset, redaction rules) and
    # the acceptance row; nothing else.
    open_rf19 = [r["decision"] for r in rf19.FOUNDER_DECISION_ROWS if r["status"].startswith("requires founder")]
    assert open_rf19 == [
        "Reset/seed or correct the official online UAT account roster.",
        "Confirm evidence redaction and storage rules.",
        "Accept, fail, defer, or rerun each RF19 UAT row after evidence is captured.",
    ]


def test_decisions_doc_records_the_closures_and_the_open_row():
    text = DECISIONS.read_text(encoding="utf-8")
    assert "## Proof rows closed 9 to 10 Sep" in text
    assert "## Proof rows this set does not cover" not in text
    for fd_id in CLOSED:
        assert re.search(rf"^\| {fd_id} \|", text, re.M), fd_id
    assert "Still open by design: RF19" in text
    for needle in ("Horse-ledger access grants", "foundering", "Owner always sees everything about their horse",
                   "RF4 retired", "Horse Trainer with Rider Lesson Program", "Equine Facility Manager",
                   "\"Barn Admin\" means a client facility administrator", "four required scenarios",
                   "Rider and guardian public sign-up (FD-30, founder ruling 10 Sep)", "Build order (founder approval 10 Sep)",
                   "docs/STAGING_REHEARSAL_RUNBOOK.md"):
        assert needle in text, needle


def test_next_actions_no_longer_ask_the_founder_for_the_decided_items():
    rf10_src = (BACKEND / "core" / "rf10_service_provider_care_partner.py").read_text(encoding="utf-8")
    rf14_src = (BACKEND / "core" / "rf14_documents_signatures_storage_consolidation.py").read_text(encoding="utf-8")
    assert "Founder should decide grant authority" not in rf10_src
    assert "Founder should accept provider/trainer document visibility" not in rf14_src
    assert "revised 10 Sep" in rf10_src and "revised 10 Sep" in rf14_src
