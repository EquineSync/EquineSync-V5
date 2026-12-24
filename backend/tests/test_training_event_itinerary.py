"""FF-17-R007: group and personal itineraries, acknowledgement and optional location consent.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import training_events as te
from core.auth import create_token

BARN = "barn_it"
# Always in the future, so the event stays live whenever the suite runs.
DAY = (datetime.now(timezone.utc) + timedelta(days=20)).date().isoformat()
ROOT = "/api/training-events"
OTHER_BARN = "barn_it_other"
ROLES = {"trainer_it": "trainer", "groom_it": "groom", "owner_a": "horse_owner", "owner_b": "horse_owner",
         "rider_c": "rider", "teen_it": "rider", "guardian_it": "parent", "other_bm": "barn_manager"}


def h(user="trainer_it"):
    barn = OTHER_BARN if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events")


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "IT Barn", "status": "active"})
    d.barns.insert_one({"id": OTHER_BARN, "name": "Other Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": OTHER_BARN if uid == "other_bm" else BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.riders.insert_many([{"id": "r_a", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "account_user_id": "owner_a"},
                          {"id": "r_b", "barn_id": BARN, "full_name": "Bea", "minor_status": "adult", "account_user_id": "owner_b"}])
    d.horses.insert_many([{"id": "h_a", "barn_id": BARN, "name": "Apple", "owner_id": "owner_a"},
                          {"id": "h_b", "barn_id": BARN, "name": "Berry", "owner_id": "owner_b"}])
    return d


@pytest.fixture
def event(client, db, on):
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "it-event", "title": "County show", "start_date": DAY,
                                                   "location": "Fairground", "notes": "Staff only: bring cash box",
                                                   "divisions": [{"name": "Novice"}]}))
    opened = ok(client.post(f"{ROOT}/{made['id']}/status", headers=h(), json={"request_id": "it-open", "version": made["version"], "status": "open"}))
    for rider, horse in (("r_a", "h_a"), ("r_b", "h_b")):
        ok(client.post(f"{ROOT}/{opened['id']}/entries", headers=h(), json={
            "request_id": f"it-entry-{rider}", "intent": "enter", "rider_id": rider, "horse_id": horse, "division_id": opened["divisions"][0]["id"]}))
    ok(client.post(f"{ROOT}/{opened['id']}/trips", headers=h(), json={
        "request_id": "it-trip", "label": "Big rig", "direction": "to_event", "responsible_user_id": "groom_it",
        "planned_departure_at": f"{DAY}T05:00", "planned_arrival_at": f"{DAY}T07:00", "load": ["h_b", "h_a"], "checklist": []}))
    ok(client.put(f"{ROOT}/{opened['id']}/stabling/h_a", headers=h(), json={"request_id": "it-stall-a", "version": 0, "stall": "A1"}))
    ok(client.put(f"{ROOT}/{opened['id']}/stabling/h_b", headers=h(), json={"request_id": "it-stall-b", "version": 0, "stall": "B2"}))
    duties = ok(client.get(f"{ROOT}/{opened['id']}/duties", headers=h()))
    ok(client.put(f"{ROOT}/{opened['id']}/duties/plan", headers=h(), json={"request_id": "it-rule", "version": duties["version"], "attendance_rule": "whole_event"}))
    for user, rider in (("owner_a", "r_a"), ("owner_b", "r_b")):
        current = ok(client.get(f"{ROOT}/{opened['id']}/duties", headers=h()))
        ok(client.post(f"{ROOT}/{opened['id']}/duties/attendance", headers=h(user),
                       json={"request_id": f"it-agree-{rider}", "version": current["version"], "rider_id": rider, "scope": "whole_event"}))
    current = ok(client.get(f"{ROOT}/{opened['id']}/duties", headers=h()))
    home = next(s for s in current["sections"] if s["key"] == "home_return")
    ok(client.post(f"{ROOT}/{opened['id']}/duties/items/{home['items'][0]['id']}/assign", headers=h(),
                   json={"request_id": "it-assign-a", "version": current["version"], "assignee": {"rider_id": "r_a"}}))
    return opened


def itinerary(client, event, user):
    return ok(client.get(f"{ROOT}/{event['id']}/itinerary", headers=h(user)))


def test_the_group_itinerary_holds_shared_logistics_and_nothing_private(client, event):
    view = itinerary(client, event, "owner_a")
    group = view["group"]
    assert group["event"]["title"] == "County show" and group["event"]["location"] == "Fairground"
    assert group["trips"] == [{"label": "Big rig", "direction": "to_event", "planned_departure_at": f"{DAY}T05:00",
                               "planned_arrival_at": f"{DAY}T07:00", "cancelled": False}]
    assert group["duty_sections"] == ["Arrival", "Departure", "Home return"] and group["roster"] is None
    text = str(group)
    for private in ("Bea", "Berry", "h_b", "B2", "cash box", "groom_it"):
        assert private not in text


def test_the_personal_itinerary_is_only_this_familys(client, event):
    mine = itinerary(client, event, "owner_a")["personal"]
    assert [e["rider_name"] for e in mine["entries"]] == ["Ada"]
    assert mine["trips"][0]["my_horses"] == [{"horse_name": "Apple", "order": 2}]
    assert mine["stabling"] == [{"horse_name": "Apple", "stall": "A1", "nights": []}]
    assert mine["duties"] == [{"section": "Home return", "label": "Unload horses", "status": "open"}]
    other = itinerary(client, event, "owner_b")["personal"]
    assert other["duties"] == [] and other["stabling"][0]["stall"] == "B2" and "Ada" not in str(other) and "Apple" not in str(other)


def test_another_familys_approvals_never_appear(client, db, event):
    db[te.ENTRIES].update_one({"rider_id": "r_b"}, {"$set": {"guardian_review": {"decision": "approved", "by_user_id": "someone"}}})
    assert "approved" not in str(itinerary(client, event, "owner_a"))
    assert itinerary(client, event, "owner_b")["personal"]["entries"][0]["guardian_review"] == "approved"


def test_a_released_roster_names_adults_in_the_group_view(client, db, event):
    current = ok(client.get(f"{ROOT}/{event['id']}", headers=h()))
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "it-release", "version": current["version"], "roster_visibility": "names_released"}))
    db.riders.update_one({"id": "r_b"}, {"$set": {"minor_status": "minor_13_to_17"}})
    roster = itinerary(client, event, "owner_a")["group"]["roster"]
    assert roster == [{"rider_name": "Ada", "division": "Novice"}]


def test_a_removed_relationship_removes_the_personal_itinerary(client, db, event):
    db.riders.update_one({"id": "r_a"}, {"$unset": {"account_user_id": ""}})
    personal = itinerary(client, event, "owner_a")["personal"]
    assert personal["entries"] == [] and personal["trips"] == [] and personal["duties"] == []


def test_acknowledging_a_version_and_seeing_later_changes(client, db, event):
    view = itinerary(client, event, "owner_a")
    assert view["acknowledged_version"] is None and view["changed_since_acknowledged"] is False
    acked = ok(client.post(f"{ROOT}/{event['id']}/itinerary/acknowledge", headers=h("owner_a"), json={"version": view["itinerary_version"]}))
    assert acked["acknowledged_version"] == view["itinerary_version"] and acked["changed_since_acknowledged"] is False
    db.training_event_trips.update_one({}, {"$set": {"planned_departure_at": f"{DAY}T04:30"}})
    later = itinerary(client, event, "owner_a")
    assert later["changed_since_acknowledged"] is True
    stale = client.post(f"{ROOT}/{event['id']}/itinerary/acknowledge", headers=h("owner_a"), json={"version": view["itinerary_version"]})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "itinerary_changed"
    # owner_b acknowledges too; a change only owner_a can see leaves owner_b's acknowledgement current.
    other = itinerary(client, event, "owner_b")
    ok(client.post(f"{ROOT}/{event['id']}/itinerary/acknowledge", headers=h("owner_b"), json={"version": other["itinerary_version"]}))
    db.training_event_stabling.update_one({"horse_id": "h_a"}, {"$set": {"stall": "A9"}})
    assert itinerary(client, event, "owner_a")["changed_since_acknowledged"] is True
    assert itinerary(client, event, "owner_b")["changed_since_acknowledged"] is False


def test_location_sharing_is_optional_and_withdrawable(client, event):
    view = itinerary(client, event, "owner_a")
    assert view["location_sharing"]["consented"] is False and "never depends" in view["location_sharing"]["note"]
    on_ = ok(client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": True}))
    assert on_["location_sharing"]["consented"] is True
    off = ok(client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": False}))
    assert off["location_sharing"]["consented"] is False and [x["consented"] for x in off["location_sharing"]["history"]] == [True, False]
    assert client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": "yes"}).status_code == 422
    assert itinerary(client, event, "owner_a")["personal"]["entries"][0]["state"] == "entered"  # attendance unaffected


def test_staff_get_the_group_view_and_drafts_are_hidden_from_families(client, db, event):
    staff = itinerary(client, event, "trainer_it")
    assert staff["personal"] is None and staff["group"]["event"]["id"] == event["id"]
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "draft"}})
    assert client.get(f"{ROOT}/{event['id']}/itinerary", headers=h("owner_a")).status_code == 404


def test_switch_off_hides_the_itinerary(client, db, event, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES")
    assert client.get(f"{ROOT}/{event['id']}/itinerary", headers=h("owner_a")).status_code == 404


def test_the_version_is_stable_and_returns_when_a_change_is_reverted(client, db, event):
    first = itinerary(client, event, "owner_a")["itinerary_version"]
    assert itinerary(client, event, "owner_a")["itinerary_version"] == first
    db.training_event_trips.update_one({}, {"$set": {"planned_departure_at": f"{DAY}T04:30"}})
    assert itinerary(client, event, "owner_a")["itinerary_version"] != first
    db.training_event_trips.update_one({}, {"$set": {"planned_departure_at": f"{DAY}T05:00"}})
    assert itinerary(client, event, "owner_a")["itinerary_version"] == first


def test_a_cancelled_trip_is_marked_in_both_views(client, db, event):
    db.training_event_trips.update_one({}, {"$set": {"cancelled": True}})
    view = itinerary(client, event, "owner_a")
    assert view["group"]["trips"][0]["cancelled"] is True and view["personal"]["trips"][0]["cancelled"] is True


def test_a_guardian_drafted_request_is_not_shown_as_approved(client, db, event):
    db[te.ENTRIES].update_one({"rider_id": "r_a"}, {"$set": {"guardian_review": {"drafted": True, "decision": "approved"}}})
    assert itinerary(client, event, "owner_a")["personal"]["entries"][0]["guardian_review"] == "drafted_by_guardian"


def test_consent_is_per_person_and_stored_once_with_the_barn(client, db, event):
    ok(client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": True}))
    ok(client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": True}))
    assert itinerary(client, event, "owner_b")["location_sharing"]["consented"] is False
    rows = list(db.training_event_location_consents.find({"event_id": event["id"]}))
    assert len(rows) == 1 and rows[0]["user_id"] == "owner_a" and rows[0]["barn_id"] == BARN
    view = itinerary(client, event, "owner_a")
    ok(client.post(f"{ROOT}/{event['id']}/itinerary/acknowledge", headers=h("owner_a"), json={"version": view["itinerary_version"]}))
    acks = list(db.training_event_itinerary_acks.find({"event_id": event["id"]}))
    assert len(acks) == 1 and acks[0]["barn_id"] == BARN
    unique = {i["name"]: i.get("unique") for i in db.training_event_location_consents.list_indexes()}
    assert unique.get("location_consents_one_per_person") is True


def test_consent_counts_only_while_taking_part_in_a_live_event(client, db, event):
    ok(client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": True}))
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "cancelled"}})
    assert itinerary(client, event, "owner_a")["location_sharing"]["consented"] is False
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "open"}})
    db.riders.update_one({"id": "r_a"}, {"$unset": {"account_user_id": ""}})
    view = itinerary(client, event, "owner_a")
    assert view["location_sharing"]["consented"] is False and view["location_sharing"]["can_consent"] is False
    refused = client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": True})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "not_participating"
    ok(client.put(f"{ROOT}/{event['id']}/location-consent", headers=h("owner_a"), json={"consented": False}))  # withdrawing always works


def _entry(db, event, rider, state="entered", active=True):
    db[te.ENTRIES].insert_one({"id": f"ent_{rider}", "event_id": event["id"], "barn_id": BARN, "rider_id": rider, "state": state,
                               "active": active, "division_id": event["divisions"][0]["id"], "created_at": "2026-10-25T00:00:00+00:00"})


def _consent(client, event, user, value=True):
    return client.put(f"{ROOT}/{event['id']}/location-consent", headers=h(user), json={"consented": value})


def test_another_barn_cannot_read_the_itinerary(client, event):
    assert client.get(f"{ROOT}/{event['id']}/itinerary", headers=h("other_bm")).status_code == 404
    assert _consent(client, event, "other_bm").status_code == 404


def test_an_adult_rider_reads_their_own_itinerary_and_may_consent(client, db, event):
    db.riders.insert_one({"id": "r_c", "barn_id": BARN, "full_name": "Cal", "minor_status": "adult", "account_user_id": "rider_c"})
    _entry(db, event, "r_c")
    view = itinerary(client, event, "rider_c")
    assert [e["rider_name"] for e in view["personal"]["entries"]] == ["Cal"] and "Ada" not in str(view["personal"])
    assert ok(_consent(client, event, "rider_c"))["location_sharing"]["consented"] is True


def _teen(db, guardian="guardian_it", linked_user="teen_it", rider_extra=None):
    db.student_profiles.insert_one({"id": "sp_teen", "barn_id": BARN, "full_name": "Tia", "minor_status": "minor_13_to_17",
                                    **({"linked_user_id": linked_user} if linked_user else {})})
    db.riders.insert_one({"id": "r_teen", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "sp_teen", **(rider_extra or {})})
    db.guardian_links.insert_one({"id": "gl_teen", "barn_id": BARN, "student_profile_id": "sp_teen", "guardian_user_id": guardian,
                                  "status": "active", "authority_scopes": ["EVENT_SIGNUP"], "verified_at": "2026-01-01T00:00:00+00:00"})


def test_a_minor_never_consents_alone_but_their_guardian_may(client, db, event):
    db.users.update_one({"id": "guardian_it"}, {"$set": {"minor_status": "adult"}})
    _teen(db)
    _entry(db, event, "r_teen")
    teen = itinerary(client, event, "teen_it")
    assert [e["rider_name"] for e in teen["personal"]["entries"]] == ["Tia"] and teen["location_sharing"]["can_consent"] is False
    refused = _consent(client, event, "teen_it")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "not_participating"
    assert ok(_consent(client, event, "guardian_it"))["location_sharing"]["consented"] is True


def test_a_pending_request_does_not_allow_consent(client, db, event):
    db[te.ENTRIES].update_one({"rider_id": "r_a"}, {"$set": {"state": "requested"}})
    assert itinerary(client, event, "owner_a")["location_sharing"]["can_consent"] is False
    assert _consent(client, event, "owner_a").status_code == 409


def test_consent_stops_counting_after_the_event_ends(client, db, event):
    ok(_consent(client, event, "owner_a"))
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"start_date": "2026-09-01", "end_date": "2026-09-02"}})
    view = itinerary(client, event, "owner_a")
    assert view["location_sharing"]["consented"] is False and view["location_sharing"]["can_consent"] is False


def test_a_withdrawn_entry_leaves_the_personal_itinerary(client, db, event):
    db[te.ENTRIES].update_one({"rider_id": "r_a"}, {"$set": {"state": "withdrawn", "active": False}})
    personal = itinerary(client, event, "owner_a")["personal"]
    assert personal["entries"] == [] and personal["trips"] == [] and personal["stabling"] == []


def test_documents_name_the_entry_and_a_changed_requirement_changes_the_version(client, db, event):
    view = itinerary(client, event, "owner_a")
    entry_id = view["personal"]["entries"][0]["entry_id"]
    assert [d["entry_id"] for d in view["personal"]["documents"]] == [entry_id]
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"document_requirements": [
        {"key": "coggins", "kind": "coggins", "purpose": "Entry requirement", "required": True}]}})
    after = itinerary(client, event, "owner_a")
    assert after["itinerary_version"] != view["itinerary_version"]
    assert [r["key"] for r in after["personal"]["documents"][0]["requirements"]] == ["coggins"]


def test_acknowledging_and_consenting_are_audited(client, db, event):
    view = itinerary(client, event, "owner_a")
    ok(client.post(f"{ROOT}/{event['id']}/itinerary/acknowledge", headers=h("owner_a"), json={"version": view["itinerary_version"]}))
    ok(_consent(client, event, "owner_a"))
    actions = {row["action"]: row for row in db.audit_log.find({"resource_id": event["id"]})}
    assert actions["training_event.itinerary_acknowledged"]["metadata"]["version"] == view["itinerary_version"]
    assert actions["training_event.location_consent_changed"]["metadata"]["consented"] is True


def test_switch_off_refuses_acknowledging_and_consenting(client, event, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES")
    assert client.post(f"{ROOT}/{event['id']}/itinerary/acknowledge", headers=h("owner_a"), json={"version": "x"}).status_code == 404
    assert _consent(client, event, "owner_a").status_code == 404


def test_a_teen_whose_rider_row_says_adult_still_cannot_consent(client, db, event):
    _teen(db, linked_user=None, rider_extra={"minor_status": "adult", "account_user_id": "teen_it"})
    _entry(db, event, "r_teen")
    assert itinerary(client, event, "teen_it")["location_sharing"]["can_consent"] is False
    assert _consent(client, event, "teen_it").status_code == 409


def test_a_guardian_link_to_oneself_does_not_let_a_minor_consent(client, db, event):
    _teen(db, guardian="teen_it", linked_user=None)
    _entry(db, event, "r_teen")
    assert _consent(client, event, "teen_it").status_code == 409


def _ward_who_is_18(db, event):
    """Tia is 18 and has her own login; her guardian's link stands."""
    db.users.update_one({"id": "guardian_it"}, {"$set": {"minor_status": "adult"}})
    _teen(db)
    db.student_profiles.update_one({"id": "sp_teen"}, {"$set": {"minor_status": "adult"}})
    db.riders.update_one({"id": "r_teen"}, {"$set": {"minor_status": "adult"}})
    _entry(db, event, "r_teen")


