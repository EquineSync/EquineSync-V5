"""R006/R007. Exercise the family projection and preview through the authenticated program routes."""
from datetime import date, timedelta

import pytest

from core.auth import create_token
from tests.test_training_program_updates import BARN, _dates_now, act, code, done, h, ok, preview, publish


PATH = "/api/horses/h1/training-updates"


def account(db, uid, role, name, *, minor=False):
    person = {"id": uid, "barn_id": BARN, "role": role, "email": f"{uid}@example.test",
              "full_name": name, "email_verified": True, "account_status": "active", "role_status": "active",
              "birthdate": "2012-05-01" if minor else "1980-01-01",
              "minor_status": "minor_13_to_17" if minor else "adult"}
    db.users.insert_one(person)
    if minor:
        db.student_profiles.insert_one({"id": f"sp-{uid}", "barn_id": BARN, "user_id": uid,
                                        "birthdate": person["birthdate"], "minor_status": person["minor_status"]})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def link(db, child, guardian):
    db.guardian_links.insert_one({"id": f"link-{child}-{guardian}", "barn_id": BARN,
                                 "student_profile_id": f"sp-{child}", "guardian_user_id": guardian,
                                 "status": "active", "version": 1, "authority_scopes": ["COMMUNICATION"]})


def owners(db, first, *others):
    db.horses.update_one({"id": "h1", "barn_id": BARN},
                         {"$set": {"owner_id": first, "secondary_owner_ids": list(others)}})


def family(client, headers):
    return client.get(PATH, params={"view": "family"}, headers=headers)


def share(client, work, rid):
    return ok(publish(client, work, ok(preview(client, work))["preview_version"], rid=rid))


def next_session(client, first, slot, *, work_date=None):
    [row] = ok(client.post(f"/api/training-enrollments/{first['enrollment_id']}/work", headers=h(),
                           json={"request_id": f"plan-slot-{slot}", "slot": slot, "date": work_date or first["date"]}))["items"]
    row = ok(act(client, row, "complete", f"complete-slot-{slot}", performer_user_id="trainer_pu",
                 segments=[{"category": "ride", "measured_minutes": 15}]))
    return ok(act(client, row, "brief-update", f"accept-slot-{slot}", decision="accept", text=f"Session {slot}."))


