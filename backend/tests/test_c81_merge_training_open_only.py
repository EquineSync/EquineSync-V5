"""Founder C93 and the lead (11 Nov 2026), found by Training while fixing training.substitute_horse_id (#1361): a horse
merge moves only the training sessions still to come. A session has no completion mark; one that has started took place
(core/lease_exercise._took_place) and is evidence, so it stays on the old profile, as finished lessons do. "Now" is
judged in the barn's time zone, the way the session's date is stored; one with no time starts at the start of its day.
A session that does move goes through the kept horse's fenced safety-stop check, as /training/{id}/substitute does: a
clash leaves it for a person, journalled, never dropped.

The clock is pinned: every "now" here is a fixed instant, never the real one.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core import horse_merge_preview, horse_merge_run
from test_c81_merge_run import BARN, _finish, _headers, _merge, _seed, switched_on  # noqa: F401 (fixture)

# 3 Jun 2030, 15:00 UTC: 09:00 in the barn (America/Denver, UTC-6 in June).
NOON_ISH = datetime(2030, 6, 3, 15, 0, 0, tzinfo=timezone.utc)
# 4 Jun 2030, 03:00 UTC: still 3 Jun, 21:00, in the barn.
EVENING = datetime(2030, 6, 4, 3, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    def pin(instant):
        monkeypatch.setattr(horse_merge_run, "_now", lambda: instant)
        monkeypatch.setattr(horse_merge_preview, "_now", lambda: instant)
    return pin


def _session(row_id, date, **over):
    return {"id": row_id, "barn_id": BARN, "horse_id": "h_dup", "trainer_id": "c81r_admin", "date": date, **over}


def _where(db, row_id):
    return db.training.find_one({"id": row_id})["horse_id"]


def _run(client):
    return _finish(client, _merge(client).json()["run"]["id"])


def test_one_second_either_side_of_the_start(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.training.insert_many([_session("after", "2030-06-03T15:00:01+00:00"),
                             _session("at", "2030-06-03T15:00:00+00:00"),
                             _session("before", "2030-06-03T14:59:59+00:00")])
    _run(client)
    assert (_where(db, "after"), _where(db, "at"), _where(db, "before")) == ("h_main", "h_dup", "h_dup")


def test_a_session_with_no_start_time_starts_at_the_start_of_its_day(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)   # 09:00 on 3 Jun in the barn
    db.training.insert_many([_session("tomorrow", "2030-06-04"), _session("today", "2030-06-03")])
    _run(client)
    assert (_where(db, "tomorrow"), _where(db, "today")) == ("h_main", "h_dup")


def test_the_barns_day_not_utcs_decides_across_midnight(client, isolated_app_database, clock):
    """At 03:00 UTC on 4 Jun it is still 3 Jun in Denver: a session dated 4 Jun, or at 22:00 barn time on 3 Jun, is
    still to come, though both would read as already started in UTC."""
    db = isolated_app_database
    _seed(db)
    clock(EVENING)
    db.training.insert_many([_session("dated_tomorrow", "2030-06-04"), _session("late_tonight", "2030-06-03T22:00:00"),
                             _session("this_afternoon", "2030-06-03T14:00:00"), _session("dated_today", "2030-06-03")])
    _run(client)
    assert _where(db, "dated_tomorrow") == "h_main" and _where(db, "late_tonight") == "h_main"
    assert _where(db, "this_afternoon") == "h_dup" and _where(db, "dated_today") == "h_dup"


def test_a_cancelled_session_stays_however_far_ahead(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.training.insert_many([_session("cancelled", "2030-07-01", cancelled=True, status="cancelled"),
                             _session("marked", "2030-07-01", status="cancelled")])
    _run(client)
    assert _where(db, "cancelled") == "h_dup" and _where(db, "marked") == "h_dup"


def test_a_session_under_the_kept_horses_safety_stop_is_left_for_a_person(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.safety_stops.insert_one({"id": "s", "barn_id": BARN, "subject_id": "h_main", "status": "active"})
    db.training.insert_one(_session("ahead", "2030-06-10"))
    run = _run(client)
    assert run["left"] == 1 and _where(db, "ahead") == "h_dup"
    [left] = list(db.horse_merge_move_items.find({"collection": "training", "state": "left"}, {"_id": 0}))
    assert left["reason"] == "a safety stop is active on the kept horse"


def test_a_moved_session_takes_the_kept_horses_fence(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.training.insert_one(_session("ahead", "2030-06-10"))
    _run(client)
    assert _where(db, "ahead") == "h_main"
    assert db.lesson_subject_fences.find_one({"_id": f"{BARN}:horses:h_main"})["revision"] == 1


def test_a_session_whose_date_cant_be_read_is_left_for_a_person(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.training.insert_one(_session("unreadable", "next week"))
    run = _run(client)
    assert run["left"] == 1 and _where(db, "unreadable") == "h_dup"
    assert db.horse_merge_move_items.find_one({"collection": "training", "state": "left"})["reason"] == "its date couldn't be read"


def test_the_preview_counts_only_sessions_still_to_come(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.training.insert_many([_session("ahead", "2030-06-10"), _session("past", "2030-05-01"),
                             _session("cancelled", "2030-06-10", cancelled=True)])
    preview = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()
    assert preview["moves"] == {"work": 1}, preview   # training is "work": only the session still to come


def test_a_barn_whose_time_zone_cant_be_read_leaves_its_sessions_for_a_person(client, isolated_app_database, clock):
    """Never judged in a zone the barn didn't set: an unreadable zone could shift a session across the barn's midnight."""
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "Mars/Base"}})
    db.training.insert_one(_session("ahead", "2030-06-10"))
    run = _run(client)
    assert run["left"] == 1 and _where(db, "ahead") == "h_dup"
    assert db.horse_merge_move_items.find_one({"collection": "training", "state": "left"})["reason"] in (
        "its date couldn't be read", "the barn's time zone couldn't be read")


def test_a_time_written_with_a_space_is_still_a_time(client, isolated_app_database, clock):
    db = isolated_app_database
    _seed(db)
    clock(EVENING)   # 21:00 on 3 Jun in the barn
    db.training.insert_many([_session("late", "2030-06-03 22:00"), _session("earlier", "2030-06-03 20:00")])
    _run(client)
    assert (_where(db, "late"), _where(db, "earlier")) == ("h_main", "h_dup")


@pytest.mark.parametrize("flags,reason", [
    ({"safety_stop_active": True}, "a safety stop is active on the kept horse"),
    ({"suitability_status": "not_suitable"}, "a safety stop is active on the kept horse"),
    ({"safety_stop_active": "yes"}, "the kept horse's safety status couldn't be read"),
])
def test_the_kept_horses_own_safety_flags_hold_a_session_as_the_substitute_route_does(client, isolated_app_database, clock,
                                                                                     flags, reason):
    db = isolated_app_database
    _seed(db)
    clock(NOON_ISH)
    db.horses.update_one({"id": "h_main"}, {"$set": flags})
    db.training.insert_one(_session("ahead", "2030-06-10"))
    run = _run(client)
    assert run["left"] == 1 and _where(db, "ahead") == "h_dup"
    assert db.horse_merge_move_items.find_one({"collection": "training", "state": "left"})["reason"] == reason