def _pays_for_tia(db, payer):
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_teen", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def test_a_guardian_decides_for_a_ward_who_is_18_until_the_rider_takes_over_the_billing(client, db, event):
    _ward_who_is_18(db, event)
    assert itinerary(client, event, "guardian_it")["location_sharing"]["can_consent"] is True
    assert ok(_consent(client, event, "guardian_it"))["location_sharing"]["consented"] is True
    _pays_for_tia(db, "teen_it")  # her own login accepts paying for herself
    assert itinerary(client, event, "guardian_it")["location_sharing"]["can_consent"] is False
    assert _consent(client, event, "guardian_it").status_code == 409
    assert itinerary(client, event, "teen_it")["location_sharing"]["can_consent"] is True


def test_a_guardian_who_still_pays_part_keeps_deciding_after_the_rider_takes_over(client, db, event):
    _ward_who_is_18(db, event)
    _pays_for_tia(db, "teen_it")
    _pays_for_tia(db, "guardian_it")
    assert ok(_consent(client, event, "guardian_it"))["location_sharing"]["consented"] is True


def test_a_guardian_the_barn_bills_for_the_rider_keeps_deciding(client, db, event):
    _ward_who_is_18(db, event)
    _pays_for_tia(db, "teen_it")
    db.riders.update_one({"id": "r_teen"}, {"$set": {"account_user_id": "guardian_it"}})
    assert ok(_consent(client, event, "guardian_it"))["location_sharing"]["consented"] is True


def test_the_last_day_is_judged_in_the_barns_zone(client, db, event, monkeypatch):
    from core import training_event_itinerary as it
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"start_date": "2026-11-14", "end_date": "2026-11-14"}})
    monkeypatch.setattr(it, "_utcnow", lambda: datetime(2026, 11, 15, 2, 0, tzinfo=timezone.utc))  # 9pm on the 14th in New York
    assert itinerary(client, event, "owner_a")["location_sharing"]["can_consent"] is True
    monkeypatch.setattr(it, "_utcnow", lambda: datetime(2026, 11, 15, 6, 0, tzinfo=timezone.utc))  # 1am on the 15th
    assert itinerary(client, event, "owner_a")["location_sharing"]["can_consent"] is False


def test_ones_own_minor_profile_is_never_a_ward_even_if_the_account_says_adult(client, db, event):
    db.users.update_one({"id": "teen_it"}, {"$set": {"minor_status": "adult"}})
    _teen(db, guardian="teen_it", linked_user="teen_it")
    _entry(db, event, "r_teen")
    assert _consent(client, event, "teen_it").status_code == 409
