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


# #1700 8033271430, condition 1: a save from an older settings card, which knows nothing of the switch, keeps it as
# stored. A request whose rules leave it out never turns a person's "off" back on, by either save path.
OLDER_CARD_RULES = {"task.completed": ["medication"], "task.skipped": ["vet"]}
EDITOR = "notification_preferences"
_requests = iter(range(1, 10_000))


def _editor_save(client, user, rules):
    source = client.get(f"/api/editor-sources/{EDITOR}", headers=h(user), params={"subject_id": BARN})
    assert source.status_code == 200, source.text
    data = {"inbox_enabled": True, "email_enabled": True, "push_enabled": False, "digest_enabled": True,
            "inbox_rules": rules, "email_rules": {}}
    body = {"request_id": f"request-{next(_requests):08d}", "base_version": source.json()["source_version"],
            "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"}, "data": data}
    return client.post(f"/api/editor-commands/{EDITOR}/save", headers=h(user), json=body)


def _stored_rules(db, uid):
    return (db.notification_preferences.find_one({"user_id": uid}) or {}).get("inbox_rules")


@pytest.mark.parametrize("switch", [[], ["*"]])
def test_an_older_card_s_save_through_the_route_keeps_the_switch_as_stored(client, world, switch):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": switch, "task.completed": ["vet"]})
    saved = client.put("/api/notifications/preferences", headers=h("owner_c"), json={"inbox_rules": OLDER_CARD_RULES})
    assert saved.status_code == 200, saved.text
    assert _stored_rules(world, "owner_c") == {**OLDER_CARD_RULES, "incident.reported": switch}
    assert (saved.json().get("inbox_rules") or {}).get("incident.reported") == switch


@pytest.mark.parametrize("switch", [[], ["*"]])
def test_an_older_card_s_save_through_the_editor_keeps_the_switch_as_stored(client, world, switch):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": switch, "task.completed": ["vet"]})
    saved = _editor_save(client, "owner_c", OLDER_CARD_RULES)
    assert saved.status_code == 200 and saved.json().get("state") == "completed", saved.text
    assert _stored_rules(world, "owner_c") == {**OLDER_CARD_RULES, "incident.reported": switch}


@pytest.mark.parametrize("path", ["route", "editor"])
def test_a_save_with_no_rules_at_all_keeps_an_off_switch(client, world, path):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": []})
    if path == "route":
        saved = client.put("/api/notifications/preferences", headers=h("owner_c"), json={"inbox_rules": None})
    else:
        saved = _editor_save(client, "owner_c", None)
    assert saved.status_code == 200, saved.text
    assert (_stored_rules(world, "owner_c") or {}).get("incident.reported") == []


def test_after_older_cards_save_an_off_switch_still_tells_that_person_nothing(client, world):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": []})
    assert client.put("/api/notifications/preferences", headers=h("owner_c"),
                      json={"inbox_rules": OLDER_CARD_RULES}).status_code == 200
    assert _editor_save(client, "owner_c", OLDER_CARD_RULES).status_code == 200
    iid = _report(client).json().get("id")
    assert _told(world, iid) == ["coowner_c", "lessee_c"]


@pytest.mark.parametrize("path", ["route", "editor"])
def test_a_save_that_names_the_switch_changes_it(client, world, path):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": []})
    rules = {**OLDER_CARD_RULES, "incident.reported": ["*"]}
    if path == "route":
        saved = client.put("/api/notifications/preferences", headers=h("owner_c"), json={"inbox_rules": rules})
    else:
        saved = _editor_save(client, "owner_c", rules)
    assert saved.status_code == 200, saved.text
    assert _stored_rules(world, "owner_c") == rules


def test_the_route_never_writes_back_a_switch_another_save_changed_meanwhile(client, world, monkeypatch):
    """The route reads the stored switch before it writes. When another save turns it off in between, the write
    must not put back the "on" it read."""
    from core import incident_owner_notices as notices

    _prefs(world, "owner_c", inbox_rules={"incident.reported": ["*"]})
    real, calls = notices.keeps_switch, []

    def meanwhile(sent, stored):
        calls.append(stored)
        if len(calls) == 1:
            world.notification_preferences.update_one({"user_id": "owner_c"},
                                                      {"$set": {"inbox_rules": {"incident.reported": []}}})
        return real(sent, stored)

    monkeypatch.setattr(notices, "keeps_switch", meanwhile)
    saved = client.put("/api/notifications/preferences", headers=h("owner_c"), json={"inbox_rules": OLDER_CARD_RULES})
    assert saved.status_code == 200, saved.text
    assert _stored_rules(world, "owner_c") == {**OLDER_CARD_RULES, "incident.reported": []}


