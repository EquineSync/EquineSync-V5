"""FF-07-R007 on a read-only barn (founder C37), through the stay routes: a horse physically leaving is still planned, recorded
and closed, by whoever each step names, and nothing else is. Lead 7 Nov; the founder confirms before the switch goes on."""
from __future__ import annotations

import pytest

from test_horse_stays import _open, _plan, _run


def _past_due(monkeypatch, db, barn="barn-b"):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    return db.barns.update_one({"id": barn}, {"$set": {"dunning_read_only": True}})


def _read_only(response):
    return response.status_code == 403 and "read-only" in response.text


def test_a_horse_leaving_is_planned_recorded_and_closed(monkeypatch):
    async def check(as_user, db):
        await _past_due(monkeypatch, db)
        planned = await _plan(as_user)
        assert planned.status_code == 200, planned.text
        url = f"/api/horse-stays/{planned.json()['id']}"
        left = await as_user("groom").post(f"{url}/departure", json={"request_id": "dep-000001", "actual_at": "2026-10-20T15:00:00Z"})
        assert left.status_code == 200, left.text
        version = (await as_user("mgr").get(url)).json()["version"]
        closed = await as_user("mgr").post(f"{url}/finish", json={"request_id": "fin-000001", "version": version, "outcome": "closed"})
        assert closed.status_code == 200, closed.text
    _run(check, monkeypatch)


@pytest.mark.parametrize("kind", ["temporary_absence", "service_ending"])
def test_a_show_trip_or_ending_service_stays_read_only(monkeypatch, kind):
    async def check(as_user, db):
        await _past_due(monkeypatch, db)
        assert _read_only(await _plan(as_user, departure_type=kind))
    _run(check, monkeypatch)


def test_an_arrival_stays_read_only(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        await _past_due(monkeypatch, db)
        assert _read_only(await as_user("mgr").post("/api/horse-stays", json={"horse_id": "h-1", "request_id": "open-0002"}))
        version = (await as_user("mgr").get(f"/api/horse-stays/{stay['id']}")).json()["version"]
        cancelled = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/finish", json={
            "request_id": "fin-000002", "version": version, "outcome": "cancelled", "reason": "x"})
        assert _read_only(cancelled)
    _run(check, monkeypatch)


def test_a_show_trip_planned_before_can_be_cancelled_so_the_horse_can_leave(monkeypatch):
    async def check(as_user, db):
        trip = (await _plan(as_user, departure_type="temporary_absence")).json()
        await _past_due(monkeypatch, db)
        url = f"/api/horse-stays/{trip['id']}"
        assert _read_only(await as_user("groom").post(f"{url}/departure",
                                                      json={"request_id": "dep-000003", "actual_at": "2026-10-20T15:00:00Z"}))
        assert _read_only(await as_user("mgr").post(f"{url}/finish", json={"request_id": "fin-000004", "version": trip["version"], "outcome": "closed"}))
        cancelled = await as_user("mgr").post(f"{url}/finish", json={
            "request_id": "fin-000005", "version": trip["version"], "outcome": "cancelled", "reason": "Sold instead"})
        assert cancelled.status_code == 200, cancelled.text
        assert (await _plan(as_user, rid="plan-00002")).status_code == 200
    _run(check, monkeypatch)


def test_each_step_still_checks_who_may_act(monkeypatch):
    async def check(as_user, db):
        await _past_due(monkeypatch, db)
        planned = (await _plan(as_user)).json()
        refused = await as_user("tb").post(f"/api/horse-stays/{planned['id']}/finish", json={
            "request_id": "fin-000003", "version": 1, "outcome": "cancelled", "reason": "x"})
        assert refused.status_code == 403 and not _read_only(refused)
    _run(check, monkeypatch)


def test_a_barn_thats_paid_up_is_unchanged(monkeypatch):
    async def check(as_user, db):
        monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
        assert (await _plan(as_user, departure_type="temporary_absence")).status_code == 200
    _run(check, monkeypatch)
