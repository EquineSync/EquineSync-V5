"""Owner notices PR 1 (FF-41-R003, #1700 7904421907; lead answers 8019504214): what someone who isn't barn staff
reads of an incident, built from a list of allowed fields.

The owner side (owner, co-owner, verified guardian, current lessee) and a rider of the horse read what kind, how
serious, when, where, what happened, what was done, whether it is resolved, and a medication error's facts. Someone
whose only link is having reported it reads less: not the follow-up, the resolution or the type facts, since that is
another family's care. Nobody but staff reads escalation steps and notes, evidence, emergency contacts or any
person's name. Staff keep the whole row. An incident notice opens the horse's Incidents part for the owner side.
Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token
from core.notification_links import link_for

BARN = "barn_oiv"
USERS = {"owner_c": "horse_owner", "coowner_c": "horse_owner", "lessee_c": "rider", "rider_c": "rider",
         "parent_c": "parent", "kid_c": "horse_owner", "reporter_x": "horse_owner", "owner_x": "horse_owner",
         "manager_c": "barn_manager", "groom_c": "groom"}
# The lists the production IncidentDetail.jsx reads, kept empty so an older copy of the app never breaks on a missing
# one (#1700 8031586656: it reads emergency_contacts.length with no guard).
OLD_APP_LISTS = {"escalations", "evidence", "emergency_contacts", "escalation_levels", "safety_stops"}
OWNER_KEYS = {"id", "horse_id", "horse_name", "type", "title", "description", "severity", "occurred_at", "status",
              "follow_up", "resolution", "resolved_at", "loose_horse", "medication_error"} | OLD_APP_LISTS
REPORTER_KEYS = {"id", "horse_id", "horse_name", "type", "title", "description", "severity", "occurred_at", "status",
                 "loose_horse", "medication_error"} | OLD_APP_LISTS
STAFF_WORDS = ("Owner phoned at home", "Mia Manager", "Rex Reporter", "SECRET-STAFF-NOTE", "reporter_x", "manager_c")


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


def _ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _incident(iid, horse_id, **over):
    return {"id": iid, "barn_id": BARN, "horse_id": horse_id, "horse_name": "Comet", "type": "injury",
            "title": "Cut", "description": "Small cut", "severity": "mild", "status": "open", "occurred_at": _ago(3),
            "escalations": [], "reported_by": "Mia Manager", "reported_by_user_id": "manager_c", **over}


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Owner View Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "minor_13_to_17" if uid == "kid_c" else "adult"})
    db.horses.insert_many([
        {"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "owner_c",
         "secondary_owner_ids": ["coowner_c"], "rider_user_id": "rider_c", "lessee_user_ids": ["lessee_c"]},
        {"id": "h_pip", "barn_id": BARN, "name": "Pip", "status": "active", "owner_id": "kid_c"},
        {"id": "h_other", "barn_id": BARN, "name": "Other", "status": "active", "owner_id": "owner_x"}])
    db.horse_access_grants.insert_one({"id": "g_lease", "horse_id": "h_comet", "barn_id": BARN, "grant_type": "lessee",
                                       "status": "active", "grantee_user_id": "lessee_c"})
    db.student_profiles.insert_one({"id": "stu_kid", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "kid_c", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_c"),
                         json={"guardian_user_id": "parent_c", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    db.incidents.insert_many([
        _incident("inc_med", "h_comet", type="medication_error", severity="severe", title="Wrong dose",
                  description="Gave the evening dose at noon", follow_up="Vet called", occurred_at=_ago(2),
                  medication_error={"medication_name": "Bute", "dose_given": "2 g", "dose_expected": "1 g",
                                    "route": "oral"},
                  status="resolved", resolution="Vet checked, no harm", resolved_at=_ago(1),
                  resolved_by_name="Mia Manager", resolved_by_user_id="manager_c",
                  reported_by="Rex Reporter", reported_by_user_id="reporter_x", escalation_level="owner",
                  escalations=[{"id": "e1", "level": "owner", "note": "Owner phoned at home", "by_name": "Mia Manager",
                                "by_user_id": "manager_c", "at": _ago(2)}],
                  evidence_count=1, preserved_by_name="Mia Manager", staff_notes="SECRET-STAFF-NOTE"),
        _incident("inc_loose", "h_comet", type="loose_horse", severity="moderate", title="Out on the lane",
                  description="Through the gate", occurred_at=_ago(1), status="escalated", escalation_level="owner",
                  loose_horse={"last_seen_location": "Back lane", "containment": "contained"},
                  reported_by="Rex Reporter", reported_by_user_id="reporter_x",
                  escalations=[{"id": "e2", "level": "owner", "note": "Owner phoned at home",
                                "by_name": "Mia Manager", "by_user_id": "manager_c", "at": _ago(1)}]),
        _incident("inc_pip", "h_pip", horse_name="Pip", title="Scrape", follow_up="Cold hosed"),
        _incident("inc_other", "h_other", horse_name="Other", title="Other family's horse")])
    db.incident_evidence.insert_one({"id": "ev1", "barn_id": BARN, "incident_id": "inc_med", "kind": "statement",
                                     "text": "SECRET-STAFF-NOTE", "recorded_by_name": "Mia Manager",
                                     "recorded_at": _ago(2)})
    return db


def ids(rows):
    return [row["id"] for row in rows]


@pytest.mark.parametrize("who,horse,expected", [
    ("owner_c", "h_comet", ["inc_loose", "inc_med"]), ("coowner_c", "h_comet", ["inc_loose", "inc_med"]),
    ("parent_c", "h_pip", ["inc_pip"]), ("lessee_c", "h_comet", ["inc_loose", "inc_med"]),
    ("rider_c", "h_comet", ["inc_loose", "inc_med"])])
def test_each_of_the_five_readers_reads_the_owner_view(client, world, who, horse, expected):
    listed = client.get(f"/api/incidents?horse_id={horse}", headers=h(who))
    assert listed.status_code == 200, listed.text
    assert ids(listed.json()) == expected
    assert all(set(row) == OWNER_KEYS for row in listed.json()), listed.json()
    one = client.get(f"/api/incidents/{expected[-1]}", headers=h(who))
    assert one.status_code == 200, one.text
    assert set(one.json()) == OWNER_KEYS | {"care_exceptions"}, one.json()


def test_the_owner_view_says_what_happened_and_what_was_done(client, world):
    row = client.get("/api/incidents/inc_med", headers=h("owner_c")).json()
    assert (row.get("type"), row.get("severity"), row.get("title")) == ("medication_error", "severe", "Wrong dose")
    assert row.get("description") == "Gave the evening dose at noon" and row.get("follow_up") == "Vet called"
    assert row.get("status") == "resolved" and row.get("resolution") == "Vet checked, no harm"
    assert row.get("resolved_at") and row.get("horse_name") == "Comet"
    assert row.get("medication_error") == {"medication_name": "Bute", "dose_given": "2 g", "dose_expected": "1 g",
                                           "route": "oral"}
    assert "loose_horse" in row and row["loose_horse"] is None


def test_a_loose_horse_shows_where_it_was_last_seen_and_whether_it_is_contained(client, world):
    row = client.get("/api/incidents/inc_loose", headers=h("owner_c")).json()
    assert row.get("loose_horse") == {"last_seen_location": "Back lane", "containment": "contained"}
    assert "medication_error" in row and row["medication_error"] is None and row.get("status") == "escalated"


def test_medication_facts_not_recorded_are_left_out(client, world):
    world.incidents.update_one({"id": "inc_med"}, {"$set": {"medication_error": {
        "medication_name": "Bute", "dose_given": "2 g", "dose_expected": "", "note": "SECRET-STAFF-NOTE"}}})
    row = client.get("/api/incidents/inc_med", headers=h("owner_c")).json()
    assert row.get("medication_error") == {"medication_name": "Bute", "dose_given": "2 g"}


def test_type_facts_show_only_for_their_own_type(client, world):
    world.incidents.update_one({"id": "inc_pip"}, {"$set": {
        "medication_error": {"medication_name": "Bute", "dose_given": "2 g"},
        "loose_horse": {"last_seen_location": "Back lane", "containment": "loose"}}})
    row = client.get("/api/incidents/inc_pip", headers=h("parent_c")).json()
    assert (row.get("medication_error"), row.get("loose_horse")) == (None, None), row


@pytest.mark.parametrize("who", ["owner_c", "rider_c", "reporter_x"])
def test_nobody_but_staff_reads_the_working_file_or_a_person_s_name(client, world, who):
    for path in ("/api/incidents", "/api/incidents/inc_med", "/api/incidents/inc_loose"):
        read = client.get(path, headers=h(who))
        assert read.status_code == 200, read.text
        for word in STAFF_WORDS:
            assert word not in read.text, (who, path, word)
        for row in (read.json() if isinstance(read.json(), list) else [read.json()]):
            assert not {"reported_by", "reported_by_user_id", "escalation_level", "resolved_by_name"} & set(row), (
                who, path, row)
            assert all(row.get(key) == [] for key in OLD_APP_LISTS & set(row)), (who, path, row)


@pytest.mark.parametrize("who,incident", [("owner_c", "inc_med"), ("rider_c", "inc_loose"), ("reporter_x", "inc_med")])
def test_an_older_app_copy_gets_every_list_it_reads_and_each_is_empty(client, world, who, incident):
    row = client.get(f"/api/incidents/{incident}", headers=h(who)).json()
    assert {key: row.get(key, "missing") for key in sorted(OLD_APP_LISTS)} == {key: [] for key in sorted(OLD_APP_LISTS)}


def test_a_reader_who_only_reported_it_reads_less(client, world):
    listed = client.get("/api/incidents", headers=h("reporter_x"))
    assert listed.status_code == 200, listed.text
    assert ids(listed.json()) == ["inc_loose", "inc_med"]
    assert all(set(row) == REPORTER_KEYS for row in listed.json()), listed.json()
    med = client.get("/api/incidents/inc_med", headers=h("reporter_x"))
    assert med.status_code == 200, med.text
    assert set(med.json()) == REPORTER_KEYS | {"care_exceptions"} and med.json()["care_exceptions"] == []
    assert med.json()["medication_error"] is None and med.json()["status"] == "resolved"
    for word in ("Vet called", "Vet checked", "Bute", "2 g"):
        assert word not in med.text and word not in listed.text, word
    loose = client.get("/api/incidents/inc_loose", headers=h("reporter_x")).json()
    assert loose.get("loose_horse") == {"last_seen_location": "Back lane"}  # where, and not the other type facts
    assert loose.get("status") == "open"  # whether it is resolved, and not how it was handled


def test_the_owner_side_reads_its_horse_in_full_even_on_a_report_of_its_own(client, world):
    world.incidents.update_one({"id": "inc_med"}, {"$set": {"reported_by_user_id": "owner_c"}})
    row = client.get("/api/incidents/inc_med", headers=h("owner_c")).json()
    assert set(row) == OWNER_KEYS | {"care_exceptions"} and row.get("follow_up") == "Vet called"


def test_a_report_with_no_horse_reads_as_its_reporter_s(client, world):
    world.incidents.insert_one(_incident("inc_yard", None, horse_name=None, type="facility", title="Gate latch",
                                         follow_up="Ordered a latch", reported_by_user_id="owner_c"))
    row = client.get("/api/incidents/inc_yard", headers=h("owner_c")).json()
    assert set(row) == REPORTER_KEYS | {"care_exceptions"} and "Ordered a latch" not in str(row)


def test_staff_keep_the_whole_row(client, world):
    row = client.get("/api/incidents/inc_med", headers=h("groom_c")).json()
    assert (row.get("escalations") or [{}])[0].get("note") == "Owner phoned at home"
    assert row.get("reported_by") == "Rex Reporter" and row.get("staff_notes") == "SECRET-STAFF-NOTE"
    assert [e.get("id") for e in row.get("evidence") or []] == ["ev1"]
    listed = client.get("/api/incidents?horse_id=h_comet", headers=h("manager_c")).json()
    assert ids(listed) == ["inc_loose", "inc_med"] and listed[1].get("resolved_by_name") == "Mia Manager"


def test_another_family_reads_nothing_of_this_horse(client, world):
    assert ids(client.get("/api/incidents", headers=h("owner_x")).json()) == ["inc_other"]
    assert client.get("/api/incidents?horse_id=h_comet", headers=h("owner_x")).json() == []
    missing = client.get("/api/incidents/inc_med", headers=h("owner_x"))
    assert missing.status_code == 404 and "Wrong dose" not in missing.text


def _queued_report(client, who):
    return client.post("/api/incidents", headers=h(who), json={
        "horse_id": "h_comet", "type": "injury", "title": "Limping", "description": "Off on the near fore",
        "severity": "moderate", "occurred_at": _ago(0), "client_write_id": f"queued-{who}-1",
        "queued_at": _ago(0)})


def test_a_family_s_repeated_report_returns_what_they_sent_not_what_staff_added(client, world):
    first = _queued_report(client, "reporter_x")
    assert first.status_code == 200, first.text
    escalated = client.post(f"/api/incidents/{first.json()['id']}/escalate", headers=h("manager_c"),
                            json={"level": "vet", "note": "Called the vet about the owner"})
    assert escalated.status_code == 200, escalated.text
    again = _queued_report(client, "reporter_x")
    assert again.status_code == 200, again.text
    assert again.json()["duplicate"] is True and again.json()["id"] == first.json()["id"]
    assert again.json().get("title") == "Limping" and again.json().get("horse_name") == "Comet"
    assert "escalations" not in again.json() and "Called the vet" not in again.text


def test_staff_s_repeated_report_still_returns_the_row(client, world):
    first = _queued_report(client, "groom_c")
    client.post(f"/api/incidents/{first.json()['id']}/escalate", headers=h("manager_c"),
                json={"level": "vet", "note": "Called the vet"})
    again = _queued_report(client, "groom_c").json()
    assert again.get("duplicate") is True and (again.get("escalations") or [{}])[0].get("note") == "Called the vet"


def test_the_horse_filter_keeps_the_fd27_fence(client, world):
    world.horses.update_one({"id": "h_comet"}, {"$set": {"removed_custodian_user_ids": ["reporter_x"]}})
    assert client.get("/api/incidents?horse_id=h_comet", headers=h("reporter_x")).json() == []
    assert client.get("/api/incidents", headers=h("reporter_x")).json() == []


@pytest.mark.parametrize("role", ["horse_owner", "parent", "rider"])
def test_an_incident_notice_opens_the_horse_s_incidents_for_the_owner_side(role):
    one = {"event_type": "incident.reported", "subject_horse_ids": ["h_comet"]}
    assert link_for(one, {"role": role}) == ("/owner/horses/h_comet#incidents", "Open incidents")
    for no_one_horse in ([], ["h_comet", "h_pip"]):
        assert link_for({"event_type": "incident.escalated", "subject_horse_ids": no_one_horse}, {"role": role}) == (
            "/owner-portal", "Open owner portal")


@pytest.mark.parametrize("role", ["admin", "barn_manager", "groom", "trainer"])
def test_staff_still_open_the_incidents_page(role):
    notice = {"event_type": "incident.escalated", "subject_horse_ids": ["h_comet"]}
    assert link_for(notice, {"role": role}) == ("/incidents", "Open incidents")