# CodeRabbit on 20b5a242 (6504997977), both confirmed: a malformed saved rule, and a first save racing another.
@pytest.mark.parametrize("rule", [[{}], [["x"]], 5], ids=["a_dict_in_the_list", "a_list_in_the_list", "a_number"])
def test_a_malformed_saved_rule_never_stops_anyone_else_being_told(client, world, rule):
    _prefs(world, "owner_c", inbox_rules={"incident.reported": rule})
    iid = _report(client).json().get("id")
    assert _told(world, iid) == ["coowner_c", "lessee_c"]


def test_a_first_save_never_writes_over_a_row_another_save_created_meanwhile(client, world, monkeypatch):
    """The route found no row; before it writes, another save creates one with the switch off. The older card's
    rules must not put the switch back on, and there is still one row."""
    import notifications

    world.notification_preferences.create_index([("user_id", 1)], unique=True)  # as notifications.ensure_indexes
    world.notification_preferences.delete_many({"user_id": "owner_c"})
    real, calls = notifications._default_prefs, []

    def meanwhile(uid):
        calls.append(uid)
        if len(calls) == 1:
            world.notification_preferences.insert_one({"user_id": "owner_c",
                                                       "inbox_rules": {"incident.reported": []}})
        return real(uid)

    monkeypatch.setattr(notifications, "_default_prefs", meanwhile)
    saved = client.put("/api/notifications/preferences", headers=h("owner_c"), json={"inbox_rules": OLDER_CARD_RULES})
    assert saved.status_code == 200, saved.text
    assert _stored_rules(world, "owner_c") == {**OLDER_CARD_RULES, "incident.reported": []}
    assert world.notification_preferences.count_documents({"user_id": "owner_c"}) == 1


# #2302 8126256497, fix 1: the incident switch is read exactly as the task rules are read (notifications._rule_matches),
# so the two agree on any value; one that reader can't read at all (a bare number) reads as off.
@pytest.mark.parametrize("rule", [[{}], [["x"]], {"a": 1}, {"*": 1}, {"incident": 1}, "incident", "x*", "", None, [],
                                  ["*"], ["incident"], "*", ["medication"]])
def test_the_switch_reads_any_value_the_way_task_rules_are_read(rule):
    import notifications
    from core import incident_owner_notices as notices

    rules = {"incident.reported": rule}
    assert notices._rule_allows(rule) is notifications._rule_matches(rules, "incident.reported", "incident")


# #2302 8126256497, fix 2: a first save inserts the row the upsert wrote: its fields, and the defaults for the rest.
def test_a_first_save_stores_what_the_upsert_stored(client, world):
    import notifications

    world.notification_preferences.delete_many({"user_id": "owner_c"})
    saved = client.put("/api/notifications/preferences", headers=h("owner_c"),
                       json={"inbox_rules": OLDER_CARD_RULES})
    assert saved.status_code == 200, saved.text
    row = world.notification_preferences.find_one({"user_id": "owner_c"}, {"_id": 0})
    defaults = notifications._default_prefs("owner_c")
    assert row["inbox_rules"] == OLDER_CARD_RULES and row["user_id"] == "owner_c" and row.get("updated_at")
    assert {k: row.get(k) for k in defaults if k not in ("inbox_rules", "user_id")} == {
        k: v for k, v in defaults.items() if k not in ("inbox_rules", "user_id")}
    assert world.notification_preferences.count_documents({"user_id": "owner_c"}) == 1


