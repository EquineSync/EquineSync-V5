"""Which feedings a changed or ended hay instruction keeps, updates, cancels, creates or reopens (FF-08-R003).

Pure: core/care_hay_change.replan. A feeding is identified by its template and its time, and one slot holds one task
whatever its status, so a feeding the new version keeps at the same time is the same task, updated in place.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_hay_change as change  # noqa: E402

NOW = "2026-12-24T15:00:00.000000Z"
FROM = "2026-12-25T00:00:00.000000Z"   # the change takes effect at the start of tomorrow
OLD, NEW = "v-old", "v-new"


def task(day, hour, *, status="scheduled", version=OLD, opens=None, **extra):
    at = f"2026-12-{day:02d}T{hour:02d}:00:00.000000Z"
    return {"_id": f"t-{day}-{hour}", "status": status, "scheduled_at": at, "instruction_version_id": version,
            "window_start": opens or f"2026-12-{day:02d}T{hour - 1:02d}:30:00.000000Z", **extra}


def at(day, hour):
    return f"2026-12-{day:02d}T{hour:02d}:00:00.000000Z"


def own_id(instant):
    """The id a feeding planned at this time gets, as task() names it."""
    return f"t-{int(instant[8:10])}-{int(instant[11:13])}"


def plan(tasks, new, *, live=(), given=(), recorded=(), versions=(OLD,), start=FROM, now=NOW, until=None):
    return change.replan(tasks, {i: own_id(i) for i in new}, effective_from=start, now=now, versions=set(versions),
                         live=set(live) | set(given), given=set(given), recorded=set(recorded) | set(live) | set(given),
                         zone="America/Chicago", until=until)


def ids(rows):
    return sorted(row["_id"] if isinstance(row, dict) else row for row in rows)


def test_the_same_time_in_both_versions_is_the_same_task_updated_in_place():
    out = plan([task(25, 13), task(26, 13)], [at(25, 13), at(26, 13)])
    assert ids(out["update"]) == ["t-25-13", "t-26-13"] and out["cancel"] == [] and out["create"] == []


def test_a_time_only_the_old_version_had_is_cancelled_and_a_new_time_is_created():
    out = plan([task(25, 13), task(26, 13)], [at(25, 14), at(26, 13)])
    assert ids(out["cancel"]) == ["t-25-13"] and ids(out["update"]) == ["t-26-13"] and out["create"] == [at(25, 14)]


def test_ending_cancels_every_later_scheduled_feeding():
    out = plan([task(25, 13), task(26, 13), task(24, 13)], [])
    assert ids(out["cancel"]) == ["t-25-13", "t-26-13"] and out["update"] == [] and out["create"] == []


def test_a_feeding_before_the_change_or_already_open_stays_as_it_is():
    early, opened = task(24, 16), task(25, 13, opens="2026-12-24T14:00:00.000000Z")   # its window opened at 14:00
    out = plan([early, opened], [at(25, 13)])
    assert ids(out["keep"]) == ["t-24-16", "t-25-13"]
    # The open one keeps its slot: the new version plans nothing in its place.
    assert out["update"] == [] and out["create"] == [] and out["cancel"] == []


def counted(out):
    return {row["_id"]: when for row, when in out["counted"]}


def held(out):
    return {row["_id"]: (recorded, noted, *(["off"] if off else [])) for row, recorded, noted, off in out["held"]}


def test_a_feeding_left_as_it_is_at_one_of_the_new_times_is_named_with_that_time():
    """Nothing is planned beside it, and nothing on the feeding says so. Not one left alone at any other time."""
    noted = {**task(26, 14), "_id": "t-28-13", "notes": "Soak it"}   # the 28th's, which a person moved
    opened = task(25, 13, opens="2026-12-24T14:00:00.000000Z")
    out = plan([task(24, 16), opened, noted, task(27, 15, status="completed"), task(29, 13)],
               [at(25, 13), at(26, 14), at(27, 13), at(28, 13), at(29, 13)])
    assert ids(out["keep"]) == ["t-24-16", "t-25-13", "t-27-15", "t-28-13"] and ids(out["update"]) == ["t-29-13"]
    assert counted(out) == {"t-25-13": at(25, 13), "t-28-13": at(26, 14)}


def test_each_other_feeding_left_as_it_is_is_named_with_where_it_stands():
    """From the first day on, one before its first moment too. Not one on a day before, at a new time, or recorded."""
    open_already = {"opens": "2026-12-24T14:00:00.000000Z"}
    out = plan([task(23, 16), task(24, 16), task(25, 13, **open_already), task(26, 13), task(27, 13, status="completed"),
                task(28, 15, **open_already)], [at(day, 15) for day in range(25, 30)])
    assert ids(out["keep"]) == ["t-23-16", "t-24-16", "t-25-13", "t-27-13", "t-28-15"]
    assert {row["_id"]: when for row, when in out["left"]} == {"t-24-16": at(24, 16), "t-25-13": at(25, 13)}


def test_a_moved_feeding_with_a_note_is_named_where_it_stands():
    """The new version has the time it was planned for, so this is where that feeding is now."""
    moved = {**task(26, 16), "_id": "t-26-13", "notes": "Soak it"}
    assert counted(plan([moved], [at(26, 13), at(27, 13)])) == {"t-26-13": at(26, 16)}
    plain = {k: v for k, v in moved.items() if k != "notes"}
    assert counted(plan([plain], [at(26, 13)], recorded=["t-26-13"])) == {"t-26-13": at(26, 16)}
    assert counted(plan([plain], [at(26, 13)], live=["t-26-13"])) == {"t-26-13": at(26, 16)}
    assert counted(plan([moved], [at(26, 14), at(27, 13)])) == {}   # its time is gone: it is taken off
    assert counted(plan([moved], [at(26, 13), at(27, 13)], until=at(26, 15))) == {}   # moved past the last day


def test_each_feeding_a_record_keeps_as_it_is_is_named():
    """Whatever the change would have made of it: once that record is withdrawn, it is asked what that is."""
    given = task(26, 12, status="completed", cancel_reason=change.CANCEL_REASON)   # off the plan
    down = task(26, 13, status="cancelled", cancel_reason=change.FED_REASON)
    for new in ([at(26, 13)], [at(26, 14)], []):
        assert held(plan([given, down], new, given=["t-26-12"])) == {"t-26-12": (True, False), "t-26-13": (False, False)}
    # One of its own keeps it, the status said yet or not. One withdrawn since doesn't.
    assert held(plan([task(26, 13)], [at(26, 13)], live=["t-26-13"])) == {"t-26-13": (True, False)}
    for status in ("completed", "skipped", "in_progress"):
        assert held(plan([task(26, 13, status=status)], [])) == {"t-26-13": (True, False)}
    assert held(plan([task(26, 13)], [], recorded=["t-26-13"])) == {}
    # One off the plan, refused or given in part, is named as off it: the day still needed its hay. One stood down
    # and then refused is not.
    for reason in (change.CANCEL_REASON, change.END_REASON):
        off = task(26, 13, status="cancelled", cancel_reason=reason)
        assert held(plan([off], [at(26, 13)])) == {}
        for refused in ({**off, "status": "skipped"}, off):
            assert held(plan([refused], [], live=["t-26-13"])) == {"t-26-13": (True, False, "off")}
    assert held(plan([{**down, "status": "skipped"}], [], live=["t-26-13"])) == {"t-26-13": (True, False)}
    assert held(plan([task(26, 13, status="cancelled", cancel_reason=None)], [])) == {}   # the barn cancelled it


def test_what_staff_did_on_a_feeding_a_record_keeps_is_named_with_it():
    down = task(26, 13, status="cancelled", cancel_reason=change.FED_REASON)
    assert held(plan([{**down, "notes": "Soak it"}], [])) == {"t-26-13": (False, True)}
    assert held(plan([{**down, "community_review_state": "pending"}], [])) == {"t-26-13": (False, True)}
    # A record withdrawn before this change counts as something done on it. The one that keeps it now is not.
    assert held(plan([down], [], recorded=["t-26-13"])) == {"t-26-13": (False, True)}
    assert held(plan([task(26, 13)], [], live=["t-26-13"])) == {"t-26-13": (True, False)}
    assert held(plan([{**task(26, 13), "notes": "Soak it"}], [], live=["t-26-13"])) == {"t-26-13": (True, True)}


def test_feedings_are_named_from_the_start_of_the_first_day_on():
    """The day a change starts on is asked as a whole: an earlier feeding of it can be what fed the horse."""
    rows = [task(day, hour, status="completed") for day, hour in ((25, 5), (25, 6), (25, 14), (26, 13))]
    assert sorted(held(plan(rows, [], start=at(25, 18)))) == ["t-25-14", "t-25-6", "t-26-13"]   # midnight is at 6:00


@pytest.mark.parametrize("extra,live", [
    ({"status": "completed"}, ()), ({"status": "skipped"}, ()), ({"status": "in_progress"}, ()),
    ({"version": "v-someone-else"}, ()), ({}, ("t-25-13",))],
    ids=["completed", "skipped", "partly_done", "another_version", "a_completion_not_yet_on_the_task"])
def test_a_feeding_that_was_worked_on_or_changed_meanwhile_is_never_rewritten(extra, live):
    out = plan([task(25, 13, **extra)], [at(25, 13)], live=live)
    assert ids(out["keep"]) == ["t-25-13"] and out["update"] == [] and out["cancel"] == [] and out["create"] == []


def test_a_replaced_feeding_whose_record_says_it_was_given_is_that_days_feeding_whatever_its_status_says():
    """The record is stored before the feeding's status is: a change between the two plans nothing more that day."""
    off = task(25, 13, status="cancelled", cancel_reason=change.CANCEL_REASON)
    out = plan([off], [at(25, 14)], given=("t-25-13",))
    assert ids(out["keep"]) == ["t-25-13"] and out["create"] == [] and out["hold"] == [] and out["bare"] == []
    assert plan([off], [at(25, 14)], live=("t-25-13",))["create"] == [at(25, 14)]   # refused, or only in part


