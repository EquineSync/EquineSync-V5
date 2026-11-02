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


def _fake_stripe(monkeypatch, calls=None):
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient(calls if calls is not None else []))


def test_read_only_from_day_14_replaces_the_day_60_block(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 13)
    assert not db.barns.rows[0].get("dunning_read_only")
    emails = list(db.subscriptions.rows[0].get("pending_emails") or [])
    _sync(db, 14)  # still the warning stage: read-only is tracked on its own, and no email goes
    barn, sub = db.barns.rows[0], db.subscriptions.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_stage"], sub["dunning_read_only"]) == (True, dunning.STAGE_WARNING, True)
    assert list(sub.get("pending_emails") or []) == emails
    _sync(db, 46)  # the $50 fee is assessed as before
    assert db.subscriptions.rows[0]["dunning_fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS
    _sync(db, 61)
    barn = db.barns.rows[0]
    # The restricted flag is written as before; with the switch on the gate reads it as read-only.
    assert (barn["dunning_stage"], barn["dunning_restricted"], barn["dunning_read_only"]) == (dunning.STAGE_RESTRICTED, True, True)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active", now=START + timedelta(days=62)))
    barn = db.barns.rows[0]  # paid: everything lifts
    assert (barn["dunning_read_only"], barn["dunning_restricted"], barn["dunning_stage"]) == (False, False, dunning.STAGE_NONE)


def test_switched_off_dunning_is_unchanged_and_switching_off_restores_the_block_at_once(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 20)
    _sync(db, 61)
    assert db.barns.rows[0]["dunning_restricted"] is True
    assert "dunning_read_only" not in db.barns.rows[0]  # not even written while dormant
    # Switched on for a barn already restricted: read-only on the next tick, no new email.
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    emails = list(db.subscriptions.rows[0].get("pending_emails") or [])
    _sync(db, 62)
    barn = db.barns.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_restricted"]) == (True, True)
    assert list(db.subscriptions.rows[0].get("pending_emails") or []) == emails
    # Switched off again: the gate blocks it at once, with no tick in between.
    monkeypatch.setenv("FINANCE_FEATURES", "")
    blocked = _client(STAFF, {**barn, "id": "barn-1"})
    assert blocked.get("/api/records").status_code == 403


def _client(user: Dict[str, Any], barn: Dict[str, Any]):
    db = _FakeDB()
    db.barns.rows.append(barn)

    async def get_current_user():
        return dict(user)
    gate = make_require_active_facility(db, get_current_user)
    app = FastAPI()

    @app.api_route("/api/records", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
    async def records(_user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/reports/families/{family}/export")
    async def export(family: str, _user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/payroll-rules/summary")
    async def payroll_summary(_user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/horses/{horse_id}/notes")
    async def note(horse_id: str, _user=Depends(gate)):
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
    assert client.head("/api/records").status_code == 200
    for method in ("post", "put", "patch", "delete"):
        refused = getattr(client, method)("/api/records")
        assert refused.status_code == 403 and "read-only" in refused.json()["detail"], method
    assert client.post("/api/reports/families/billing/export").status_code == 200
    assert client.post("/api/payroll-rules/summary").status_code == 200  # a read that is a POST
    assert client.post("/api/export-settings").status_code == 403  # only listed routes are reads
    assert client.post("/api/horses/export/notes").status_code == 403  # the route, not the URL, decides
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
    # Restricted before the switch went on, not yet re-synced: read-only, as the gate treats it.
    db.barns.rows[0] = {"id": "barn-1", "dunning_stage": dunning.STAGE_RESTRICTED, "dunning_restricted": True}
    assert asyncio.run(dunning.dunning_status_for(db, STAFF))["read_only"] is True


def _gated(dependant) -> bool:
    return any(getattr(d.call, "__name__", "") == "_require_active_facility" or _gated(d) for d in dependant.dependencies)


def test_the_read_only_post_list_matches_the_apps_gated_routes():
    """Every listed route is a gated non-GET route of the real app, and every gated non-GET export route
    is listed, so a new export (or a write that looks like one) gets a decision, not a silent pass."""
    from fastapi.routing import APIRoute
    from core.tenancy import READ_ONLY_POSTS
    from server import app
    gated_writes = {r.path_format for r in app.routes if isinstance(r, APIRoute) and _gated(r.dependant)
                    and set(r.methods) - {"GET", "HEAD", "OPTIONS"}}
    assert READ_ONLY_POSTS <= gated_writes, READ_ONLY_POSTS - gated_writes
    assert {p for p in gated_writes if "export" in p} <= READ_ONLY_POSTS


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
