"""FF-16-R004: lesson preparation lists what the trainer shared, each with its source and version.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from core.auth import create_token

BARN = "barn_ps"
ROLES = {"trainer_ps": "trainer", "rider_ps": "rider", "rider_2": "rider", "minor_ps": "rider", "guardian_ps": "parent"}
TODAY = date.today().isoformat()
SOON = (date.today() + timedelta(days=3)).isoformat()


def h(user="trainer_ps"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "PS", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active",
                            "minor_status": "minor_13_to_17" if uid == "minor_ps" else "adult"})
    d.student_profiles.insert_many([
        {"id": "s_rider", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_ps"},
        {"id": "s_rider2", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_2"},
        {"id": "s_minor", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "minor_ps"}])
    d.riders.insert_many([
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_rider", "minor_status": "adult", "trainer_id": "trainer_ps"},
        {"id": "r_adult2", "barn_id": BARN, "full_name": "Bea", "student_profile_id": "s_rider2", "minor_status": "adult", "trainer_id": "trainer_ps"},
        {"id": "r_minor", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "s_minor", "minor_status": "minor_13_to_17",
         "trainer_id": "trainer_ps"}])
    d.guardian_links.insert_one({"id": "gl", "barn_id": BARN, "guardian_user_id": "guardian_ps", "student_profile_id": "s_minor",
                                 "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    lesson = lambda i, rider, **f: {"id": i, "barn_id": BARN, "rider_id": rider, "trainer_id": "trainer_ps", "trainer_name": "Taylor",
                                    "horse_name": "Cedar", "location_name": "Arena", "start_time": f"{SOON}T17:00:00+00:00",
                                    "duration_min": 45, "updated_at": "2026-10-20T10:00:00+00:00", **f}
    d.lessons.insert_many([lesson("l_adult", "r_adult"), lesson("l_adult2", "r_adult2"), lesson("l_minor", "r_minor"),
                           lesson("l_done", "r_adult", completed=True)])
    return d


def add(client, rider, rid, text):
    return ok(client.post(f"/api/riders/{rider}/practice-items", headers=h(), json={"request_id": rid, "text": text}))


def report(client, item, rid, user):
    return ok(client.post(f"/api/practice-items/{item['id']}/reports", headers=h(user), json={
        "request_id": rid, "item_version": item["text_version"], "practiced_on": TODAY}))


def respond(client, rep, text, shared):
    return ok(client.put(f"/api/practice-reports/{rep['id']}/response", headers=h(), json={"text": text, "shared": shared}))


def prep(client, lesson="l_adult", user="rider_ps"):
    return ok(client.get(f"/api/my-lessons/{lesson}/preparation", headers=h(user)))["preparation"]


def test_switch_off_leaves_preparation_exactly_as_before(client, db, monkeypatch):
    item = add(client, "r_adult", "ps-add-1", "Two-point, 3 x 1 minute")
    monkeypatch.delenv("TRAINING_FEATURES")
    view = prep(client)
    assert "shared_sources" not in view and "ask_trainer" not in view and item["text"] not in str(view)


def test_an_adult_rider_sees_their_homework_and_only_shared_feedback_with_sources(client, db):
    item = add(client, "r_adult", "ps-add-1", "Two-point, 3 x 1 minute")
    other = add(client, "r_adult", "ps-add-2", "Sitting trot without stirrups")
    respond(client, report(client, item, "ps-rep-1", "rider_ps"), "Shorter reins next time", shared=True)
    respond(client, report(client, other, "ps-rep-2", "rider_ps"), "PRIVATE trainer note", shared=False)
    view = prep(client)
    shared = view["shared_sources"]
    assert [(h_["text"], h_["source"]["kind"], h_["source"]["text_version"]) for h_ in shared["homework"]] == [
        ("Two-point, 3 x 1 minute", "practice_item", 1), ("Sitting trot without stirrups", "practice_item", 1)]
    assert [(f["text"], f["source"]["item_id"], f["source"]["item_version"]) for f in shared["feedback"]] == [
        ("Shorter reins next time", item["id"], 1)]
    assert "PRIVATE" not in str(view)
    ask = view["ask_trainer"]
    assert ask["available"] is True and ask["sent"] is False and ask["thread"] == "rider"
    assert "Two-point, 3 x 1 minute" in ask["draft"] and "Nothing is sent" in ask["note"]


def test_another_riders_items_never_appear(client, db):
    add(client, "r_adult2", "ps-add-b", "Bea's own homework")
    view = prep(client)
    assert "Bea's own homework" not in str(view) and view["shared_sources"]["homework"] == []
    assert any("not added practice items" in g for g in view["shared_sources"]["gaps"])


def test_an_archived_item_is_gone_and_a_changed_item_flags_its_old_feedback(client, db):
    item = add(client, "r_adult", "ps-add-1", "Two-point, 3 x 1 minute")
    gone = add(client, "r_adult", "ps-add-2", "Retired exercise")
    respond(client, report(client, item, "ps-rep-1", "rider_ps"), "Good", shared=True)
    ok(client.patch(f"/api/practice-items/{gone['id']}", headers=h(), json={"request_id": "ps-arch", "version": gone["version"], "status": "archived"}))
    ok(client.patch(f"/api/practice-items/{item['id']}", headers=h(), json={"request_id": "ps-edit", "version": item["version"],
                                                                          "text": "Two-point, 3 x 2 minutes"}))
    shared = prep(client)["shared_sources"]
    assert [x["text"] for x in shared["homework"]] == ["Two-point, 3 x 2 minutes"] and shared["homework"][0]["source"]["text_version"] == 2
    assert shared["feedback"][0]["source"]["item_version"] == 1 and shared["feedback"][0]["source"]["item_changed_since"] is True


def test_a_guardian_prepares_for_their_ward_in_the_guardian_thread(client, db):
    add(client, "r_minor", "ps-add-m", "Heels down at the walk")
    view = prep(client, "l_minor", "guardian_ps")
    assert [x["text"] for x in view["shared_sources"]["homework"]] == ["Heels down at the walk"]
    assert view["ask_trainer"]["thread"] == "guardian" and "guardian is included" in view["ask_trainer"]["note"]


def test_a_minors_own_login_gets_no_trainer_text_and_no_ask(client, db):
    add(client, "r_minor", "ps-add-m", "Heels down at the walk")
    view = prep(client, "l_minor", "minor_ps")
    assert view["available"] is True and view["facts"]["trainer_name"] == "Taylor"  # the schedule facts stay
    assert "Heels down" not in str(view) and view["shared_sources"]["homework"] == []
    assert view["ask_trainer"] == {"available": False, "reason": "guardian_asks"}


def test_a_completed_lesson_has_no_shared_sources(client, db):
    add(client, "r_adult", "ps-add-1", "Two-point")
    view = prep(client, "l_done")
    assert view["available"] is False and "shared_sources" not in view


def test_missing_facts_become_questions_in_the_draft(client, db):
    db.lessons.update_one({"id": "l_adult"}, {"$unset": {"horse_name": "", "location_name": ""}})
    ask = prep(client)["ask_trainer"]
    assert "Confirm your horse with your trainer" in ask["draft"] and "Confirm where to meet your trainer" in ask["draft"]
    assert ask["draft"].startswith(f"Questions before my lesson on {SOON}:")


def test_preparing_writes_nothing(client, db):
    item = add(client, "r_adult", "ps-add-1", "Two-point")
    report(client, item, "ps-rep-1", "rider_ps")
    before = {c: list(db[c].find({}, {"_id": 0})) for c in ("practice_items", "practice_reports", "lessons", "messages")}
    prep(client)
    assert {c: list(db[c].find({}, {"_id": 0})) for c in before} == before


def test_a_revoked_guardian_link_ends_the_preparation(client, db):
    add(client, "r_minor", "ps-add-m", "Heels down at the walk")
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    assert client.get("/api/my-lessons/l_minor/preparation", headers=h("guardian_ps")).status_code == 404