def test_a_completion_the_barn_withdrew_does_not_stop_an_update():
    out = plan([task(25, 13)], [at(25, 13)], recorded=("t-25-13",))
    assert ids(out["update"]) == ["t-25-13"]


def test_a_scheduled_instruction_waiting_to_start_is_replaced_with_the_one_in_force():
    """The selection can hold the instruction in force and one still to start: both lose their feedings from there."""
    out = plan([task(25, 13), task(27, 13, version="v-next")], [at(27, 13)], versions=(OLD, "v-next"))
    assert ids(out["cancel"]) == ["t-25-13"] and ids(out["update"]) == ["t-27-13"]


def test_a_feeding_this_writer_cancelled_is_reopened_when_its_time_comes_back():
    ours = task(25, 13, status="cancelled", cancel_reason=change.CANCEL_REASON, version="v-between")
    out = plan([ours], [at(25, 13)])
    assert ids(out["reopen"]) == ["t-25-13"] and out["create"] == [] and out["hold"] == []


@pytest.mark.parametrize("reason", [change.CANCEL_REASON, change.END_REASON], ids=["by_a_change", "by_an_end"])
def test_both_of_this_writers_own_reasons_can_be_reopened(reason):
    out = plan([task(25, 13, status="cancelled", cancel_reason=reason)], [at(25, 13)])
    assert ids(out["reopen"]) == ["t-25-13"]


