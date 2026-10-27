"""The pilot-close scorecard (FF-45-R006), behind PROVIDER_FEATURES=pilot_scorecard.

Founder decisions 27 Oct 2026 (FOUNDER_ROW_DECISIONS A12 = B11): a read-only,
admin-only scorecard over the FD-2026-09-20-19 close-of-pilot criteria, built
now; ongoing customer-success metrics come after the pilot.

One row per criterion, each with where its evidence comes from:

* hard-launch blockers: open pilot support tickets (status not resolved),
  sorted by the FD-2026-09-20-19 classifier already in
  core/rf19_staging_uat_evidence_capture.classify_pilot_finding into blocker,
  review (for the founder) and non-blocking; the scorecard lists ids,
  subjects, severity and category, never the ticket bodies;
* every RF19 journey passed with evidence: the RF19 evidence report's UAT rows;
* production observability operating, and pilot users completing real
  workflows: no honest in-app signal exists, so these say "manual" and what
  evidence the founder looks for;
* the founder's pilot-close decision: always the founder's, never inferred.

The overall verdict is at best "ready for founder review"; the scorecard
never says the pilot is closed. It reads and writes nothing else.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

from core import provider_features
from core import rf19_staging_uat_evidence_capture as rf19

FEATURE = "pilot_scorecard"
VIEWER_ROLES = ("super_admin", "platform_admin")
TICKET_LIMIT = 2000
_TICKET_FIELDS = {"_id": 0, "id": 1, "subject": 1, "description": 1, "severity": 1, "category": 1, "status": 1,
                  "created_at": 1}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _ticket(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "subject", "severity", "category", "status", "created_at")}


async def _findings(db) -> Dict[str, Any]:
    rows = await db.support_tickets.find({"status": {"$ne": "resolved"}}, _TICKET_FIELDS) \
        .sort("created_at", -1).to_list(TICKET_LIMIT + 1)
    truncated = len(rows) > TICKET_LIMIT
    by: Dict[str, List[Dict[str, Any]]] = {"blocker": [], "review": [], "non_blocking": []}
    for row in rows[:TICKET_LIMIT]:
        text = f"{row.get('subject') or ''} {row.get('description') or ''}"
        by[rf19.classify_pilot_finding(text)].append(_ticket(row))
    return {"counts": {k: len(v) for k, v in by.items()}, "blocker": by["blocker"], "review": by["review"],
            "truncated": truncated}


def _journeys() -> Dict[str, Any]:
    try:
        report = rf19.build_rf19_staging_uat_evidence_capture()
    except Exception as exc:   # the report reads repository documents; a missing one is shown, not hidden
        return {"available": False, "reason": type(exc).__name__, "rows": [], "passed": 0, "total": 0}
    rows = [{k: r.get(k) for k in ("key", "area", "status", "blocker")} for r in report.get("uat_rows") or []]
    passed = sum(1 for r in rows if r.get("status") == "ready")
    return {"available": True, "overall_status": report.get("overall_status"), "rows": rows,
            "passed": passed, "total": len(rows)}


async def build(db) -> Dict[str, Any]:
    criteria = rf19.CLOSE_OF_PILOT_CRITERIA
    findings = await _findings(db)
    journeys = _journeys()
    blockers_open = findings["counts"]["blocker"]
    journeys_met = journeys["available"] and journeys["total"] > 0 and journeys["passed"] == journeys["total"]
    rows = [
        {"key": "hard_launch_blockers", "criterion": "No open hard-launch blocker",
         "status": "not_met" if blockers_open else ("review" if findings["counts"]["review"] else "met"),
         "evidence": f"{blockers_open} open pilot ticket(s) classified as blockers, "
                     f"{findings['counts']['review']} for founder review",
         "classes": list(criteria.get("hard_launch_blockers", ()))},
        {"key": "rf19_journeys", "criterion": "Every RF19 journey passed with evidence",
         "status": "met" if journeys_met else ("unavailable" if not journeys["available"] else "not_met"),
         "evidence": (f"{journeys['passed']} of {journeys['total']} journeys ready" if journeys["available"]
                      else "the RF19 evidence report could not be read")},
        {"key": "observability", "criterion": "Production observability operating", "status": "manual",
         "evidence": "Not measured in the app: the founder checks error reporting, uptime and alerting."},
        {"key": "real_workflows", "criterion": "Pilot users completing real workflows", "status": "manual",
         "evidence": "Not measured in the app: ongoing customer-success metrics come after the pilot (A12)."},
        {"key": "founder_decision", "criterion": "An explicit founder pilot-close decision", "status": "founder",
         "evidence": "The founder decides; the app does not record or infer it."},
    ]
    ready = all(r["status"] in ("met", "manual", "founder") for r in rows)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "verdict": "ready_for_founder_review" if ready else "not_ready",
        "rows": rows,
        "findings": findings,
        "journeys": journeys,
        "non_blocking_classes": list(criteria.get("non_blocking", ())),
        "not_pilot_close_blockers": list(criteria.get("not_pilot_close_blockers", ())),
    }
