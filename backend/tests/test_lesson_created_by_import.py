"""Who made a lesson, for a lesson a calendar import books.

An imported lesson is built where every lesson is built, so it keeps ``created_by_user_id``: the importer, who is
also its ``imported_by_user_id``. It writes no ``lesson.created`` row: the import stamps who imported it on the
lesson and writes one ``calendar_import.committed`` row for the run.

Real app and MongoDB (the calendar-import tests' fixture). See test_lesson_created_by.py for the rule.
"""
from __future__ import annotations

from tests.test_calendar_import import BARN, cal, db, ev, h, rows  # noqa: F401 (db is the shared fixture)
from tests.test_calendar_import_commit import LESSON_ADA, key_of, ok_commit


def test_an_imported_lesson_names_its_importer_and_writes_no_second_record(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace on Apple", LESSON_ADA, end="20990105T164500"))
    key = key_of(client, text)
    result = ok_commit(client, text, [{"key": key}])[key]
    lesson = db.lessons.find_one({"id": result["id"]}, {"_id": 0})
    assert (lesson.get("created_by_user_id"), lesson["imported_by_user_id"]) == ("trainer_cal", "trainer_cal")
    assert db.audit_log.count_documents({"action": "lesson.created"}) == 0
    assert db.audit_log.count_documents({"action": "calendar_import.committed"}) == 1


def test_a_lesson_management_imports_for_a_trainer_names_management_as_its_maker(client, db):
    text = cal(ev("u1", "Lesson Ada Lovelace", LESSON_ADA))
    key = key_of(client, text, user="manager_cal", trainer_user_id="trainer_two")
    result = ok_commit(client, text, [{"key": key}], user="manager_cal", trainer_user_id="trainer_two")[key]
    lesson = db.lessons.find_one({"id": result["id"]}, {"_id": 0})
    assert (lesson.get("created_by_user_id"), lesson["trainer_id"]) == ("manager_cal", "trainer_two")