TOUCHED = pytest.mark.parametrize("extra,recorded", [
    ({"notes": "Soak it first"}, ()), ({"community_review_state": "pending"}, ()), ({}, ("t-25-13",))],
    ids=["notes", "a_report_waiting_for_staff", "a_completion_even_withdrawn"])


@TOUCHED
def test_a_feeding_someone_touched_before_it_was_cancelled_is_not_reopened(extra, recorded):
    out = plan([task(25, 13, status="cancelled", cancel_reason=change.CANCEL_REASON, **extra)], [at(25, 13)],
               recorded=recorded)
    assert out["reopen"] == [] and out["hold"] == [at(25, 13)] and out["create"] == []


@pytest.mark.parametrize("extra", [
    {"assignee_user_id": "groom-1"}, {"assignee_role": "groom"}, {"last_reassignment": {"id": "r1"}}],
    ids=["a_person", "a_role", "reassigned"])
def test_a_feeding_that_was_only_given_to_someone_is_reopened(extra):
    out = plan([task(25, 13, status="cancelled", cancel_reason=change.CANCEL_REASON, **extra)], [at(25, 13)])
    assert ids(out["reopen"]) == ["t-25-13"] and out["hold"] == [] and out["create"] == []


def test_a_reopened_feeding_whose_window_is_open_is_reopened_and_not_lost():
    """Changed to 8:00 and back to 7:00 on the morning itself: the 7:00 feeding comes back, and is never left out."""
    ours = task(25, 13, status="cancelled", cancel_reason=change.CANCEL_REASON)
    out = plan([ours], [at(25, 13)], start="2026-12-25T12:45:00.000000Z", now="2026-12-25T12:45:00.000000Z")
    assert ids(out["reopen"]) == ["t-25-13"] and out["create"] == [] and out["skip"] == []


