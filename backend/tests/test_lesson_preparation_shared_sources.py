"""FF-16-R004: lesson preparation lists what the trainer shared, each with its source and version.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_ps"
ROLES = {"trainer_ps": "trainer", "rider_ps": "rider", "rider_2": "rider", "minor_ps": "rider", "guardian_ps": "parent"}
TODAY = date.today().isoformat()
SOON = (date.today() + timedelta(days=3)).isoformat()


@pytest.fixture(autouse=True)
def _dates_now():
    """Read when each test starts, in UTC like the test barn (see test_practice_assignments)."""
    global TODAY, SOON
    today = datetime.now(timezone.utc).date()
    TODAY, SOON = today.isoformat(), (today + timedelta(days=3)).isoformat()


def h(user="trainer_ps"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "PS", "status": "active", "timezone": "UTC"})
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


def _stable(view):
    return {**view, "source": {k: v for k, v in view["source"].items() if k != "checked_at"}}


def test_switch_off_leaves_preparation_exactly_as_before(client, db, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES")
    baseline = _stable(prep(client))
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    add(client, "r_adult", "ps-add-1", "Two-point, 3 x 1 minute")
    on = _stable(prep(client))
    monkeypatch.delenv("TRAINING_FEATURES")
    assert _stable(prep(client)) == baseline
    assert {k: v for k, v in on.items() if k not in ("shared_sources", "ask_trainer")} == baseline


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
    ask = view["ask_trainer"]
    assert ask["thread"] == "guardian" and "Tia's guardian thread" in ask["note"]
    assert ask["draft"].startswith(f"Questions about Tia's lesson on {SOON}:") and "Tia's practice item" in ask["draft"]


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
    assert "- Which horse will be ridden?" in ask["draft"] and "- Where should we meet you?" in ask["draft"]
    assert "Confirm" not in ask["draft"] and ask["draft"].startswith(f"Questions about my lesson on {SOON}:")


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


def test_a_guardian_whose_consent_is_pending_gets_nothing(client, db):
    add(client, "r_minor", "ps-add-m", "Heels down at the walk")
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"consent_status": "pending"}})
    assert client.get("/api/my-lessons/l_minor/preparation", headers=h("guardian_ps")).status_code == 404


def test_shared_feedback_on_an_archived_item_stays_and_long_lists_say_so(client, db):
    items = [add(client, "r_adult", f"ps-add-{n}", f"Exercise {n}") for n in range(7)]
    respond(client, report(client, items[0], "ps-rep-0", "rider_ps"), "Kept after archiving", shared=True)
    ok(client.patch(f"/api/practice-items/{items[0]['id']}", headers=h(), json={"request_id": "ps-arch", "version": items[0]["version"], "status": "archived"}))
    view = prep(client)
    assert [f["text"] for f in view["shared_sources"]["feedback"]] == ["Kept after archiving"]
    assert len(view["shared_sources"]["homework"]) == 6 and "(1 more practice item is not listed here.)" in view["ask_trainer"]["draft"]


@pytest.mark.parametrize("user,lesson,status", [("rider_ps", "l_adult", 403), ("rider_ps", "l_adult", 404),
                                                 ("guardian_ps", "l_minor", 403), ("minor_ps", "l_minor", 404)])
def test_any_other_refusal_from_the_practice_view_propagates(client, db, monkeypatch, user, lesson, status):
    """Only a minor reached other than through their guardian turns a 403 into guardian_asks; a guardian's 403 or any 404 propagates."""
    from fastapi import HTTPException
    from core import practice_assignments

    async def refuse(*args, **kwargs):
        raise HTTPException(status, "Refused")
    monkeypatch.setattr(practice_assignments, "family_view", refuse)
    assert client.get(f"/api/my-lessons/{lesson}/preparation", headers=h(user)).status_code == status


def test_every_checklist_question_reaches_the_draft(client, db):
    from core import lesson_preparation as lp
    db.lessons.update_one({"id": "l_adult"}, {"$unset": {"horse_name": "", "location_name": "", "trainer_name": "", "duration_min": ""}})
    view = prep(client)
    assert len([line for line in view["ask_trainer"]["draft"].splitlines() if line.endswith("?")]) == len(view["questions"]) == 4
    assert {q["field"] for q in view["questions"]} <= set(lp.TRAINER_QUESTIONS)


