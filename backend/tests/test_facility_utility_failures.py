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
    assert stored["escalation"] == {"level": "heightened", "notified": 2, "at": stored["escalation"]["at"]}
    again = ok(report(client, rid="rep-water", user="groom_fm", utility_kind="water",
                      action_taken="Shut the barn valve and moved the horses' buckets to the wash rack."))
    assert again["replayed"] is True and db.notifications.count_documents({"event_type": "facility_maintenance.utility_failure"}) == 2
    assert report(client, rid="rep-bad", utility_kind="plumbing").status_code == 422
