"""core/rehearsal_evidence.py — staging rehearsal evidence (cutover plan §3).

The engineering-side half of the staging rehearsal against a restored copy
of production data. The founder holds the Atlas restore and the Render
configuration; this module holds the pass criteria as code and renders the
evidence record, so a rehearsal is judged the same way every time and the
record is written by the same tool that judged it.

The collector requests one readiness response and optionally a login followed
by ``/auth/me`` for the UAT-account check. The CLI uses GET for readiness/me
and POST for login. Readiness can make a server-side provider lookup when
configured; login can have authentication/session effects. These actions need
the run's explicit effect admission and are not a universally read-only probe.
No token, password, or connection string is written to the evidence record.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

POLICY_VERSION = "cutover-plan-3-2026-09-09"

# The pass criteria from docs/V5_PRODUCTION_CUTOVER_PLAN.md §3, as checks.
READY_CHECKS = (
    ("http_200", "GET /api/health/ready returns 200"),
    ("database_connected", "database: connected"),
    ("indexes_ensured", "indexes_ensured: true"),
    ("no_failed_index_blocks", "index_blocks_failed: []"),
    ("production_environment", "config.environment: production"),
    ("jwt_and_cors_configured", "config.jwt_configured and config.cors_configured"),
)

ME_CHECKS = (
    ("login_ok", "UAT login succeeds"),
    ("dunning_status_present", "/auth/me carries dunning_status"),
    ("facility_status_present", "/auth/me carries facility_status"),
)

# Steps the tool cannot run itself; the record lists them unchecked with the
# evidence each needs, so nothing is claimed that was not done.
MANUAL_STEPS = (
    ("boot_log", "Boot log line: startup complete: env=production db_ok=True indexes_ensured=True "
                 "index_blocks_failed=none, and: Stripe catalog validated against env Price IDs (production)."),
    ("barn_id_audit", "scripts/barn_id_null_vs_missing_audit.js run after boot: users explicit-null count "
                      "unchanged, audit_log missing count 0."),
    ("launch_migrations_dry_run", "backend/scripts/launch_migrations.py dry run against the copy, report saved "
                                  "(sizing per category, payroll signal)."),
    ("retention_dry_run", "POST /admin/retention/run {\"apply\": false} against the copy, run record saved."),
    ("trainer_uat_scenarios", "FD-2026-09-09-33 scenarios: assigned-horse training update, lesson schedule, "
                              "owner-visible training summary, unrelated-horse denial."),
    ("rf19_rows", "RF19 UAT rows executed with redacted evidence per the evidence privacy protocol."),
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def evaluate_ready(status_code: int, body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    body = body or {}
    config = body.get("config") or {}
    results = {
        "http_200": status_code == 200,
        "database_connected": body.get("database") == "connected",
        "indexes_ensured": body.get("indexes_ensured") is True,
        "no_failed_index_blocks": body.get("index_blocks_failed") == [],
        "production_environment": config.get("environment") == "production",
        "jwt_and_cors_configured": bool(config.get("jwt_configured")) and bool(config.get("cors_configured")),
    }
    return {
        "checks": results,
        "passed": all(results.values()),
        "status_code": status_code,
        "index_blocks_failed": list(body.get("index_blocks_failed") or []),
        "index_blocks_skipped": list(body.get("index_blocks_skipped") or []),
        "index_blocks_pending": list(body.get("index_blocks_pending") or []),
        "version": body.get("version"),
        "dependencies": body.get("dependencies") or {},
    }


def evaluate_me(login_status: Optional[int], me_body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    me_body = me_body or {}
    results = {
        "login_ok": login_status == 200,
        "dunning_status_present": "dunning_status" in me_body,
        "facility_status_present": "facility_status" in me_body,
    }
    return {
        "checks": results,
        "passed": all(results.values()),
        "skipped": login_status is None,
        "role": me_body.get("role"),
        "dunning_status": me_body.get("dunning_status"),
        "facility_status": me_body.get("facility_status"),
    }


def build_record(*, api_base_url: str, ready: Dict[str, Any], me: Dict[str, Any],
                 release_head: Optional[str] = None, operator: Optional[str] = None,
                 generated_at: Optional[str] = None) -> Dict[str, Any]:
    automated_passed = ready["passed"] and (me["passed"] or me["skipped"])
    return {
        "policy_version": POLICY_VERSION,
        "generated_at": generated_at or now_iso(),
        "api_base_url": api_base_url,
        "release_head": release_head,
        "operator": operator,
        "ready": ready,
        "uat_account": me,
        "manual_steps": [{"key": k, "description": d, "done": False, "evidence": ""} for k, d in MANUAL_STEPS],
        "automated_passed": automated_passed,
        # The rehearsal passes only when the manual steps are done too; the
        # record is written with them open so the reviewer closes each one.
        "rehearsal_passed": False,
    }


def _mark(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def render_markdown(record: Dict[str, Any]) -> str:
    ready = record["ready"]
    me = record["uat_account"]
    lines: List[str] = [
        "# Staging rehearsal evidence",
        "",
        f"Generated: {record['generated_at']}  ",
        f"API: {record['api_base_url']}  ",
        f"Release head: {record.get('release_head') or 'not recorded'}  ",
        f"Operator: {record.get('operator') or 'not recorded'}  ",
        f"Policy: {record['policy_version']}",
        "",
        "## Automated checks",
        "",
        "| Check | Result |",
        "| --- | --- |",
    ]
    for key, label in READY_CHECKS:
        lines.append(f"| {label} | {_mark(ready['checks'][key])} |")
    if me["skipped"]:
        lines.append("| UAT login and /auth/me | SKIPPED (no UAT credentials supplied) |")
    else:
        for key, label in ME_CHECKS:
            lines.append(f"| {label} | {_mark(me['checks'][key])} |")
    lines += [
        "",
        f"Index blocks failed: {', '.join(ready['index_blocks_failed']) or 'none'}  ",
        f"Index blocks skipped: {', '.join(ready['index_blocks_skipped']) or 'none'}  ",
        f"Index blocks pending: {', '.join(ready['index_blocks_pending']) or 'none'}  ",
        f"Service version: {ready.get('version') or 'unknown'}",
        "",
        f"Automated result: **{_mark(record['automated_passed'])}**",
        "",
        "## Manual steps (close each with its evidence reference)",
        "",
    ]
    for step in record["manual_steps"]:
        box = "x" if step["done"] else " "
        lines.append(f"- [{box}] `{step['key']}` — {step['description']}"
                     + (f" Evidence: {step['evidence']}" if step["evidence"] else ""))
    lines += [
        "",
        "## Result",
        "",
        f"Rehearsal passed: **{'YES' if record['rehearsal_passed'] else 'NOT YET'}** "
        "(set only when every automated check passes and every manual step is closed).",
        "",
        "No token, password, or connection string appears in this record.",
        "",
    ]
    return "\n".join(lines)


Fetch = Callable[[str, Optional[Dict[str, Any]]], tuple]


def collect(fetch: Fetch, *, api_base_url: str, uat_email: Optional[str] = None,
            uat_password: Optional[str] = None) -> Dict[str, Any]:
    """Run the probes through ``fetch(url, json_body) -> (status, body)``.
    Readiness and optional login/me requests can have server-side effects;
    their admission is the caller's responsibility. The login body is built
    here and never returned; only the /auth/me projection is kept."""
    base = api_base_url.rstrip("/")
    status, body = fetch(f"{base}/api/health/ready", None)
    ready = evaluate_ready(status, body if isinstance(body, dict) else None)
    if uat_email and uat_password:
        login_status, login_body = fetch(f"{base}/api/auth/login", {"email": uat_email, "password": uat_password})
        me_status, me_body = None, None
        # routes/auth.py returns {"token", "refresh_token", ...}; accept the
        # OAuth-style key too so a future rename does not silently skip /auth/me.
        token = None
        if isinstance(login_body, dict):
            token = login_body.get("token") or login_body.get("access_token")
        if login_status == 200 and token:
            me_status, me_body = fetch(f"{base}/api/auth/me", {"__bearer__": token})
        # A failed login fails on its own status; a failed /auth/me after a
        # good login fails on the /auth/me status.
        outcome = login_status if login_status != 200 else (me_status or 0)
        me = evaluate_me(outcome, me_body if isinstance(me_body, dict) else None)
    else:
        me = evaluate_me(None, None)
    return {"ready": ready, "me": me}