# #2302 8128561285, ruling 1 (a): a guardian's copy of a minor lessee's notice below Urgent follows the guardian's own
# setting, as for a minor owner. With no guardian left, C47 tells the minor nothing either (never unaccompanied).
def _minor_lessee(client, db, monkeypatch, second_guardian=False):
    from core import comms_features

    monkeypatch.setenv(comms_features.ENV_VAR, comms_features.MINOR_SENDER_POLICY)
    db.horse_access_grants.insert_one({"id": "g_kid", "horse_id": "h_comet", "barn_id": BARN, "grant_type": "lessee",
                                       "status": "active", "grantee_user_id": "kid_c"})
    db.horses.update_one({"id": "h_comet"}, {"$push": {"lessee_user_ids": "kid_c"}})
    if second_guardian:
        db.users.insert_one({"id": "parent2_c", "email": "parent2_c@example.test", "full_name": "Name parent2_c",
                             "role": "parent", "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
        linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_c"),
                             json={"guardian_user_id": "parent2_c", "relationship": "parent", "is_primary": False})
        assert linked.status_code in (200, 201), linked.text


def _kid_side(db, incident_id):
    """Who on the minor's side was told: the minor's own row, and each guardian copy written for the minor."""
    return sorted(n["user_id"] for n in db.notifications.find({"event_id": incident_id, "$or": [
        {"user_id": "kid_c"}, {"guardian_copy_for": "kid_c"}]}))


def test_a_minor_lessee_and_their_guardian_are_both_told_when_both_are_on(client, world, monkeypatch):
    _minor_lessee(client, world, monkeypatch)
    assert _kid_side(world, _report(client).json().get("id")) == ["kid_c", "parent_c"]


@pytest.mark.parametrize("off", [{"inbox_rules": {"incident.reported": []}}, {"inbox_enabled": False}],
                         ids=["the_switch", "the_app_switch"])
def test_a_guardian_who_switched_it_off_gets_no_copy_and_the_minor_is_not_told_alone(client, world, monkeypatch, off):
    _minor_lessee(client, world, monkeypatch)
    _prefs(world, "parent_c", **off)
    iid = _report(client).json().get("id")
    assert _kid_side(world, iid) == []
    assert _told(world, iid) == COMET_SIDE  # everyone else on the owner side is still told


def test_a_minor_lessee_who_switched_it_off_is_not_told_and_no_copy_is_made(client, world, monkeypatch):
    _minor_lessee(client, world, monkeypatch)
    _prefs(world, "kid_c", inbox_rules={"incident.reported": []})
    assert _kid_side(world, _report(client).json().get("id")) == []


def test_with_two_guardians_and_one_off_the_other_and_the_minor_are_told(client, world, monkeypatch):
    _minor_lessee(client, world, monkeypatch, second_guardian=True)
    _prefs(world, "parent_c", inbox_rules={"incident.reported": []})
    assert _kid_side(world, _report(client).json().get("id")) == ["kid_c", "parent2_c"]


def test_an_urgent_report_still_copies_a_guardian_who_switched_it_off(client, world, monkeypatch):
    _minor_lessee(client, world, monkeypatch)
    _prefs(world, "parent_c", inbox_rules={"incident.reported": []})
    assert _kid_side(world, _report(client, severity="urgent").json().get("id")) == ["kid_c", "parent_c"]


# #2302 8128561285, ruling 2: the compare-and-set reads the stored rules as a value, never as a query, so a saved
# rule shaped like an operator never blocks a later save.
def test_a_saved_rule_shaped_like_a_query_never_blocks_a_later_save(client, world):
    world.notification_preferences.delete_many({"user_id": "owner_c"})
    first = client.put("/api/notifications/preferences", headers=h("owner_c"), json={"inbox_rules": {"$exists": False}})
    assert first.status_code == 200, first.text
    later = client.put("/api/notifications/preferences", headers=h("owner_c"),
                       json={"inbox_rules": {"task.assigned": ["*"]}})
    assert later.status_code == 200, later.text
    assert _stored_rules(world, "owner_c") == {"task.assigned": ["*"]}


def test_a_later_save_over_a_rule_shaped_like_a_query_keeps_the_switch(client, world):
    world.notification_preferences.delete_many({"user_id": "owner_c"})
    world.notification_preferences.insert_one({"user_id": "owner_c",
                                               "inbox_rules": {"$exists": False, "incident.reported": []}})
    later = client.put("/api/notifications/preferences", headers=h("owner_c"),
                       json={"inbox_rules": {"task.assigned": ["*"]}})
    assert later.status_code == 200, later.text
    assert _stored_rules(world, "owner_c") == {"task.assigned": ["*"], "incident.reported": []}


# #2302 8128561285, ruling 2, the sweep: the card's editor save builds its filter from the whole stored form, so it too
# reads each stored value as a value, never as a query.
@pytest.mark.parametrize("field", ["inbox_rules", "email_rules"])
def test_an_editor_save_over_a_stored_rule_shaped_like_a_query_is_saved(client, world, field):
    world.notification_preferences.delete_many({"user_id": "owner_c"})
    world.notification_preferences.insert_one({"user_id": "owner_c", "inbox_enabled": True, "email_enabled": True,
                                               "push_enabled": False, "digest_enabled": True, "inbox_rules": {},
                                               "email_rules": {}, field: {"$exists": False}})
    saved = _editor_save(client, "owner_c", {"task.assigned": ["*"]})
    assert saved.status_code == 200, saved.text
    assert _stored_rules(world, "owner_c") == {"task.assigned": ["*"]}
