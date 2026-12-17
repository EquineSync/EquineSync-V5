"""Who made a lesson, for a lesson a family joins in a group and one filled from the waiting list.

Both build their lesson where every lesson is built, so each keeps ``created_by_user_id``: the family member who
joined, or whoever put the rider on the waiting list. Neither writes ``lesson.created``: the join already writes
``lesson_group.joined`` for that lesson, and the waiting-list entry keeps who enrolled the rider.

Real app and MongoDB (the group-lesson tests' fixtures). See test_lesson_created_by.py for the rule.
"""
from __future__ import annotations

import test_lesson_group_openings as gt
import test_lesson_group_promotion as pt

db = gt.db
_dates_now = gt._dates_now
group = gt.group
full = pt.full


def created_rows(db):
    return db.audit_log.count_documents({"action": "lesson.created"})


def test_a_group_join_names_the_family_member_who_joined_and_writes_no_second_record(client, db, group):
    done = gt.ok(gt.join(client, group))
    row = db.lessons.find_one({"barn_id": gt.BARN}, {"_id": 0})
    assert row.get("created_by_user_id") == "rider_a"
    assert created_rows(db) == 0
    joined = list(db.audit_log.find({"action": "lesson_group.joined"}, {"_id": 0}))
    assert [(r["actor_user_id"], r["resource_id"]) for r in joined] == [("rider_a", row["id"])]
    assert gt.ok(gt.join(client, group)) == done and db.lessons.count_documents({}) == 1    # the same request: no second lesson


def test_a_place_filled_from_the_waiting_list_names_whoever_put_the_rider_on_it(client, db, full):
    first = pt.ward_waits(client, db, full)
    gt.ok(pt.staff_cancel(client, pt.active(db, "r_b")))
    lesson = pt.active(db, "r_m")
    assert lesson["group_waitlist_entry_id"] == first["id"]
    assert lesson.get("created_by_user_id") == "guardian_g"             # the guardian who put the ward on the list
    assert db.lesson_group_waitlist.find_one({"id": first["id"]})["enrolled_by_user_id"] == "guardian_g"
    assert created_rows(db) == 0
