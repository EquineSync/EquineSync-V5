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
