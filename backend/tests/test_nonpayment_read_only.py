"""FF-35-R006 (founder, C37, 2 Nov 2026 12:30Z): from day 14 past due a barn is read-only (no new records
or edits; reads and exports stay), replacing the day-60 block entirely. Emails and the reinstatement fee
are unchanged. Behind FINANCE_FEATURES=nonpayment_read_only; with it off, dunning is exactly as before.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from core import dunning
from core.tenancy import make_require_active_facility
from tests.test_dunning_engine import _FakeDB, _FakeStripeClient, _sub_row

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _db(**sub):
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(dunning_stage=dunning.STAGE_WARNING, dunning_started_at=START.isoformat(), **sub))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})
    return db


def _sync(db, days):
    return asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                                  now=START + timedelta(days=days)))


def test_read_only_from_day_14_replaces_the_day_60_block(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient([]))
    db = _db()
    _sync(db, 13)
    assert not db.barns.rows[0].get("dunning_read_only")
    _sync(db, 14)  # still the warning stage: read-only is tracked on its own
    barn, sub = db.barns.rows[0], db.subscriptions.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_stage"], sub["dunning_read_only"]) == (True, dunning.STAGE_WARNING, True)
    _sync(db, 61)
    barn = db.barns.rows[0]
    assert (barn["dunning_stage"], barn["dunning_restricted"], barn["dunning_read_only"]) == (dunning.STAGE_RESTRICTED, False, True)
    # Paid: both lift.
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active", now=START + timedelta(days=62)))
    barn = db.barns.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_restricted"], barn["dunning_stage"]) == (False, False, dunning.STAGE_NONE)


def test_switched_off_dunning_is_unchanged(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient([]))
    db = _db()
    _sync(db, 20)
    assert not db.barns.rows[0].get("dunning_read_only")
    _sync(db, 61)
    assert db.barns.rows[0]["dunning_restricted"] is True


def _client(user: Dict[str, Any], barn: Dict[str, Any]):
    db = _FakeDB()
    db.barns.rows.append(barn)

    async def get_current_user():
        return dict(user)
    gate = make_require_active_facility(db, get_current_user)
    app = FastAPI()

    @app.get("/api/records")
    async def read(_user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/records")
    async def write(_user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/reports/families/{family}/export")
    async def export(family: str, _user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/staff-portal/payroll-export")
    async def payroll_export(_user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/export-settings")
    async def export_settings(_user=Depends(gate)):
        return {"ok": True}
    return TestClient(app)


STAFF = {"id": "u1", "role": "barn_manager", "barn_id": "barn-1"}


def test_a_read_only_barn_reads_and_exports_but_writes_nothing(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert client.get("/api/records").status_code == 200
    refused = client.post("/api/records")
    assert refused.status_code == 403 and "read-only" in refused.json()["detail"]
    assert client.post("/api/reports/families/billing/export").status_code == 200
    assert client.post("/api/staff-portal/payroll-export").status_code == 200
    assert client.post("/api/export-settings").status_code == 403  # only an export segment is a read
    owner = _client({**STAFF, "role": "horse_owner"}, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert owner.post("/api/records").status_code == 200  # the founder's data-continuity carve-out stays


def test_with_read_only_on_a_restricted_barn_still_reads(monkeypatch):
    """A barn restricted before the switch went on is read-only, never fully blocked."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_restricted": True})
    assert client.get("/api/records").status_code == 200
    assert client.post("/api/records").status_code == 403


def test_switched_off_the_gate_is_unchanged(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    stale = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert stale.post("/api/records").status_code == 200  # read-only means nothing while dormant
    blocked = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_restricted": True})
    assert blocked.get("/api/records").status_code == 403  # the day-60 block as before


def test_the_status_names_read_only_only_while_switched_on(monkeypatch):
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "dunning_stage": dunning.STAGE_WARNING, "dunning_read_only": True})
    monkeypatch.setenv("FINANCE_FEATURES", "")
    assert asyncio.run(dunning.dunning_status_for(db, STAFF)) == {"stage": dunning.STAGE_WARNING, "restricted": False}
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    assert asyncio.run(dunning.dunning_status_for(db, STAFF))["read_only"] is True


def test_direct_late_rechecks_still_work_and_still_refuse_a_disabled_barn(monkeypatch):
    """report_selection calls the gate as gate(user=...) and ai_workflows as gate(user): no request, so no
    method to judge (their own request already passed the gate); a disabled barn is still refused."""
    import pytest
    from fastapi import HTTPException
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "status": "active", "dunning_read_only": True})
    gate = make_require_active_facility(db, lambda: None)
    assert asyncio.run(gate(user=dict(STAFF)))["id"] == "u1"
    assert asyncio.run(gate(dict(STAFF)))["id"] == "u1"
    db.barns.rows[0]["status"] = "disabled"
    with pytest.raises(HTTPException) as refused:
        asyncio.run(gate(dict(STAFF)))
    assert refused.value.status_code == 403