def test_a_feeding_of_ours_before_the_change_starts_stays_cancelled():
    ours = task(24, 23, status="cancelled", cancel_reason=change.CANCEL_REASON)
    out = plan([ours], [at(25, 13)])
    assert ids(out["keep"]) == ["t-24-23"] and out["reopen"] == [] and out["create"] == [at(25, 13)]


# ---------------------------------------------------------------- one feeding a day

@pytest.mark.parametrize("kept", [
    {"opens": "2026-12-25T12:30:00.000000Z"}, {"status": "completed"}, {"status": "in_progress"}],
    ids=["open", "done", "partly_done"])
def test_a_day_whose_feeding_stays_is_not_fed_twice(kept):
    """The time moves from 7:00 to 8:00 while today's 7:00 feeding is open or done: today keeps that one alone."""
    morning = "2026-12-25T12:45:00.000000Z"
    out = plan([task(25, 13, **kept)], [at(25, 14), at(26, 14)], start=morning, now=morning)
    assert ids(out["keep"]) == ["t-25-13"]
    assert out["skip"] == [at(25, 14)] and out["create"] == [at(26, 14)]


def test_a_day_whose_feeding_stays_gets_no_reopened_one_and_holds_nothing():
    morning = "2026-12-25T12:45:00.000000Z"
    done = task(25, 13, status="completed")
    for reason in (change.CANCEL_REASON, "the barn cancelled it"):
        other = task(25, 14, status="cancelled", cancel_reason=reason)
        out = plan([done, other], [at(25, 14)], start=morning, now=morning)
        assert out["reopen"] == [] and out["hold"] == [] and out["create"] == [] and out["skip"] == [at(25, 14)]


def test_the_day_is_the_barns_and_not_the_servers():
    # 8 PM on the 24th in Chicago is 02:00 on the 25th UTC: it is the 24th's feeding, so the 25th is still planned.
    late = task(25, 2, status="completed")
    out = plan([late], [at(25, 13)], start="2026-12-25T03:00:00.000000Z", now="2026-12-25T03:00:00.000000Z")
    assert out["create"] == [at(25, 13)] and out["skip"] == []


# ---------------------------------------------------------------- a feeding a person moved

def test_a_feeding_moved_to_another_time_that_day_takes_the_new_hay_where_it_was_moved():
    """Its id is still its own time's, so planning that time again would collide with it."""
    moved = {**task(25, 13), "scheduled_at": "2026-12-25T15:00:00+00:00",
             "window_start": "2026-12-25T14:30:00+00:00"}
    out = plan([moved], [at(25, 13), at(26, 13)])
    assert ids(out["update"]) == ["t-25-13"] and out["cancel"] == [] and out["create"] == [at(26, 13)]


def moved(day, hour, to_day, to_hour, **more):
    return {**task(day, hour, **more), "scheduled_at": at(to_day, to_hour),
            "window_start": f"2026-12-{to_day:02d}T{to_hour - 1:02d}:30:00+00:00"}


def test_a_feeding_moved_to_another_day_the_new_version_covers_takes_its_hay_there():
    out = plan([moved(27, 13, 28, 18)], [at(27, 13)], until=at(29, 6))
    assert ids(out["update"]) == ["t-27-13"] and out["create"] == [] and out["hold"] == []


