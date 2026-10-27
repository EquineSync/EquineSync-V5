"""FF-18-R007 (FACILITY_FEATURES=maintenance,utility_failures): a utility
failure report records what was done on the spot and escalates at once to the
barn's primary and backup facility contacts (founder, 27 Oct, A24: by default
the barn owner, then a manager), listing affected horses and services; it
links the incident and care follow-up. Real app and MongoDB."""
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


def test_a_utility_failure_tells_both_default_contacts_at_once(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    caps = ok(client.get(f"{ROOT}/capabilities", headers=h()))
    assert caps["utility_kinds"][0] == "water" and "fallback_contacts" not in caps["unavailable"]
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


def test_a_resend_finishes_a_failed_escalation(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    from core import facility_maintenance as fm
    real = fm.facility_contacts
    calls = {"n": 0}

    async def flaky(db_, barn_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("lookup down")
        return await real(db_, barn_id)
    monkeypatch.setattr(fm, "facility_contacts", flaky)
    body = dict(rid="rep-gate", user="owner_fm", utility_kind="gate")  # an owner sees only whether anyone was told
    first = ok(report(client, **body))
    assert first["issue"]["escalation"]["anyone_told"] is False
    assert db.notifications.count_documents({"event_type": "facility_maintenance.utility_failure"}) == 0
    again = ok(report(client, **body))
    assert again["replayed"] is True and again["issue"]["escalation"] == {"level": "heightened", "anyone_told": True}
    told = {n["user_id"] for n in db.notifications.find({"event_type": "facility_maintenance.utility_failure"})}
    assert told == {"manager_fm", "bo_fm"}
    ok(report(client, **body))
    assert db.notifications.count_documents({"event_type": "facility_maintenance.utility_failure"}) == 2


def test_named_contacts_are_told_and_a_named_contact_who_left_falls_back(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    contacts = ok(client.get(f"{ROOT}/contacts", headers=h("manager_fm")))
    assert (contacts["primary"]["user_id"], contacts["primary"]["source"]) == ("bo_fm", "default")
    assert contacts["backup"]["user_id"] == "manager_fm"
    assert client.put(f"{ROOT}/contacts", headers=h("groom_fm"), json={"version": 0, "primary_user_id": "groom_fm"}).status_code == 403
    assert client.put(f"{ROOT}/contacts", headers=h("manager_fm"),
                      json={"version": 0, "primary_user_id": "groom_fm", "backup_user_id": "groom_fm"}).status_code == 422
    named = ok(client.put(f"{ROOT}/contacts", headers=h("manager_fm"),
                          json={"version": 0, "primary_user_id": "groom_fm", "backup_user_id": "trainer_fm"}))
    assert (named["primary"]["user_id"], named["backup"]["user_id"]) == ("groom_fm", "trainer_fm")
    ok(report(client, rid="rep-elec", user="owner_fm", utility_kind="electrical"))
    told = {n["user_id"] for n in db.notifications.find({"event_type": "facility_maintenance.utility_failure"})}
    assert told == {"groom_fm", "trainer_fm"}  # both at once, not every lead
    db.users.update_one({"id": "groom_fm"}, {"$set": {"account_status": "disabled"}})
    after = ok(client.get(f"{ROOT}/contacts", headers=h("manager_fm")))
    assert after["primary"]["user_id"] == "bo_fm" and after["primary_named_not_current"] == "Groom_Fm"


def test_with_no_owner_or_manager_another_lead_is_the_default_contact(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    db.users.update_many({"id": {"$in": ["bo_fm", "manager_fm"]}}, {"$set": {"role": "groom"}})
    db.users.insert_one({"id": "admin_fm", "email": "a@example.test", "full_name": "Admin", "role": "admin", "barn_id": "barn_fm",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    made = ok(report(client, rid="rep-fire", user="owner_fm", utility_kind="fire"))
    stored = db.maintenance_issues.find_one({"id": made["issue"]["id"]})
    assert stored["escalation"]["to"] == "facility_contacts" and stored["escalation"]["told"] == ["admin_fm"]


def test_the_report_lists_affected_horses_and_services_and_links_care_follow_up(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    db.horses.insert_many([{"id": "h_comet", "barn_id": "barn_fm", "name": "Comet"},
                           {"id": "h_far", "barn_id": "barn_other", "name": "Far"}])
    db.tasks.insert_one({"id": "task_water", "barn_id": "barn_fm", "title": "Hand-water barn B"})
    assert report(client, rid="rep-a0", affected_services=["Water"]).status_code == 422  # needs a utility
    assert report(client, rid="rep-a1", utility_kind="water", affected_horse_ids=["h_far"]).status_code == 422
    made = ok(report(client, rid="rep-a2", user="groom_fm", utility_kind="water", affected_horse_ids=["h_comet"],
                     affected_services=["Automatic waterers, barn B", "Wash rack"]))
    assert made["issue"]["affected"] == {"horses": [{"id": "h_comet", "name": "Comet"}],
                                         "services": ["Automatic waterers, barn B", "Wash rack"]}
    note = db.notifications.find_one({"event_type": "facility_maintenance.utility_failure", "user_id": "bo_fm"})
    assert "Horses: Comet" in note["summary"] and "Services: Automatic waterers, barn B, Wash rack" in note["summary"]
    assert note["subject_horse_ids"] == ["h_comet"]
    issue = made["issue"]
    linked = client.post(f"{ROOT}/issues/{issue['id']}/actions", headers=h("manager_fm"),
                         json={"action": "link_care_task", "request_id": "link-0001", "version": issue["version"],
                               "task_id": "task_water"})
    assert linked.status_code == 200, linked.text
    assert ok(client.get(f"{ROOT}/issues/{issue['id']}", headers=h("manager_fm")))["care_task_ids"] == ["task_water"]


def test_action_taken_needs_a_utility(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    assert report(client, rid="rep-act", action_taken="Did something").status_code == 422


def test_a_contact_who_loses_their_staff_role_or_reports_it_themselves_is_covered(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    ok(client.put(f"{ROOT}/contacts", headers=h("manager_fm"), json={"version": 0, "primary_user_id": "groom_fm"}))
    db.users.update_one({"id": "groom_fm"}, {"$set": {"role": "horse_owner"}})
    after = ok(client.get(f"{ROOT}/contacts", headers=h("manager_fm")))
    assert after["primary"]["user_id"] == "bo_fm" and after["primary_named_not_current"] == "Groom_Fm"
    assert after["backup"]["user_id"] == "manager_fm"  # the next distinct default, not dropped


def test_the_reporter_as_only_contact_still_tells_another_lead(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "maintenance,utility_failures")
    db.users.update_one({"id": "manager_fm"}, {"$set": {"role": "groom"}})
    db.users.insert_one({"id": "admin_fm2", "email": "a2@example.test", "full_name": "Zed Admin", "role": "admin", "barn_id": "barn_fm",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.users.update_one({"id": "admin_fm2"}, {"$set": {"role": "admin"}})
    contacts = ok(client.get(f"{ROOT}/contacts", headers=h("bo_fm")))
    assert (contacts["primary"]["user_id"], contacts["backup"]["user_id"]) == ("bo_fm", "admin_fm2")
    made = ok(report(client, rid="rep-own", user="bo_fm", utility_kind="fire"))
    stored = db.maintenance_issues.find_one({"id": made["issue"]["id"]})
    assert stored["escalation"]["told"] == ["admin_fm2"]
