"""RP-2: the directory's guardian allowance counts currently authorized students."""

from functools import partial
from itertools import islice

import pytest

from core.minor_safety import load_verified_guardian_linked_students
from test_rider_directory_authority import PAST, rows
from test_rider_profile import BARN, db


PARENT = "stranger_rp"  # An authenticated parent in BARN with no pre-existing rider ties.


def seed_wards(db, count):
    students = [f"cap_student_{i:03d}" for i in range(count)]
    db.student_profiles.insert_many([
        {"id": student, "barn_id": BARN, "minor_status": "minor_13_to_17"} for student in students
    ])
    db.riders.insert_many([
        {"id": f"r_{student}", "student_profile_id": student, "barn_id": BARN,
         "full_name": f"Ward {i}", "minor_status": "minor_13_to_17", "created_by": "trainer_rp"}
        for i, student in enumerate(students)
    ])
    return students


def link(student, *, legacy=False):
    provenance = {"migration_verified_barn_id": BARN} if legacy else {"barn_id": BARN}
    return {
        "id": f"{'legacy' if legacy else 'scoped'}_{student}", "student_profile_id": student,
        "guardian_user_id": PARENT, "status": "active", "authority_scopes": ["COMMUNICATION"], **provenance,
    }


def original_source_window(db):
    # The historical lookup has no sort. Observe its native window instead of
    # assuming Mongo reads in insertion order or hinting an index on the app.
    query = {"guardian_user_id": PARENT, "status": "active",
             "$or": [{"barn_id": BARN}, {"barn_id": None}, {"barn_id": {"$exists": False}}]}
    with db.guardian_links.find(query, {"_id": 0}) as cursor:
        return list(islice(cursor, 100))


@pytest.fixture
def ward_after_invalid_links(db):
    students = seed_wards(db, 101)
    db.guardian_links.insert_many([link(student) for student in students])
    window = original_source_window(db)
    assert len(window) == 100
    (later_student,) = set(students) - {row["student_profile_id"] for row in window}
    # Only authority fields change. All 101 rows still match the same indexed
    # guardian, status and barn query, and each has a real student and rider.
    for offset, state in enumerate(({"expires_at": PAST}, {"suspended_at": PAST}, {"disputed": True})):
        ids = [row["id"] for row in window[offset::3]]
        change = db.guardian_links.update_many({"id": {"$in": ids}}, {"$set": state})
        assert change.modified_count == len(ids)
    assert all(row["student_profile_id"] != later_student for row in original_source_window(db))
    return f"r_{later_student}"


def test_a_current_ward_beyond_100_invalid_links_is_in_the_directory(client, ward_after_invalid_links):
    result = rows(client, PARENT)
    assert [row["id"] for row in result] == [ward_after_invalid_links]


@pytest.fixture
def overlapping_links(db):
    students = seed_wards(db, 100)
    links = []
    for index, student in enumerate(students):
        # 98 pairs, plus one legacy-only and one scoped-only student. No
        # guardian has two current scoped rows for the same canonical student.
        if index != 49:
            links.append(link(student, legacy=True))
        if index != 50:
            links.append(link(student))
    db.guardian_links.insert_many(links)
    window = original_source_window(db)
    window_students = {row["student_profile_id"] for row in window}
    assert len(window) == 100 and len(window_students) < 100, "fixture must exhaust the raw window with duplicates"
    return students, window_students


def test_proven_legacy_and_scoped_links_share_one_directory_place_per_student(client, overlapping_links):
    students, _ = overlapping_links
    result = rows(client, PARENT)
    assert sorted(row["id"] for row in result) == sorted(f"r_{student}" for student in students)


def test_directory_limits_guardian_results_to_100_distinct_current_students(client, db):
    students = seed_wards(db, 101)
    db.guardian_links.insert_many([link(student) for student in students])
    result = rows(client, PARENT)
    ids = {row["id"] for row in result}
    assert len(result) == len(ids) == 100
    assert ids <= {f"r_{student}" for student in students}


def test_default_guardian_loader_keeps_its_raw_window_and_status_only_authority(client, db, overlapping_links):
    from core.db import db as app_db

    _, window_students = overlapping_links
    db.guardian_links.update_many({"guardian_user_id": PARENT}, {"$set": {"expires_at": PAST}})
    linked = client.portal.call(partial(
        load_verified_guardian_linked_students, app_db, barn_id=BARN, guardian_user_id=PARENT,
    ))
    assert sorted(pair["student"]["id"] for pair in linked) == sorted(window_students)
