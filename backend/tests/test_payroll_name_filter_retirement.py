"""FD-25: the admin payroll staff-name filter retires itself once an applied
staff-identity backfill verifies that no time-clock row is name-only.

core/launch_migrations.py records ``payroll_name_filter_retirement_ready`` in
``launch_signals`` on an applied run; routes/backlog.py's payroll export reads
it on every call. Fake-DB harness from test_launch_migrations (no mocked
Motor calls).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_launch_migrations import NOW, _DB, _legacy, _seed_staff  # noqa: E402

from core import launch_migrations as lm  # noqa: E402
from routes.backlog import build_router as build_backlog_router  # noqa: E402

MANAGER = {"id": "mgr-1", "barn_id": "barn-1", "role": "admin", "full_name": "Morgan Manager"}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _client(db: _DB, user: Dict[str, Any] = MANAGER) -> TestClient:
    async def get_current_user():
        return dict(user)

    counter = {"n": 0}

    def new_id():
        counter["n"] += 1
        return f"new-{counter['n']}"

    app = FastAPI()
    app.include_router(build_backlog_router(db=db, get_current_user=get_current_user, new_id=new_id), prefix="/api")
    return TestClient(app)


def _seeded() -> _DB:
    db = _DB()
    _seed_staff(db)
    db.time_clock_entries.rows += [
        _legacy("tc", id="tc-1", staff_name="Sam Groom", clock_in="2026-09-01T08:00:00+00:00",
                clock_out="2026-09-01T16:00:00+00:00", break_minutes=30),
        # "Pat Groom" matches two same-barn staff rows, so it stays name-only.
        _legacy("tc", id="tc-2", staff_name="Pat Groom", clock_in="2026-09-02T08:00:00+00:00",
                clock_out="2026-09-02T12:00:00+00:00", break_minutes=0),
    ]
    return db


def _export(db: _DB, **filters):
    return _client(db).post("/api/staff-portal/payroll-export", json=filters)


def _run(db: _DB, *, dry_run: bool):
    return asyncio.run(lm.run(db, ["staff_identity"], dry_run=dry_run, now=NOW))


def _retired(db: _DB) -> bool:
    return asyncio.run(lm.payroll_name_filter_retired(db))


def test_name_filter_stays_until_an_applied_backfill_verifies_no_name_only_rows(_quiet_audit):
    db = _seeded()

    # Before any run: legacy filter applies and the manifest says so.
    before = _export(db, staff_name="sam groom")
    assert before.status_code == 200
    assert before.json()["row_count"] == 1 and before.json()["rows"][0]["entry_id"] == "tc-1"
    assert before.json()["filters"]["staff_name_filter"] == "legacy_until_backfill_verified"
    assert _retired(db) is False

    # A dry run projects the signal but records nothing.
    dry = _run(db, dry_run=True)
    assert dry["payroll_name_filter_retirement_ready"] is False
    assert db.launch_signals.rows == [] and "launch_signals" not in db.written

    # An applied run with a name-only row left records False: still legacy.
    applied = _run(db, dry_run=False)
    assert applied["payroll_name_filter_retirement_ready"] is False
    assert db.launch_signals.rows == [{
        "key": "payroll_name_filter_retirement_ready", "value": False, "verified_at": lm.iso(NOW),
        "detail": {"time_clock_name_only": 1},
    }]
    assert _retired(db) is False
    assert _export(db, staff_name="Pat Groom").status_code == 200
    assert [c["action"] for c in _quiet_audit if c["action"] == "launch_migration.signal_recorded"] == [
        "launch_migration.signal_recorded"]
    signal_audit = next(c for c in _quiet_audit if c["action"] == "launch_migration.signal_recorded")
    assert signal_audit["metadata"] == {"value": False, "verified_at": lm.iso(NOW), "time_clock_name_only": 1}


def test_name_filter_is_refused_after_verification_and_staff_user_id_is_the_selector(_quiet_audit):
    db = _seeded()
    # Resolve the ambiguity: one Pat Groom in the barn, so every row resolves.
    db.users.rows[:] = [u for u in db.users.rows if u["id"] != "groom-3"]

    applied = _run(db, dry_run=False)
    assert applied["payroll_name_filter_retirement_ready"] is True
    assert applied["reports"]["staff_identity"]["by_collection"]["time_clock_entries"] == {
        "scanned": 2, "backfilled": 2, "unresolved": 0}
    assert db.launch_signals.rows[0]["value"] is True and len(db.launch_signals.rows) == 1
    assert _retired(db) is True

    refused = _export(db, staff_name="Sam Groom")
    assert refused.status_code == 410
    assert "FD-2026-09-09-25" in refused.json()["detail"] and "staff_user_id" in refused.json()["detail"]
    assert not any(e["action"] == "payroll_export_requested" for e in db.backlog_audit_events.rows)

    by_id = _export(db, staff_user_id="groom-1")
    assert by_id.status_code == 200
    assert by_id.json()["row_count"] == 1 and by_id.json()["rows"][0]["entry_id"] == "tc-1"
    assert by_id.json()["filters"] == {
        "start_date": None, "end_date": None, "staff_user_id": "groom-1", "staff_name": None,
        "staff_name_filter": "retired"}
    everyone = _export(db)
    assert everyone.status_code == 200 and everyone.json()["row_count"] == 2
    assert everyone.json()["total_hours"] == 11.5


def test_a_later_applied_run_that_finds_new_name_only_rows_reopens_the_filter(_quiet_audit):
    db = _seeded()
    db.users.rows[:] = [u for u in db.users.rows if u["id"] != "groom-3"]
    _run(db, dry_run=False)
    assert _retired(db) is True

    db.time_clock_entries.rows.append(_legacy("tc", id="tc-3", staff_name="Nobody Known",
                                              clock_in="2026-09-03T08:00:00+00:00"))
    reopened = _run(db, dry_run=False)
    assert reopened["payroll_name_filter_retirement_ready"] is False
    assert len(db.launch_signals.rows) == 1 and db.launch_signals.rows[0]["value"] is False
    assert _retired(db) is False
    again = _export(db, staff_name="Nobody Known")
    assert again.status_code == 200 and again.json()["row_count"] == 1
    assert again.json()["filters"]["staff_name_filter"] == "legacy_until_backfill_verified"


def test_signal_helpers_and_the_docs_describe_the_gate():
    db = _DB()
    assert asyncio.run(lm.signal_value(db, lm.PAYROLL_NAME_FILTER_SIGNAL)) is None
    asyncio.run(lm.record_signal(db, "other_signal", True, now=NOW))
    assert asyncio.run(lm.signal_value(db, "other_signal")) is True
    assert asyncio.run(lm.payroll_name_filter_retired(db)) is False
    assert lm.LAUNCH_SIGNALS_COLLECTION == "launch_signals"

    doc = (ROOT / "docs" / "LAUNCH_MIGRATIONS.md").read_text(encoding="utf-8")
    for needle in ("`launch_signals`", "launch_migration.signal_recorded", "legacy_until_backfill_verified",
                   "refused with 410", "reopens the filter"):
        assert needle in doc, needle
    backlog = (BACKEND / "routes" / "backlog.py").read_text(encoding="utf-8")
    assert "launch_migrations.payroll_name_filter_retired(db)" in backlog
    assert "FD-2026-09-09-25" in backlog
