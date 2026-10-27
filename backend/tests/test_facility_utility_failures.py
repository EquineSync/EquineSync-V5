"""FF-18-R007 (FACILITY_FEATURES=maintenance,utility_failures): a utility
failure report escalates at once to the barn's leads, records what was done
on the spot, and invents no fallback contact. Real app and MongoDB."""
from __future__ import annotations

import pytest

from test_facility_maintenance import ROOT, h, ok, report, seed  # noqa: F401


@pytest.fixture
def db(isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.users.insert_one({"id": "bo_fm", "email": "bo@example.test", "full_name": "Owner", "role": "barn_owner",
                                            "barn_id": "barn_fm", "email_verified": True, "account_status": "active", "role_status": "active"})
    return isolated_app_database


def test_without_the_switch_a_utility_report_is_refused(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance")
    assert report(client, utility_kind="water").status_code == 422
    assert ok(client.get(f"{ROOT}/capabilities", headers=h()))["utility_kinds"] == []
    assert ok(report(client, rid="rep-plain"))["issue"].get("utility_kind") is None


def test_a_utility_failure_tells_every_lead_at_once(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h()))
    assert caps["utility_kinds"][0] == "water" and "fallback_contacts" in caps["unavailable"]
    made = ok(report(client, rid="rep-water", user="groom_fm", utility_kind="water",
                     action_taken="Shut the barn valve and moved the horses' buckets to the wash rack."))
    assert made["issue"]["utility_kind"] == "water" and made["issue"]["action_taken"].startswith("Shut the barn valve")
    notes = list(db.notifications.find({"event_type": "facility_maintenance.utility_failure"}))
    assert {n["user_id"] for n in notes} == {"manager_fm", "bo_fm"}
    stored = db.maintenance_issues.find_one({"id": made["issue"]["id"]})
    assert stored["escalation"]["told"] == ["bo_fm", "manager_fm"] and stored["escalation"]["complete"] is True
    assert made["issue"]["escalation"]["notified"] == 2  # staff see the full escalation record
    assert all(n["link"] == f"/maintenance/issues/{made['issue']['id']}" for n in notes)
    again = ok(report(client, rid="rep-water", user="groom_fm", utility_kind="water",
                      action_taken="Shut the barn valve and moved the horses' buckets to the wash rack."))
    assert again["replayed"] is True and db.notifications.count_documents({"event_type": "facility_maintenance.utility_failure"}) == 2
    assert report(client, rid="rep-bad", utility_kind="plumbing").status_code == 422


def test_second_barn_leads_are_told_and_a_resend_finishes_a_failed_escalation(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    db.users.insert_one({"id": "visiting_mgr", "email": "vm@example.test", "full_name": "Visiting", "role": "trainer",
                         "barn_id": "barn_other", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m1", "user_id": "visiting_mgr", "barn_id": "barn_fm", "account_type": "facility",
                                       "membership_status": "active", "role": "barn_manager"})
    from core import facility_maintenance as fm
    real = fm._barn_leads
    calls = {"n": 0}

    async def flaky(db_, barn_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("lookup down")
        return await real(db_, barn_id)
    monkeypatch.setattr(fm, "_barn_leads", flaky)
    body = dict(rid="rep-gate", user="owner_fm", utility_kind="gate")  # an owner sees only whether anyone was told
    first = ok(report(client, **body))
    assert first["issue"]["escalation"]["anyone_told"] is False
    assert db.notifications.count_documents({"event_type": "facility_maintenance.utility_failure"}) == 0
    again = ok(report(client, **body))
    assert again["replayed"] is True and again["issue"]["escalation"] == {"level": "heightened", "anyone_told": True}
    told = {n["user_id"] for n in db.notifications.find({"event_type": "facility_maintenance.utility_failure"})}
    assert told == {"manager_fm", "bo_fm", "visiting_mgr"}
    ok(report(client, **body))
    assert db.notifications.count_documents({"event_type": "facility_maintenance.utility_failure"}) == 3


def test_action_taken_needs_a_utility(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    assert report(client, rid="rep-act", action_taken="Did something").status_code == 422
