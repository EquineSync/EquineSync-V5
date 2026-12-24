"""CE-5, second half: incidents below Urgent "follow their settings" (#1700; scope note 8032439669, defaults).

A new incident naming a horse at a level other than Urgent or Emergency tells the same owner side as #2234, in the
app, when each person's own setting allows it. The setting is ``inbox_rules["incident.reported"]`` in
``notification_preferences``: no rule saved means on, an empty list means off, and the app's master switch
(``inbox_enabled``) is respected. Urgent and Emergency ignore the setting. The words leave out the level. Real app
and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_ins"
USERS = {"owner_c": "horse_owner", "coowner_c": "horse_owner", "lessee_c": "rider", "parent_c": "parent",
         "kid_c": "horse_owner", "groom_c": "groom", "manager_c": "barn_manager"}
COMET_SIDE = ["coowner_c", "lessee_c", "owner_c"]


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Settings Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "minor_13_to_17" if uid == "kid_c" else "adult"})
    db.horses.insert_many([
        {"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "owner_c",
         "secondary_owner_ids": ["coowner_c"], "lessee_user_ids": ["lessee_c"]},
        {"id": "h_pip", "barn_id": BARN, "name": "Pip", "status": "active", "owner_id": "kid_c"}])
    db.horse_access_grants.insert_one({"id": "g_lease", "horse_id": "h_comet", "barn_id": BARN, "grant_type": "lessee",
                                       "status": "active", "grantee_user_id": "lessee_c"})
    db.student_profiles.insert_one({"id": "stu_kid", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "kid_c", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_c"),
                         json={"guardian_user_id": "parent_c", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    return db


def _report(client, severity="moderate", horse_id="h_comet", **over):
    body = {"horse_id": horse_id, "type": "injury", "title": "Scrape on the leg", "description": "Small scrape",
            "occurred_at": datetime.now(timezone.utc).isoformat(), **over}
    if severity is not None:
        body["severity"] = severity
    return client.post("/api/incidents", headers=h("groom_c"), json=body)


def _told(db, incident_id):
    return sorted(n["user_id"] for n in db.notifications.find({"event_id": incident_id,
                                                               "event_type": "incident.reported"}))


def _prefs(db, uid, **fields):
    db.notification_preferences.update_one({"user_id": uid}, {"$set": {"user_id": uid, **fields}}, upsert=True)


@pytest.mark.parametrize("severity", ["moderate", "mild", None])
def test_an_incident_below_urgent_tells_the_owner_side_by_default(client, world, severity):
    made = _report(client, severity=severity)
    assert made.status_code == 200, made.text
    iid = made.json().get("id")
    assert _told(world, iid) == COMET_SIDE
    row = world.notifications.find_one({"id": f"incident.reported:{iid}:owner_c"}) or {}
    assert row.get("title") == "Comet: an incident was reported."
    assert row.get("summary") == "Open it to read more."
    assert row.get("subject_horse_ids") == ["h_comet"]
    for word in ("moderate", "mild", "urgent", "Scrape", "scrape"):
        assert word not in f"{row.get('title')} {row.get('summary')}", word


def test_someone_who_switched_it_off_is_not_told(client, world):
    _prefs(world, "coowner_c", inbox_rules={"incident.reported": []})
    iid = _report(client).json().get("id")
    assert _told(world, iid) == ["lessee_c", "owner_c"]


def test_the_apps_own_switch_is_followed(client, world):
    _prefs(world, "lessee_c", inbox_enabled=False)
    iid = _report(client).json().get("id")
    assert _told(world, iid) == ["coowner_c", "owner_c"]


@pytest.mark.parametrize("rule", [["*"], ["incident"], "*"])
def test_a_rule_that_includes_incidents_tells_them(client, world, rule):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": rule})
    iid = _report(client).json().get("id")
    assert _told(world, iid) == COMET_SIDE


def test_saved_task_rules_alone_leave_incidents_on(client, world):
    _prefs(world, "owner_c", inbox_rules={"task.completed": ["medication"]})
    iid = _report(client).json().get("id")
    assert _told(world, iid) == COMET_SIDE


def test_urgent_and_emergency_ignore_the_setting(client, world):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": []})
    _prefs(world, "coowner_c", inbox_enabled=False)
    for severity, said in (("severe", "an urgent"), ("emergency", "an emergency")):
        iid = _report(client, severity=severity).json().get("id")
        assert _told(world, iid) == COMET_SIDE, severity
        row = world.notifications.find_one({"id": f"incident.reported:{iid}:owner_c"}) or {}
        assert row.get("title") == f"Comet: {said} incident was reported."


def test_a_guardian_s_own_setting_decides_for_them(client, world):
    first = _report(client, horse_id="h_pip").json().get("id")
    assert _told(world, first) == ["parent_c"]
    _prefs(world, "parent_c", inbox_rules={"incident.reported": []})
    second = _report(client, horse_id="h_pip", title="Second scrape").json().get("id")
    assert _told(world, second) == []


def test_a_repeat_completes_a_missing_notice_once_each(client, world):
    queued = {"client_write_id": "queued-moderate-1", "queued_at": datetime.now(timezone.utc).isoformat()}
    first = _report(client, **queued)
    iid = first.json().get("id")
    world.notifications.delete_one({"id": f"incident.reported:{iid}:lessee_c"})
    again = _report(client, **queued)
    assert again.status_code == 200 and again.json().get("duplicate") is True, again.text
    assert _told(world, iid) == COMET_SIDE


def test_staff_see_who_was_told_about_an_incident_below_urgent(client, world):
    _prefs(world, "coowner_c", inbox_rules={"incident.reported": []})
    iid = _report(client).json().get("id")
    told = client.get(f"/api/incidents/{iid}", headers=h("manager_c")).json().get("owners_told") or []
    assert [(t.get("user_id"), t.get("why")) for t in told] == [("lessee_c", "reported"), ("owner_c", "reported")]


def test_the_setting_is_saved_and_read_back_through_the_preferences_route(client, world):
    saved = client.put("/api/notifications/preferences", headers=h("owner_c"),
                       json={"inbox_rules": {"incident.reported": [], "task.completed": ["medication"]}})
    assert saved.status_code == 200, saved.text
    read = client.get("/api/notifications/preferences", headers=h("owner_c")).json()
    assert (read.get("inbox_rules") or {}).get("incident.reported") == []
    iid = _report(client).json().get("id")
    assert _told(world, iid) == ["coowner_c", "lessee_c"]