def test_a_missing_item_version_is_left_out_not_printed(client, db):
    item = add(client, "r_adult", "ps-add-1", "Legacy item")
    db.practice_items.update_one({"id": item["id"]}, {"$unset": {"text_version": ""}})
    draft = prep(client)["ask_trainer"]["draft"]
    assert '"Legacy item":' in draft and "version" not in draft


def test_only_the_ten_most_recent_shared_responses_are_listed(client, db):
    item = add(client, "r_adult", "ps-add-1", "Two-point")
    for n in range(11):
        respond(client, report(client, item, f"ps-rep-{n}", "rider_ps"), f"Response {n}", shared=True)
    shared = prep(client)["shared_sources"]
    assert len(shared["feedback"]) == 10 and any("10 most recent" in g for g in shared["gaps"])



def _mislabel(db, account):
    db.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult", "account_user_id": account}})


def _admit_account_links(monkeypatch, db, *modules):
    """Visibility as it was before #684: an account link admitted the rider on the record's own label.

    #684 now stops a mislabelled minor at visible_riders (404). These tests keep practice's own
    refusal under test as the second layer, by restoring the old, looser visibility.
    """
    from core import own_lessons
    real = own_lessons.visible_riders

    async def looser(database, user):
        rows = await real(database, user)
        seen = {r["id"] for r in rows}
        linked = await database.riders.find({"barn_id": user.get("barn_id"), "account_user_id": user.get("id")}, {"_id": 0}).to_list(50)
        return rows + [r for r in linked if r["id"] not in seen]
    monkeypatch.setattr(own_lessons, "visible_riders", looser)
    for module in modules:
        monkeypatch.setattr(module, "visible_riders", looser)


@pytest.mark.parametrize("looser", [False, True])
def test_the_payer_of_a_minor_whose_record_wrongly_says_adult_gets_no_trainer_text(client, db, monkeypatch, looser):
    db.users.insert_one({"id": "payer_ps", "email": "payer_ps@example.test", "full_name": "payer", "role": "horse_owner", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    ROLES["payer_ps"] = "horse_owner"
    try:
        add(client, "r_minor", "ps-add-m", "Heels down at the walk")
        _mislabel(db, "payer_ps")
        if not looser:  # #684: the payer cannot see the minor's lesson at all
            refused = client.get("/api/my-lessons/l_minor/preparation", headers=h("payer_ps"))
            assert refused.status_code == 404 and "Heels down" not in refused.text
            return
        from core import lesson_preparation
        _admit_account_links(monkeypatch, db, lesson_preparation)
        view = prep(client, "l_minor", "payer_ps")
        assert view["ask_trainer"] == {"available": False, "reason": "guardian_asks"} and "Heels down" not in str(view)
        assert view["shared_sources"]["gaps"][0] == "A guardian keeps this rider's practice list and asks the trainer for them."
    finally:
        ROLES.pop("payer_ps")


def test_a_guardian_who_is_also_the_payer_still_prepares_with_the_homework(client, db):
    add(client, "r_minor", "ps-add-m", "Heels down at the walk")
    _mislabel(db, "guardian_ps")
    view = prep(client, "l_minor", "guardian_ps")
    assert [x["text"] for x in view["shared_sources"]["homework"]] == ["Heels down at the walk"] and view["ask_trainer"]["thread"] == "guardian"


def test_a_trainer_confirmed_ai_item_keeps_its_note_here_too(client, db):
    # FF-16-R003: the note goes wherever the item's text goes.
    add(client, "r_adult", "ps-add-ai", "Heels down")
    db.practice_items.update_one({"create_request_id": "ps-add-ai"}, {"$set": {"ai_drafted": True}})
    add(client, "r_adult", "ps-add-own", "Sitting trot")
    homework = prep(client)["shared_sources"]["homework"]
    assert [(x["text"], x.get("ai_note")) for x in homework] == [
        ("Heels down", "Drafted with AI, confirmed by your trainer."), ("Sitting trot", None)]
