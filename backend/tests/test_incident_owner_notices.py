"""Owner notices PR 2 (FF-41-R003, #1700 7904421907): the horse's owner side is told in the app every time an
Urgent or Emergency incident naming their horse is reported. Until the four levels are built, "severe" counts as
Urgent; nothing is raised to Emergency automatically. Told: owners and co-owners, a minor's verified guardians
instead of the minor, and a current lessee; never the reporter, anyone the owner removed (FD-27), a guardian withheld
by a protected report, or another family. One notice each, a repeat completes a missing one, and a failed notice
never loses the report. Escalating to "owner" tells the same people. Staff see who was told and when. Real app and
MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.auth import create_token
from core.notification_links import link_for

BARN = "barn_oin"
USERS = {"owner_c": "horse_owner", "coowner_c": "horse_owner", "removed_c": "rider", "lessee_c": "rider",
         "rider_c": "rider", "parent_c": "parent", "kid_c": "horse_owner", "owner_x": "horse_owner",
         "manager_c": "barn_manager", "groom_c": "groom"}
COMET_SIDE = ["coowner_c", "lessee_c", "owner_c"]


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "Notice Barn", "status": "active", "timezone": "UTC"},
                          {"id": "barn_far", "name": "Far Barn", "status": "active", "timezone": "UTC"}])
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "minor_13_to_17" if uid == "kid_c" else "adult"})
    db.horses.insert_many([
        {"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "owner_c",
         "secondary_owner_ids": ["coowner_c"], "removed_custodian_user_ids": ["removed_c"],
         "rider_user_id": "rider_c", "lessee_user_ids": ["lessee_c", "removed_c"]},
        {"id": "h_pip", "barn_id": BARN, "name": "Pip", "status": "active", "owner_id": "kid_c"},
        {"id": "h_other", "barn_id": BARN, "name": "Other", "status": "active", "owner_id": "owner_x"},
        {"id": "h_far", "barn_id": "barn_far", "name": "Far", "status": "active", "owner_id": "owner_x"}])
    db.horse_access_grants.insert_many([  # FD-27 never fences an owner, so the removed person is a lessee
        {"id": f"g_{uid}", "horse_id": "h_comet", "barn_id": BARN, "grant_type": "lessee", "status": "active",
         "grantee_user_id": uid} for uid in ("lessee_c", "removed_c")])
    db.student_profiles.insert_one({"id": "stu_kid", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "kid_c", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_c"),
                         json={"guardian_user_id": "parent_c", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    return db


def _report(client, who="groom_c", horse_id="h_comet", severity="severe", **over):
    return client.post("/api/incidents", headers=h(who), json={
        "horse_id": horse_id, "type": "injury", "title": "Kick in the field", "severity": severity,
        "description": "Deep cut on the near hind, vet called", "occurred_at": datetime.now(timezone.utc).isoformat(),
        **over})


def _told(db, incident_id, event_type="incident.reported"):
    return sorted(n["user_id"] for n in db.notifications.find({"event_id": incident_id, "event_type": event_type}))


def _incident_notices(db):
    return list(db.notifications.find({"event_type": {"$regex": "^incident\\."}}, {"_id": 0}))


def test_an_urgent_report_tells_the_owner_side_and_the_lessee_once_each(client, world):
    made = _report(client)
    assert made.status_code == 200, made.text
    iid = made.json().get("id")
    assert _told(world, iid) == COMET_SIDE  # not the rider, the removed lessee, another family or the reporter
    rows = {n["user_id"]: n for n in world.notifications.find({"event_id": iid, "event_type": "incident.reported"})}
    assert {n.get("id") for n in rows.values()} == {f"incident.reported:{iid}:{uid}" for uid in COMET_SIDE}
    one = rows.get("owner_c") or {}
    assert one.get("title") == "Comet: an urgent incident was reported."
    assert one.get("summary") == "Open it to read more."
    assert one.get("subject_horse_ids") == ["h_comet"] and one.get("barn_id") == BARN
    assert link_for(one, {"role": "horse_owner"}) == ("/owner/horses/h_comet#incidents", "Open incidents")
    for word in ("Kick", "cut", "vet", "Name groom_c", "groom_c"):
        assert word not in f"{one.get('title')} {one.get('summary')}", word


@pytest.mark.parametrize("severity,said", [("severe", "an urgent"), ("urgent", "an urgent"),
                                           ("emergency", "an emergency"), ("Severe", "an urgent")])
def test_urgent_and_emergency_reports_say_their_level(client, world, severity, said):
    iid = _report(client, severity=severity).json().get("id")
    titles = {n.get("title") for n in world.notifications.find({"event_id": iid, "event_type": "incident.reported"})}
    assert titles == {f"Comet: {said} incident was reported."}


@pytest.mark.parametrize("severity", ["moderate", "mild", "", None])
def test_a_report_below_urgent_names_no_level(client, world, severity):
    # CE-5's second half (test_incident_notice_settings): these follow each person's settings, on by default.
    made = _report(client, severity=severity) if severity is not None else client.post(
        "/api/incidents", headers=h("groom_c"), json={"horse_id": "h_comet", "type": "injury", "title": "Scrape",
                                                      "description": "Scrape", "occurred_at": "2026-12-24T06:00:00Z"})
    assert made.status_code == 200, made.text
    titles = {n.get("title") for n in _incident_notices(world)}
    assert titles == {"Comet: an incident was reported."}


def test_the_reporter_is_not_told(client, world):
    iid = _report(client, who="owner_c").json().get("id")
    assert _told(world, iid) == ["coowner_c", "lessee_c"]


def test_a_minor_owner_s_verified_guardian_is_told_instead_of_the_minor(client, world):
    iid = _report(client, horse_id="h_pip").json().get("id")
    assert _told(world, iid) == ["parent_c"]


def test_a_guardian_withheld_by_a_protected_report_is_not_told(client, world):
    world.safeguarding_reports.insert_one({"id": "sg_1", "barn_id": BARN, "student_profile_id": "stu_kid",
                                           "status": "open", "guardian_notice_exception": True,
                                           "about_user_id": "parent_c"})
    made = _report(client, horse_id="h_pip")
    assert made.status_code == 200, made.text
    assert _told(world, made.json().get("id")) == []


@pytest.mark.parametrize("horse_id", [None, "h_far", "h_missing"])
def test_a_report_with_no_horse_or_a_horse_not_in_this_barn_tells_nobody(client, world, horse_id):
    made = _report(client, horse_id=horse_id)
    assert made.status_code == 200, made.text
    assert _incident_notices(world) == []


def test_a_third_owner_in_the_same_barn_gets_nothing(client, world):
    _report(client)
    _report(client, horse_id="h_pip")
    assert world.notifications.count_documents({"user_id": "owner_x"}) == 0


def _queued(client, who="groom_c"):
    return _report(client, who=who, client_write_id="queued-urgent-1", queued_at=datetime.now(timezone.utc).isoformat())


def test_two_offline_sends_of_one_report_give_one_notice_each(client, world):
    first = _queued(client)
    again = _queued(client)
    assert first.status_code == again.status_code == 200, (first.text, again.text)
    assert again.json().get("duplicate") is True and again.json().get("id") == first.json().get("id")
    assert _told(world, first.json().get("id")) == COMET_SIDE  # one each, not two


def test_a_missing_notice_is_completed_on_a_repeat(client, world):
    first = _queued(client)
    iid = first.json().get("id")
    world.notifications.delete_one({"id": f"incident.reported:{iid}:lessee_c"})  # lost between the report and it
    assert _told(world, iid) == ["coowner_c", "owner_c"]
    again = _queued(client)
    assert again.status_code == 200 and again.json().get("duplicate") is True, again.text
    assert _told(world, iid) == COMET_SIDE


def test_a_repeat_from_a_removed_reporter_still_completes_the_notices(client, world):
    world.horses.update_one({"id": "h_comet"}, {"$addToSet": {"removed_custodian_user_ids": "groom_c"}})
    first = _queued(client)
    iid = first.json().get("id")
    world.notifications.delete_many({"event_id": iid})
    assert _queued(client).status_code == 200
    assert _told(world, iid) == COMET_SIDE


def test_a_failed_notice_never_loses_the_report_or_changes_its_answer(client, world, monkeypatch):
    from core import incident_owner_notices

    async def broken(*args, **kwargs):
        raise RuntimeError("notice store down")

    told_keys = set(_report(client).json())
    monkeypatch.setattr(incident_owner_notices, "tell_reported", broken)
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)  # a raised notice answers 500 here
    made = _report(client, title="Second kick")
    assert made.status_code == 200, made.text
    assert set(made.json()) == told_keys
    assert world.incidents.find_one({"id": made.json().get("id")}, {"_id": 0, "title": 1}) == {"title": "Second kick"}
    first, again = _queued(client), _queued(client)
    assert (first.status_code, again.status_code) == (200, 200), (first.text, again.text)


def test_a_notice_store_failure_for_one_person_still_tells_the_rest(client, world, monkeypatch):
    from core import in_app_notices
    real = in_app_notices.update_one

    async def flaky(db, query, *args, **kwargs):
        if str(query.get("_id", "")).endswith(":coowner_c"):
            raise RuntimeError("write failed")
        return await real(db, query, *args, **kwargs)

    monkeypatch.setattr(in_app_notices, "update_one", flaky)
    made = _report(client)
    assert made.status_code == 200, made.text
    assert _told(world, made.json().get("id")) == ["lessee_c", "owner_c"]


def test_escalating_to_owner_tells_the_owner_side_as_well_as_the_managers(client, world):
    iid = _report(client, severity="moderate").json().get("id")
    assert _told(world, iid, "incident.escalated_to_owner") == []
    escalated = client.post(f"/api/incidents/{iid}/escalate", headers=h("groom_c"),
                            json={"level": "owner", "note": "Swelling is worse"})
    assert escalated.status_code == 200, escalated.text
    assert _told(world, iid, "incident.escalated_to_owner") == COMET_SIDE
    assert "manager_c" in _told(world, iid, "incident.escalated")
    row = world.notifications.find_one({"id": f"incident.escalated_to_owner:{iid}:owner_c"}) or {}
    assert row.get("title") == "Comet: an incident was escalated to you."
    assert row.get("summary") == "Open it to read more."
    assert "Swelling" not in f"{row.get('title')} {row.get('summary')}"


@pytest.mark.parametrize("level", ["manager", "vet", "emergency_services"])
def test_other_escalations_tell_no_owner(client, world, level):
    iid = _report(client, severity="moderate").json().get("id")
    client.post(f"/api/incidents/{iid}/escalate", headers=h("groom_c"), json={"level": level, "note": "x"})
    assert _told(world, iid, "incident.escalated_to_owner") == []


def test_staff_see_who_was_told_and_when_and_an_owner_does_not(client, world):
    iid = _report(client).json().get("id")
    client.post(f"/api/incidents/{iid}/escalate", headers=h("groom_c"), json={"level": "owner", "note": "x"})
    staff = client.get(f"/api/incidents/{iid}", headers=h("manager_c")).json()
    told = staff.get("owners_told") or []
    assert [(t.get("user_id"), t.get("name"), t.get("why")) for t in told] == [
        (uid, f"Name {uid}", why) for why in ("reported", "escalated") for uid in COMET_SIDE]
    assert all(t.get("told_at") for t in told) and not any("read" in key for t in told for key in t)
    owner = client.get(f"/api/incidents/{iid}", headers=h("owner_c")).json()
    assert "owners_told" not in owner
