"""The pilot-close scorecard (FF-45-R006), behind PROVIDER_FEATURES=pilot_scorecard.

Founder decisions 27 Oct 2026 (FOUNDER_ROW_DECISIONS A12 = B11): a read-only,
admin-only scorecard over the FD-2026-09-20-19 close-of-pilot criteria, built
now; ongoing customer-success metrics come after the pilot.

One row per criterion, each with where its evidence comes from:

* hard-launch blockers: every open in-app support ticket (status not
  resolved, any barn or source), sorted by the FD-2026-09-20-19 classifier in
  core/rf19_staging_uat_evidence_capture.classify_pilot_finding into blocker,
  review and non-blocking, with a high or urgent ticket never left as
  non-blocking. All three lists are shown (subjects, severity, category, never
  the bodies). The classifier is a triage aid and tickets are not the only
  channel, so this row is "not_met" while a blocker is open and otherwise
  "review": the app never says no blocker is open;
* every RF19 journey passed with evidence: the RF19 evidence report. Its rows
  are ready for founder acceptance at best, so this row is "founder" when the
  report is ready for founder UAT review and every journey is ready, else
  "not_met";
* production observability operating, and pilot users completing real
  workflows: no honest in-app signal exists, so these say "manual" and what
  evidence the founder looks for;
* the founder's pilot-close decision: always the founder's, never inferred.

The overall verdict is "not_ready" while any row is not met, else "ready for
founder review" with the checks the founder still has to make listed; the
scorecard never says the pilot is closed. It writes nothing but its own audit
row (in the route).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

from core import provider_features
from core import rf19_staging_uat_evidence_capture as rf19

FEATURE = "pilot_scorecard"
VIEWER_ROLES = ("super_admin", "platform_admin")
TICKET_LIMIT = 2000
URGENT = ("high", "urgent")
_TICKET_FIELDS = {"_id": 1, "subject": 1, "description": 1, "severity": 1, "category": 1, "status": 1, "created_at": 1}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _ticket(row: Dict[str, Any]) -> Dict[str, Any]:
    """The route turns ``_id`` into the support tab's admin_ref and scrubs the subject."""
    return {k: row.get(k) for k in ("_id", "subject", "severity", "category", "status", "created_at")}


def _bucket(row: Dict[str, Any]) -> str:
    verdict = rf19.classify_pilot_finding(f"{row.get('subject') or ''} {row.get('description') or ''}")
    if verdict == "non_blocking" and str(row.get("severity") or "").strip().lower() in URGENT:
        return "review"   # a keyword match never downgrades an urgent report
    return verdict


async def _findings(db) -> Dict[str, Any]:
    rows = await db.support_tickets.find({"status": {"$ne": "resolved"}}, _TICKET_FIELDS) \
        .sort("created_at", -1).to_list(TICKET_LIMIT + 1)
    truncated = len(rows) > TICKET_LIMIT
    by: Dict[str, List[Dict[str, Any]]] = {"blocker": [], "review": [], "non_blocking": []}
    for row in rows[:TICKET_LIMIT]:
        by[_bucket(row)].append(_ticket(row))
    return {"counts": {k: len(v) for k, v in by.items()}, **by, "truncated": truncated}


def _journeys() -> Dict[str, Any]:
    try:
        report = rf19.build_rf19_staging_uat_evidence_capture()
    except Exception as exc:   # the report reads repository documents; a failure is shown, not hidden
        return {"available": False, "reason": type(exc).__name__, "overall_status": None, "rows": [],
                "ready": 0, "total": 0}
    rows = [{k: r.get(k) for k in ("key", "area", "status", "blocker")} for r in report.get("uat_rows") or []]
    return {"available": True, "overall_status": report.get("overall_status"), "rows": rows,
            "ready": sum(1 for r in rows if r.get("status") == "ready"), "total": len(rows)}


def _blocker_row(findings: Dict[str, Any], criteria: Dict[str, Any]) -> Dict[str, Any]:
    counts = findings["counts"]
    open_total = sum(counts.values())
    if counts["blocker"]:
        status, evidence = "not_met", f"{counts['blocker']} open ticket(s) classified as hard-launch blockers"
    elif not open_total and not findings["truncated"]:
        status, evidence = "review", ("No open in-app support tickets are recorded; reports made by email, "
                                      "phone or in person are not here. The founder confirms none is open.")
    else:
        status = "review"
        evidence = (f"{counts['review']} ticket(s) for founder review and {counts['non_blocking']} classified "
                    "non-blocking by keyword; the founder confirms none is a blocker")
    if findings["truncated"]:
        evidence += f"; only the newest {TICKET_LIMIT} open tickets were read, older ones were not"
    return {"key": "hard_launch_blockers", "criterion": "No open hard-launch blocker", "status": status,
            "evidence": evidence, "classes": list(criteria.get("hard_launch_blockers", ()))}


def _journey_row(journeys: Dict[str, Any]) -> Dict[str, Any]:
    ready = (journeys["available"] and journeys["overall_status"] == "ready_for_founder_uat_review"
             and journeys["total"] > 0 and journeys["ready"] == journeys["total"])
    if not journeys["available"]:
        evidence = "the RF19 evidence report could not be read"
    else:
        evidence = (f"{journeys['ready']} of {journeys['total']} journeys ready; report status "
                    f"{journeys['overall_status']}" + ("; the founder accepts each at the close-of-pilot review"
                                                       if ready else ""))
    return {"key": "rf19_journeys", "criterion": "Every RF19 journey passed with evidence",
            "status": "founder" if ready else "not_met", "evidence": evidence}


async def build(db) -> Dict[str, Any]:
    criteria = rf19.CLOSE_OF_PILOT_CRITERIA
    findings = await _findings(db)
    journeys = _journeys()
    rows = [
        _blocker_row(findings, criteria),
        _journey_row(journeys),
        {"key": "observability", "criterion": "Production observability operating", "status": "manual",
         "evidence": "Not measured in the app: the founder checks error reporting, uptime and alerting."},
        {"key": "real_workflows", "criterion": "Pilot users completing real workflows", "status": "manual",
         "evidence": "Not measured in the app: ongoing customer-success metrics come after the pilot (A12)."},
        {"key": "founder_decision", "criterion": "An explicit founder pilot-close decision", "status": "founder",
         "evidence": "The founder decides; the app does not record or infer it."},
    ]
    not_met = [r["key"] for r in rows if r["status"] == "not_met"]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "verdict": "not_ready" if not_met else "ready_for_founder_review",
        "not_met": not_met,
        "founder_checks": [r["key"] for r in rows if r["status"] in ("review", "manual", "founder")],
        "rows": rows,
        "findings": findings,
        "journeys": journeys,
        "non_blocking_classes": list(criteria.get("non_blocking", ())),
        "not_pilot_close_blockers": list(criteria.get("not_pilot_close_blockers", ())),
    }