@TOUCHED
def test_a_feeding_moved_and_touched_as_well_stays_as_it_is(extra, recorded):
    """Moved alone, it takes the new hay where it stands. With a note, a report or a record, it is left, and its day is
    not given a second one."""
    assert ids(plan([moved(25, 13, 25, 16)], [at(25, 13)])["update"]) == ["t-25-13"]
    assert ids(plan([task(25, 13, **extra)], [at(25, 13)], recorded=recorded)["update"]) == ["t-25-13"]   # not moved
    out = plan([moved(25, 13, 25, 16, **extra)], [at(25, 13), at(26, 13)], recorded=recorded, until=at(27, 6))
    assert ids(out["keep"]) == ["t-25-13"] and out["update"] == [] and out["cancel"] == []
    assert out["create"] == [at(26, 13)] and out["hold"] == [] and out["skip"] == []


@pytest.mark.parametrize("extra,live", [
    ({"status": "completed"}, ()), ({"status": "in_progress"}, ()), ({}, ("t-25-13",))],
    ids=["given", "given_in_part", "a_record_not_yet_on_the_task"])
@pytest.mark.parametrize("new,until", [([at(25, 14)], None), ([], None), ([at(25, 13)], at(25, 15))],
                         ids=["its_time_changes", "the_instruction_ends", "it_is_past_the_new_last_day"])
def test_a_moved_feeding_with_a_record_that_stands_is_never_cancelled(extra, live, new, until):
    """It stays as it was given, with its own hay, and its day gets no second one. With only a note, or a record that
    was withdrawn since, it goes."""
    out = plan([moved(25, 13, 25, 16, **extra)], new, live=live, until=until)
    assert ids(out["keep"]) == ["t-25-13"] and out["cancel"] == [] and out["update"] == []
    assert out["create"] == [] and out["hold"] == []
    assert out["skip"] == [i for i in new if i != at(25, 13)]   # which is its own time
    for less, recorded in (({"notes": "Soak it first"}, ()), ({}, ("t-25-13",))):
        assert ids(plan([moved(25, 13, 25, 16, **less)], new, recorded=recorded, until=until)["cancel"]) == ["t-25-13"]


def test_a_feeding_moved_past_the_new_versions_last_day_never_takes_its_hay():
    """Its own day is left without one, and its id is in use, so the change is held rather than quietly missing a day."""
    out = plan([moved(27, 13, 28, 18)], [at(27, 13)], until=at(28, 6))
    assert out["update"] == [] and ids(out["cancel"]) == ["t-27-13"]
    assert out["hold"] == [at(27, 13)] and out["create"] == []


@pytest.mark.parametrize("held", [
    moved(25, 23, 25, 18, status="cancelled", cancel_reason=change.CANCEL_REASON),        # to noon, and noon has gone
    moved(25, 23, 28, 18, status="cancelled", cancel_reason=change.CANCEL_REASON)],       # past the last day
    ids=["its_moved_time_has_passed", "past_the_last_day"])
def test_a_moved_and_cancelled_feeding_that_cannot_come_back_holds_its_own_time(held):
    """Its id is still its first time's: a new feeding there would be a second row with the same id."""
    out = plan([held], [at(25, 23)], start=at(25, 19), now=at(25, 19), until=at(26, 6))
    assert out["hold"] == [at(25, 23)] and out["create"] == [] and out["reopen"] == []


def test_a_moved_and_cancelled_feeding_never_comes_back_on_another_day():
    ours = moved(25, 13, 26, 18, status="cancelled", cancel_reason=change.CANCEL_REASON)
    out = plan([ours, task(26, 13)], [at(25, 13), at(26, 13)], until=at(27, 6))
    assert out["reopen"] == [] and out["hold"] == [at(25, 13)] and ids(out["update"]) == ["t-26-13"]


def test_a_day_whose_feeding_leaves_it_and_whose_own_is_on_another_day_holds_the_change():
    """The 28th's feeding is on the 29th and the 26th's is on the 28th. New hay from the 27th at the same time cancels
    the 26th's where it stands, and the 28th's own id is in use on the 29th, so the 28th would be left with none."""
    out = plan([moved(26, 13, 28, 18), task(27, 13), moved(28, 13, 29, 18)], [at(27, 13), at(28, 13), at(29, 13)],
               start=at(27, 6), until=at(30, 6))
    assert ids(out["cancel"]) == ["t-26-13"] and ids(out["update"]) == ["t-27-13", "t-28-13"]
    assert out["hold"] == [at(28, 13)] and out["create"] == [] and out["bare"] == []


