"""FF-16-R009: a rider's recorded history, compared side by side with no invented score.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_rh"
ROLES = {"trainer_rh": "trainer", "trainer_2": "trainer", "manager_rh": "barn_manager", "groom_rh": "groom", "rider_rh": "rider",
         "minor_rh": "rider", "guardian_rh": "parent", "stranger_rh": "parent", "other_bm": "barn_manager"}


def h(user="trainer_rh"):
    barn = "barn_rh_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def result(rid, event, outcome="completed", published=True, **numbers):
    res = {"outcome": outcome, "source": {"kind": "show_office_results", "reference": f"Sheet {rid}"},
           **{k: numbers.get(k) for k in ("placing", "class_size", "score", "time_seconds", "faults")},
           "recorded_by_user_id": "trainer_rh", "recorded_at": "2026-10-01T00:00:00+00:00"}
    review = {"feedback": "Good round", "next_steps": None, "private": "PRIVATE-REVIEW"}
    record = {"id": rid, "barn_id": BARN, "event_id": event, "entry_id": f"e_{rid}", "rider_id": "r_adult", "division_id": "d1",
              "version": 1, "result": res, "review": review}
    if published:
        from core.training_event_results import _public
        record["published"] = {"public": _public(record), "at": "2026-10-02T00:00:00+00:00", "by_user_id": "trainer_rh"}
    return record


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice,events,results")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "RH", "status": "active"}, {"id": "barn_rh_other", "name": "O", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_rh_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active",
                            "minor_status": "minor_13_to_17" if uid == "minor_rh" else "adult"})
    d.student_profiles.insert_many([
        {"id": "s_rider", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_rh"},
        {"id": "s_minor", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "minor_rh"}])
    d.riders.insert_many([
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_rider", "minor_status": "adult", "trainer_id": "trainer_rh"},
        {"id": "r_minor", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "s_minor", "minor_status": "minor_13_to_17", "trainer_id": "trainer_rh"}])
    d.guardian_links.insert_one({"id": "gl", "barn_id": BARN, "guardian_user_id": "guardian_rh", "student_profile_id": "s_minor",
                                 "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    d.training_events.insert_many([
        {"id": "ev_dressage", "barn_id": BARN, "status": "closed", "title": "Autumn Dressage", "discipline": "Dressage",
         "start_date": "2026-09-10", "divisions": [{"id": "d1", "name": "Training Level"}]},
        {"id": "ev_jump", "barn_id": BARN, "status": "closed", "title": "Fall Jumpers", "discipline": "Show jumping",
         "start_date": "2026-09-20", "divisions": [{"id": "d1", "name": "0.9 m"}]},
        {"id": "ev_draft", "barn_id": BARN, "status": "draft", "title": "Draft", "discipline": "Dressage", "start_date": "2026-09-30"}])
    d.training_event_results.insert_many([
        result("res_d1", "ev_dressage", score=68.5, placing=2, class_size=9),
        result("res_d2", "ev_dressage", score=None, placing=4, class_size=7),
        result("res_j1", "ev_jump", faults=4, time_seconds=61.2),
        result("res_unpub", "ev_jump", published=False, faults=0),
        result("res_draft", "ev_draft", score=70.0)])
    d.lessons.insert_many([
        {"id": "l_done", "barn_id": BARN, "rider_id": "r_adult", "trainer_id": "trainer_rh", "trainer_name": "T", "focus": "Canter work",
         "start_time": "2026-10-01T15:00:00+00:00", "completed": True, "rating": 4, "notes": "PRIVATE-LESSON"},
        {"id": "l_given", "barn_id": BARN, "rider_id": "r_adult", "substitute_rider_id": "r_minor", "trainer_id": "trainer_rh",
         "start_time": "2026-10-02T15:00:00+00:00", "completed": True},
        {"id": "l_open", "barn_id": BARN, "rider_id": "r_adult", "trainer_id": "trainer_rh", "start_time": "2026-10-03T15:00:00+00:00"}])
    d.practice_items.insert_one({"id": "pi1", "barn_id": BARN, "rider_id": "r_adult", "create_request_id": "rq1", "status": "active",
                                 "text": "Two-point, 3 x 2 min", "text_version": 2,
                                 "versions": [{"text_version": 1, "text": "Two-point, 3 x 1 min", "replaced_at": "2026-10-05"}]})
    d.practice_reports.insert_one({"id": "pr1", "barn_id": BARN, "rider_id": "r_adult", "item_id": "pi1", "item_version": 1,
                                   "practiced_on": "2026-10-04", "note": "Did it", "reported_at": "2026-10-04T10:00:00+00:00"})
    return d


def hist(client, rider="r_adult", user="trainer_rh"):
    return client.get(f"/api/riders/{rider}/history", headers=h(user))


def compare(client, keys, rider="r_adult", user="trainer_rh"):
    return client.get(f"/api/riders/{rider}/history/compare", params={"select": ",".join(keys)}, headers=h(user))


def test_staff_history_lists_every_recorded_piece_with_its_source(client, db):
    view = ok(hist(client))
    keys = [p["key"] for p in view["pieces"]]
    assert keys == ["practice_report:pr1", "lesson:l_done", "event_result:res_j1", "event_result:res_unpub",
                    "event_result:res_d1", "event_result:res_d2"]
    by = {p["key"]: p for p in view["pieces"]}
    assert by["event_result:res_d1"]["discipline"] == "Dressage" and by["event_result:res_d1"]["source"]["kind"] == "show_office_results"
    assert by["event_result:res_unpub"]["published"] is False and by["lesson:l_done"]["values"] == {"trainer_rating": 4}
    assert by["practice_report:pr1"]["title"] == "Two-point, 3 x 1 min"  # the version the rider reported against
    assert view["score"] is None and "PRIVATE" not in str(view)


def test_a_family_sees_only_published_results_and_no_trainer_rating(client, db):
    view = ok(hist(client, user="rider_rh"))
    keys = {p["key"] for p in view["pieces"]}
    assert "event_result:res_unpub" not in keys and "event_result:res_draft" not in keys
    by = {p["key"]: p for p in view["pieces"]}
    assert by["lesson:l_done"]["values"] == {} and "published" not in by["event_result:res_d1"]
    assert "trainer_rh" not in str(view) and "recorded_at" not in str(view) and "PRIVATE" not in str(view)


def test_within_a_discipline_missing_numbers_are_unknown_not_zero(client, db):
    view = ok(compare(client, ["event_result:res_d1", "event_result:res_d2"], user="rider_rh"))
    [group] = view["groups"]
    assert group["discipline"] == "Dressage" and group["fields"] == ["class_size", "outcome", "placing", "score"]
    by = {p["key"]: p for p in group["pieces"]}
    assert by["event_result:res_d2"]["unknown"] == ["score"] and by["event_result:res_d2"]["values"]["score"] is None
    assert by["event_result:res_d1"]["unknown"] == [] and view["score"] is None


def test_different_disciplines_are_never_set_against_each_other(client, db):
    view = ok(compare(client, ["event_result:res_d1", "event_result:res_j1", "lesson:l_done"]))
    assert [g["discipline"] for g in view["groups"]] == ["Dressage", "Not recorded", "Show jumping"]
    jump = next(g for g in view["groups"] if g["discipline"] == "Show jumping")
    assert jump["fields"] == ["faults", "outcome", "time_seconds"] and "score" not in jump["fields"]
    assert any("separate groups" in n for n in view["notes"]) and view["score"] is None


@pytest.mark.parametrize("keys", [["event_result:res_d1"], ["event_result:res_d1"] * 2,
                                  [f"lesson:x{n}" for n in range(9)], []])
def test_a_comparison_needs_two_to_eight_different_pieces(client, db, keys):
    assert compare(client, keys).status_code == 422


def test_a_piece_the_reader_may_not_see_is_not_found(client, db):
    assert compare(client, ["event_result:res_d1", "event_result:res_unpub"], user="rider_rh").status_code == 404
    assert compare(client, ["event_result:res_d1", "lesson:l_given"]).status_code == 404  # a substitute rode it
    assert compare(client, ["event_result:res_d1", "event_result:res_draft"]).status_code == 404
    assert compare(client, ["event_result:res_d1", "lesson:l_open"]).status_code == 404  # not completed


def test_results_join_only_while_the_results_switch_is_on(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    view = ok(hist(client))
    assert not any(p["kind"] == "event_result" for p in view["pieces"]) and view["gaps"] == ["Event results are not switched on here."]
    monkeypatch.setenv("TRAINING_FEATURES", "events,results")
    assert hist(client).status_code == 404


def test_a_guardian_reads_for_their_ward_and_the_minor_alone_does_not(client, db):
    db.training_event_results.update_many({}, {"$set": {"rider_id": "r_minor"}})
    assert [p["key"] for p in ok(hist(client, "r_minor", "guardian_rh"))["pieces"] if p["kind"] == "event_result"] == [
        "event_result:res_j1", "event_result:res_d1", "event_result:res_d2"]
    assert hist(client, "r_minor", "minor_rh").status_code == 403


@pytest.mark.parametrize("user,status", [("stranger_rh", 404), ("other_bm", 404), ("groom_rh", 403), ("trainer_2", 403)])
def test_others_cannot_read_it(client, db, user, status):
    assert hist(client, user=user).status_code == status


def test_reading_writes_nothing(client, db):
    before = {c: list(db[c].find({}, {"_id": 0})) for c in ("training_event_results", "lessons", "practice_reports")}
    ok(compare(client, ["event_result:res_d1", "practice_report:pr1"]))
    assert {c: list(db[c].find({}, {"_id": 0})) for c in before} == before


def test_a_family_keeps_the_published_copy_after_staff_edit_the_record(client, db):
    db.training_event_results.update_one({"id": "res_d1"}, {"$set": {"result.score": 99.0}})
    family = {p["key"]: p for p in ok(hist(client, user="rider_rh"))["pieces"]}
    staff = {p["key"]: p for p in ok(hist(client))["pieces"]}
    assert family["event_result:res_d1"]["values"]["score"] == 68.5
    assert staff["event_result:res_d1"]["values"]["score"] == 99.0 and staff["event_result:res_d1"]["published_is_current"] is False


def test_another_riders_results_never_appear(client, db):
    other = result("res_other", "ev_jump", faults=8)
    db.training_event_results.insert_one({**other, "rider_id": "r_minor", "entry_id": "e_other"})
    assert "event_result:res_other" not in str(ok(hist(client)))
