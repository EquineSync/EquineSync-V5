"""Calendar import, step C2 (founder, 15 Nov 2026): the rows an importer confirms become lessons and past training,
each through the normal lesson or training path and its checks. Standing weekly lessons and planned training wait for
step C3. Real app and MongoDB; the barn keeps Chicago time.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from tests.test_calendar_import import BARN, cal, db, ev, h, past_stamp, rows  # noqa: F401

LESSON_ADA = "20990105T160000"


def commit(client, text, picks, user="trainer_cal", **body):
    return client.post("/api/calendar-import/commit", headers=h(user), json={"ics": text, "rows": picks, **body})


def ok_commit(client, text, picks, **kw):
    response = commit(client, text, picks, **kw)
    assert response.status_code == 200, response.text
    return {r["key"]: r for r in response.json()["results"]}


def key_of(client, text, **kw):
    got = rows(client, text, **kw)
    assert len(got) == 1, got
    return got[0]["key"]


def test_a_confirmed_lesson_is_booked_with_its_calendar_key(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace on Apple", LESSON_ADA, end="20990105T164500"))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    assert result["status"] == "created"
    lesson = db.lessons.find_one({"id": result["id"]}, {"_id": 0})
    assert (lesson["rider_id"], lesson["trainer_id"], lesson["horse_id"], lesson["duration_min"]) == (
        "r_ada", "trainer_cal", "h_apple", 45)
    assert (lesson["calendar_event_key"], lesson["imported_from"], lesson["imported_by_user_id"],
            lesson["calendar_trainer_id"]) == (key, "calendar", "trainer_cal", "trainer_cal")
    # The calendar's title stays out of the lesson: focus is what the rider's family reads in rider history.
    assert lesson.get("focus") is None and "Apple" not in str(lesson.get("notes"))
    # Imported once: the next preview and commit say so, and write nothing more.
    assert rows(client, text)[0]["status"] == "already_here"
    assert ok_commit(client, text, [{"key": key}])[key]["status"] == "already_here"
    assert db.lessons.count_documents({"calendar_event_key": key}) == 1


def test_past_training_is_logged_with_its_calendar_key(client, db):
    stamp = past_stamp(3)   # 15:00 UTC, the same day in Chicago (09:00 or 10:00)
    text = cal(ev("p1", "Schooling Apple", stamp))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    assert result["status"] == "created"
    row = db.training.find_one({"id": result["id"]}, {"_id": 0})
    assert row["horse_id"] == "h_apple" and row["trainer_id"] == "trainer_cal" and row["calendar_event_key"] == key
    assert row["date"] == datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").date().isoformat()
    assert row["notes"] == "Schooling Apple" and row["visibility"] == "internal"


def test_management_imports_for_the_trainer_whose_calendar_it_is(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text, user="manager_cal", trainer_user_id="trainer_two")
    result = ok_commit(client, text, [{"key": key}], user="manager_cal", trainer_user_id="trainer_two")[key]
    assert db.lessons.find_one({"id": result["id"]})["trainer_id"] == "trainer_two"


@pytest.mark.parametrize("kind,person,change,expected", [
    ("lesson", "manager_cal", {"account_status": "closed"}, 403),
    ("training", "trainer_two", {"role": "barn_manager"}, 422),
])
def test_file_write_rechecks_authority_if_it_changes_during_the_row_transaction(client, db, monkeypatch,
                                                                                 kind, person, change, expected):
    from core import schedule_fences

    text = cal(ev("session", "Lesson Ada Lovelace", LESSON_ADA) if kind == "lesson" else
               ev("session", "Schooling Apple", past_stamp(3)))
    acting = {"user": "manager_cal", "trainer_user_id": "trainer_two"}
    key = key_of(client, text, **acting)
    bump = schedule_fences.bump_subject_fences
    changed = False

    async def change_after_snapshot(database, user, subjects, session):
        nonlocal changed
        await bump(database, user, subjects, session)
        if not changed:
            result = await database.users.update_one({"id": person}, {"$set": change})
            assert result.modified_count == 1
            changed = True

    monkeypatch.setattr(schedule_fences, "bump_subject_fences", change_after_snapshot)
    response = commit(client, text, [{"key": key}], **acting)
    assert changed and response.status_code == expected, response.text
    assert db.lessons.count_documents({}) == db.training.count_documents({}) == 0


def test_the_importer_picks_a_rider_or_horse_the_preview_couldnt(client, db):
    text = cal(ev("u1", "Private lesson", LESSON_ADA), ev("p1", "Schooling", past_stamp(3)))
    got = {r["uid"]: r["key"] for r in rows(client, text)}
    results = ok_commit(client, text, [{"key": got["u1"], "rider_id": "r_bea"}, {"key": got["p1"], "horse_id": "h_berry"}])
    lesson = db.lessons.find_one({"id": results[got["u1"]]["id"]})
    training = db.training.find_one({"id": results[got["p1"]]["id"]})
    assert (lesson["rider_id"], training["horse_id"]) == ("r_bea", "h_berry")


def test_a_pick_from_outside_the_barn_or_none_at_all_is_refused(client, db):
    db.riders.insert_one({"id": "r_far", "barn_id": "barn_far", "full_name": "Far Rider", "minor_status": "adult"})
    text = cal(ev("u1", "Private lesson", LESSON_ADA))
    key = key_of(client, text)
    assert ok_commit(client, text, [{"key": key, "rider_id": "r_far"}])[key]["status"] == "needs_choice"
    assert ok_commit(client, text, [{"key": key}])[key]["status"] == "needs_choice"
    assert db.lessons.count_documents({}) == 0


def test_standing_lessons_and_planned_training_wait_for_the_next_step(client, db):
    text = cal(ev("s1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY"),
               ev("f1", "Schooling Berry", "20990105T090000"))
    keys = [r["key"] for r in rows(client, text)]
    results = ok_commit(client, text, [{"key": k} for k in keys])
    assert {r["status"] for r in results.values()} == {"later"}
    assert db.lessons.count_documents({}) == 0 and db.lesson_standing_commitments.count_documents({}) == 0


def test_a_held_standing_lesson_is_held_not_promised_a_later_step(client, db):
    db.lesson_openings.insert_one({"id": "lop1", "barn_id": BARN, "trainer_user_id": "trainer_cal", "status": "active",
                                   "weekday": 0, "start": "17:00"})
    db.lesson_standing_commitments.insert_one({"id": "lsc1", "barn_id": BARN, "opening_id": "lop1", "rider_id": "r_bea",
                                               "status": "active", "starts_on": "2099-01-05", "ends_on": "2099-01-11"})
    text = cal(ev("s1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY;UNTIL=20990223T230000Z"))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    assert result["status"] == "held" and "only part of the series" in result["reasons"][0]


def test_two_events_sharing_an_id_are_both_held(client, db):
    # An export that reuses one UID for two times: the key can't say which is which, so neither goes in.
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA), ev("u1", "Lesson Bea Smith", "20990106T160000"))
    got = rows(client, text)
    assert [r["status"] for r in got] == ["held", "held"] and got[0]["key"] == got[1]["key"]
    assert got[0]["reasons"][0].startswith("Another event in this calendar file has the same event ID")
    assert ok_commit(client, text, [{"key": got[0]["key"], "rider_id": "r_ada"}])[got[0]["key"]]["status"] == "held"
    assert db.lessons.count_documents({}) == 0


def test_a_pick_that_isnt_an_id_needs_a_choice_not_a_server_error(client, db):
    text = cal(ev("u1", "Private lesson", LESSON_ADA), ev("p1", "Schooling", past_stamp(3)))
    got = {r["uid"]: r["key"] for r in rows(client, text)}
    results = ok_commit(client, text, [{"key": got["u1"], "rider_id": {"a": 1}}, {"key": got["p1"], "horse_id": []}])
    assert {r["status"] for r in results.values()} == {"needs_choice"}
    assert db.lessons.count_documents({}) == 0 and db.training.count_documents({}) == 0


def test_skipped_held_and_unknown_rows_write_nothing(client, db):
    text = cal(ev("x1", "Dentist", LESSON_ADA), ev("x2", "Lesson Ada Lovelace", "x", "DTSTART;TZID=Mars/Base:20990105T160000"))
    keys = [r["key"] for r in rows(client, text)]
    results = ok_commit(client, text, [{"key": k} for k in keys] + [{"key": "cal_not_in_the_file"}])
    assert [results[k]["status"] for k in keys] == ["skipped", "held"]
    assert results["cal_not_in_the_file"]["status"] == "not_found"
    assert db.lessons.count_documents({}) == 0 and db.training.count_documents({}) == 0


def test_a_rows_own_check_refuses_it_and_the_others_still_go_in(client, db):
    # Ada already has a lesson with another trainer at that time. An import books as an approved lesson request does
    # (_book_lesson), which refuses a clash; POST /lessons only warns of one.
    db.lessons.insert_one({"id": "l_busy", "barn_id": BARN, "rider_id": "r_ada", "trainer_id": "trainer_two",
                           "start_time": "2099-01-05T22:00:00+00:00", "duration_min": 60})
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA), ev("u2", "Lesson Bea Smith", LESSON_ADA))
    got = {r["uid"]: r["key"] for r in rows(client, text)}
    results = ok_commit(client, text, [{"key": got["u1"]}, {"key": got["u2"]}])
    assert results[got["u1"]]["status"] == "refused" and results[got["u2"]]["status"] == "created"
    message = results[got["u1"]]["detail"]["message"]   # in an importer's words, not a lesson request's
    assert message.endswith(" It wasn't imported.") and "decline" not in message
    assert db.lessons.count_documents({"rider_id": "r_ada"}) == 1   # only the one already there


def test_the_importer_can_clear_a_matched_horse(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace on Apple", LESSON_ADA))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key, "horse_id": None}])[key]
    assert result["status"] == "created" and db.lessons.find_one({"id": result["id"]})["horse_id"] is None


def test_a_horse_from_another_barn_cant_be_picked(client, db):
    db.horses.insert_one({"id": "h_far", "barn_id": "barn_far", "name": "Far Horse"})
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA), ev("p1", "Schooling", past_stamp(3)))
    got = {r["uid"]: r["key"] for r in rows(client, text)}
    results = ok_commit(client, text, [{"key": k, "horse_id": "h_far"} for k in got.values()])
    assert {r["status"] for r in results.values()} == {"needs_choice"}
    assert db.lessons.count_documents({}) == 0 and db.training.count_documents({}) == 0


def test_session_logging_rules_apply_to_imported_training(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import,session_logging_restricted")
    text = cal(ev("p1", "Schooling Apple", past_stamp(3)))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    assert result["status"] == "refused" and result["detail"].startswith("You can log sessions only for horses you train here.")
    db.horses.update_one({"id": "h_apple"}, {"$set": {"trainer_id": "trainer_cal"}})
    assert ok_commit(client, text, [{"key": key}])[key]["status"] == "created"


def test_two_events_on_one_day_or_at_one_time_go_in_once(client, db):
    stamp = past_stamp(3)
    later = stamp.replace("T150000Z", "T210000Z")
    text = cal(ev("p1", "Schooling Apple", stamp), ev("p2", "Schooling Apple again", later),
               ev("l1", "Lesson Ada Lovelace", LESSON_ADA), ev("l2", "Ada Lovelace lesson (copy)", LESSON_ADA))
    results = ok_commit(client, text, [{"key": r["key"]} for r in rows(client, text)])
    assert sorted(r["status"] for r in results.values()) == ["created", "created", "duplicate", "duplicate"]
    assert db.training.count_documents({}) == 1 and db.lessons.count_documents({}) == 1


def test_a_copy_of_a_refused_event_is_a_duplicate_not_already_here(client, db):
    # The first copy is refused (Ada is busy with another trainer then), so nothing was written: the second copy is
    # reported as a copy in the file, never as "already has a lesson".
    db.lessons.insert_one({"id": "l_busy", "barn_id": BARN, "rider_id": "r_ada", "trainer_id": "trainer_two",
                           "start_time": "2099-01-05T22:00:00+00:00", "duration_min": 60})
    text = cal(ev("l1", "Lesson Ada Lovelace", LESSON_ADA), ev("l2", "Ada Lovelace lesson (copy)", LESSON_ADA))
    got = {r["uid"]: r["key"] for r in rows(client, text)}
    results = ok_commit(client, text, [{"key": got["l1"]}, {"key": got["l2"]}])
    assert results[got["l1"]]["status"] == "refused"
    second = results[got["l2"]]
    assert second["status"] == "duplicate" and second["reasons"][0].startswith("Another event in this file is the same")
    assert db.lessons.count_documents({"rider_id": "r_ada"}) == 1


def test_an_event_on_two_trainers_calendars_is_imported_for_each(client, db):
    # A shared invite: imported for trainer_cal, then (with another rider picked) for trainer_two. Each trainer's
    # import checks its own records, as the preview does.
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA), ev("p1", "Schooling Apple", past_stamp(3)))
    keys = {r["uid"]: r["key"] for r in rows(client, text)}
    first = ok_commit(client, text, [{"key": k} for k in keys.values()])
    assert {r["status"] for r in first.values()} == {"created"}
    assert {r["status"] for r in rows(client, text, user="manager_cal", trainer_user_id="trainer_two")} == {"ready"}
    second = ok_commit(client, text, [{"key": keys["u1"], "rider_id": "r_bea"}, {"key": keys["p1"]}],
                       user="manager_cal", trainer_user_id="trainer_two")
    assert {r["status"] for r in second.values()} == {"created"}, second
    lesson = db.lessons.find_one({"id": second[keys["u1"]]["id"]}, {"_id": 0})
    training = db.training.find_one({"id": second[keys["p1"]]["id"]}, {"_id": 0})
    assert (lesson["trainer_id"], lesson["calendar_trainer_id"], training["trainer_id"]) == (
        "trainer_two", "trainer_two", "trainer_two")
    assert db.lessons.count_documents({"calendar_event_key": keys["u1"]}) == 2
    assert db.training.count_documents({"calendar_event_key": keys["p1"]}) == 2


def test_an_import_racing_another_finds_its_record_already_there(client, db):
    # What the second of two simultaneous commits meets inside its own transaction: a record holding the same key
    # (here written first, as the winner's would be). The write is refused, not doubled.
    text = cal(ev("p1", "Schooling Apple", past_stamp(3)), ev("l1", "Lesson Ada Lovelace", LESSON_ADA))
    keys = {r["uid"]: r["key"] for r in rows(client, text)}
    db.training.insert_one({"id": "t_won", "barn_id": BARN, "horse_id": "h_berry", "trainer_id": "trainer_cal",
                            "date": "2020-01-01", "calendar_event_key": keys["p1"]})
    db.lessons.insert_one({"id": "l_won", "barn_id": BARN, "rider_id": "r_bea", "trainer_id": "trainer_cal",
                           "start_time": "2099-02-01T15:00:00+00:00", "calendar_event_key": keys["l1"]})
    import core.calendar_import as ci
    real = ci._existing

    async def blind(*args, **kwargs):   # the plan read before the winner wrote: it saw no key
        got = await real(*args, **kwargs)
        got["keys"] = set()
        return got
    from unittest import mock
    with mock.patch.object(ci, "_existing", blind):
        results = ok_commit(client, text, [{"key": k} for k in keys.values()])
    assert {r["status"] for r in results.values()} == {"refused"}
    assert {r["detail"] for r in results.values()} == {"Already imported from this calendar."}
    assert db.training.count_documents({"calendar_event_key": keys["p1"]}) == 1
    assert db.lessons.count_documents({"calendar_event_key": keys["l1"]}) == 1


def test_training_substituted_to_this_trainer_or_horse_is_already_here(client, db):
    # A re-run never doubles: a session handed to this trainer (or moved to this horse) by a substitution is the
    # trainer's and the horse's now (POST /training/{id}/substitute), as a substituted lesson is.
    stamp = past_stamp(3)
    day = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").date().isoformat()
    db.training.insert_many([
        {"id": "t_sub_trainer", "barn_id": BARN, "horse_id": "h_apple", "trainer_id": "trainer_two",
         "substitute_trainer_id": "trainer_cal", "date": day},
        {"id": "t_sub_horse", "barn_id": BARN, "horse_id": "h_apple", "substitute_horse_id": "h_berry",
         "trainer_id": "trainer_cal", "date": day}])
    text = cal(ev("p1", "Schooling Apple", stamp), ev("p2", "Schooling Berry", stamp.replace("T150000Z", "T170000Z")))
    got = {r["uid"]: r for r in rows(client, text)}
    assert (got["p1"]["status"], got["p2"]["status"]) == ("already_here", "already_here")
    assert db.training.count_documents({}) == 2


def test_training_handed_over_from_this_trainer_can_be_logged_again_for_them(client, db):
    # Founder FQ-C2 C2-4 "allow it" (18 Nov 2026): a session trainer_cal logged and then handed to trainer_two is
    # trainer_two's now, so trainer_cal's import may log the horse again that day for trainer_cal.
    stamp = past_stamp(3)
    day = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").date().isoformat()
    db.training.insert_one({"id": "t_handed", "barn_id": BARN, "horse_id": "h_apple", "trainer_id": "trainer_cal",
                            "substitute_trainer_id": "trainer_two", "date": day})
    text = cal(ev("p1", "Schooling Apple", stamp))
    key = key_of(client, text)
    assert rows(client, text)[0]["status"] == "ready"
    assert ok_commit(client, text, [{"key": key}])[key]["status"] == "created"
    assert db.training.count_documents({"horse_id": "h_apple", "date": day}) == 2


def test_two_commits_of_one_session_under_different_ids_log_it_once(client, db):
    # The second of two simultaneous commits (two exports of one calendar, different event IDs) meets, inside its own
    # transaction, the first one's entry for the same horse and day: refused, not doubled.
    stamp = past_stamp(3)
    day = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").date().isoformat()
    text = cal(ev("p1", "Schooling Apple", stamp))
    key = key_of(client, text)
    db.training.insert_one({"id": "t_won", "barn_id": BARN, "horse_id": "h_apple", "trainer_id": "trainer_cal",
                            "date": day, "calendar_event_key": "cal_other_export"})
    import core.calendar_import as ci
    real = ci._existing

    async def blind(*args, **kwargs):   # the plan read before the winner wrote
        got = await real(*args, **kwargs)
        got["trained"], got["keys"] = set(), set()
        return got
    from unittest import mock
    with mock.patch.object(ci, "_existing", blind):
        result = ok_commit(client, text, [{"key": key}])[key]
    assert (result["status"], result["detail"]) == ("refused", "This horse already has training logged with this "
                                                               "trainer that day.")
    assert db.training.count_documents({}) == 1


def test_another_rider_picked_is_checked_as_itself(client, db):
    # Ada already has 4pm with this trainer, so the title's match reads "already here"; the event is really Bea's.
    # Bea is checked as herself: not "this rider already has a lesson" (untrue of Bea), but by the lesson path's own
    # checks. The trainer teaching Ada then is no refusal on an import (founder FQ-C2 C2-2: a group lesson), so Bea's
    # lesson is booked beside Ada's.
    db.lessons.insert_one({"id": "l_ada", "barn_id": BARN, "rider_id": "r_ada", "trainer_id": "trainer_cal",
                           "start_time": "2099-01-05T22:00:00+00:00", "duration_min": 60})
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text)
    assert rows(client, text)[0]["status"] == "already_here"
    assert ok_commit(client, text, [{"key": key}])[key]["status"] == "already_here"
    picked = ok_commit(client, text, [{"key": key, "rider_id": "r_bea"}])[key]
    assert picked["status"] == "created", picked
    assert db.lessons.find_one({"id": picked["id"]})["rider_id"] == "r_bea"
    assert db.lessons.count_documents({}) == 2


# ---------------------------------------------------------------- FQ-C2 C2-2: a group lesson imports every rider

def test_a_group_lesson_imports_every_rider(client, db):
    # Founder FQ-C2 C2-2 (18 Nov 2026): two riders, one trainer, the same time. The trainer's clash isn't refused on an
    # import; each rider is checked as themselves.
    text = cal(ev("u1", "Lesson Ada Lovelace on Apple", LESSON_ADA), ev("u2", "Lesson Bea Smith on Berry", LESSON_ADA))
    results = ok_commit(client, text, [{"key": r["key"]} for r in rows(client, text)])
    assert {r["status"] for r in results.values()} == {"created"}, results
    booked = list(db.lessons.find({"trainer_id": "trainer_cal"}, {"_id": 0, "rider_id": 1, "start_time": 1}))
    assert sorted(b["rider_id"] for b in booked) == ["r_ada", "r_bea"] and len({b["start_time"] for b in booked}) == 1


def test_a_rider_busy_with_another_trainer_is_still_refused(client, db):
    db.lessons.insert_one({"id": "l_busy", "barn_id": BARN, "rider_id": "r_ada", "trainer_id": "trainer_two",
                           "start_time": "2099-01-05T22:00:00+00:00", "duration_min": 60})
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    assert result["status"] == "refused" and result["detail"]["code"] == "rider_busy", result
    assert db.lessons.count_documents({}) == 1


def test_a_horse_busy_at_that_time_is_still_refused(client, db):
    # Bea rides Apple then with another trainer: Ada's imported lesson on Apple is refused, the group-lesson rule
    # notwithstanding (it lets the trainer overlap only).
    db.lessons.insert_one({"id": "l_busy", "barn_id": BARN, "rider_id": "r_bea", "trainer_id": "trainer_two",
                           "horse_id": "h_apple", "start_time": "2099-01-05T22:00:00+00:00", "duration_min": 60})
    text = cal(ev("u1", "Lesson Ada Lovelace on Apple", LESSON_ADA))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    assert result["status"] == "refused" and result["detail"]["code"] == "horse_busy", result
    assert db.lessons.count_documents({}) == 1


def test_two_riders_on_one_horse_in_a_group_lesson_are_refused_for_the_second(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace on Apple", LESSON_ADA), ev("u2", "Lesson Bea Smith on Apple", LESSON_ADA))
    got = {r["uid"]: r["key"] for r in rows(client, text)}
    results = ok_commit(client, text, [{"key": got["u1"]}, {"key": got["u2"]}])
    assert results[got["u1"]]["status"] == "created"
    assert results[got["u2"]]["status"] == "refused" and results[got["u2"]]["detail"]["code"] == "horse_busy"
    assert db.lessons.count_documents({}) == 1


# ---------------------------------------------------------------- FQ-C2 C2-1: one summary notice per import run

def _rider_logins(db):
    """Ada and Bea each have their own login (a student profile linked to a user), so a lesson notice reaches them."""
    for rider, name in (("r_ada", "ada"), ("r_bea", "bea")):
        db.users.insert_one({"id": f"{name}_user", "email": f"{name}@example.test", "full_name": name, "role": "rider",
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
        db.student_profiles.insert_one({"id": f"s_{name}", "barn_id": BARN, "linked_user_id": f"{name}_user",
                                        "minor_status": "adult", "status": "active"})
        db.riders.update_one({"id": rider}, {"$set": {"student_profile_id": f"s_{name}"}})


THREE_LESSONS = (ev("u1", "Lesson Ada Lovelace", LESSON_ADA), ev("u2", "Lesson Ada Lovelace", "20990112T160000"),
                 ev("u3", "Lesson Bea Smith", "20990105T170000"))


def test_an_import_sends_one_summary_per_person_not_a_notice_per_lesson(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import,lesson_notices")
    _rider_logins(db)
    text = cal(*THREE_LESSONS)
    keys = [r["key"] for r in rows(client, text, user="manager_cal", trainer_user_id="trainer_cal")]
    response = commit(client, text, [{"key": k} for k in keys], user="manager_cal", trainer_user_id="trainer_cal")
    assert response.status_code == 200, response.text
    assert {r["status"] for r in response.json()["results"]} == {"created"}
    # No lesson owes or sent its own "Lesson booked" notice.
    assert db.notifications.count_documents({"event_type": "lesson.booked"}) == 0
    assert db.lesson_notice_deliveries.count_documents({}) == 0
    assert all(not row.get("notice_outbox") for row in db.lessons.find({}))
    # One summary each: the trainer about all three, each rider about their own, naming no one else's.
    told = {n["user_id"]: n for n in db.notifications.find({"event_type": "lesson.calendar_import"}, {"_id": 0})}
    assert sorted(told) == ["ada_user", "bea_user", "trainer_cal"]
    assert told["trainer_cal"]["summary"].startswith("3 lessons were booked from your calendar.")
    assert told["ada_user"]["summary"].startswith("2 lessons were booked for you from your trainer's calendar.")
    assert told["bea_user"]["summary"].startswith("1 lesson was booked for you from your trainer's calendar.")
    assert "Bea" not in told["ada_user"]["summary"] and "Ada" not in told["bea_user"]["summary"]
    assert (told["trainer_cal"]["link"], told["ada_user"]["link"]) == ("/lessons", "/my-lessons")
    assert response.json()["notices"] == {"sent": 3, "skipped": 0, "failed": 0, "requeued": 0}
    row = db.audit_log.find_one({"action": "calendar_import.committed"}, {"_id": 0})
    assert row["metadata"]["notices"] == {"sent": 3, "skipped": 0, "failed": 0, "requeued": 0}
    assert "Lovelace" not in str(row)
    # A re-run books nothing, so tells no one again.
    assert commit(client, text, [{"key": k} for k in keys], user="manager_cal",
                  trainer_user_id="trainer_cal").json()["notices"] == {"sent": 0, "skipped": 0, "failed": 0, "requeued": 0}
    assert db.notifications.count_documents({}) == 3


def test_the_summary_skips_whoever_a_lesson_notice_would(client, db, monkeypatch):
    # The same rule as a lesson notice (lesson_notices.booked_audience): the trainer importing their own calendar isn't
    # told of their own action, and a rider whose account is unavailable isn't told.
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import,lesson_notices")
    _rider_logins(db)
    db.users.update_one({"id": "bea_user"}, {"$set": {"account_status": "disabled"}})
    text = cal(*THREE_LESSONS)
    response = commit(client, text, [{"key": r["key"]} for r in rows(client, text)])
    assert response.status_code == 200, response.text
    assert sorted(n["user_id"] for n in db.notifications.find({})) == ["ada_user"]
    assert response.json()["notices"] == {"sent": 1, "skipped": 2, "failed": 0, "requeued": 0}


def test_with_lesson_notices_off_an_import_tells_no_one(client, db):
    _rider_logins(db)
    text = cal(*THREE_LESSONS)
    response = commit(client, text, [{"key": r["key"]} for r in rows(client, text)], user="manager_cal",
                      trainer_user_id="trainer_cal")
    assert response.status_code == 200 and "notices" not in response.json()
    assert db.notifications.count_documents({}) == 0
    assert "notices" not in db.audit_log.find_one({"action": "calendar_import.committed"})["metadata"]


def test_a_summary_that_fails_to_write_never_fails_the_import(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import,lesson_notices")
    _rider_logins(db)
    import core.in_app_notices as in_app

    async def broken(*args, **kwargs):
        raise RuntimeError("notice store down")
    monkeypatch.setattr(in_app, "update_one", broken)
    text = cal(*THREE_LESSONS)
    response = commit(client, text, [{"key": r["key"]} for r in rows(client, text)], user="manager_cal",
                      trainer_user_id="trainer_cal")
    assert response.status_code == 200, response.text
    assert db.lessons.count_documents({}) == 3
    assert response.json()["notices"] == {"sent": 0, "skipped": 0, "failed": 3, "requeued": 0}


def test_an_imported_event_stays_already_here_whoever_is_picked(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text)
    assert ok_commit(client, text, [{"key": key}])[key]["status"] == "created"
    assert ok_commit(client, text, [{"key": key, "rider_id": "r_bea"}])[key]["status"] == "already_here"
    assert db.lessons.count_documents({}) == 1


@pytest.mark.parametrize("first_kind", ["lesson", "past_training"])
def test_file_review_survives_an_already_stamped_event(client, db, first_kind):
    first_event, match, override, collection = (
        (ev("first", "Lesson Ada Lovelace", LESSON_ADA), {"rider_id": "r_ada", "horse_id": None},
         {"rider_id": "r_bea"}, db.lessons)
        if first_kind == "lesson" else
        (ev("first", "Schooling Apple", past_stamp(3)), {"rider_id": None, "horse_id": "h_apple"},
         {"horse_id": "h_berry"}, db.training)
    )
    text = cal(first_event, ev("remaining", "Lesson Bea Smith", "20990106T160000"))
    first, remaining = rows(client, text)
    reviewed = {"key": first["key"], "reviewed_match": {"start": first["start"], **match}}
    assert ok_commit(client, text, [{**reviewed, **override}])[first["key"]]["status"] == "created"

    # A deliberate override was written. The reviewed match is still the one inferred from the event.
    results = ok_commit(client, text, [reviewed, {"key": remaining["key"]}])
    assert results[first["key"]]["status"] == "already_here"
    assert results[remaining["key"]]["status"] == "created"
    assert collection.count_documents({"calendar_event_key": first["key"]}) == 1


def test_file_review_of_a_stamped_event_still_rejects_a_changed_match(client, db):
    text = cal(ev("first", "Lesson Ada Lovelace", LESSON_ADA),
               ev("remaining", "Lesson Ada King", "20990106T160000"))
    first, remaining = rows(client, text)
    before = {"key": first["key"], "reviewed_match": {
        "start": first["start"], "rider_id": "r_ada", "horse_id": None,
    }}
    assert ok_commit(client, text, [before])[first["key"]]["status"] == "created"
    db.riders.update_one({"id": "r_ada"}, {"$set": {"full_name": "Former Rider"}})
    db.riders.update_one({"id": "r_bea"}, {"$set": {"full_name": "Ada Lovelace"}})

    response = commit(client, text, [before, {"key": remaining["key"]}])
    assert response.status_code == 409
    assert db.lessons.count_documents({"calendar_event_key": remaining["key"]}) == 0


def test_a_cancelled_copy_sharing_an_id_is_held_with_the_other(client, db):
    # The commit keeps one row per key (the last): a cancelled copy last in the file must not answer "skipped" for
    # a key the preview showed held.
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA), ev("u1", "Lesson Ada Lovelace", LESSON_ADA,
                                                                "STATUS:CANCELLED"))
    got = rows(client, text)
    assert [r["status"] for r in got] == ["held", "held"]
    assert ok_commit(client, text, [{"key": got[0]["key"]}])[got[0]["key"]]["status"] == "held"
    assert db.lessons.count_documents({}) == 0


def test_a_barn_owner_who_cant_book_or_log_cant_import(client, db, monkeypatch):
    from tests import test_calendar_import as base
    monkeypatch.setitem(base.ROLES, "owner_cal", "barn_owner")
    db.users.insert_one({"id": "owner_cal", "email": "owner_cal@example.test", "full_name": "Owner", "role": "barn_owner",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    previewed = client.post("/api/calendar-import/preview", headers=h("owner_cal"),
                            json={"ics": text, "trainer_user_id": "trainer_cal"})
    assert previewed.status_code == 403
    key = key_of(client, text)
    assert commit(client, text, [{"key": key}], user="owner_cal", trainer_user_id="trainer_cal").status_code == 403
    assert db.lessons.count_documents({}) == 0


def test_a_commit_that_stops_partway_is_still_audited(client, db, monkeypatch):
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = rows(client, text)[0]["key"]
    import core.lesson_notices as notices

    async def boom(*args, **kwargs):
        raise RuntimeError("delivery broke")
    monkeypatch.setattr(notices, "deliver_safely", boom)   # after the lesson is written, inside _book_lesson
    with pytest.raises(RuntimeError):
        commit(client, text, [{"key": key}])
    row = db.audit_log.find_one({"action": "calendar_import.committed"}, {"_id": 0})
    assert row is not None and row["outcome"] == "failure"


def test_who_may_commit(client, db, monkeypatch):
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    assert commit(client, text, [{"key": "x"}], user="groom_cal").status_code == 403
    assert commit(client, text, [], user="trainer_cal").status_code == 422
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs")
    assert commit(client, text, [{"key": "x"}]).status_code == 404


def test_a_commit_is_audited_by_counts_never_titles(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA), ev("x1", "Dentist", LESSON_ADA))
    keys = [r["key"] for r in rows(client, text)]
    ok_commit(client, text, [{"key": k} for k in keys])
    row = db.audit_log.find_one({"action": "calendar_import.committed"}, {"_id": 0})
    assert row["metadata"] == {"trainer_user_id": "trainer_cal", "counts": {"skipped": 1, "created": 1}}
    assert "Dentist" not in str(row) and "Lovelace" not in str(row)


def test_a_guardian_is_told_of_their_riders_lessons_by_name_and_no_one_else_is(client, db, monkeypatch):
    # A 13 to 17 rider: their guardian and their own login are told (the minors rule a lesson notice follows), the
    # guardian by the rider's name; Ada's summary says nothing of Tia, and Tia's guardian nothing of Ada.
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import,lesson_notices")
    _rider_logins(db)
    for uid, role, status in (("tia_user", "rider", "minor_13_to_17"), ("guardian_cal", "parent", "adult")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": status})
    db.student_profiles.insert_one({"id": "s_tia", "barn_id": BARN, "minor_status": "minor_13_to_17",
                                    "linked_user_id": "tia_user"})
    db.riders.insert_one({"id": "r_tia", "barn_id": BARN, "full_name": "Tia Young", "student_profile_id": "s_tia",
                          "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_one({"id": "gl_tia", "barn_id": BARN, "guardian_user_id": "guardian_cal",
                                  "student_profile_id": "s_tia", "status": "active", "consent_status": "granted",
                                  "authority_scopes": ["LESSON_PARTICIPATION"]})
    db.guardian_workflow_consents.insert_one({
        "id": "consent_tia", "barn_id": BARN, "student_profile_id": "s_tia", "guardian_user_id": "guardian_cal",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_tia", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    text = cal(ev("u1", "Lesson Tia Young", LESSON_ADA), ev("u2", "Lesson Ada Lovelace", "20990106T160000"))
    response = commit(client, text, [{"key": r["key"]} for r in rows(client, text)])
    assert {r["status"] for r in response.json()["results"]} == {"created"}, response.text
    told = {n["user_id"]: n["summary"] for n in db.notifications.find({}, {"_id": 0})}
    assert sorted(told) == ["ada_user", "guardian_cal", "tia_user"]
    assert told["guardian_cal"] == "1 lesson was booked for Tia Young from the trainer's calendar."
    assert told["tia_user"] == "1 lesson was booked for you from your trainer's calendar."
    assert "Tia" not in told["ada_user"] and "Ada" not in told["guardian_cal"]


# ---------------------------------------------------------------- review round 1 (family lead, 19 Nov 2026)

def _minor(db, rider_id, profile, login, name, guardian="guardian_cal"):
    """A 13 to 17 rider with their own login, a guardian with a standing link, and lesson consent."""
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    for uid, role, status in ((login, "rider", "minor_13_to_17"), (guardian, "parent", "adult")):
        if not db.users.find_one({"id": uid}):
            db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                                 "barn_id": BARN, "email_verified": True, "account_status": "active",
                                 "role_status": "active", "minor_status": status})
    db.student_profiles.insert_one({"id": profile, "barn_id": BARN, "minor_status": "minor_13_to_17",
                                    "linked_user_id": login})
    db.riders.insert_one({"id": rider_id, "barn_id": BARN, "full_name": name, "student_profile_id": profile,
                          "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_one({"id": f"gl_{profile}", "barn_id": BARN, "guardian_user_id": guardian,
                                  "student_profile_id": profile, "status": "active", "consent_status": "granted",
                                  "authority_scopes": ["LESSON_PARTICIPATION"]})
    db.guardian_workflow_consents.insert_one({
        "id": f"consent_{profile}", "barn_id": BARN, "student_profile_id": profile, "guardian_user_id": guardian,
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope(profile, WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})


def _notices_on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import,lesson_notices")


def _owed(db, lesson_id):
    return [(o["op"], o["ref"], o["by"]) for o in db.lessons.find_one({"id": lesson_id}).get("notice_outbox") or []]


def test_only_this_lessons_booked_entry_is_dropped(client, db, monkeypatch):
    # Anything else a new lesson owes stays owed: another op, or a booked entry for another ref.
    _notices_on(monkeypatch)
    import core.lesson_notices as notices
    import core.quick_add_commands as quick
    real_insert = quick.insert_record

    async def with_more_owed(database, collection, doc, **kwargs):
        if collection == "lessons":
            doc = {**doc, "notice_outbox": [*doc.get("notice_outbox", []),
                                            notices.entry("cancelled", doc["id"], "x"), notices.entry("booked", "other", "x")]}
        return await real_insert(database, collection, doc, **kwargs)

    async def no_delivery(*args, **kwargs):
        return {}
    monkeypatch.setattr(quick, "insert_record", with_more_owed)
    monkeypatch.setattr(notices, "deliver_safely", no_delivery)
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text)
    lesson_id = ok_commit(client, text, [{"key": key}])[key]["id"]
    assert _owed(db, lesson_id) == [("cancelled", lesson_id, "x"), ("booked", "other", "x")]


def test_a_guardian_of_two_riders_gets_one_notice_naming_both(client, db, monkeypatch):
    _notices_on(monkeypatch)
    _minor(db, "r_tia", "s_tia", "tia_user", "Tia Young")
    _minor(db, "r_sam", "s_sam", "sam_user", "Sam Young")
    text = cal(ev("u1", "Lesson Tia Young", LESSON_ADA), ev("u2", "Lesson Sam Young", "20990106T160000"),
               ev("u3", "Lesson Sam Young", "20990107T160000"))
    response = commit(client, text, [{"key": r["key"]} for r in rows(client, text)])
    assert {r["status"] for r in response.json()["results"]} == {"created"}, response.text
    mine = list(db.notifications.find({"user_id": "guardian_cal"}, {"_id": 0}))
    assert len(mine) == 1
    assert mine[0]["summary"] == ("2 lessons were booked for Sam Young from the trainer's calendar. "
                                  "1 lesson was booked for Tia Young from the trainer's calendar.")


def test_a_case_guardian_gets_a_case_row_with_counts_only(client, db, monkeypatch):
    # HLF-115/C48: a guardian an open protected report names is never told; the case gets a row with counts only, and
    # the 13 to 17 rider, with no guardian told, gets no copy alone (canon §27).
    _notices_on(monkeypatch)
    _minor(db, "r_tia", "s_tia", "tia_user", "Tia Young")
    db.safeguarding_reports.insert_one({"id": "sg_cal", "barn_id": BARN, "student_profile_id": "s_tia", "status": "open",
                                        "guardian_notice_exception": True, "about_user_id": "guardian_cal"})
    text = cal(ev("u1", "Lesson Tia Young", LESSON_ADA), ev("u2", "Lesson Tia Young", "20990106T160000"))
    response = commit(client, text, [{"key": r["key"]} for r in rows(client, text)])
    assert {r["status"] for r in response.json()["results"]} == {"created"}, response.text
    assert db.notifications.count_documents({}) == 0
    case = list(db.audit_log.find({"action": "safeguarding.guardian_notice_held"}, {"_id": 0}))
    assert [(c["resource_id"], c["metadata"]) for c in case] == [("sg_cal", {"held": 2})]
    assert db.audit_log.count_documents({"action": "lesson.guardian_notice_skipped"}) == 0
    assert all(not row.get("notice_outbox") for row in db.lessons.find({}))   # decided, not uncertain: nothing owed


def test_an_uncertain_audience_leaves_that_lessons_notice_owed(client, db, monkeypatch):
    # Who is withheld can't be read (a safeguarding read failed): that lesson's "booked" notice is owed again, for the
    # notice retry to deliver, and no skip is recorded for it. Ada's summary still goes.
    _notices_on(monkeypatch)
    _rider_logins(db)
    _minor(db, "r_tia", "s_tia", "tia_user", "Tia Young")
    import core.safeguarding as safeguarding

    async def unreadable(*args, **kwargs):
        raise RuntimeError("safeguarding read failed")
    monkeypatch.setattr(safeguarding, "notice_cases", unreadable)
    text = cal(ev("u1", "Lesson Tia Young", LESSON_ADA), ev("u2", "Lesson Ada Lovelace", "20990106T160000"))
    got = {r["uid"]: r["key"] for r in rows(client, text)}
    response = commit(client, text, [{"key": k} for k in got.values()])
    results = {r["key"]: r for r in response.json()["results"]}
    tia_lesson, ada_lesson = results[got["u1"]]["id"], results[got["u2"]]["id"]
    assert _owed(db, tia_lesson) == [("booked", tia_lesson, "trainer_cal")]
    assert _owed(db, ada_lesson) == []
    assert sorted(n["user_id"] for n in db.notifications.find({})) == ["ada_user"]
    assert db.audit_log.count_documents({"action": {"$in": ["lesson.guardian_notice_skipped",
                                                             "safeguarding.guardian_notice_held"]}}) == 0
    assert response.json()["notices"] == {"sent": 1, "skipped": 1, "failed": 0, "requeued": 1}   # skipped: the importer


def test_an_audience_read_that_fails_leaves_every_notice_owed_and_says_so(client, db, monkeypatch):
    _notices_on(monkeypatch)
    _rider_logins(db)
    import core.lesson_notices as notices

    async def broken(*args, **kwargs):
        raise RuntimeError("audience read failed")
    monkeypatch.setattr(notices, "booked_audience", broken)
    text = cal(*THREE_LESSONS)
    response = commit(client, text, [{"key": r["key"]} for r in rows(client, text)], user="manager_cal",
                      trainer_user_id="trainer_cal")
    assert response.status_code == 200, response.text
    for row in db.lessons.find({}):
        assert _owed(db, row["id"]) == [("booked", row["id"], "manager_cal")]
    assert db.notifications.count_documents({}) == 0
    assert response.json()["notices"] == {"sent": 0, "skipped": 0, "failed": 0, "requeued": 3}
    assert db.audit_log.find_one({"action": "calendar_import.committed"})["metadata"]["notices"]["requeued"] == 3


def test_a_trainer_teaching_at_another_barn_then_is_still_refused(client, db):
    # A group lesson is lessons at this barn (founder FQ-C2 C2-2). The trainer teaching elsewhere at that time
    # (core/trainer_elsewhere) is no group lesson: still trainer_busy, naming nothing of the other barn.
    db.barns.insert_one({"id": "barn_away", "name": "Away Barn", "status": "active", "timezone": "America/Chicago"})
    db.account_memberships.insert_one({"id": "m_away", "user_id": "trainer_cal", "barn_id": "barn_away",
                                       "account_id": "barn_away", "account_type": "facility",
                                       "membership_status": "active", "source": "invite", "role": "trainer"})
    db.lessons.insert_one({"id": "l_away", "barn_id": "barn_away", "trainer_id": "trainer_cal", "rider_id": "r_far",
                           "rider_name": "Far Away Rider", "start_time": "2099-01-05T22:00:00+00:00",
                           "duration_min": 60, "status": "scheduled"})
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    assert result["status"] == "refused" and result["detail"]["code"] == "trainer_busy", result
    assert "Far Away" not in str(result) and "Away Barn" not in str(result)
    assert db.lessons.count_documents({"barn_id": BARN}) == 0


def test_a_group_lesson_beside_this_barns_lesson_is_still_booked_when_the_trainer_is_free_elsewhere(client, db):
    # The control for the refusal above: the same trainer works at the other barn, but teaches nothing there then.
    db.account_memberships.insert_one({"id": "m_away", "user_id": "trainer_cal", "barn_id": "barn_away",
                                       "account_id": "barn_away", "account_type": "facility",
                                       "membership_status": "active", "source": "invite", "role": "trainer"})
    db.lessons.insert_one({"id": "l_here", "barn_id": BARN, "rider_id": "r_bea", "trainer_id": "trainer_cal",
                           "start_time": "2099-01-05T22:00:00+00:00", "duration_min": 60})
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text)
    assert ok_commit(client, text, [{"key": key}])[key]["status"] == "created"