@pytest.mark.parametrize("off", [
    task(25, 13, status="skipped", cancel_reason=change.CANCEL_REASON),
    task(25, 13, status="cancelled", cancel_reason=change.FED_REASON)], ids=["refused_from_an_old_page", "stood_down"])
def test_one_off_the_plan_that_gave_no_hay_never_counts_as_its_days_feeding(off):
    """8:00 replaced it, and now 9:00 replaces 8:00: the day still gets its hay."""
    out = plan([off, task(25, 14)], [at(25, 15)], recorded=("t-25-13",), until=at(26, 6))
    assert ids(out["cancel"]) == ["t-25-14"] and out["create"] == [at(25, 15)]
    back = plan([off, task(25, 14)], [at(25, 13)], recorded=("t-25-13",), until=at(26, 6))
    assert back["reopen"] == [] and back["hold"] == [at(25, 13)]   # its record stands, so its time can't be used again


def test_a_moved_and_cancelled_feeding_comes_back_at_the_time_a_person_gave_it():
    ours = moved(25, 13, 25, 18, status="cancelled", cancel_reason=change.CANCEL_REASON)
    out = plan([ours], [at(25, 13)], until=at(26, 6))
    assert ids(out["reopen"]) == ["t-25-13"] and out["create"] == [] and out["hold"] == []


def test_no_new_feeding_is_planned_with_an_id_another_day_is_using():
    """The 26th's feeding was moved onto the 25th's time, and the 25th's own was cancelled."""
    onto = moved(26, 13, 25, 13)
    out = plan([onto, moved(25, 13, 25, 16)], [at(25, 13), at(26, 13)])
    assert ids(out["update"]) == ["t-26-13"] and ids(out["cancel"]) == ["t-25-13"]
    assert out["hold"] == [at(26, 13)] and out["create"] == []


def test_a_moved_feeding_is_cancelled_when_the_time_itself_changes():
    moved = {**task(25, 13), "scheduled_at": "2026-12-25T15:00:00+00:00",
             "window_start": "2026-12-25T14:30:00+00:00"}
    out = plan([moved], [at(25, 14)])
    assert ids(out["cancel"]) == ["t-25-13"] and out["create"] == [at(25, 14)] and out["update"] == []


def test_a_feeding_moved_onto_a_wanted_time_holds_it_and_the_wanted_ones_own_feeding_goes():
    onto = {**task(26, 18), "scheduled_at": "2026-12-25T13:00:00+00:00", "window_start": "2026-12-25T12:30:00+00:00"}
    away = {**task(25, 13), "scheduled_at": "2026-12-25T16:00:00+00:00", "window_start": "2026-12-25T15:30:00+00:00"}
    out = plan([away, onto], [at(25, 13)])
    assert ids(out["update"]) == ["t-26-18"] and ids(out["cancel"]) == ["t-25-13"] and out["create"] == []


def test_a_feeding_cancelled_any_other_way_holds_the_change_at_its_time():
    other = task(25, 13, status="cancelled", cancel_reason="the barn cancelled it")
    out = plan([other], [at(25, 13)])
    assert out["hold"] == [at(25, 13)] and out["create"] == [] and out["reopen"] == []


def test_a_cancelled_feeding_the_new_version_does_not_need_stays_cancelled():
    other = task(25, 13, status="cancelled", cancel_reason="the barn cancelled it")
    out = plan([other], [at(26, 13)])
    assert out["hold"] == [] and out["create"] == [at(26, 13)] and ids(out["keep"]) == ["t-25-13"]


def test_every_feeding_lands_in_exactly_one_place():
    tasks = [task(24, 16), task(25, 13), task(25, 18), task(26, 13, status="completed"),
             task(27, 13, status="cancelled", cancel_reason=change.CANCEL_REASON)]
    out = plan(tasks, [at(25, 13), at(26, 13), at(27, 13), at(28, 13)])
    placed = ids(out["keep"]) + ids(out["update"]) + ids(out["cancel"]) + ids(out["reopen"])
    assert sorted(placed) == ids(tasks)
    assert out["create"] == [at(28, 13)]   # 26th is the done task's slot, 27th reopened
    assert out["hold"] == [] and out["skip"] == []