def test_family_history_uses_the_addressed_wards_of_each_publication(client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    parent = account(db, "parent_a3", "parent", "Kim Lee")
    for child, name in [("kid_1", "Tia Lee"), ("kid_2", "Sam Lee")]:
        account(db, child, "rider", name, minor=True)
        link(db, child, "parent_a3")
    owners(db, "kid_1")
    single = share(client, done, "publish-single")
    owners(db, "kid_1", "kid_2")
    both = share(client, next_session(client, done, 2), "publish-both")
    owners(db, "parent_a3")
    own = share(client, next_session(client, done, 3), "publish-own")
    owners(db, "kid_1", "kid_2")
    ward_rows = {r["id"]: r for r in ok(family(client, parent))["items"]}
    assert set(ward_rows) == {single["id"], both["id"]}
    assert ward_rows[single["id"]]["for_child"] == "Tia"
    default_rows = ok(client.get(PATH, headers=parent))["items"]
    assert {r["id"]: r for r in default_rows} == ward_rows
    owners(db, "parent_a3", "kid_1", "kid_2")
    rows = {r["id"]: r for r in ok(family(client, parent))["items"]}
    assert set(rows) == {single["id"], both["id"], own["id"]}
    assert rows[single["id"]]["for_child"] == "Tia"
    assert rows[single["id"]]["text"] == f"For Tia: {single['text']}"
    assert set(rows[both["id"]]["for_child"].split(" and ")) == {"Tia", "Sam"}
    assert "for_child" not in rows[own["id"]] and rows[own["id"]]["text"] == own["text"]

    db.guardian_links.update_one({"id": "link-kid_1-parent_a3"}, {"$set": {"restricted_scopes": ["COMMUNICATION"]}})
    rows = {r["id"]: r for r in ok(family(client, parent))["items"]}
    assert set(rows) == {both["id"], own["id"]}
    assert rows[both["id"]]["for_child"] == "Sam"
    monkeypatch.setenv("COMMS_FEATURES", "")
    assert [r["id"] for r in ok(family(client, parent))["items"]] == [own["id"]]


def test_staff_owner_and_guardian_have_separate_family_and_management_reads(client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    first = share(client, done, "before-owner-change")
    account(db, "kid_1", "rider", "Tia Lee", minor=True)
    link(db, "kid_1", "manager_pu")
    owners(db, "manager_pu")
    mine = share(client, next_session(client, done, 2), "own-publication")
    changed = ok(act(client, done, "correction", "correct-original", field="segments",
                     value=[{"category": "lunge", "measured_minutes": 20}], reason="Activity correction"))
    changed = ok(act(client, changed, "brief-update", "accept-correction", decision="accept"))
    owners(db, "kid_1")
    ward = share(client, changed, "ward-publication")
    owners(db, "manager_pu", "kid_1")
    manager = h("manager_pu")
    history = ok(client.get(PATH, headers=manager))["items"]
    assert {r["id"] for r in history} == {first["id"], mine["id"], ward["id"]}
    assert all("published_by_user_id" in r for r in history)
    rows = {r["id"]: r for r in ok(family(client, manager))["items"]}
    assert set(rows) == {mine["id"], ward["id"]}
    assert rows[ward["id"]]["for_child"] == "Tia" and "for_child" not in rows[mine["id"]]
    assert all({"preview_version", "published_by_user_id", "audience_user_ids"}.isdisjoint(r) for r in rows.values())
    assert family(client, h("trainer_2")).status_code == 404


def test_adult_rider_needs_current_ownership_and_a_publication_to_them(client, done, isolated_app_database):
    db = isolated_app_database
    rider = account(db, "adult_rider", "rider", "Alex Lee")
    assert family(client, rider).status_code == 404
    share(client, done, "earlier-owner")
    owners(db, "adult_rider")
    assert ok(family(client, rider))["items"] == []
    mine = share(client, next_session(client, done, 2), "adult-rider-update")
    assert [r["id"] for r in ok(family(client, rider))["items"]] == [mine["id"]]
    owners(db, "owner_pu")
    assert family(client, rider).status_code == 404


@pytest.mark.parametrize("publisher,can_read", [("trainer_pu", True), ("manager_pu", False)])
def test_effective_in_app_preview_matches_minor_and_guardian_reads(
        client, done, isolated_app_database, monkeypatch, publisher, can_read):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    children = {}
    for uid, name in [("kid_1", "Tia Lee"), ("kid_2", "Sam Lee")]:
        children[uid] = account(db, uid, "rider", name, minor=True)
        link(db, uid, "owner_pu")  # one directly addressed adult stands for both children
    second_guardian = account(db, "parent_a3", "parent", "Kim Lee")
    link(db, "kid_2", "parent_a3")
    owners(db, "owner_pu", *children)
    db.notification_preferences.insert_one({"user_id": "parent_a3", "owner_update_email": "each"})
    shown = ok(preview(client, done, publisher))
    assert shown["text"] == done["completion"]["brief_update"]["text"]
    assert shown["will_send_notice"] is False
    assert db.training_owner_updates.count_documents({"work_id": done["id"]}) == 0
    readers = shown.get("in_app_audience") or {}
    expected_owners = {"owner_pu": "Name owner_pu"}
    if can_read:
        expected_owners.update(kid_1="Tia Lee", kid_2="Sam Lee")
    assert {u["user_id"]: u["name"] for u in readers.get("owners", [])} == expected_owners
    wards = sorted(readers["wards"], key=lambda ward: ward["user_id"])
    assert wards == [{"user_id": "kid_1", "name": "Tia Lee", "guardian_count": 1},
                     {"user_id": "kid_2", "name": "Sam Lee", "guardian_count": 2}]
    assert readers["reader_count"] == (4 if can_read else 2)
    # The only individually named adults have independent owner standing.
    for private in ("parent_a3", "Kim Lee", "owner_update_email", "'each'", "PRIVATE"):
        assert private not in str(shown)
    receipt = ok(publish(client, done, shown["preview_version"], user=publisher))
    assert [r["id"] for r in ok(family(client, h("owner_pu")))["items"]] == [receipt["id"]]
    assert [r["for_child"] for r in ok(family(client, second_guardian))["items"]] == ["Sam"]
    for headers in children.values():
        assert [r["id"] for r in ok(family(client, headers))["items"]] == ([receipt["id"]] if can_read else [])


def test_guardian_replacement_with_the_same_count_requires_a_fresh_preview(client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    account(db, "kid_1", "rider", "Tia Lee", minor=True)
    first_guardian = account(db, "parent_a3", "parent", "Kim Lee")
    replacement = account(db, "new_parent", "parent", "Bea Lee")
    owners(db, "kid_1")
    link(db, "kid_1", "parent_a3")
    shown = ok(preview(client, done))
    db.guardian_links.update_one({"id": "link-kid_1-parent_a3"}, {"$set": {"status": "revoked"}})
    link(db, "kid_1", "new_parent")
    stale = publish(client, done, shown["preview_version"])
    assert stale.status_code == 409 and code(stale) == "preview_changed"
    assert db.training_owner_updates.count_documents({"work_id": done["id"]}) == 0
    fresh = ok(preview(client, done))
    receipt = ok(publish(client, done, fresh["preview_version"]))
    assert ok(publish(client, done, fresh["preview_version"]))["id"] == receipt["id"]
    assert receipt["delivery"]["state"] == "published" and receipt["delivery"]["notice"] == "not_sent"
    assert family(client, first_guardian).status_code == 404
    assert [r["for_child"] for r in ok(family(client, replacement))["items"]] == ["Tia"]


def test_family_projection_stays_in_the_active_barn_and_behind_programs(client, done, monkeypatch):
    shared = share(client, done, "programs-on")
    assert [r["id"] for r in ok(family(client, h("owner_pu")))["items"]] == [shared["id"]]
    assert family(client, h("other_bm")).status_code == 404
    monkeypatch.setenv("TRAINING_FEATURES", "")
    refused = family(client, h("owner_pu"))
    assert refused.status_code == 404 and shared["text"] not in refused.text


def test_guardians_exchanging_wards_invalidates_preview_with_identical_readers_and_counts(
        client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    for uid, name in [("kid_1", "Tia Lee"), ("kid_2", "Sam Lee")]:
        account(db, uid, "rider", name, minor=True)
    for uid, name in [("parent_a3", "Kim Lee"), ("new_parent", "Bea Lee")]:
        account(db, uid, "parent", name)
    owners(db, "kid_1", "kid_2")
    link(db, "kid_1", "parent_a3")
    link(db, "kid_2", "new_parent")
    shown = ok(preview(client, done))
    db.guardian_links.update_many({"barn_id": BARN, "id": {"$in": ["link-kid_1-parent_a3", "link-kid_2-new_parent"]}},
                                  {"$set": {"status": "revoked"}})
    link(db, "kid_1", "new_parent")
    link(db, "kid_2", "parent_a3")
    stale = publish(client, done, shown["preview_version"])
    assert stale.status_code == 409 and code(stale) == "preview_changed"
    assert db.training_owner_updates.count_documents({"work_id": done["id"]}) == 0
    fresh = ok(preview(client, done))
    assert fresh["in_app_audience"] == shown["in_app_audience"]
    assert fresh["preview_version"] != shown["preview_version"]


def test_minor_family_read_finds_the_permitted_update_beyond_200_withheld_sessions(
        client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    minor = account(db, "kid_1", "rider", "Tia Lee", minor=True)
    owners(db, "owner_pu", "kid_1")
    latest_day = date.fromisoformat(done["date"])
    older_day = (latest_day - timedelta(days=201)).isoformat()
    db.training_enrollments.update_one({"id": done["enrollment_id"]}, {"$set": {"effective_from": older_day}})
    readable = share(client, next_session(client, done, 2, work_date=older_day), "older-eligible-author")
    shown = ok(preview(client, done, "manager_pu"))
    assert [p["user_id"] for p in shown["in_app_audience"]["owners"]] == ["owner_pu"]
    latest = ok(publish(client, done, shown["preview_version"], user="manager_pu"))

    # Scale just the stored history. Each snapshot has a different work/date and
    # request ID. The two actual authors, decisions and stamps come from the routes.
    template = db.training_owner_updates.find_one({"id": latest["id"]}, {"_id": 0})
    work = db.training_program_work.find_one({"id": done["id"]}, {"_id": 0})
    updates, sessions = [], []
    for offset in range(1, 201):
        day = (latest_day - timedelta(days=offset)).isoformat()
        wid, uid = f"work-{day}", f"published-{day}"
        updates.append({**template, "id": uid, "work_id": wid, "date": day, "request_id": f"share-{day}"})
        brief = {**work["completion"]["brief_update"], "published_update_id": uid}
        sessions.append({**work, "id": wid, "date": day, "create_request_id": f"plan-{day}",
                         "completion": {**work["completion"], "brief_update": brief}})
    db.training_program_work.insert_many(sessions)
    db.training_owner_updates.insert_many(updates)

    newest_200 = [latest["id"]] + [u["id"] for u in updates[:199]]
    assert [r["id"] for r in ok(family(client, h("owner_pu")))["items"]] == newest_200
    assert [r["id"] for r in ok(client.get(PATH, headers=h("manager_pu")))["items"]] == newest_200
    audit = {"action": "minor_communication.owner_update_hidden", "barn_id": BARN}
    previous = db.audit_log.distinct("_id", audit)
    items = ok(family(client, minor))["items"]
    assert [(r["id"], r["text"]) for r in items] == [(readable["id"], readable["text"])]
    assert latest["text"] not in str(items)
    new_events = list(db.audit_log.find({**audit, "_id": {"$nin": previous}}))
    assert [e["metadata"] for e in new_events] == [{"kind": "training", "hidden": 201, "shown": 1}]


def test_verification_after_publication_does_not_add_a_direct_reader_to_new_copy(
        client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")
    owners(db, "owner_pu", "owner_b")
    # Retain a publication with the actual pre-stamp schema, independent of the
    # internal field name chosen for future direct-reader snapshots.
    legacy = share(client, done, "legacy")
    publications = db.training_owner_updates
    legacy_fields = ("id barn_id work_id horse_id enrollment_id date text revision replaces_update_id superseded_by "
                     "brief_decided_at audience_user_ids preview_version cadence published_at published_by_user_id "
                     "delivery request_id author_may_reach_minors").split()
    old_row = publications.find_one({"id": legacy["id"]}, dict.fromkeys(legacy_fields, 1))
    publications.replace_one({"_id": old_row["_id"]}, old_row)

    later = next_session(client, done, 2)
    db.users.update_one({"id": "owner_b"}, {"$set": {"email_verified": False}})
    shown = ok(preview(client, later))
    assert {p["user_id"] for p in shown["audience"]} == {"owner_pu", "owner_b"}
    assert [p["user_id"] for p in shown["in_app_audience"]["owners"]] == ["owner_pu"]
    assert shown["in_app_audience"]["reader_count"] == 1
    receipt = ok(publish(client, later, shown["preview_version"], rid="one-direct-reader"))
    assert set(receipt["audience_user_ids"]) == {"owner_pu", "owner_b"}
    assert family(client, h("owner_b")).status_code == 403
    db.users.update_one({"id": "owner_b"}, {"$set": {"email_verified": True}})
    assert [r["id"] for r in ok(family(client, h("owner_b")))["items"]] == [legacy["id"]]
    direct = ok(family(client, h("owner_pu")))["items"]
    assert {r["id"] for r in direct} == {legacy["id"], receipt["id"]}
    # FF-13-R009: the goal line is published beside the text, shown in the preview and the family read, so it is no
    # direct-reader stamp.
    stamp_keys = publications.find_one({"id": receipt["id"]}).keys() - old_row.keys() - {"goals"}
    assert stamp_keys and stamp_keys.isdisjoint(shown)
    assert all(stamp_keys.isdisjoint(row) and "audience_user_ids" not in row for row in direct)
    owners(db, "owner_b")
    assert family(client, h("owner_pu")).status_code == 404


def test_later_verified_co_owner_reads_as_guardian_only_for_the_addressed_ward(
        client, done, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    parent = account(db, "parent_a3", "parent", "Kim Lee")
    account(db, "kid_1", "rider", "Tia Lee", minor=True)
    account(db, "other_guardian", "parent", "Sam Lee")
    link(db, "kid_1", "other_guardian")
    link(db, "kid_1", "parent_a3")
    owners(db, "parent_a3", "kid_1")
    db.users.update_one({"id": "parent_a3"}, {"$set": {"email_verified": False}})
    # The manager cannot address the minor directly. Only the other guardian is eligible today.
    shown = ok(preview(client, done, "manager_pu"))
    assert shown["in_app_audience"] == {"owners": [], "reader_count": 1, "wards": [
        {"user_id": "kid_1", "name": "Tia Lee", "guardian_count": 1}]}
    receipt = ok(publish(client, done, shown["preview_version"], user="manager_pu"))
    db.users.update_one({"id": "parent_a3"}, {"$set": {"email_verified": True}})
    [row] = ok(family(client, parent))["items"]
    assert (row["id"], row.get("for_child"), row["text"]) == (receipt["id"], "Tia", f"For Tia: {receipt['text']}")
    db.guardian_links.update_one({"id": "link-kid_1-parent_a3"}, {"$set": {"status": "revoked"}})
    assert ok(family(client, parent))["items"] == []
