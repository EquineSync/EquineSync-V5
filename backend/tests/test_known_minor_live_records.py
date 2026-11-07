"""The lead's Training ruling: a live record saying minor stops the person, and ended records say nothing. An adult with an
ended rider row or profile from when they were 15 isn't a minor, and a live record still decides."""
from __future__ import annotations

import pytest

from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

ENDED = [{"status": "archived"}, {"status": "deleted"}, {"archived_at": "2026-01-01T00:00:00+00:00"}, {"deleted_at": "2026-01-01T00:00:00+00:00"}]


def _owner(db, uid="grown", **person):
    db.users.insert_one(_person(uid, **person))
    db.horses.insert_one({"id": f"h_{uid}", "barn_id": BARN, "name": "Theirs", "status": "active", "owner_id": uid})
    return f"h_{uid}"


def _edit(client, horse, uid):
    return client.patch(f"/api/horses/{horse}", headers=_headers(uid), json={"breed": "Arab"})


def _profile(db, uid, **fields):
    db.student_profiles.insert_one({"id": f"stu_{uid}", "barn_id": BARN, "full_name": uid, "minor_status": "minor_13_to_17", "user_id": uid,
                                    "created_at": "2026-09-01T00:00:00+00:00", **fields})


def _rider(db, uid, **fields):
    db.riders.insert_one({"id": f"rider_{uid}", "barn_id": BARN, "name": uid, "user_id": uid, "minor_status": "minor_13_to_17",
                          "created_at": "2026-09-01T00:00:00+00:00", **fields})


@pytest.mark.parametrize("ended", ENDED)
def test_an_ended_profile_says_nothing(client, isolated_app_database, ended):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db, minor_status="adult")
    _profile(db, "grown", **ended)
    assert _edit(client, horse, "grown").status_code == 200


@pytest.mark.parametrize("ended", ENDED)
def test_an_ended_rider_row_says_nothing(client, isolated_app_database, ended):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db, minor_status="adult")
    _rider(db, "grown", **ended)
    assert _edit(client, horse, "grown").status_code == 200


def test_a_live_profile_still_decides(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db, minor_status="adult")
    _profile(db, "grown", status="lesson_ready")
    assert _edit(client, horse, "grown").status_code == 403


def test_a_live_rider_row_still_decides(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db, minor_status="adult")
    _rider(db, "grown")
    assert _edit(client, horse, "grown").status_code == 403


def test_the_account_itself_still_decides(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db, minor_status="minor_13_to_17")
    _profile(db, "grown", status="archived", minor_status="adult")
    assert _edit(client, horse, "grown").status_code == 403


def test_a_live_record_beside_an_ended_one_still_decides(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db, minor_status="adult")
    _profile(db, "grown", status="archived")
    _rider(db, "grown")
    assert _edit(client, horse, "grown").status_code == 403


def test_an_ended_rider_doesnt_end_the_live_profile_behind_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db, minor_status="adult")
    db.student_profiles.insert_one({"id": "stu_behind", "barn_id": BARN, "full_name": "Behind", "minor_status": "minor_13_to_17",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _profile(db, "grown", status="archived", minor_status="unknown")   # what the resolver picks first
    _rider(db, "grown", status="archived", student_profile_id="stu_behind", minor_status=None)
    assert _edit(client, horse, "grown").status_code == 403


def test_a_live_riders_typed_age_counts_though_its_profile_ended(client, isolated_app_database):
    """A legacy row: today's rider routes store a status as well."""
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db)
    db.student_profiles.insert_one({"id": "stu_old", "barn_id": BARN, "full_name": "Old", "minor_status": "minor_13_to_17",
                                    "status": "archived", "created_at": "2026-09-01T00:00:00+00:00"})
    _rider(db, "grown", age=15, student_profile_id="stu_old", minor_status=None)
    assert _edit(client, horse, "grown").status_code == 403


@pytest.mark.parametrize("fields,with_profile", [({"minor_status": "adult"}, True), ({"minor_status": None}, True), ({"minor_status": "adult"}, False)])
def test_a_stale_typed_age_doesnt_refuse_an_adult(client, isolated_app_database, fields, with_profile):
    """Legacy rows, as scripts/repair_adult_rider_rows.py finds them: the age went stale, and a live profile or the row's own
    status is the better record."""
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db)
    if with_profile:
        _profile(db, "grown", minor_status="adult", birthdate="1990-01-01", user_id=None)
    _rider(db, "grown", age=16, **({"student_profile_id": "stu_grown"} if with_profile else {}), **fields)
    assert _edit(client, horse, "grown").status_code == 200


@pytest.mark.parametrize("fields,profile", [
    ({"minor_status": "unknown"}, {"status": "archived"}), ({"minor_status": "teen"}, {"status": "archived"}),
    ({"minor_status": None, "birthdate": "03/14/2011"}, {"status": "archived"}),
    ({"minor_status": None, "birthdate": "2099-01-01"}, {"status": "archived"}),
    ({"minor_status": None}, {"minor_status": None})])
def test_a_typed_age_counts_where_nothing_live_has_one(client, isolated_app_database, fields, profile):
    """Legacy rows: a live rider of 15 beside an ended profile, or a live one with no age on it."""
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db)
    _profile(db, "grown", user_id=None, **{"minor_status": "minor_13_to_17", **profile})
    _rider(db, "grown", age=15, student_profile_id="stu_grown", **fields)
    assert _edit(client, horse, "grown").status_code == 403


def test_an_unreadable_date_doesnt_undo_a_profiles_adult_status(client, isolated_app_database):
    """A legacy date beside a recorded status: the status is still an age on file."""
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db)
    _profile(db, "grown", minor_status="adult", birthdate="03/14/1990", user_id=None)
    _rider(db, "grown", age=16, student_profile_id="stu_grown", minor_status=None)
    assert _edit(client, horse, "grown").status_code == 200


def test_the_refusal_says_how_to_fix_a_stale_age(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    horse = _owner(db)
    _rider(db, "grown", age=16, minor_status=None)
    refused = _edit(client, horse, "grown")
    assert refused.status_code == 403 and "If the age on file is wrong, ask the barn to correct it." in refused.json()["detail"]

