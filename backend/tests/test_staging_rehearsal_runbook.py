"""Staging rehearsal runbook and evidence collector (cutover plan §3).

The pass criteria live in core/rehearsal_evidence.py; these tests pin them
against the cutover plan, exercise the evaluator and the renderer with fake
probe responses (no network), and prove no secret can reach the record.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import rehearsal_evidence as ev  # noqa: E402

RUNBOOK = ROOT / "docs" / "STAGING_REHEARSAL_RUNBOOK.md"
PLAN = ROOT / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md"

GOOD_READY = {
    "status": "ok", "service": "equinesync-api", "version": "5.0.0", "database": "connected",
    "config": {"jwt_configured": True, "cors_configured": True, "environment": "production"},
    "dependencies": {"stripe": True}, "indexes_ensured": True,
    "index_blocks_failed": [], "index_blocks_skipped": ["owner_digest"], "index_blocks_pending": [],
}


def test_ready_criteria_match_the_cutover_plan():
    plan = PLAN.read_text(encoding="utf-8")
    for needle in ("`/api/health/ready` returns 200", "`database: connected`", "`indexes_ensured: true`",
                   "`index_blocks_failed: []`", "startup complete: env=production db_ok=True indexes_ensured=True",
                   "Stripe catalog validated against env Price IDs (production)."):
        assert needle in plan, needle
    expected_keys = ["http_200", "database_connected", "indexes_ensured", "no_failed_index_blocks",
                     "production_environment", "jwt_and_cors_configured"]
    assert [k for k, _ in ev.READY_CHECKS] == expected_keys
    good = ev.evaluate_ready(200, GOOD_READY)
    assert good["passed"] is True and good["index_blocks_skipped"] == ["owner_digest"]
    degraded = ev.evaluate_ready(503, {**GOOD_READY, "status": "degraded", "index_blocks_failed": ["billing_dedup"]})
    assert degraded["passed"] is False
    assert degraded["checks"]["http_200"] is False and degraded["checks"]["no_failed_index_blocks"] is False
    dev = ev.evaluate_ready(200, {**GOOD_READY, "config": {**GOOD_READY["config"], "environment": "development"}})
    assert dev["checks"]["production_environment"] is False and dev["passed"] is False
    assert ev.evaluate_ready(0, None)["passed"] is False


def test_uat_account_check_reads_the_two_status_fields_and_can_be_skipped():
    me = ev.evaluate_me(200, {"role": "trainer", "dunning_status": "none", "facility_status": "active"})
    assert me["passed"] is True and me["skipped"] is False and me["role"] == "trainer"
    assert ev.evaluate_me(401, None)["passed"] is False
    missing = ev.evaluate_me(200, {"role": "trainer"})
    assert missing["checks"] == {"login_ok": True, "dunning_status_present": False, "facility_status_present": False}
    skipped = ev.evaluate_me(None, None)
    assert skipped["skipped"] is True and skipped["passed"] is False


def _fake_fetch(calls: List[Tuple[str, Optional[Dict[str, Any]]]]):
    def fetch(url: str, payload: Optional[Dict[str, Any]]):
        calls.append((url, payload))
        if url.endswith("/api/health/ready"):
            return 200, dict(GOOD_READY)
        if url.endswith("/api/auth/login"):
            assert payload == {"email": "uat@example.test", "password": "hunter2-not-in-record"}
            return 200, {"token": "tok_secret_value", "refresh_token": "rt_secret_value"}
        if url.endswith("/api/auth/me"):
            assert payload == {"__bearer__": "tok_secret_value"}
            return 200, {"id": "u1", "role": "trainer", "dunning_status": "none", "facility_status": "active"}
        raise AssertionError(url)
    return fetch


def test_collect_probes_read_only_and_the_record_carries_no_secret():
    calls: List[Tuple[str, Optional[Dict[str, Any]]]] = []
    probes = ev.collect(_fake_fetch(calls), api_base_url="https://staging.example/",
                        uat_email="uat@example.test", uat_password="hunter2-not-in-record")
    assert [u for u, _ in calls] == ["https://staging.example/api/health/ready",
                                     "https://staging.example/api/auth/login",
                                     "https://staging.example/api/auth/me"]
    record = ev.build_record(api_base_url="https://staging.example/", ready=probes["ready"], me=probes["me"],
                             release_head="abc123", operator="Rian", generated_at="2026-09-10T09:00:00+00:00")
    assert record["automated_passed"] is True and record["rehearsal_passed"] is False
    assert [s["key"] for s in record["manual_steps"]] == [k for k, _ in ev.MANUAL_STEPS]
    assert all(s["done"] is False for s in record["manual_steps"])
    blob = json.dumps(record) + ev.render_markdown(record)
    for secret in ("tok_secret_value", "rt_secret_value", "hunter2-not-in-record", "uat@example.test"):
        assert secret not in blob, secret
    md = ev.render_markdown(record)
    assert "| GET /api/health/ready returns 200 | PASS |" in md
    assert "| UAT login succeeds | PASS |" in md
    assert "Automated result: **PASS**" in md and "Rehearsal passed: **NOT YET**" in md
    assert "- [ ] `barn_id_audit`" in md and "- [ ] `trainer_uat_scenarios`" in md
    assert "Index blocks skipped: owner_digest" in md


def test_collect_without_credentials_skips_login_and_a_failed_login_fails_the_check():
    calls: List[Tuple[str, Optional[Dict[str, Any]]]] = []
    probes = ev.collect(_fake_fetch(calls), api_base_url="https://staging.example")
    assert [u for u, _ in calls] == ["https://staging.example/api/health/ready"]
    assert probes["me"]["skipped"] is True
    record = ev.build_record(api_base_url="https://staging.example", ready=probes["ready"], me=probes["me"])
    assert record["automated_passed"] is True  # skipped login does not fail the automated half
    assert "SKIPPED (no UAT credentials supplied)" in ev.render_markdown(record)

    def failing(url, payload):
        if url.endswith("/api/auth/login"):
            return 401, {"detail": "bad credentials"}
        return 200, dict(GOOD_READY)

    failed = ev.collect(failing, api_base_url="https://staging.example", uat_email="a@b.c", uat_password="x")
    assert failed["me"]["checks"]["login_ok"] is False and failed["me"]["skipped"] is False
    assert ev.build_record(api_base_url="x", ready=failed["ready"], me=failed["me"])["automated_passed"] is False


def test_runbook_names_every_step_the_collector_leaves_open_and_takes_no_credential_flags():
    text = RUNBOOK.read_text(encoding="utf-8")
    for key, _ in ev.MANUAL_STEPS:
        assert key in ("boot_log", "barn_id_audit", "launch_migrations_dry_run", "retention_dry_run",
                       "trainer_uat_scenarios", "rf19_rows"), key
    for needle in ("Financial Assurance Atlas project", "not `ESProd1`",
                   "Never point staging at the production cluster", "backend/scripts/rehearsal_evidence.py",
                   "REHEARSAL_UAT_EMAIL", "scripts/barn_id_null_vs_missing_audit.js",
                   "scripts/launch_migrations.py", '{"apply": false}', "FD-2026-09-09-33",
                   "never takes credentials as flags", "cutover plan §5"):
        assert needle in text, needle
    script = (BACKEND / "scripts" / "rehearsal_evidence.py").read_text(encoding="utf-8")
    assert "--password" not in script and "--email" not in script
    assert 'os.environ.get("REHEARSAL_UAT_PASSWORD")' in script
    assert "urlopen" in script and "insert_one" not in script and "update_one" not in script
