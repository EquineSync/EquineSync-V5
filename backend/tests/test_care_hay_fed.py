"""One feeding a day, when one a changed hay instruction took off the plan is recorded all the same (FF-08-R003).

At 6:50 AM a change moves the 7:00 feeding to 8:00, and someone records the 7:00 one from a page read before it. The
rows are the ones the change's own writer makes (test_care_hay_change.py), and everything after that goes through the
real app: normal JWTs, real MongoDB, the clock pinned at 6:50 AM. What ``decide`` picks, case by case, needs neither.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pymongo.errors import OperationFailure

import task_engine
from core import care_hay_change as change
from core import care_hay_fed as fed
from core import care_hay_notices as notices
from core import care_instruction_versions as w1
from core import care_lifecycle
from core import care_task_outcomes as outcomes
from core.auth import create_token
from tests.test_care_hay_change import BARN, HORSE, HORSE_ROW, MEAL_ROW, ZONE, applied, asked, eight, made, rows_of, saved, seven
from tests.test_care_hay_off_the_plan import corrected

BEFORE_SEVEN = datetime(2026, 12, 26, 12, 50, tzinfo=timezone.utc)   # 6:50 AM in Chicago
DAY = 26


def row(name, status="scheduled", reason=None, hour=13):
    return {"_id": name, "status": status, "scheduled_at": f"2026-12-26T{hour}:00:00.000000Z", "instruction_version_id": "old",
            **({"cancel_reason": reason} if reason else {})}


SEVEN_GIVEN = row("seven", "completed", change.CANCEL_REASON)
WITHDRAWN = row("seven", "cancelled", change.CANCEL_REASON)
STOOD_DOWN = row("eight", "cancelled", change.FED_REASON, hour=14)
OWN = {"seven", "eight", "nine"}


# ---------------------------------------------------------------- what is picked

def _picked(rows, **then):
    """What is done to the day, where ``then`` says how some of them would stand had nothing off the plan been given."""
    there = {r["_id"]: {"id": r["_id"], **r} for r in rows}
    there.update({name: {"_id": name, **({"id": name} if name in there else {}), **it} for name, it in then.items()})
    given, steps = fed.decide(rows, OWN, there)
    return given and given["_id"], [(how, (feeding or then)["_id"]) for how, feeding, then in steps]


@pytest.mark.parametrize("status", sorted(fed.WAITING))
def test_the_days_own_feeding_stops_being_work_once_one_off_the_plan_was_given(status):
    assert _picked([SEVEN_GIVEN, row("eight", status, hour=14)]) == ("seven", [("down", "eight")])
    assert _picked([SEVEN_GIVEN, row("eight", status, hour=14), row("nine", status, hour=15)]) == (
        "seven", [("down", "eight"), ("down", "nine")])   # it can have two


@pytest.mark.parametrize("off", [
    row("seven", "skipped", change.CANCEL_REASON), WITHDRAWN, row("seven", "completed")],
    ids=["refused", "not_recorded", "on_the_plan"])
def test_nothing_stops_while_nothing_off_the_plan_was_given(off):
    assert _picked([off, row("eight", hour=14)]) == (None, [])


@pytest.mark.parametrize("status", ["completed", "skipped", "in_progress"])
def test_one_someone_started_or_recorded_stands_beside_it(status):
    assert _picked([SEVEN_GIVEN, row("eight", status, hour=14)]) == ("seven", [])


def test_another_days_feeding_that_a_person_moved_here_is_left_where_they_put_it():
    assert _picked([SEVEN_GIVEN, row("the-27ths", hour=20)]) == ("seven", [])
    # Unless a change only a record kept from it would have taken it off.
    off = {"cancel_reason": change.CANCEL_REASON}
    assert _picked([SEVEN_GIVEN, row("the-27ths", hour=20)], **{"the-27ths": off}) == ("seven", [("replace", "the-27ths")])


def test_while_one_off_the_plan_stands_as_given_nothing_comes_back_and_nothing_is_made():
    on, new = {"instruction_version_id": "new"}, {"scheduled_at": eight(DAY)}
    assert _picked([SEVEN_GIVEN, STOOD_DOWN], eight=on, nine=new) == ("seven", [])
    # One stood down for it stays so whoever's day it was planned for.
    assert _picked([SEVEN_GIVEN, {**STOOD_DOWN, "_id": "the-27ths"}], **{"the-27ths": on}) == ("seven", [])


def test_without_one_the_day_is_made_what_it_would_have_been():
    off, on = {"cancel_reason": change.CANCEL_REASON}, {}
    assert _picked([WITHDRAWN, STOOD_DOWN], eight=on) == (None, [("back", "eight")])
    assert _picked([WITHDRAWN, STOOD_DOWN], eight=off, nine=on) == (None, [("replace", "eight"), ("create", "nine")])
    assert _picked([WITHDRAWN, STOOD_DOWN], eight={"cancel_reason": change.END_REASON}) == (None, [("replace", "eight")])
    assert _picked([WITHDRAWN, STOOD_DOWN], seven=on, eight=off) == (None, [("back", "seven"), ("replace", "eight")])
    assert _picked([row("eight")], eight={"instruction_version_id": "new"}) == (None, [("renew", "eight")])
    assert _picked([row("eight")], eight=off) == (None, [("replace", "eight")])
    assert _picked([WITHDRAWN], nine=off) == (None, [])   # made by one change, and taken off by the next
    assert _picked([WITHDRAWN], seven={"cancel_reason": change.END_REASON}) == (None, [])   # off already
    assert _picked([WITHDRAWN, row("eight")], elsewhere={"id": "elsewhere"}) == (None, [])   # there, on another day


# ---------------------------------------------------------------- what a record kept from a feeding

def _save(name, *held, recorded=False, on=26, version=None, off=False):
    return {"saved": name, "version": version and {"id": version}, "held": {
        one: {"task_id": one, "recorded": recorded, "noted": False, "scheduled_at": eight(on), "off": off} for one in held}}


def _held_back(rows, saves, put_right=None, live=(), made="0"):
    """``made``: when each record of those ``live`` was made, before every save where a test doesn't say."""
    return fed.kept_back([{**r, "id": r["_id"]} for r in rows], saves, put_right or {},
                         live={one: "completed" for one in live}, made={one: made for one in live}, day="2026-12-26",
                         on_day=lambda when: when == EIGHT)


def test_the_changes_a_record_kept_from_a_feeding_are_those_whose_proofs_name_it():
    saves = [_save("1", "eight"), _save("2"), _save("3", "eight", "nine")]
    assert _held_back([WITHDRAWN, STOOD_DOWN], saves) == ({"eight": {"1", "3"}}, {})
    assert _held_back([WITHDRAWN, STOOD_DOWN], []) == ({"eight": set()}, {})   # it comes back as it was
    assert _held_back([row("eight", "due")], saves) == ({"eight": {"1", "3"}}, {})   # its own record, withdrawn since
    assert _held_back([row("eight", "due")], [_save("2")]) == ({}, {})
    # One done, or that the barn cancelled, stays as it is.
    assert _held_back([row("eight", "completed"), row("nine", "cancelled")], saves) == ({}, {})


def test_a_change_a_feeding_or_the_day_was_put_right_for_is_not_asked_again():
    saves, today = [_save("1", "seven", "eight"), _save("3", "seven", "eight")], "2026-12-26"
    assert _held_back([STOOD_DOWN], saves, {"eight": "1"}) == ({"eight": {"3"}}, {})
    assert _held_back([STOOD_DOWN], saves, {"eight": "3"}) == ({"eight": set()}, {})
    assert _held_back([STOOD_DOWN], saves, {"nine": "3", today: "3"}) == ({"eight": {"1", "3"}}, {})
    # One given off the plan and withdrawn since: a change planned nothing that day because of it.
    assert _held_back([WITHDRAWN], saves) == ({}, {"seven": {"1", "3"}})
    assert _held_back([{**WITHDRAWN, "cancel_reason": change.END_REASON}], saves, {today: "1"}) == ({}, {"seven": {"3"}})
    assert _held_back([WITHDRAWN], saves, {today: "3"}) == ({}, {})
    assert _held_back([WITHDRAWN], saves, {"2026-12-27": "3", "seven": "3"}) == ({}, {"seven": {"1", "3"}})   # not today
    # That is of the day that change found it on. It is itself put right wherever it is now.
    there = [_save("1", "seven", "eight"), _save("3", "seven", "eight", on=27)]
    assert _held_back([WITHDRAWN, STOOD_DOWN], there) == ({"eight": {"1", "3"}}, {"seven": {"1"}})


def test_a_change_that_found_one_off_the_plan_and_refused_planned_that_day_all_the_same():
    """It is asked about that feeding again only once a day put right has it back on the plan, with no record of its own."""
    refused = _save("1", "seven", recorded=True, off=True)
    assert _held_back([WITHDRAWN], [refused]) == ({}, {})
    assert _held_back([row("seven")], [refused]) == ({"seven": {"1"}}, {})
    assert _held_back([row("seven")], [refused], live=["seven"]) == ({}, {})


def test_a_change_whose_hay_a_feeding_has_took_it_as_work_and_so_did_each_before_it():
    saves = [_save("1", "eight"), _save("2", version="hers"), _save("3", "eight", version="his")]
    assert _held_back([{**row("eight"), "instruction_version_id": "hers"}], saves) == ({"eight": {"3"}}, {})
    assert _held_back([{**row("eight"), "instruction_version_id": "hers"}], saves, {"eight": "3"}) == ({}, {})
    assert _held_back([{**row("eight"), "instruction_version_id": "hers"}], saves, {"eight": "0"}) == ({"eight": {"3"}}, {})


def test_a_record_that_stands_still_keeps_from_a_feeding_what_it_kept():
    begun = {**STOOD_DOWN, "status": "scheduled"}
    before, after = _save("1", "eight", recorded=True), _save("2", "eight")   # recorded when "1" came, or after "2" did
    assert _held_back([begun], [before, after], live=["eight"]) == ({"eight": {"2"}}, {})
    assert _held_back([begun], [before, after]) == ({"eight": {"1", "2"}}, {})
    # Made after "1" was saved: the one that "1" had found is gone, and this one kept nothing from it.
    assert _held_back([begun], [before, after], live=["eight"], made="1b") == ({"eight": {"1", "2"}}, {})


# ---------------------------------------------------------------- the changes, asked again

EARLY, NOON = "2026-12-26T12:00:00.000000Z", "2026-12-26T18:00:00.000000Z"   # 6:00 AM, and noon
TEN_O_CLOCK = "2026-12-26T16:00:00.000000Z"


def _version(name, hour, until="2026-12-28T06:00:00.000000Z"):
    return {"id": name, "zone": ZONE, "local_time": f"{hour:02d}:00", "effective_until": until, "plan_digest": name * 2,
            "window_minutes_before": 30, "window_minutes_after": 60, "source": {"content": {"hay_type": name}}}


def _feeding(hour, day=DAY, *, planned=None, hay="old", status="scheduled", **more):
    """One of the ``day`` at that time, whose id says when it was ``planned``."""
    when = f"2026-12-{day}T{hour + 6:02d}:00:00.000000Z"
    return {"_id": planned or when, "id": planned or when, "scheduled_at": when, "status": status,
            "instruction_version_id": hay, "window_start": f"2026-12-{day}T{hour + 5:02d}:30:00.000000Z",
            "window_end": w1.stamp(w1.utc(when) + timedelta(minutes=120)), **more}


def _replayed(rows, *asks, live=(), waited=None, since="2026-12-26T06:00:00.000000Z"):
    """What becomes of the day once each change was asked again. ``asks``: (when it was saved, the hour it plans or None
    for an end, what it left because of a record: {id: noted}, more). ``more``: ``recorded``, whether those of ``live``
    were by then; ``until``, the end of its days; ``then``, where one it left stood, if elsewhere: {id: feeding}; and
    ``off_plan``, what else it found off the plan: {id: noted}. Each other one stood where it is now."""
    versions = {"old": _version("old", 8), "new": _version("new", 9)}
    proofs = [{"created_at": EARLY, "result": {"version_id": "old"}}]   # the first: it has no first day of its own
    now = {r["_id"]: r for r in rows}
    for n, (saved_at, hour, held, *more) in enumerate(asks):
        name, more = None if hour is None else f"v{n}", more[0] if more else {}
        if name:
            versions[name] = _version(name, hour, more.get("until", "2026-12-28T06:00:00.000000Z"))
        proofs.insert(0, {"created_at": saved_at, "result": {"version_id": name, "effective_from": max(saved_at, since)},
                          "held": [{"task_id": one, "recorded": more.get("recorded", one in live), "noted": noted,
                                    "version_id": now[one]["instruction_version_id"], "off": False,
                                    **{k: {**now, **more.get("then", {})}[one][k] for k in ("scheduled_at", "window_start")}}
                                   for one, noted in held.items()],
                          "off_plan": [{"task_id": one, "noted": noted, "version_id": now[one]["instruction_version_id"],
                                        **{k: now[one][k] for k in ("scheduled_at", "window_start")}}
                                       for one, noted in more.get("off_plan", {}).items()],
                          "updated": [{"collection": "tasks", "id": one, "how": "cancel"} for one, r in now.items()
                                      if r.get("cancel_reason") in change.OURS
                                      and one not in {**held, **more.get("off_plan", {})}]})
    saves = fed.changes(proofs, versions, ZoneInfo(ZONE), lambda when: when)
    waited = {r["_id"]: {s["saved"] for s in saves if r["_id"] in s["held"]} for r in rows
              if any(r["_id"] in s["held"] for s in saves)} if waited is None else waited
    return fed.replayed(rows, saves, waited, first=min((s["saved"] for s in saves), default=None), live=dict(live),
                        made=dict.fromkeys(live, EARLY), versions=set(versions),
                        on_day=lambda when: w1.utc(when).astimezone(ZoneInfo(ZONE)).day == DAY,
                        then_at={(s["saved"], r["id"]): r["scheduled_at"] for s in saves for r in rows
                                 if r["id"] not in s["found"] and (r["status"] != "cancelled" or r.get("cancel_reason") in change.OURS)
                                 and not any(kept < s["saved"] for kept in waited.get(r["_id"], ()))})


def _after(rows, *asks, **more):
    """{when: (its hay, or why it is off, and its id where that says another time)}."""
    there = _replayed(rows, *asks, **more)
    return {r["scheduled_at"]: (r.get("cancel_reason") or r["instruction_version_id"], *(
        [r["_id"]] if r["_id"] != r["scheduled_at"] else [])) for r in there.values()}


EIGHT = eight(DAY)
OFF, OVER = (change.CANCEL_REASON,), (change.END_REASON,)


@pytest.mark.parametrize("since", [{"notes": "Soaked"}, {"community_review_state": "pending"}], ids=["a_note", "a_report"])
@pytest.mark.parametrize("by_then", [False, True], ids=["since", "by_then"])
def test_what_staff_wrote_since_a_change_is_not_what_it_found_on_one_off_the_plan(by_then, since):
    """9:00 is on the plan again, and staff have written on it. The change to 9:00 found it off, and gives it its hay unless
    they had written on it by then: then it stays as staff put it right."""
    nine, ten = _feeding(9, **since), _feeding(10)
    gone = _after([nine, ten], (EIGHT, 9, {ten["_id"]: False}, {"off_plan": {nine["_id"]: by_then}}))
    assert gone == {nine["scheduled_at"]: ("old",) if by_then else ("v0",), TEN_O_CLOCK: OFF}


def test_each_change_is_asked_again_as_it_was_saved():
    first, second = _version("a", 9), _version("b", 10)
    held, off = {"task_id": "eight", "recorded": True, "noted": False}, {"task_id": "nine", "noted": True}
    proofs = [{"created_at": "2026-12-26T14:00:00+00:00", "result": {"version_id": "b", "effective_from": TEN_O_CLOCK},
               "off_plan": [off], "left": [{"task_id": "ten", "scheduled_at": TEN_O_CLOCK}], "counted": [{"task_id": "six"}],
               "updated": [{"collection": "tasks", "id": "one", "how": "cancel"}, {"collection": "tasks", "id": "two",
                                                                                 "how": "update"},
                           {"collection": "task_templates", "id": "all", "how": "template"}]},
              {"created_at": NOON, "result": {"version_id": None, "effective_from": NOON}, "held": [held]},
              {"created_at": EARLY, "result": {"version_id": "first"}},
              {"created_at": seven(DAY), "result": {"version_id": "a", "effective_from": seven(DAY)}, "held": [held]}]
    found = fed.changes(proofs, {"a": first, "b": second}, ZoneInfo("America/Los_Angeles"), lambda when: "at " + when)
    assert [(s["saved"], s["version"], s["held"], s["asks"]["zone"], s["asks"]["until"]) for s in found] == [
        (seven(DAY), first, {"eight": held}, ZONE, first["effective_until"]),
        (EIGHT, second, {}, ZONE, second["effective_until"]), (NOON, None, {"eight": held}, "America/Los_Angeles", None)]
    assert [s["found"] for s in found] == [{"eight": held}, {"nine": {**off, "recorded": False, "off": True}}, {"eight": held}]
    assert [s["left"] for s in found] == [{}, {"ten": TEN_O_CLOCK}, {}]
    assert [(s["counted"], s["altered"]) for s in found] == [(set(), {}), ({"six"}, {"one": "cancel", "two": "update"}), (set(), {})]
    nine, ten = "2026-12-{}T15:00:00.000000Z".format, "2026-12-{}T16:00:00.000000Z".format
    assert found[0]["wanted"] == {nine(26): "at " + nine(26), nine(27): "at " + nine(27)} and not found[0]["asks"]["passed"]
    assert found[1]["wanted"] == {ten(26): "at " + ten(26), ten(27): "at " + ten(27)} and not found[2]["wanted"]
    # The first day's own time, gone by when its first moment came: the feeding of it may have been moved to later.
    late = {**proofs[0], "result": {"version_id": "b", "effective_from": NOON}}
    assert fed.changes([late], {"b": second}, ZoneInfo(ZONE), str)[0]["asks"]["passed"] == {ten(26): ten(26)}
    assert fed.changes([late], {"a": first}, ZoneInfo(ZONE), str) == []   # it is no end, only one whose hay can't be read


def test_a_change_gives_a_feeding_a_record_kept_from_it_what_it_gives_any():
    down = _feeding(8)
    assert _after([down], (EARLY, 8, {EIGHT: False})) == {EIGHT: ("v0",)}
    assert _after([down], (EARLY, 10, {EIGHT: False})) == {EIGHT: OFF, TEN_O_CLOCK: ("v0",)}
    assert _after([down], (EARLY, None, {EIGHT: False})) == {EIGHT: OVER}
    assert _after([down], (EARLY, 8, {})) == {EIGHT: ("old",)}   # no record kept that one from it
    # Open when it was saved: it stays as it was, and an end leaves it too.
    opened = "2026-12-26T13:40:00.000000Z"
    for hour in (8, 10, None):
        assert _after([down], (opened, hour, {EIGHT: False})) == {EIGHT: ("old",)}
    assert _after([down], (EARLY, 10, {EIGHT: False}), since="2026-12-27T06:00:00.000000Z") == {EIGHT: ("old",)}


def test_the_changes_follow_each_other_as_they_were_saved():
    down, later = _feeding(8), "2026-12-26T12:30:00.000000Z"
    asked = {EIGHT: False}
    assert _after([down], (EARLY, 8, asked), (later, 8, asked)) == {EIGHT: ("v1",)}
    assert _after([down], (EARLY, 10, asked), (later, 8, asked)) == {EIGHT: ("v1",), TEN_O_CLOCK: OFF}
    assert _after([down], (EARLY, 10, asked), (later, 10, asked)) == {EIGHT: OFF, TEN_O_CLOCK: ("v1",)}
    assert _after([down], (EARLY, 10, asked), (later, None, asked)) == {EIGHT: OFF, TEN_O_CLOCK: OVER}
    # A change nothing was kept from, since it found this one as it was, is not asked: this one stands after it.
    assert _after([down], (EARLY, 10, {}), (later, None, asked)) == {EIGHT: OVER}
    # The one the first made was open when the second came.
    assert _after([down], (EARLY, 10, asked), ("2026-12-26T15:40:00.000000Z", None, asked)) == {EIGHT: OFF, TEN_O_CLOCK: ("v0",)}
    # One the second doesn't name was then on a day before its first, and it isn't about that.
    assert _after([down], (EARLY, 8, asked), (later, 8, {})) == {EIGHT: ("v0",)}


def test_one_a_person_moved_and_staff_wrote_on_keeps_its_time_and_its_hay():
    moved = _feeding(11, planned=EIGHT, notes="Soak it")
    eleven = moved["scheduled_at"]
    assert _after([moved], (EARLY, 8, {EIGHT: True})) == {eleven: ("old", EIGHT)}
    assert _after([moved], (EARLY, 8, {EIGHT: False})) == {eleven: ("v0", EIGHT)}   # it was written since
    helped = {**_feeding(11, planned=EIGHT), "community_review_state": "pending"}   # and so was this report
    assert _after([helped], (EARLY, 8, {EIGHT: False})) == {eleven: ("v0", EIGHT)}
    assert _after([helped], (EARLY, 8, {EIGHT: True})) == {eleven: ("old", EIGHT)}
    assert _after([moved], (EARLY, 10, {EIGHT: True})) == {eleven: (*OFF, EIGHT), TEN_O_CLOCK: ("v0",)}


def test_a_change_goes_by_where_it_found_one_that_a_person_has_moved_since():
    now, asked = _feeding(11, planned=EIGHT), {EIGHT: False}
    eleven, seven_forty = now["scheduled_at"], "2026-12-26T13:40:00.000000Z"
    then = {"then": {EIGHT: _feeding(8)}}   # and it was open
    for hour in (8, 10, None):
        assert _after([now], (seven_forty, hour, asked, then)) == {eleven: ("old", EIGHT)}
    assert _after([now], (seven_forty, None, asked)) == {eleven: (*OVER, EIGHT)}   # it stood there already, and wasn't
    here = {"then": {EIGHT: _feeding(11, planned=EIGHT)}}
    assert _after([_feeding(8)], (seven_forty, None, asked, here)) == {EIGHT: OVER}
    # It has left that time to another that a person put there, and still has the hay it would have been given.
    theirs = _feeding(8, planned=eight(27))
    assert _after([now, theirs], (EARLY, 8, asked, then)) == {eleven: ("v0", EIGHT), EIGHT: ("old", eight(27))}


def test_a_change_goes_by_the_window_that_the_one_before_it_gave():
    """Hay due at 8:00 on the dot goes to one with half an hour before it, and at 7:40 to another time."""
    down = {**_feeding(8), "window_start": EIGHT}
    first, seven_forty = (EARLY, 8, {EIGHT: False}), "2026-12-26T13:40:00.000000Z"
    assert _after([down], first, (seven_forty, 11, {EIGHT: False})) == {EIGHT: ("v0",)}   # it was open by then
    assert _after([down], (seven_forty, 11, {EIGHT: False})) == {EIGHT: OFF, "2026-12-26T17:00:00.000000Z": ("v0",)}
    # One a person moved between the two has the window of that move.
    moved = {**_feeding(9, planned=EIGHT), "window_start": "2026-12-26T15:00:00.000000Z"}   # 9:00, on the dot
    second = ("2026-12-26T14:40:00.000000Z", 11, {EIGHT: False}, {"then": {EIGHT: moved}})   # at 8:40
    assert _after([moved], (*first, {"then": {EIGHT: _feeding(8)}}), second)[moved["scheduled_at"]] == (*OFF, EIGHT)


def test_beside_one_that_stands_or_that_a_person_moved_here_nothing_is_planned():
    down, asked = _feeding(8), {EIGHT: False}
    theirs = _feeding(12, planned=eight(27))
    assert _after([down, theirs], (EARLY, 10, asked)) == {EIGHT: OFF, NOON: ("old", eight(27))}
    given = _feeding(9, status="completed")
    assert _after([down, given], (EARLY, 10, asked), live={given["_id"]: "completed"}, waited={EIGHT: {EARLY}}) == {
        EIGHT: OFF, given["scheduled_at"]: ("old",)}


def test_one_gives_way_to_another_that_came_to_its_very_time_meanwhile():
    """A person can only have put it there while this one was off the plan: as that change took it."""
    down, theirs = _feeding(8), _feeding(8, planned=eight(27))
    there = _replayed([down, theirs], (EARLY, 8, {EIGHT: False}))
    assert there[EIGHT].get("cancel_reason") == change.CANCEL_REASON
    assert "cancel_reason" not in there[eight(27)] and there[eight(27)]["instruction_version_id"] == "old"
    # One off the plan at that time is in nobody's way, on a day that also has another.
    off, given = _feeding(8, status="cancelled", cancel_reason=change.CANCEL_REASON), _feeding(9, status="completed")
    there = _replayed([off, theirs, given], (EARLY, 8, {eight(27): False}), live={given["_id"]: "completed"})
    assert there[EIGHT]["cancel_reason"] == change.CANCEL_REASON
    assert "cancel_reason" not in there[eight(27)] and there[eight(27)]["instruction_version_id"] == "v0"


def test_the_day_keeps_its_last_when_nothing_can_take_its_place():
    down, asked = _feeding(11), {_feeding(11)["_id"]: False}
    nine_forty = "2026-12-26T15:40:00.000000Z"
    assert _after([down], (nine_forty, 8, asked)) == {down["scheduled_at"]: ("v0",)}   # 8:00 had gone by
    away = _feeding(12, 27, planned=EIGHT)   # its own feeding, which a person moved to the 27th
    assert _after([down, away], (EARLY, 8, asked)) == {
        down["scheduled_at"]: ("v0",), away["scheduled_at"]: ("old", EIGHT)}
    assert _after([down], (nine_forty, None, asked)) == {down["scheduled_at"]: OVER}
    # Another day's that comes back is no feeding of this one. And one later than the new days end is off all the same.
    tomorrows = _feeding(8, 27, status="cancelled", cancel_reason=change.CANCEL_REASON)
    assert _after([down, tomorrows], (nine_forty, 8, asked))[down["scheduled_at"]] == ("v0",)
    assert _after([down], (nine_forty, 8, asked, {"until": TEN_O_CLOCK})) == {down["scheduled_at"]: OFF}
    # Nor is one there with a note on it, whose time is the new one: it isn't of this day, which still has none.
    noted = {**_feeding(8, 27, status="cancelled", cancel_reason=change.CANCEL_REASON), "notes": "Soak it"}
    assert _after([down, noted], (nine_forty, 8, asked))[down["scheduled_at"]] == ("v0",)
    # One that save took off itself, for no record kept it from that: another day's, moved here. Not an earlier save's.
    theirs = _feeding(13, planned=eight(27), status="cancelled", cancel_reason=change.CANCEL_REASON, superseded_by_version_id="v0")
    one = "2026-12-26T19:00:00.000000Z"
    assert _after([down, theirs], (nine_forty, 8, asked)) == {down["scheduled_at"]: OFF, one: ("v0", eight(27))}
    before, off_plan = {**theirs, "superseded_by_version_id": "old"}, {"off_plan": {theirs["_id"]: False}}
    assert _after([down, before], (nine_forty, 8, asked, off_plan)) == {down["scheduled_at"]: ("v0",), one: (*OFF, eight(27))}
    # That save took it, though the one after it has it off by now: it was the last, so the other stays off for both.
    since = {**theirs, "superseded_by_version_id": "v1"}
    assert _after([down, since], (nine_forty, 8, asked), (TEN_O_CLOCK, 9, {})) == {
        down["scheduled_at"]: OFF, one: ("v1", eight(27))}
    # One off the plan that the horse refused fed nobody, so the day still needs its last.
    refused = _feeding(9, status="skipped", cancel_reason=change.CANCEL_REASON)
    assert _after([refused, down], (nine_forty, 8, asked), live={refused["_id"]: "skipped"})[down["scheduled_at"]] == ("v0",)
    # Nor is its last one that has an earlier change's hay and was refused, though it stood later that day.
    earlier = {**_feeding(12, status="skipped", cancel_reason=change.CANCEL_REASON), "instruction_version_id": "v0"}
    assert _after([down, earlier], (EARLY, 12, {}), (nine_forty, 8, asked, {"off_plan": {earlier["_id"]: False}}),
                  live={earlier["_id"]: "skipped"})[down["scheduled_at"]] == ("v1",)
    two = [_feeding(12), _feeding(11)]   # in no order, as they are read
    assert _after(two, (nine_forty, 8, {r["_id"]: False for r in two})) == {down["scheduled_at"]: OFF, NOON: ("v0",)}


def test_one_taken_off_comes_back_when_its_time_is_planned_again():
    off = _feeding(8, status="cancelled", cancel_reason=change.CANCEL_REASON)
    down = _feeding(9)
    asked = {down["_id"]: False}
    assert _after([off, down], (EARLY, 8, asked)) == {EIGHT: ("v0",), down["scheduled_at"]: OFF}
    # A save asks for one with a note to be put right first. This one was saved, for a record had fed the day.
    assert _after([{**off, "notes": "Soak it"}, down], (EARLY, 8, asked)) == {EIGHT: ("v0",), down["scheduled_at"]: OFF}
    # Also where a person had moved that one, unless another stood at that time: then it asks for the other.
    gone = {"status": "cancelled", "cancel_reason": change.CANCEL_REASON, "notes": "Soak it"}
    moved, other = _feeding(10, planned=EIGHT, **gone), _feeding(8, planned=eight(27), **gone)
    assert _after([moved, down], (EARLY, 8, asked)) == {TEN_O_CLOCK: ("v0", EIGHT), down["scheduled_at"]: OFF}
    assert _after([moved, other, down], (EARLY, 8, asked)) == {
        TEN_O_CLOCK: (*OFF, EIGHT), EIGHT: ("v0", eight(27)), down["scheduled_at"]: OFF}
    barn = {**off, "cancel_reason": None}
    assert _after([barn, down], (EARLY, 8, asked)) == {EIGHT: ("old",), down["scheduled_at"]: ("v0",)}


def test_a_record_that_stands_now_and_did_not_then_is_kept_on_what_the_change_would_have_made_of_it():
    """A feeding a change at 6:00 would have taken off is refused after it, or a part of it is given."""
    since = {"recorded": False}
    asked, ten = (EARLY, 10, {EIGHT: False}, since), TEN_O_CLOCK
    refused = _replayed([_feeding(8, status="skipped")], asked, live={EIGHT: "skipped"})
    assert (refused[EIGHT]["status"], refused[EIGHT]["cancel_reason"]) == ("skipped", change.CANCEL_REASON)
    assert refused[ten]["status"] == "scheduled"
    begun = {EIGHT: outcomes.OPEN_STATUS}
    part = _replayed([_feeding(8, status=outcomes.OPEN_STATUS)], asked, live=begun)
    assert (part[EIGHT]["status"], part[EIGHT]["cancel_reason"]) == ("cancelled", change.CANCEL_REASON)
    # The same time and other hay: it gets that hay, and stays as its record has it.
    same = _replayed([_feeding(8, status=outcomes.OPEN_STATUS)], (EARLY, 8, {EIGHT: False}, since), live=begun)
    assert (same[EIGHT]["status"], same[EIGHT]["instruction_version_id"]) == (outcomes.OPEN_STATUS, "v0")
    # One the change before had taken off by then is no work the next one finds.
    later = ("2026-12-26T14:10:00.000000Z", 11, {EIGHT: False}, since)   # at 8:10, when 10:00 was not open yet
    assert _after([_feeding(8, status="skipped")], asked, later, live={EIGHT: "skipped"}) == {
        EIGHT: OFF, ten: OFF, "2026-12-26T17:00:00.000000Z": ("v1",)}
    # Where a person had moved it too: nobody had recorded it by then. And a change saved after the record leaves it.
    moved = _feeding(11, planned=EIGHT, status="skipped")
    assert _after([moved], (EARLY, 8, {EIGHT: False}, since), live={EIGHT: "skipped"}) == {moved["scheduled_at"]: ("v0", EIGHT)}
    assert _after([_feeding(8, status="skipped")], (EARLY, 8, {EIGHT: False}, since), ("2026-12-26T12:30:00.000000Z", 8, {
        EIGHT: False}), live={EIGHT: "skipped"}, waited={EIGHT: {EARLY}}) == {EIGHT: ("v0",)}


@pytest.mark.parametrize("stored,outcomes_standing,says", [
    (("cancelled", change.CANCEL_REASON), ["done"], "completed"), (("scheduled", None), ["done"], "completed"),
    (("scheduled", None), ["refused"], "skipped"), (("scheduled", None), ["skipped", "done"], "completed"),
    (("completed", None), ["refused"], "skipped"), (("completed", None), [], "scheduled"), (("skipped", None), [], "scheduled"),
    (("completed", change.CANCEL_REASON), [], "cancelled"), (("skipped", change.FED_REASON), [], "cancelled"),
    (("in_progress", None), [], "scheduled"), (("overdue", None), [], "scheduled"),
    (("cancelled", None), ["done"], "cancelled"), (("cancelled", "merged_duplicate"), ["done"], "cancelled")],
    ids=["given_off_the_plan", "given", "refused", "skipped_and_given", "corrected", "withdrawn", "skip_withdrawn",
         "withdrawn_off_the_plan", "skip_withdrawn_when_stood_down", "part_withdrawn", "overdue", "cancelled_by_the_barn", "a_double"])
def test_a_feedings_status_is_what_its_records_say(monkeypatch, stored, outcomes_standing, says):
    monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN)
    feeding = {**row("seven", *stored), "window_start": "2026-12-26T12:30:00.000000Z"}
    assert fed.recorded_status(feeding, [{"outcome": o} for o in outcomes_standing]) == says


def test_a_part_leaves_a_feeding_begun_unless_it_is_off_the_plan_or_closed():
    part = {"outcome": "partial", outcomes.PROGRESS_FIELD: True}
    assert fed.recorded_status(row("seven"), [part]) == outcomes.OPEN_STATUS
    assert fed.recorded_status(row("seven", "completed", change.CANCEL_REASON), [part]) == "cancelled"
    assert fed.recorded_status(row("seven"), [part, {"outcome": "done"}]) == "completed"


def test_a_versions_time_that_day_is_its_own_clocks_whatever_they_do():
    from datetime import date
    version = {"zone": ZONE, "local_time": "02:30"}
    assert fed._planned_on(version, date(2027, 3, 13), ZoneInfo(ZONE)) == ["2027-03-13T08:30:00.000000Z"]
    assert fed._planned_on(version, date(2027, 3, 15), ZoneInfo(ZONE)) == ["2027-03-15T07:30:00.000000Z"]
    assert fed._planned_on(version, date(2027, 3, 14), ZoneInfo(ZONE)) == []   # 2:30 AM doesn't happen that day
    # A day of another clock can touch two of its dates. One without that time loses nothing of the other's.
    assert fed._planned_on(version, date(2027, 3, 13), ZoneInfo("America/Los_Angeles")) == ["2027-03-13T08:30:00.000000Z"]
    assert [when[8:10] for when in fed._due(version, w1.utc("2027-03-12T06:00:00Z"), w1.utc("2027-03-17T05:00:00Z"))] == [
        "12", "13", "15", "16"]
    assert len(fed._due(version, w1.utc("2027-04-01T05:00:00Z"), w1.utc("2027-05-11T05:00:00Z"))) == 40   # however many days
    # And one of 25 hours, where the clocks go back, can hold the same time twice of a zone that has no such change.
    assert fed._planned_on({"zone": "America/Phoenix", "local_time": "00:30"}, date(2027, 11, 7),
                           ZoneInfo("America/Los_Angeles")) == ["2027-11-07T07:30:00.000000Z", "2027-11-08T07:30:00.000000Z"]


def test_a_day_is_the_one_of_the_clock_a_change_brought_with_it():
    """Los Angeles from noon on the 27th: a change groups its whole first day by its own clock, so this does too."""
    versions = {"chicago": {"zone": ZONE}, "la": {"zone": "America/Los_Angeles"}}
    intervals = [{"from": "2026-12-27T20:00:00.000000Z", "until": "2026-12-31T08:00:00.000000Z", "version_id": "la"},
                 {"from": "2026-12-26T12:50:00.000000Z", "until": "2026-12-27T20:00:00.000000Z", "version_id": "chicago"}]

    def clock(at):
        return fed.day_clock(intervals, versions, w1.utc(at)).key
    assert clock("2026-12-26T12:00:00.000000Z") == ZONE   # before any of them: the first one's
    assert clock("2026-12-27T07:59:00.000000Z") == ZONE
    assert clock("2026-12-27T08:00:00.000000Z") == clock("2026-12-28T13:00:00.000000Z") == "America/Los_Angeles"
    assert fed.day_clock([], versions, w1.utc(seven(DAY))) is None
    # And what the other clock's version had planned on that day is what falls between that day's midnights.
    half_past = {"zone": ZONE, "local_time": "00:30"}
    assert fed._planned_on(half_past, w1.utc(seven(DAY)).date(), ZoneInfo("America/Los_Angeles")) == [
        "2026-12-27T06:30:00.000000Z"]


# ---------------------------------------------------------------- through the app

@pytest.fixture
def morning(isolated_app_database, monkeypatch):
    """6:50 AM: today's 7:00 feeding has just been moved to 8:00 by a change that is in force from now."""
    db = isolated_app_database
    monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN)
    sweep = care_lifecycle.sweep_missed_care

    async def swept(db_, *, now=None, **more):
        """The app's own sweep goes by the clock on the wall, which is past this day: it is kept from these feedings."""
        return await sweep(db_, now=now, **more) if now else 0
    monkeypatch.setattr(care_lifecycle, "sweep_missed_care", swept)
    before = saved(window_minutes_before=0)
    _, _, records = made(before, asked(before, now=BEFORE_SEVEN, effective_from=w1.stamp(BEFORE_SEVEN), local_time="08:00"),
                         staged_at=w1.stamp(BEFORE_SEVEN))
    state = applied(before, records)
    db.care_assignment_proofs.insert_many(rows_of(records, "care_assignment_proofs"))
    db.task_events.insert_many([e for e in rows_of(records, "task_events") if e["event_type"] == change.EVENT_TYPE])
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active", "timezone": ZONE})
    db.horses.insert_one(copy.deepcopy(HORSE_ROW))
    db.feed_templates.insert_one(copy.deepcopy(MEAL_ROW))
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active"}
                          for uid, role in (("lead", "barn_manager"), ("groom-1", "groom"))])
    db.task_templates.insert_one(state["template"])
    db.care_instruction_selections.insert_one(state["selection"])
    db.care_instruction_versions.insert_many(list(state["versions"].values()))
    db.tasks.insert_many(state["tasks"])
    made_here = Morning(db)

    class Clock(datetime):
        """A day is put right by the clock on the wall, which is past every change made here: a moment after the last."""
        @classmethod
        def now(cls, tz=None):
            made_here.now += timedelta(microseconds=1)
            return made_here.now
    monkeypatch.setattr(fed, "datetime", Clock)
    return made_here


class Morning:
    def __init__(self, db):
        self.db, self.now = db, BEFORE_SEVEN
        self.headers = {"Authorization": f"Bearer {create_token('lead', 'barn_manager', BARN)}"}
        self.seven, self.eight = (self.at(when)["id"] for when in (seven(DAY), eight(DAY)))

    def at(self, when):
        found = list(self.db.tasks.find({"scheduled_at": when}))
        assert len(found) == 1, f"{len(found)} feedings at {when}"
        return found[0]

    def task(self, task_id):
        return self.db.tasks.find_one({"id": task_id})

    def stands(self):
        """(status, reason) of the 7:00 and the 8:00 feeding."""
        return [(t["status"], t.get("cancel_reason")) for t in (self.task(self.seven), self.task(self.eight))]

    def change_again(self, minutes=5, **asks):
        """Five minutes on, another change is saved, by the same writer and from what is stored now."""
        now, done = BEFORE_SEVEN + timedelta(minutes=minutes), list(self.db.task_completions.find({}))
        self.now = now
        state = {"template": self.db.task_templates.find_one({}), "selection": self.db.care_instruction_selections.find_one({}),
                 "versions": {v["id"]: v for v in self.db.care_instruction_versions.find({})},
                 "tasks": list(self.db.tasks.find({})), "live": {c["task_id"] for c in done if not c.get("voided")},
                 "given": {c["task_id"] for c in done if not c.get("voided") and c["outcome"] == "done"},
                 "recorded": {c["task_id"] for c in done}, "can_act": set(), "meal": copy.deepcopy(MEAL_ROW),
                 "horse": copy.deepcopy(HORSE_ROW)}
        _, _, records = made(state, asked(state, now=now, **{"effective_from": w1.stamp(now), **asks}), staged_at=w1.stamp(now),
                             request_id=f"r-{minutes}")
        for _, collection, *rows in records:
            if collection in {"tasks", "task_templates", "care_instruction_selections", "care_instruction_versions",
                              "care_assignment_proofs"}:
                self.db[collection].replace_one({"_id": rows[-1]["_id"]}, rows[-1], upsert=True)
            elif collection == "task_events" and rows[-1]["event_type"] == change.EVENT_TYPE:
                self.db[collection].insert_one(rows[-1])

    def _goes_on(self):
        """A second after whatever came last: each record and withdrawal has its own moment, and the day is put right then."""
        now = self.now = max(self.now, task_engine.now_utc()) + timedelta(seconds=1)
        task_engine.now_utc = lambda: now   # the ``morning`` fixture puts the real one back

    def record(self, client, task_id, outcome="done", key="from-the-stall", expect=200):
        self._goes_on()
        made = client.post(f"/api/tasks/{task_id}/complete", headers=self.headers, json={
            "client_completion_id": key, "outcome": outcome, "notes": "Recorded at the stall"})
        assert made.status_code == expect, made.text[:300]
        return made.json()

    def withdraw(self, client, task_id, expect=200, **more):
        self._goes_on()
        gone = client.post(f"/api/tasks/{task_id}/void", headers=self.headers, json={"reason": "wrong horse", **more})
        assert gone.status_code == expect, gone.text[:300]
        return gone.json()

    def today(self, client):
        """That day's feedings as Today lists them. The day before's was never recorded, so it is listed as overdue."""
        read = client.get("/api/tasks/today", headers=self.headers)
        assert read.status_code == 200, read.text[:300]
        return {t["id"]: t["status"] for group in read.json()["groups"].values() for t in group
                if t["scheduled_at"] >= "2026-12-26"}

    def voided(self):
        """(record, reason) of each withdrawal's event."""
        return [(e["payload_snapshot"]["voided_completion_id"], e["payload_snapshot"]["reason"])
                for e in self.db.task_events.find({"event_type": "task.voided"})]

    def told(self):
        """The events of feedings that stopped or started being work as their day was put right, oldest first."""
        return [e["payload_snapshot"] for e in self.db.task_events.find(
            {"event_type": change.EVENT_TYPE, "task_id": self.eight, "payload_snapshot.status": {"$exists": True}}
        ).sort("occurred_at", 1)]


REPLACED, FED = ("cancelled", change.CANCEL_REASON), ("cancelled", change.FED_REASON)
ENDED = ("cancelled", change.END_REASON)
GIVEN, TO_DO = ("completed", change.CANCEL_REASON), ("scheduled", None)


def test_the_horse_is_fed_once_when_the_replaced_feeding_is_recorded(client, morning):
    """7:00 is recorded from a page read before the change: 8:00 is no longer work, until that record is withdrawn."""
    others = {t["id"]: t for t in morning.db.tasks.find({"id": {"$nin": [morning.seven, morning.eight]}})}
    assert morning.stands() == [REPLACED, TO_DO] and set(morning.today(client)) == {morning.eight}
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED] and morning.today(client) == {morning.seven: "completed"}
    assert morning.record(client, morning.seven)["deduped"] is True   # a resend says and changes nothing more
    assert morning.stands() == [GIVEN, FED]
    assert morning.told() == [{"status": "cancelled", "given_task_id": morning.seven}]
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO] and set(morning.today(client)) == {morning.eight}
    assert morning.told()[1:] == [{"status": "scheduled", "given_task_id": None}]
    assert fed.PUT_RIGHT not in morning.db.task_templates.find_one({})   # no change was kept from any of them
    assert {t["id"]: t for t in morning.db.tasks.find({"id": {"$in": list(others)}})} == others   # no other day's


def test_a_resend_finishes_what_a_first_try_left_undone(client, morning, monkeypatch, caplog):
    real, tries = fed._settle_once, []

    async def dies_first(*args):
        tries.append(1)
        if len(tries) in {1, 3}:
            raise RuntimeError("the server stopped here")
        return await real(*args)
    monkeypatch.setattr(fed, "_settle_once", dies_first)
    with pytest.raises(RuntimeError):
        morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, TO_DO] and "were not put right" in caplog.text
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED]
    with pytest.raises(RuntimeError):
        morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, FED]
    assert morning.withdraw(client, morning.seven)["voided_completion_id"]   # the day is put right, so it went through
    assert morning.stands() == [REPLACED, TO_DO]
    morning.withdraw(client, morning.seven, expect=404)   # and now nothing is left to do


@pytest.mark.parametrize("outcome", ["refused", "skipped"])
def test_one_that_was_not_eaten_leaves_the_days_feeding_as_work(client, morning, outcome):
    morning.record(client, morning.seven, outcome)
    assert morning.stands() == [("skipped", change.CANCEL_REASON), TO_DO]


def test_a_part_of_it_leaves_the_days_feeding_as_work(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.seven, "partial")
    assert morning.stands() == [REPLACED, TO_DO]


@pytest.mark.parametrize("first", ["08:00", "10:00"])
@pytest.mark.parametrize("then", ["08:00", "10:00"])
def test_a_change_that_came_before_a_stopped_withdrawal_was_finished_has_had_its_say(client, morning, monkeypatch, first, then):
    """8:00 is refused by mistake when the hay changes. Its withdrawal stops once 8:00 is work again, so the next change
    takes it as it does any other. Sending the withdrawal again leaves today as that change made it."""
    real, stopped = fed._settle_once, []

    async def dies_first(*args):
        if not stopped:
            stopped.append(1)
            raise RuntimeError("the server stopped here")
        return await real(*args)
    morning.record(client, morning.eight, "refused")
    morning.change_again(local_time=first, hay_type="Brome", hay_lbs=2.5)
    monkeypatch.setattr(fed, "_settle_once", dies_first)
    with pytest.raises(RuntimeError):
        morning.withdraw(client, morning.eight)
    morning.change_again(minutes=10, local_time=then, hay_type="Clover", hay_lbs=2)
    morning.withdraw(client, morning.eight)
    today = [morning.task(one) for one in morning.today(client)]
    assert [(t["scheduled_at"], t["payload"]["hay_type"]) for t in today] == [(EIGHT if then == "08:00" else TEN, "Clover")]


def test_a_correction_decides_it_again_both_ways(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    assert morning.stands() == [GIVEN, FED]
    for n, (outcome, now) in enumerate((("refused", [("skipped", change.CANCEL_REASON), TO_DO]), ("done", [GIVEN, FED]))):
        corrected(client, morning.db, morning.seven, recorded, outcome, n)
        assert morning.stands() == now, outcome


def test_when_both_were_recorded_both_records_stand(client, morning):
    morning.record(client, morning.eight, key="at-eight")
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, ("completed", None)]
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, ("completed", None)]


@pytest.mark.parametrize("outcome", ["done", "refused", "skipped", "partial"])
def test_its_own_record_withdrawn_after_the_other_was_given_makes_no_second_feeding(client, morning, monkeypatch, outcome):
    """8:00 is recorded, then 7:00 from the old page. Tidying up the 8:00 record leaves a horse that had its hay."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, outcome, key="at-eight")
    morning.record(client, morning.seven)
    assert morning.stands()[0] == GIVEN and morning.stands()[1][1] is None
    morning.withdraw(client, morning.eight)
    assert morning.stands() == [GIVEN, FED] and morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO]


@pytest.mark.parametrize("hour,utc_hour", [("08:00", 14), ("09:00", 15), ("07:00", 13)],
                         ids=["new_hay_at_eight", "nine", "back_to_seven"])
def test_after_another_change_the_day_has_that_changes_hay_at_its_time(client, morning, hour, utc_hour):
    """The change found the day already fed and planned nothing on it. With the record gone, the horse gets the hay it
    is on now, never the 4 lb of the version between."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {"notes": "Soak it first"}})
    morning.record(client, morning.seven)
    morning.change_again(local_time=hour, hay_type="Orchard", hay_lbs=1.5)
    assert morning.stands() == [GIVEN, FED] and morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    due = morning.at(f"2026-12-26T{utc_hour}:00:00.000000Z")
    newest = morning.db.care_instruction_selections.find_one({})["intervals"][-1]["version_id"]
    tomorrow = morning.at(f"2026-12-27T{utc_hour}:00:00.000000Z")
    assert set(morning.today(client)) == {due["id"]}
    assert (due["status"], due.get("cancel_reason"), due["instruction_version_id"]) == ("scheduled", None, newest)
    assert "superseded_by_version_id" not in due and due["linked_horse_ids"] == [HORSE]
    assert due["payload"] == tomorrow["payload"] and (due["payload"]["hay_type"], due["payload"]["hay_lbs"]) == ("Orchard", 1.5)
    assert [w1.utc(due[k]) + timedelta(days=1) for k in ("window_start", "window_end")] == [
        w1.utc(tomorrow[k]) for k in ("window_start", "window_end")]
    assert due["notes"] == ("Soak it first" if utc_hour == 14 else None)
    told = [e for e in morning.db.task_events.find({"task_id": due["id"], "actor_user_id": "lead"})
            if e["event_type"] == "task.created" or e["payload_snapshot"].get("status") == "scheduled"]
    assert [e["event_type"] for e in told] == ["task.created" if utc_hour == 15 else change.EVENT_TYPE]


@pytest.mark.parametrize("then,utc_hour", [
    ({"local_time": "08:00"}, 14), ({"local_time": "09:00"}, 15), ({"ends": True}, None)],
    ids=["new_hay_at_eight", "nine", "ended"])
def test_one_recorded_before_a_change_and_withdrawn_after_it_never_brings_the_old_hay_back(client, morning, then, utc_hour):
    """Tomorrow's 8:00 is recorded today by mistake, so a change from tomorrow leaves it as it is. Once the record is
    withdrawn, tomorrow has what that change planned for every other day. A note staff wrote on it stays."""
    early = morning.at(eight(27))["id"]
    morning.db.tasks.update_one({"id": early}, {"$set": {"notes": "Soak it first"}})
    morning.record(client, early)
    new = {} if "ends" in then else {"hay_type": "Orchard", "hay_lbs": 1.5}
    morning.change_again(**then, **new, effective_from="2026-12-27T06:00:00.000000Z")
    assert morning.task(early)["status"] == "completed" and morning.task(early).get("cancel_reason") is None
    morning.withdraw(client, early)
    on = [t for t in morning.db.tasks.find({"scheduled_at": {"$gte": "2026-12-27", "$lt": "2026-12-28"}})
          if t["status"] != "cancelled"]
    assert [t["scheduled_at"] for t in on] == ([f"2026-12-27T{utc_hour}:00:00.000000Z"] if utc_hour else [])
    if utc_hour:
        assert on[0]["payload"] == morning.at(f"2026-12-28T{utc_hour}:00:00.000000Z")["payload"]
    if utc_hour != 14:
        assert morning.task(early)["cancel_reason"] == (change.CANCEL_REASON if utc_hour else change.END_REASON)
        assert morning.task(early).get("superseded_by_version_id") == (on[0]["instruction_version_id"] if on else None)
    stands = list(morning.db.tasks.find({}))
    assert morning.task(early)["notes"] == "Soak it first"
    morning.withdraw(client, early, expect=404)
    assert list(morning.db.tasks.find({})) == stands


def _stored_and_no_more(client, morning, monkeypatch, task_id, *outcome):
    """The server stops after storing the record and before marking the feeding done."""
    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(task_engine.TaskEngine, "_record_task_evidence", stops)
        with pytest.raises(RuntimeError):
            morning.record(client, task_id, *outcome)


def _withdrawn_and_no_more(client, morning, monkeypatch, task_id, **more):
    """The server stops after withdrawing the record and before its feeding says so."""
    def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(change, "as_read", stops)
        with pytest.raises(RuntimeError):
            morning.withdraw(client, task_id, **more)


def test_a_record_that_stands_counts_before_its_feeding_says_so(client, morning, monkeypatch):
    _stored_and_no_more(client, morning, monkeypatch, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO]
    again = morning.record(client, morning.seven)
    assert again["deduped"] is True and again["task"]["status"] == "completed"   # and it says what is stored now
    assert morning.db.task_events.count_documents({"event_type": "task.completed", "task_id": morning.seven}) == 1
    assert morning.stands() == [GIVEN, FED] and morning.today(client) == {morning.seven: "completed"}
    morning.change_again(local_time="09:00")
    assert morning.today(client) == {morning.seven: "completed"}   # that day was fed, so the change plans nothing on it
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {morning.at("2026-12-26T15:00:00.000000Z")["id"]}


def test_a_change_counts_a_record_whose_feeding_does_not_say_so_yet(client, morning, monkeypatch):
    _stored_and_no_more(client, morning, monkeypatch, morning.seven)
    morning.change_again(local_time="09:00")
    assert morning.db.tasks.count_documents({"scheduled_at": "2026-12-26T15:00:00.000000Z"}) == 0
    assert morning.record(client, morning.seven)["deduped"] is True
    assert morning.stands()[0] == GIVEN and morning.today(client) == {morning.seven: "completed"}


@pytest.mark.parametrize("which", ["seven", "eight"])
def test_a_withdrawal_that_stopped_half_way_is_finished_by_the_next(client, morning, monkeypatch, which):
    """The server stops after the record is withdrawn and before its feeding says so. Nobody had that hay. The next
    one names the record that was withdrawn, and not the second person's, kept as a double."""
    task_id = getattr(morning, which)
    recorded = morning.record(client, task_id)["completion"]["id"]
    monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN + timedelta(minutes=1))
    assert morning.record(client, task_id, key="someone-elses")["completion"]["id"] == recorded
    _withdrawn_and_no_more(client, morning, monkeypatch, task_id)
    assert morning.task(task_id)["status"] == "completed"
    assert morning.db.task_completions.count_documents({"task_id": task_id, "voided": True}) == 2
    assert morning.withdraw(client, task_id)["voided_completion_id"] == recorded
    assert morning.stands() == [REPLACED, TO_DO] and set(morning.today(client)) == {morning.eight}
    morning.withdraw(client, task_id, expect=404)
    assert morning.voided() == [(recorded, "wrong horse")]   # what the owners' counts leave it out by


@pytest.mark.parametrize("sent_again", ["from-the-stall", "someone-elses"])
def test_the_next_record_finishes_one_begun_in_part(client, morning, monkeypatch, sent_again):
    """A part of 8:00 is recorded, then the rest, and the server stops before the feeding says it is done."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, "partial", key="a-part-of-it")
    _stored_and_no_more(client, morning, monkeypatch, morning.eight)
    assert morning.stands()[1] == (outcomes.OPEN_STATUS, None)
    assert morning.record(client, morning.eight, key=sent_again)["task"]["status"] == "completed"
    assert morning.stands()[1] == ("completed", None)


def test_a_resend_that_meets_its_own_first_try_finishes_it(client, morning, monkeypatch):
    """Sent twice at once: the first is stored after the second looked for it, and its server stops there."""
    real = task_engine.TaskEngine._build_completion_doc

    def raced(self, *args):
        made = real(*args)
        morning.db.task_completions.insert_one({**made, "_id": "first-try", "id": "first-try"})
        return made
    monkeypatch.setattr(task_engine.TaskEngine, "_build_completion_doc", raced)
    again = morning.record(client, morning.seven)
    assert (again["deduped"], again["completion"]["id"], again["task"]["status"]) == (True, "first-try", "completed")
    assert morning.stands() == [GIVEN, FED]


def test_a_part_whose_withdrawal_stopped_half_way_is_work_again(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.eight, "partial")["completion"]["id"]
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.eight)
    assert morning.stands()[1] == (outcomes.OPEN_STATUS, None)
    assert morning.withdraw(client, morning.eight)["voided_completion_id"] == recorded
    assert morning.stands()[1][0] in fed.WAITING
    morning.record(client, morning.eight, "partial", key="another-part")
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.eight)
    morning.record(client, morning.seven)   # or the next record of that day finds it, and the horse is fed once
    assert morning.stands() == [GIVEN, FED]


@pytest.mark.parametrize("then", ["refused", "done"])
def test_a_withdrawal_sent_again_never_takes_the_part_recorded_before(client, morning, monkeypatch, then):
    """A part of it, then the rest by mistake. That record's withdrawal stops half way and is sent again."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.eight, "partial", key="a-part-of-it")["completion"]["id"]
    closed = morning.record(client, morning.eight, then)["completion"]["id"]
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.eight)
    assert morning.withdraw(client, morning.eight)["voided_completion_id"] == closed
    assert morning.stands()[1] == (outcomes.OPEN_STATUS, None)
    assert [c["id"] for c in morning.db.task_completions.find({"voided": {"$ne": True}})] == [part]
    assert morning.withdraw(client, morning.eight)["voided_completion_id"] == part   # asked for once more, it is
    assert morning.stands()[1][0] in fed.WAITING


def test_a_withdrawal_sent_again_with_its_own_id_takes_nothing_else_however_often(client, morning, monkeypatch):
    """A part of 7:00, then the rest by mistake. That record's withdrawal stops half way, with 8:00 still stood down."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"]
    closed = morning.record(client, morning.seven)["completion"]["id"]
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.seven, client_void_id="from-my-phone")
    assert morning.stands() == [GIVEN, FED] and morning.voided() == []
    for _ in range(3):
        assert morning.withdraw(client, morning.seven, client_void_id="from-my-phone") == {
            "ok": True, "voided_completion_id": closed, "deduped": True}
        assert morning.stands() == [REPLACED, TO_DO] and morning.voided() == [(closed, "wrong horse")]
    assert [c["id"] for c in morning.db.task_completions.find({"voided": {"$ne": True}})] == [part]


def test_a_withdrawal_sent_again_naming_its_record_finishes_that_one(client, morning, monkeypatch):
    """A part of 7:00, then the rest by mistake. That record's withdrawal names it and stops half way."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"]
    closed = morning.record(client, morning.seven)["completion"]["id"]
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.seven, expected_completion_id=closed)
    assert morning.withdraw(client, morning.seven, expected_completion_id=closed)["voided_completion_id"] == closed
    assert morning.stands() == [REPLACED, TO_DO] and morning.voided() == [(closed, "wrong horse")]
    morning.withdraw(client, morning.seven, expect=404, expected_completion_id=closed)
    assert [c["id"] for c in morning.db.task_completions.find({"voided": {"$ne": True}})] == [part]


def test_a_withdrawal_takes_the_record_it_names_though_another_ones_had_stopped(client, morning, monkeypatch):
    """The rest's withdrawal stopped half way. The next one names the part, so it finishes that one and takes the part."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"]
    closed = morning.record(client, morning.seven)["completion"]["id"]
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.seven)
    assert morning.withdraw(client, morning.seven, expected_completion_id=part)["voided_completion_id"] == part
    assert morning.stands() == [REPLACED, TO_DO]
    assert sorted(morning.voided()) == sorted([(closed, "wrong horse"), (part, "wrong horse")])


@pytest.mark.parametrize("outcome", ["refused", "partial"])
def test_a_withdrawal_whose_event_failed_writes_it_when_sent_again(client, morning, monkeypatch, outcome):
    """7:00 gave no hay off the plan, so its withdrawal changes nothing else that day; a part never changed its status."""
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven, outcome)["completion"]["id"]

    async def stops(*args, **more):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(task_engine.TaskEngine, "emit_event", stops)
        with pytest.raises(RuntimeError):
            morning.withdraw(client, morning.seven)
    assert morning.voided() == []
    assert morning.withdraw(client, morning.seven)["voided_completion_id"] == recorded
    assert morning.voided() == [(recorded, "wrong horse")] and morning.stands() == [REPLACED, TO_DO]
    morning.withdraw(client, morning.seven, expect=404)


def test_two_withdrawals_left_without_their_events_are_both_told(client, morning, monkeypatch):
    """A part and the rest, withdrawn by two people at once, and the server stopped before either was told."""
    monkeypatch.setenv(outcomes.ENV, "true")
    both = [morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"],
            morning.record(client, morning.seven)["completion"]["id"]]
    for _ in both:
        morning.withdraw(client, morning.seven)
    morning.db.task_events.delete_many({"event_type": "task.voided"})
    morning.withdraw(client, morning.seven)
    assert sorted(morning.voided()) == sorted((record, "wrong horse") for record in both)
    morning.withdraw(client, morning.seven, expect=404)


def test_a_record_withdrawn_before_its_event_had_an_id_of_its_own_is_not_told_again(client, morning):
    """Its event has a random id, as any other task's had then. Nor is it the one a later withdrawal took."""
    old = morning.record(client, morning.seven)["completion"]["id"]
    morning.withdraw(client, morning.seven)
    event = morning.db.task_events.find_one({"event_type": "task.voided"}, {"_id": 0})
    morning.db.task_events.delete_many({"event_type": "task.voided"})
    morning.db.task_events.insert_one({**event, "id": "a-random-id"})
    morning.withdraw(client, morning.seven, expect=404)
    new = morning.record(client, morning.seven, key="the-next-one")["completion"]["id"]
    assert morning.withdraw(client, morning.seven)["voided_completion_id"] == new
    morning.withdraw(client, morning.seven, expect=404)
    assert morning.voided() == [(old, "wrong horse"), (new, "wrong horse")]


@pytest.mark.parametrize("when", ["before_the_day_is_put_right", "as_its_event_is_written"])
def test_two_that_finish_one_withdrawal_at_once_tell_it_once_and_both_name_it(client, morning, monkeypatch, when):
    """A part of 7:00, then the rest, whose withdrawal stopped. Two people send it again: the first finds it has no
    event, and the other then goes through whole. The part neither of them meant still stands."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"]
    given = morning.record(client, morning.seven)["completion"]["id"]
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.seven)
    _, engine, user = _connection(morning)
    on, name = {"before_the_day_is_put_right": (fed, "_settle_once"),
                "as_its_event_is_written": (task_engine.TaskEngine, "emit_event")}[when]
    goes_on, other = getattr(on, name), []

    async def after_the_other(*args, **more):
        if not other:
            other.append(None)
            other[0] = await engine.void_completion(morning.seven, "wrong horse", user)
        return await goes_on(*args, **more)
    monkeypatch.setattr(on, name, after_the_other)
    first = morning.withdraw(client, morning.seven)
    assert [first["voided_completion_id"], other[0]["voided_completion_id"]] == [given, given]
    assert morning.voided() == [(given, "wrong horse")] and morning.stands() == [REPLACED, TO_DO]
    assert [c["id"] for c in morning.db.task_completions.find({"voided": {"$ne": True}})] == [part]


def test_a_withdrawal_that_stopped_before_the_day_was_looked_at_is_the_one_finished(client, morning, monkeypatch):
    """A part of 7:00, then the rest. The rest's withdrawal says so on 7:00 and stops, with 8:00 still stood down."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"]
    given = morning.record(client, morning.seven)["completion"]["id"]
    assert morning.stands() == [GIVEN, FED]

    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(fed, "_settle_once", stops)
        with pytest.raises(RuntimeError):
            morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, FED]
    assert morning.withdraw(client, morning.seven)["voided_completion_id"] == given
    assert morning.stands() == [REPLACED, TO_DO] and morning.voided() == [(given, "wrong horse")]
    assert [c["id"] for c in morning.db.task_completions.find({"voided": {"$ne": True}})] == [part]


def test_a_withdrawal_sent_again_names_the_last_one_withdrawn(client, morning, monkeypatch):
    """A part, then the rest, both by mistake: the rest is withdrawn, and the part's withdrawal stops half way."""
    monkeypatch.setenv(outcomes.ENV, "true")
    kept = []
    for minute, outcome in enumerate(("partial", "done")):
        monkeypatch.setattr(task_engine, "now_utc", lambda at=BEFORE_SEVEN + timedelta(minutes=minute): at)
        kept.append(morning.record(client, morning.eight, outcome, key=f"record-{minute}")["completion"]["id"])
    monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN + timedelta(minutes=2))
    assert morning.withdraw(client, morning.eight)["voided_completion_id"] == kept[1]
    monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN + timedelta(minutes=3))
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.eight)
    assert morning.withdraw(client, morning.eight)["voided_completion_id"] == kept[0]


def test_a_withdrawal_after_a_half_finished_correction_takes_the_record_that_stands(client, morning, monkeypatch):
    """8:00 is refused and that is withdrawn. It is recorded done, and corrected to a part by a server that stops before
    the feeding says so: it still reads as done, and the withdrawal finished long ago is not what is asked for."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, "refused", key="by-mistake")
    morning.withdraw(client, morning.eight)
    recorded = morning.record(client, morning.eight)["completion"]["id"]

    def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(change, "as_read", stops)
        with pytest.raises(RuntimeError):
            client.portal.call(_correcting(morning.eight, recorded, "partial"), *_connection(morning))
    assert morning.stands()[1] == ("completed", None)
    assert morning.withdraw(client, morning.eight)["voided_completion_id"] == recorded
    assert morning.stands()[1][0] in fed.WAITING


def test_a_withdrawal_takes_the_part_that_stands_while_the_other_feeding_is_behind(client, morning, monkeypatch):
    """7:00 has a part, then the rest, whose withdrawal is finished. The server stops while 8:00 is recorded. The next
    withdrawal of 7:00 puts 8:00 right on its way, and still takes the part."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"]
    morning.record(client, morning.seven)
    morning.withdraw(client, morning.seven)
    _stored_and_no_more(client, morning, monkeypatch, morning.eight)
    assert morning.stands()[1] == TO_DO
    assert morning.withdraw(client, morning.seven)["voided_completion_id"] == part
    assert morning.stands() == [REPLACED, ("completed", None)]


def test_the_next_record_finishes_a_withdrawal_that_stopped(client, morning, monkeypatch):
    """It reads as begun, its answer says so, and what the server had not told the owners' counts is told."""
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.eight)["completion"]["id"]
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.eight)
    part = morning.record(client, morning.eight, "partial", key="a-part-of-it")
    assert part["task"]["status"] == outcomes.OPEN_STATUS and morning.stands()[1] == (outcomes.OPEN_STATUS, None)
    assert morning.voided() == [(recorded, "wrong horse")]


def test_a_withdrawal_finished_by_another_person_is_told_as_the_first_ones(client, morning, monkeypatch):
    recorded = morning.record(client, morning.eight)["completion"]["id"]
    _, engine, user = _connection(morning)

    def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(change, "as_read", stops)
        with pytest.raises(RuntimeError):
            client.portal.call(engine.void_completion, morning.eight, "never fed", {**user, "id": "the-groom"})
    morning.withdraw(client, morning.eight)
    (event,) = morning.db.task_events.find({"event_type": "task.voided"})
    assert event["_id"] == task_engine.void_event_id(recorded)   # as any other task's
    assert (event["actor_user_id"], event["payload_snapshot"]["reason"]) == ("the-groom", "never fed")
    assert event["subject_horse_ids"] == [HORSE] and event["payload_snapshot"]["title"]


def _connection(morning):
    from core.db import db as app_db
    return app_db, task_engine.TaskEngine(app_db), morning.db.users.find_one({"id": "lead"}, {"_id": 0})


def _at_once(client, morning, act, other=None, once_read=False):
    """``act(db, engine, user)`` twice at once, on the app's own connection: the second goes through whole after the
    first has read the feeding and before it writes its status. ``other``: what the second one does instead.
    ``once_read``: right after the first one's first read of the feeding, before it reads or writes any record."""
    app_db, engine, user = _connection(morning)
    done = []

    class Tasks:
        def __getattr__(self, name):
            return getattr(app_db.tasks, name)

        async def find_one(self, query, projection=None, **more):
            found = await app_db.tasks.find_one(query, projection, **more)
            if once_read and not done and projection == {"_id": 0}:   # the whole feeding, not a look at its kind
                done.append(await (other or act)(app_db, engine, user))
            return found

        async def update_one(self, *args, **more):
            if not once_read and not done:
                done.append(await (other or act)(app_db, engine, user))
            return await app_db.tasks.update_one(*args, **more)

    class Slow:
        tasks = Tasks()

        def __getattr__(self, name):
            return getattr(app_db, name)

        def __getitem__(self, name):
            return app_db[name]

    async def run():
        return await act(Slow(), task_engine.TaskEngine(Slow()), user)
    return [client.portal.call(run), *done]


def _withdrawing(task_id):
    async def act(db, engine, user):
        return await engine.void_completion(task_id, "wrong horse", user)
    return act


def _recording(task_id, outcome="done", key="someone-elses"):
    async def act(db, engine, user):
        body = task_engine.CompleteBody(outcome=outcome, client_completion_id=key, notes="Seen at the stall")
        return await engine.complete_task(task_id, body, user)
    return act


def _correcting(task_id, completion_id, outcome, n=1):
    body = outcomes.CorrectionIn(client_correction_id=f"fix-number-{n}", completion_id=completion_id, outcome=outcome,
                                 reason="Asked the groom")

    async def act(db, engine, user):
        return await outcomes.correct(db, engine, user=user, barn_id=BARN, task_id=task_id, body=body, is_lead=True,
                                      now=task_engine.now_utc())
    return act


def test_two_withdrawals_at_once_put_it_back_on_the_plan(client, morning):
    """7:00 is given off the plan and the hay goes back to 7:00, so without the record it is that day's feeding."""
    morning.record(client, morning.seven)
    morning.change_again(local_time="07:00")
    assert len(_at_once(client, morning, _withdrawing(morning.seven))) == 2
    assert morning.stands() == [TO_DO, REPLACED] and len(morning.voided()) == 1
    morning.withdraw(client, morning.seven, expect=404)


def test_two_withdrawals_at_once_leave_one_feeding_to_do(client, morning):
    """8:00 is recorded ahead, the hay moves to 9:00, and the record is withdrawn by two people."""
    morning.record(client, morning.eight)
    morning.change_again(local_time="09:00")
    assert len(_at_once(client, morning, _withdrawing(morning.eight))) == 2
    assert morning.stands() == [REPLACED, REPLACED]
    assert set(morning.today(client)) == {morning.at("2026-12-26T15:00:00.000000Z")["id"]}


def test_one_given_while_an_earlier_refusal_is_withdrawn_is_given(client, morning, monkeypatch):
    """A part of it stands, so the withdrawal would leave it begun; another person gave the rest meanwhile."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, "partial", key="a-part-of-it")
    morning.record(client, morning.eight, "refused")
    assert len(_at_once(client, morning, _withdrawing(morning.eight), _recording(morning.eight))) == 2
    assert morning.stands()[1] == ("completed", None)


@pytest.mark.parametrize("outcome", ["done", "refused", "partial"])
def test_one_withdrawn_while_it_is_being_recorded_is_work_again(client, morning, monkeypatch, outcome):
    """The record is stored, another person withdraws it, and only then does the first one's feeding say so."""
    monkeypatch.setenv(outcomes.ENV, "true")
    answers = _at_once(client, morning, _recording(morning.eight, outcome), _withdrawing(morning.eight))
    assert morning.stands()[1][0] in fed.WAITING and answers[0]["task"]["status"] == morning.stands()[1][0]


def test_one_sent_twice_at_once_answers_both_times_with_what_is_stored(client, morning):
    answers = _at_once(client, morning, _recording(morning.eight), once_read=True)
    assert [a["task"]["status"] for a in answers] == ["completed", "completed"]
    assert sorted(a["deduped"] for a in answers) == [False, True]


def test_a_part_corrected_to_done_while_the_done_record_is_withdrawn_is_given(client, morning, monkeypatch):
    """7:00 has a part and a done record off the plan, and the hay goes back to 7:00. The withdrawal puts it back on the
    plan as begun; the correction, which read it off the plan, says it was given."""
    monkeypatch.setenv(outcomes.ENV, "true")
    part = morning.record(client, morning.seven, "partial", key="a-part-of-it")["completion"]["id"]
    morning.record(client, morning.seven)
    morning.change_again(local_time="07:00")
    answers = _at_once(client, morning, _correcting(morning.seven, part, "done"), _withdrawing(morning.seven),
                       once_read=True)
    assert morning.stands() == [("completed", None), REPLACED] and answers[0]["task_status"] == "completed"


def test_two_corrections_of_one_record_at_once_leave_what_the_record_says(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="07:00")
    answers = _at_once(client, morning, _correcting(morning.seven, recorded, "refused", 2),
                       _correcting(morning.seven, recorded, "partial"), once_read=True)
    assert morning.stands() == [("skipped", None), REPLACED] and answers[0]["task_status"] == "skipped"
    assert answers[1]["task_status"] == outcomes.OPEN_STATUS   # as the day has it, not as the change had left it


def test_a_correction_applied_twice_at_once_puts_it_back_on_the_plan(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="07:00")
    answers = _at_once(client, morning, _correcting(morning.seven, recorded, "partial"))
    assert [a["task_status"] for a in answers] == [outcomes.OPEN_STATUS] * 2
    assert morning.db.task_outcome_corrections.find_one({})["task_status"] == outcomes.OPEN_STATUS
    assert morning.stands() == [(outcomes.OPEN_STATUS, None), REPLACED]


def test_withdrawing_what_nobody_recorded_is_not_said_to_have_gone_through(client, morning, monkeypatch):
    _day_not_put_right(monkeypatch, lambda: morning.record(client, morning.seven))
    assert morning.stands() == [GIVEN, TO_DO]
    morning.withdraw(client, morning.eight, expect=404)
    assert morning.stands() == [GIVEN, TO_DO]   # and does nothing: it is 7:00 that stopped
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.stands() == [GIVEN, FED]


def test_one_moved_past_the_end_of_its_instruction_stays_off_once_its_record_is_withdrawn(client, morning):
    """A person moves 8:00 to 10:00 and the instruction ends at 8:10. Recorded by mistake and withdrawn, it is off."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.change_again(minutes=80, ends=True)
    assert morning.stands()[1] == ("cancelled", change.END_REASON)
    morning.record(client, morning.eight)
    morning.withdraw(client, morning.eight)
    assert morning.stands()[1] == ("cancelled", change.END_REASON) and morning.today(client) == {}


def test_a_day_whose_new_time_had_gone_by_still_has_its_hay(client, morning):
    """7:00 is recorded, then at 7:20 the hay is changed from now on, to 7:00: today is fed, so nothing is planned on
    it. With that record gone the 8:00 feeding is work again, with the hay the instruction has at 8:00."""
    morning.record(client, morning.seven)
    morning.change_again(minutes=30, local_time="07:00", hay_type="Orchard", hay_lbs=1.5)
    assert morning.stands() == [GIVEN, FED]
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO] and set(morning.today(client)) == {morning.eight}
    assert morning.task(morning.eight)["payload"] == morning.at(seven(27))["payload"]
    assert morning.task(morning.eight)["window_start"] == "2026-12-26T13:30:00.000000Z"


def test_one_recorded_ahead_has_the_new_hay_when_the_new_time_had_gone_by(client, morning):
    """The 27th's 8:00 is recorded today, then the hay changes from 7:30 on the 27th to 7:00."""
    early = morning.at(eight(27))["id"]
    morning.record(client, early)
    morning.change_again(local_time="07:00", hay_type="Orchard", hay_lbs=1.5, effective_from="2026-12-27T13:30:00.000000Z")
    morning.withdraw(client, early)
    assert morning.task(early)["status"] == "scheduled"
    assert morning.task(early)["payload"] == morning.at(seven(28))["payload"]


def test_another_days_feeding_moved_to_the_same_clock_time_is_left_where_it_was_put(client, morning):
    """From the 27th the hay is at 9:00, and a person moves the 26th's 8:00 to 8:00 on the 27th. Recording that day's
    own replaced 8:00 as skipped, or the moved one by mistake, takes nothing off."""
    replaced = morning.at(eight(27))["id"]
    morning.change_again(local_time="09:00", effective_from="2026-12-27T06:00:00.000000Z")
    assert morning.task(replaced)["status"] == "cancelled"
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-27T14:00:00+00:00", "window_start": "2026-12-27T13:30:00+00:00"}})
    before = morning.task(morning.eight)
    morning.record(client, replaced, "skipped")
    assert morning.task(morning.eight) == before
    morning.record(client, morning.eight, key="the-moved-one")
    morning.withdraw(client, morning.eight)
    assert (morning.stands()[1], morning.task(morning.eight)["payload"]) == (TO_DO, before["payload"])


TEN = "2026-12-26T16:00:00.000000Z"


def _taken(morning, reopened=False, day=27):
    """A person moves an 8:00 feeding, the 27th's, to 10:00 on the 26th, then the hay is changed to 10:00 every day: the
    change takes the one already there as the 26th's. ``reopened``: a change to 9:00 between the two had taken it off."""
    moved = morning.at(eight(day))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    if reopened:
        morning.change_again(local_time="09:00")
        assert morning.task(moved)["status"] == "cancelled"
    morning.change_again(minutes=10, local_time="10:00", hay_type="Orchard", hay_lbs=1.5)
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0   # none of its own was made beside it
    row = morning.task(moved)
    assert (row["status"], row["payload"]["hay_type"]) == ("scheduled", "Orchard")
    return moved


@pytest.mark.parametrize("reopened", [False, True], ids=["still_on_the_plan", "reopened"])
def test_one_a_change_took_as_that_days_own_stops_being_work_like_any_other(client, morning, reopened):
    """G-136. It has the id of the day it was moved from, and the replaced feeding is recorded all the same."""
    moved = _taken(morning, reopened)
    replaced = morning.at("2026-12-26T15:00:00.000000Z")["id"] if reopened else morning.eight
    assert set(morning.today(client)) == {moved}
    for _ in range(2):   # a resend changes nothing more
        morning.record(client, replaced)
        assert morning.today(client) == {replaced: "completed"}
        assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == FED
    morning.withdraw(client, replaced)
    assert set(morning.today(client)) == {moved} and morning.task(moved)["payload"]["hay_type"] == "Orchard"


def test_one_a_change_took_comes_back_when_a_later_changes_time_has_gone_by(client, morning):
    """The horse was fed when the hay was changed to 7:00, at 7:20. Without that record it still needs today's hay."""
    moved = _taken(morning)
    morning.record(client, morning.eight)
    morning.change_again(minutes=30, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.today(client) == {morning.eight: "completed"}
    morning.withdraw(client, morning.eight)
    assert set(morning.today(client)) == {moved} and morning.task(moved)["payload"]["hay_type"] == "Brome"


@pytest.mark.parametrize("day, notes", [(27, None), (DAY, None), (27, "Soak it")],
                         ids=["from_another_day", "within_its_day", "with_a_note"])
def test_one_a_change_took_gives_way_to_the_next_change_once_its_record_is_withdrawn(client, morning, day, notes):
    """It was recorded when the hay was changed to 11:00, so that change left it alone and planned nothing beside it."""
    moved = _taken(morning, day=day)
    morning.db.tasks.update_one({"id": moved}, {"$set": {"notes": notes}})
    morning.record(client, moved)
    morning.change_again(minutes=15, local_time="11:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.today(client) == {moved: "completed"}
    morning.withdraw(client, moved)
    eleven = morning.at("2026-12-26T17:00:00.000000Z")
    assert set(morning.today(client)) == {eleven["id"]} and eleven["payload"]["hay_type"] == "Brome"
    assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == REPLACED


@pytest.mark.parametrize("hour, away", [(15, False), (16, False), (16, True)],
                         ids=["at_another_time", "at_that_days_own_time", "in_place_of_that_days_own"])
def test_one_a_change_took_and_a_person_moved_to_another_day_is_left_where_they_put_it(client, morning, hour, away):
    """It was the 26th's own. On the 28th it is a feeding a person put there, and the 28th's own is the one stood down,
    also once a person moved that one to 3:00 PM."""
    moved, own = _taken(morning), morning.at("2026-12-28T16:00:00.000000Z")["id"]
    if away:
        morning.db.tasks.update_one({"id": own}, {"$set": {
            "scheduled_at": "2026-12-28T21:00:00+00:00", "window_start": "2026-12-28T20:30:00+00:00"}})
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": f"2026-12-28T{hour}:00:00+00:00", "window_start": f"2026-12-28T{hour - 1}:30:00+00:00"}})
    there, replaced = morning.task(moved), morning.at(eight(28))["id"]
    for _ in range(2):   # a resend changes nothing more
        morning.record(client, replaced)
        assert morning.task(moved) == there
        assert (morning.task(own)["status"], morning.task(own)["cancel_reason"]) == FED
    morning.withdraw(client, replaced)
    assert morning.task(moved) == there
    assert (morning.task(own)["status"], morning.task(own).get("cancel_reason")) == TO_DO


def test_one_a_change_only_gave_its_hay_where_a_person_put_it_is_left_there(client, morning):
    """A person moves the 27th's 8:00 to 9:20 today. A change to the hay only gives it that hay where it stands: it is
    not at a time that change plans, so it is still the one they put there, beside today's own."""
    moved = morning.at(eight(27))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T15:20:00+00:00", "window_start": "2026-12-26T14:50:00+00:00"}})
    morning.change_again(minutes=10, local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    there = morning.task(moved)
    assert there["payload"]["hay_type"] == "Orchard"
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED] and morning.task(moved) == there


def test_one_a_change_took_and_a_person_moved_to_a_day_before_that_change_is_left_where_they_put_it(client, morning):
    """The change was from the 27th. On the 26th nothing was ever planned at that time, so nothing there stands for it."""
    moved = morning.at(eight(28))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-27T16:00:00+00:00", "window_start": "2026-12-27T15:30:00+00:00"}})
    morning.change_again(local_time="10:00", hay_type="Orchard", hay_lbs=1.5, effective_from="2026-12-27T06:00:00.000000Z")
    assert morning.task(moved)["payload"]["hay_type"] == "Orchard"
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    there = morning.task(moved)
    morning.record(client, morning.seven)
    assert morning.task(moved) == there and morning.stands()[1] == FED


@pytest.mark.parametrize("its_own", ["stood_down", "already_open", "recorded_ahead"])
def test_one_a_change_took_is_that_days_own_whatever_became_of_the_one_planned_for_it(client, morning, its_own):
    """From the 27th the hay goes to 10:00. A person moves that day's to 8:00 today, and the hay goes back to 8:00 from
    today: the change takes that one, though today's own 8:00 is still there, off the plan, open or recorded."""
    if its_own == "stood_down":
        morning.record(client, morning.seven)
    elif its_own == "recorded_ahead":
        morning.record(client, morning.eight, key="at-eight")
    morning.change_again(local_time="10:00", effective_from="2026-12-27T06:00:00.000000Z")
    if its_own == "already_open":
        morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
            "scheduled_at": "2026-12-26T13:20:00+00:00", "window_start": "2026-12-26T12:50:00+00:00"}})
    moved = morning.at("2026-12-27T16:00:00.000000Z")["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T14:00:00+00:00", "window_start": "2026-12-26T13:30:00+00:00"}})
    morning.change_again(minutes=10, local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    assert morning.task(moved)["payload"]["hay_type"] == "Orchard"
    if its_own == "stood_down":
        morning.withdraw(client, morning.seven)
        assert set(morning.today(client)) == {moved}   # one feeding to do, and not two
    elif its_own == "recorded_ahead":
        morning.withdraw(client, morning.eight)
    morning.record(client, morning.seven, key="again-from-the-stall")
    assert morning.today(client) == {morning.seven: "completed"}
    assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == FED


def test_one_a_change_took_is_that_days_own_though_that_change_plans_its_id_for_another_day(client, morning):
    """The 27th was given ahead, so a change to the hay only plans nothing there. It takes the 27th's 8:00, which a person
    moved to 8:00 today, for today."""
    moved = morning.at(eight(27))["id"]
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T14:00:00+00:00", "window_start": "2026-12-26T13:30:00+00:00"}})
    morning.record(client, morning.at(seven(27))["id"], key="ahead-by-mistake")
    morning.change_again(minutes=10, local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    assert morning.task(moved)["payload"]["hay_type"] == "Orchard"
    morning.record(client, morning.seven)
    assert morning.today(client) == {morning.seven: "completed"}
    assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == FED


def test_one_a_change_took_and_a_person_moved_later_that_day_is_left_where_they_put_it(client, morning):
    moved = _taken(morning)
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T17:00:00+00:00", "window_start": "2026-12-26T16:30:00+00:00"}})
    there = morning.task(moved)
    morning.record(client, morning.seven)
    assert morning.task(moved) == there


@pytest.mark.parametrize("which", ["seven", "eight"])
def test_one_a_change_took_beside_the_one_it_had_replaced_stops_being_work_too(client, morning, which):
    """A person moves the 27th's 8:00 to 7:00 today, and the hay is changed back to 7:00: the change takes that one, and
    leaves off the plan the 7:00 it had replaced. Whichever replaced one is then recorded, the horse has had its hay."""
    moved = morning.at(eight(27))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T13:00:00+00:00", "window_start": "2026-12-26T13:00:00+00:00"}})
    morning.change_again(local_time="07:00", hay_type="Orchard", hay_lbs=1.5)
    assert morning.stands() == [REPLACED, REPLACED] and set(morning.today(client)) == {moved}
    given = getattr(morning, which)
    morning.record(client, given)
    assert morning.today(client) == {given: "completed"}
    assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == FED
    morning.withdraw(client, given)
    [again] = morning.today(client)   # one of the two at 7:00, with the hay it is now
    assert (morning.task(again)["payload"]["hay_type"], w1.utc(morning.task(again)["scheduled_at"]).hour) == ("Orchard", 13)


def test_every_feeding_of_a_day_already_given_comes_off_at_once(client, morning):
    """A person moves the 27th's 8:00 to 10:00 today. At 7:35 today's 8:00 is open and stays, and the change to 10:00
    takes the moved one as today's too. Then 7:00 is recorded: neither is work until that record is withdrawn."""
    moved = morning.at(eight(27))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.change_again(minutes=45, local_time="10:00", hay_type="Orchard", hay_lbs=1.5)
    assert set(morning.today(client)) == {morning.eight, moved}
    for _ in range(2):   # a resend changes nothing more
        morning.record(client, morning.seven)
        assert morning.today(client) == {morning.seven: "completed"}
        assert morning.stands()[1] == FED and (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == FED
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {morning.eight, moved}
    assert morning.task(morning.eight)["payload"]["hay_type"] != "Orchard"   # open then, so that change left its hay


def test_one_a_change_took_never_brings_the_old_hay_back_once_its_record_is_withdrawn(client, morning):
    """It was recorded when the next change altered only the hay, so that change left it as it was."""
    moved = _taken(morning)
    morning.record(client, moved)
    morning.change_again(minutes=15, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, moved)
    row = morning.task(moved)
    assert set(morning.today(client)) == {moved} and (row["payload"]["hay_type"], row["payload"]["hay_lbs"]) == ("Brome", 2.5)


@pytest.mark.parametrize("notes, hay", [("Soak it", "Orchard"), (None, "Brome")], ids=["with_a_note", "without"])
def test_one_a_change_took_at_another_time_is_what_the_next_change_would_have_made_of_it(client, morning, notes, hay):
    """A person moves today's 8:00 to 10:00, and a change to 10:00 takes it there. It is recorded when the hay goes back
    to 8:00, which it has the id of. That change gives one a person moved its new hay where it is, but for a note."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.change_again(local_time="10:00", hay_type="Orchard", hay_lbs=1.5)
    assert morning.task(morning.eight)["payload"]["hay_type"] == "Orchard"
    if notes:
        morning.db.tasks.update_one({"id": morning.eight}, {"$set": {"notes": notes}})
    morning.record(client, morning.eight)
    morning.change_again(minutes=10, local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.eight)
    row = morning.task(morning.eight)
    assert set(morning.today(client)) == {morning.eight}
    assert (row["scheduled_at"], row["payload"]["hay_type"]) == ("2026-12-26T16:00:00+00:00", hay)


def test_one_a_change_took_stays_work_beside_one_a_person_moved_onto_the_day(client, morning):
    """Recorded by mistake, then only the hay changes: that change would have given it the new hay, as the day's own."""
    moved = _taken(morning)
    beside = morning.at("2026-12-28T16:00:00.000000Z")["id"]
    morning.db.tasks.update_one({"id": beside}, {"$set": {
        "scheduled_at": "2026-12-26T18:00:00+00:00", "window_start": "2026-12-26T17:30:00+00:00"}})
    morning.record(client, moved)
    morning.change_again(minutes=15, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, moved)
    assert set(morning.today(client)) == {moved, beside}
    assert morning.task(moved)["payload"]["hay_type"] == morning.task(beside)["payload"]["hay_type"] == "Brome"


def test_a_days_own_that_staff_wrote_on_never_brings_the_old_hay_back(client, morning):
    """Only one a person had moved keeps the hay it was left with for a note: a change gives the day's own its new hay,
    note and all. Here it was recorded when the last of two changes to the hay was saved."""
    morning.change_again(local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {"notes": "Soak it"}})
    morning.record(client, morning.eight)
    morning.change_again(minutes=10, local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.eight)
    row = morning.task(morning.eight)
    assert set(morning.today(client)) == {morning.eight} and (row["payload"]["hay_type"], row["notes"]) == ("Brome", "Soak it")


def test_one_a_change_took_keeps_the_hay_it_was_left_with_when_staff_wrote_on_it(client, morning):
    """The next change alters only the hay, and leaves this one as it is for its note. So does what is recorded later, and
    its history doesn't say its instruction changed then."""
    moved = _taken(morning)
    morning.db.tasks.update_one({"id": moved}, {"$set": {"notes": "Soak it"}})
    morning.change_again(minutes=15, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.task(moved)["payload"]["hay_type"] == "Orchard"
    said = {"task_id": moved, "event_type": change.EVENT_TYPE}
    before = morning.db.task_events.count_documents(said)
    morning.record(client, moved)
    morning.withdraw(client, moved)
    row = morning.task(moved)
    assert (row["status"] in fed.WAITING, row["payload"]["hay_type"], row["notes"]) == (True, "Orchard", "Soak it")
    assert morning.db.task_events.count_documents(said) == before


def test_one_a_change_took_comes_back_with_the_hay_it_was_left_with_when_staff_wrote_on_it(client, morning):
    """7:00 is recorded by mistake after a change to the hay only had left this one as it was for its note."""
    moved = _taken(morning)
    morning.db.tasks.update_one({"id": moved}, {"$set": {"notes": "Soak it"}})
    morning.change_again(minutes=15, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    before = morning.task(moved)
    morning.record(client, morning.seven)
    assert morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {moved}
    after = morning.task(moved)
    assert {k: after.get(k) for k in before if k != "updated_at"} == {k: v for k, v in before.items() if k != "updated_at"}


def _kept(client, morning, why):
    """A person moves the 27th's 8:00 to 10:00 today, or to 8:20. The hay is changed to that time, and the change plans
    nothing beside it, but it leaves that one as it is: staff wrote on it, it is open already, or it is recorded."""
    moved, minutes = morning.at(eight(27))["id"], 75 if why == "already_open" else 10
    at, opens, local = (("14:20", "13:50", "08:20") if why == "already_open" else ("16:00", "15:30", "10:00"))
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": f"2026-12-26T{at}:00+00:00", "window_start": f"2026-12-26T{opens}:00+00:00",
        **({"notes": "Soak it"} if why == "with_a_note" else {})}})
    if why == "recorded":
        morning.record(client, moved, key="at-ten")
    was = morning.task(moved)
    morning.change_again(minutes=minutes, local_time=local, hay_type="Orchard", hay_lbs=1.5)
    assert morning.task(moved) == was
    assert morning.db.tasks.count_documents({"scheduled_at": f"2026-12-26T{at}:00.000000Z"}) == 0
    return moved, was


@pytest.mark.parametrize("why", ["with_a_note", "already_open", "recorded"])
def test_one_a_change_counted_as_that_days_own_and_left_as_it_was_stops_being_work_too(client, morning, why):
    """G-136. Nothing on the feeding itself says that change planned nothing beside it, so the change writes it down."""
    moved, was = _kept(client, morning, why)
    if why == "recorded":   # by mistake: it has the hay the change would have given it
        morning.withdraw(client, moved)
        assert morning.task(moved)["payload"]["hay_type"] == "Orchard"
    before = set(morning.today(client))
    assert before == ({moved, morning.eight} if why == "already_open" else {moved})   # at 8:05 its own 8:00 is open too
    for _ in range(2):   # a resend changes nothing more
        morning.record(client, morning.seven)
        assert morning.today(client) == {morning.seven: "completed"}
        assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == FED
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == before
    if why == "with_a_note":
        assert (morning.task(moved)["payload"], morning.task(moved)["notes"]) == (was["payload"], "Soak it")


def test_one_a_change_left_as_it_was_gives_way_to_the_next_change_once_its_record_is_withdrawn(client, morning):
    moved, _ = _kept(client, morning, "with_a_note")
    morning.record(client, moved)
    morning.change_again(minutes=15, local_time="11:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, moved)
    eleven = morning.at("2026-12-26T17:00:00.000000Z")
    assert set(morning.today(client)) == {eleven["id"]} and eleven["payload"]["hay_type"] == "Brome"
    assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == REPLACED


@pytest.mark.parametrize("left_as_it_was", ["by_neither", "by_the_first", "by_the_second"])
def test_one_a_change_took_and_a_later_change_found_elsewhere_is_left_where_a_person_puts_it_next(
        client, morning, left_as_it_was):
    """One change took it for today. A person moved it back to the 27th, where the change to 8:00 found it. Moved to that
    time today once more, it is a feeding they put there beside today's own."""
    opened, noted = left_as_it_was == "by_the_first", left_as_it_was == "by_the_second"
    moved = _kept(client, morning, "already_open")[0] if opened else _taken(morning)
    ten = {k: morning.task(moved)[k] for k in ("scheduled_at", "window_start", "window_end")}
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": f"2026-12-27T14:{'20' if noted else '00'}:00+00:00", "window_start": "2026-12-27T13:30:00+00:00",
        **({"notes": "Soak it"} if noted else {})}})
    morning.change_again(minutes=80 if opened else 15, local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.task(moved)["payload"]["hay_type"] == ("Orchard" if noted else "Brome")
    morning.db.tasks.update_one({"id": moved}, {"$set": ten})
    there = morning.task(moved)
    assert set(morning.today(client)) == {morning.eight, moved}
    morning.record(client, morning.seven)
    assert morning.task(moved) == there and morning.stands() == [GIVEN, FED]
    morning.withdraw(client, morning.seven)
    assert morning.task(moved) == there and set(morning.today(client)) == {morning.eight, moved}


def test_a_day_whose_planned_feeding_a_person_moved_away_is_not_left_without_hay(client, morning):
    """A person moves the 27th's 8:00 to 9:00 today, the hay goes to 11:00, and the 27th's 7:00 is recorded ahead by
    mistake. The hay goes back to 8:00 from the 27th, a day already given then. That time's own feeding is today's now,
    so once the record is withdrawn the 27th has the one stood down for it, with the hay it is now."""
    moved, wrong = morning.at(eight(27))["id"], morning.at(seven(27))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T15:00:00+00:00", "window_start": "2026-12-26T14:30:00+00:00"}})
    morning.change_again(minutes=45, local_time="11:00", hay_type="Orchard", hay_lbs=1.5)
    eleven, there = morning.at("2026-12-27T17:00:00.000000Z")["id"], morning.task(moved)
    morning.record(client, wrong)
    assert (morning.task(eleven)["status"], morning.task(eleven)["cancel_reason"]) == FED
    morning.change_again(minutes=50, local_time="08:00", hay_type="Brome", hay_lbs=2.5,
                         effective_from="2026-12-27T06:00:00.000000Z")
    morning.withdraw(client, wrong)
    row = morning.task(eleven)
    assert (row["status"], row.get("cancel_reason"), row["payload"]["hay_type"]) == ("scheduled", None, "Brome")
    assert morning.task(moved)["scheduled_at"] == there["scheduled_at"]


@pytest.mark.parametrize("again", ["refused", "given_by_mistake"])
def test_a_day_whose_feeding_a_person_moved_away_since_stays_as_they_left_it(client, morning, again):
    """8:00 was stood down for a mistake, and the hay went to 10:00 meanwhile: 10:00 took its place when that record was
    withdrawn. A person then moves today's hay to tomorrow. Recording 7:00 once more doesn't bring 8:00 back."""
    morning.record(client, morning.seven)
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.seven)
    ten = morning.at(TEN)["id"]
    assert set(morning.today(client)) == {ten} and morning.stands() == [REPLACED, REPLACED]
    morning.db.tasks.update_one({"id": ten}, {"$set": {
        "scheduled_at": "2026-12-27T18:00:00+00:00", "window_start": "2026-12-27T17:30:00+00:00"}})
    morning.record(client, morning.seven, "refused" if again == "refused" else "done", key="once-more")
    if again != "refused":
        morning.withdraw(client, morning.seven)
    assert morning.stands()[1] == REPLACED and not {morning.eight, ten} & set(morning.today(client))


def test_a_change_from_a_later_day_says_nothing_about_a_feeding_of_today(client, morning):
    """It is today's own at 10:00. A person puts it back on the 27th, a change from the 27th on gives it its hay there,
    and they bring it to 10:00 today again. It is still the only hay today, so 7:00 being given takes it off."""
    moved = _taken(morning)
    ten = {k: morning.task(moved)[k] for k in ("scheduled_at", "window_start", "window_end")}
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-27T14:00:00+00:00", "window_start": "2026-12-27T13:30:00+00:00"}})
    morning.change_again(minutes=15, local_time="08:00", hay_type="Brome", hay_lbs=2.5,
                         effective_from="2026-12-27T06:00:00.000000Z")
    morning.db.tasks.update_one({"id": moved}, {"$set": ten})
    assert set(morning.today(client)) == {moved}
    morning.record(client, morning.seven)
    assert morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {moved}


@pytest.mark.parametrize("then", ["refused", "given_by_mistake", "swept"])
def test_one_two_changes_left_for_what_staff_wrote_keeps_its_hay(client, morning, then):
    """Today's 8:00 has a note and stands at 10:00. The change to 10:00 leaves it, and so does the one that goes back to
    8:00 at 8:10, a time gone by. Nothing later says that its instruction changed, or gives it other hay."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00", "notes": "Soak it"}})
    was = morning.task(morning.eight)
    morning.change_again(local_time="10:00", hay_type="Orchard", hay_lbs=1.5)
    morning.change_again(minutes=80, local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.task(morning.eight) == was
    if then == "swept":
        assert _swept(client, "2026-12-27T05:00:00.000000Z") == [morning.eight]
    else:
        morning.record(client, morning.seven, "refused" if then == "refused" else "done")
        if then == "given_by_mistake":
            assert morning.today(client) == {morning.seven: "completed"}
            morning.withdraw(client, morning.seven)
        assert set(morning.today(client)) - {morning.seven} == {morning.eight}
    assert morning.task(morning.eight)["payload"] == was["payload"]
    assert [e["status"] for e in morning.told()] == (["cancelled", "scheduled"] if then == "given_by_mistake" else [])


@pytest.mark.parametrize("own", ["at_that_time_too", "given_already"])
def test_one_a_person_added_to_a_day_comes_back_beside_the_days_own(client, morning, own):
    """It has a note, so the change to its time leaves it as it is. It comes off with whatever else is work that day, and
    the day is as it was once that record is withdrawn, though another of its own is there or was given."""
    if own == "given_already":
        morning.record(client, morning.eight, key="at-eight")
    else:
        morning.change_again(minutes=2, local_time="10:00", effective_from="2026-12-27T06:00:00.000000Z")
    extra = (morning.at(eight(27)) if own == "given_already" else morning.at("2026-12-27T16:00:00.000000Z"))["id"]
    at, opens = ("16:00", "15:30") if own == "given_already" else ("14:00", "13:30")
    morning.db.tasks.update_one({"id": extra}, {"$set": {
        "scheduled_at": f"2026-12-26T{at}:00+00:00", "window_start": f"2026-12-26T{opens}:00+00:00",
        "notes": "One more"}})
    was = morning.task(extra)
    morning.change_again(minutes=10, local_time="10:00" if own == "given_already" else "08:00", hay_type="Orchard",
                         hay_lbs=1.5)
    before = morning.today(client)
    assert set(before) == {morning.eight, extra}
    morning.record(client, morning.seven)
    assert set(morning.today(client).values()) == {"completed"}
    morning.withdraw(client, morning.seven)
    assert morning.today(client) == before and morning.task(extra)["payload"] == was["payload"]


@pytest.mark.parametrize("which", ["the_days_own", "one_a_change_left"])
def test_one_that_was_open_when_the_instruction_ended_is_work_again(client, morning, which):
    """An end leaves one that is open as work. 7:00 is then recorded by mistake: the horse still needs that hay."""
    if which == "the_days_own":
        left = morning.eight
        morning.change_again(minutes=45, ends=True)
    else:
        left, _ = _kept(client, morning, "with_a_note")
        morning.change_again(minutes=170, ends=True)   # at 9:40, and it opened at 9:30
    was = morning.task(left)
    assert set(morning.today(client)) == {left}
    morning.record(client, morning.seven)
    assert morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {left}
    assert {k: morning.task(left)[k] for k in ("payload", "scheduled_at", "instruction_version_id")} == {
        k: was[k] for k in ("payload", "scheduled_at", "instruction_version_id")}


@pytest.mark.parametrize("asks", [{"local_time": "09:00", "hay_type": "Orchard", "hay_lbs": 1.5},
                                  {"local_time": "07:00", "hay_type": "Orchard", "hay_lbs": 1.5}, {"ends": True}],
                         ids=["a_change", "to_a_time_gone_by", "an_end"])
def test_one_that_was_open_when_a_change_was_saved_is_as_it_was_wherever_a_person_moves_it_then(client, morning, asks):
    """8:00 is open at 7:35, so the change leaves it. A person then moves it to 11:00, so its window has yet to open.
    A record of 7:00 made by mistake and withdrawn leaves the day as that person left it."""
    morning.change_again(minutes=45, **asks)
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T17:00:00+00:00", "window_start": "2026-12-26T16:30:00+00:00"}})
    was = morning.task(morning.eight)
    morning.record(client, morning.seven)
    assert morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {morning.eight}
    assert {k: morning.task(morning.eight)[k] for k in ("payload", "scheduled_at", "instruction_version_id")} == {
        k: was[k] for k in ("payload", "scheduled_at", "instruction_version_id")}


def test_one_a_change_gave_new_hay_where_another_had_taken_it_is_still_the_days_own(client, morning):
    """It stands at 10:00 today, and the 27th, which it came from, was given ahead. The change back to 8:00 gives it its
    hay where it stands and plans nothing else today, though 10:00 is no time of its own."""
    moved = morning.at(eight(27))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.record(client, morning.at(seven(27))["id"], key="given-ahead")
    morning.change_again(local_time="10:00", hay_type="Orchard", hay_lbs=1.5)
    morning.change_again(minutes=10, local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    assert set(morning.today(client)) == {moved} and morning.task(moved)["payload"]["hay_type"] == "Brome"
    morning.record(client, morning.seven)
    assert morning.today(client) == {morning.seven: "completed"}


def test_one_with_a_note_keeps_its_hay_through_a_change_saved_while_it_was_stood_down(client, morning):
    """Its person moved it to 10:00. Had 7:00 not been recorded, the change would have left it for that note."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00", "notes": "Soak it"}})
    was = morning.task(morning.eight)
    morning.record(client, morning.seven)
    morning.change_again(local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {morning.eight} and morning.task(morning.eight)["payload"] == was["payload"]


def test_a_note_written_since_a_change_does_not_keep_the_old_hay(client, morning):
    """That change left it alone for its record, not for a note: there was none."""
    moved, _ = _kept(client, morning, "recorded")
    morning.db.tasks.update_one({"id": moved}, {"$set": {"notes": "Soak it"}})
    morning.withdraw(client, moved)
    row = morning.task(moved)
    assert set(morning.today(client)) == {moved} and (row["payload"]["hay_type"], row["notes"]) == ("Orchard", "Soak it")


def test_one_taken_off_at_the_time_planned_now_comes_back_as_that_days(client, morning):
    """The 27th's 8:00, moved to 10:00 today, was replaced when the hay went to 9:00. Today was already given when it
    went to 10:00, so that change made nothing of it; it would have put it back otherwise, and so does this."""
    moved = morning.at(eight(27))["id"]
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.change_again(local_time="09:00")
    morning.record(client, morning.eight)
    morning.change_again(minutes=10, local_time="10:00", hay_type="Orchard", hay_lbs=1.5)
    assert morning.today(client) == {morning.eight: "completed"}
    morning.withdraw(client, morning.eight)
    assert set(morning.today(client)) == {moved}
    assert morning.task(moved)["payload"] == morning.at("2026-12-27T16:00:00.000000Z")["payload"]
    morning.record(client, morning.eight, key="given-after-all")   # and from then on it is the day's own
    assert morning.today(client) == {morning.eight: "completed"}


def test_a_days_own_that_came_back_where_a_person_moved_it_gives_way_to_the_next_change_too(client, morning):
    """Today's 8:00, moved to 10:00, was replaced when the hay went to 9:00. It comes back when a change to 10:00 finds
    the 9:00 given and that record is withdrawn, and from then on it is there as one that change had taken."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.change_again(local_time="09:00")
    nine = morning.at("2026-12-26T15:00:00.000000Z")["id"]
    morning.record(client, nine)
    morning.change_again(minutes=10, local_time="10:00", hay_type="Orchard", hay_lbs=1.5)
    morning.withdraw(client, nine)
    assert set(morning.today(client)) == {morning.eight}
    morning.record(client, morning.eight, key="at-ten")
    morning.change_again(minutes=15, local_time="11:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.eight)
    assert set(morning.today(client)) == {morning.at("2026-12-26T17:00:00.000000Z")["id"]}


def test_the_day_is_the_one_the_new_clock_says_when_the_barns_zone_changed(client, morning):
    """G-137. 11:00 PM in Chicago became 11:00 PM in Los Angeles: one evening's hay, on two dates in Chicago."""
    morning.change_again(local_time="23:00")
    morning.change_again(minutes=10, zone="America/Los_Angeles", local_time="23:00",
                         effective_until="2026-12-31T08:00:00.000000Z")
    chicago, los_angeles = (morning.at(f"2026-12-27T0{hour}:00:00.000000Z")["id"] for hour in (5, 7))
    next_evening = morning.at("2026-12-28T07:00:00.000000Z")
    morning.record(client, chicago)
    row = morning.task(los_angeles)
    assert (row["status"], row.get("cancel_reason")) == FED
    assert morning.task(next_evening["id"]) == next_evening
    morning.withdraw(client, chicago)
    assert (morning.task(los_angeles)["status"], morning.task(los_angeles).get("cancel_reason")) == TO_DO


# ---------------------------------------------------------------- the missed-care sweep (G-125)

def _swept(client, now, **only):
    """The feedings of the 26th that the sweep has recorded as missed by then."""
    async def go():
        from core.db import db as app_db
        await care_lifecycle.sweep_missed_care(app_db, tenant_id="default", now=w1.utc(now), **only)
        return [m["task_id"] for m in await app_db.care_misses.find(
            {"scheduled_at": {"$gte": "2026-12-26"}}, {"_id": 0}).to_list(None)]
    return client.portal.call(go)


AFTER_EIGHT = "2026-12-26T17:30:00.000000Z"   # its window closed at 10:00 AM, and an hour more has gone by


def _day_not_put_right(monkeypatch, act):
    """``act``'s own writes land, its feeding's status among them, and the server stops before the rest of the day."""
    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(fed, "_settle_once", stops)
        with pytest.raises(RuntimeError):
            act()


@pytest.mark.parametrize("stopped", ["before_its_status", "before_its_day"])
def test_the_feeding_that_took_the_place_of_one_given_is_not_missed(client, morning, monkeypatch, stopped):
    """7:00 is recorded from the old page once the 8:00 that replaced it has closed, and the sweep runs before the day
    is put right. The horse had its hay: no miss, and nobody is told there was one."""
    if stopped == "before_its_status":
        _stored_and_no_more(client, morning, monkeypatch, morning.seven)
    else:
        _day_not_put_right(monkeypatch, lambda: morning.record(client, morning.seven))
    assert morning.stands()[1] == TO_DO
    assert _swept(client, AFTER_EIGHT) == []
    assert morning.stands() == [GIVEN, FED] and morning.task(morning.eight).get("missed_at") is None
    assert morning.db.notifications.count_documents({"miss_ids": care_lifecycle.miss_id(morning.eight)}) == 0


def test_a_feeding_its_change_would_have_replaced_is_not_missed(client, morning, monkeypatch):
    """8:00 is recorded ahead, the hay moves to 9:00, and the record is withdrawn. The sweep runs before the day is put
    right: 9:00 is that day's feeding, and the one missed if nobody gives it."""
    morning.record(client, morning.eight)
    morning.change_again(local_time="09:00")
    _day_not_put_right(monkeypatch, lambda: morning.withdraw(client, morning.eight))
    assert morning.stands()[1][0] in fed.WAITING
    assert _swept(client, AFTER_EIGHT) == []
    nine = morning.at("2026-12-26T15:00:00.000000Z")["id"]
    assert morning.stands()[1] == REPLACED and set(morning.today(client)) == {nine}
    assert _swept(client, "2026-12-26T18:30:00.000000Z") == [nine]
    assert morning.db.notifications.count_documents({"miss_ids": care_lifecycle.miss_id(nine)}) == 1


@pytest.mark.parametrize("before", [True, False], ids=["swept_before_it_closed", "first_swept_after"])
def test_a_feeding_given_a_longer_window_is_not_missed_before_it_closes(client, morning, monkeypatch, before):
    """8:00 is recorded ahead, a change gives it until 2:00 PM, and the record is withdrawn. The sweep that puts the day
    right writes the new window, and goes by it. Its miss says when it was really due by."""
    morning.record(client, morning.eight)
    morning.change_again(local_time="08:00", hay_type="Orchard", hay_lbs=1.5, window_minutes_after=360)
    _day_not_put_right(monkeypatch, lambda: morning.withdraw(client, morning.eight))
    if before:
        assert _swept(client, "2026-12-26T17:30:00.000000Z") == [] and not morning.task(morning.eight).get("missed_at")
    assert _swept(client, "2026-12-26T21:30:00.000000Z") == [morning.eight]
    row, miss = morning.task(morning.eight), morning.db.care_misses.find_one({"task_id": morning.eight})
    assert (row["window_end"], row["payload"]["hay_type"]) == ("2026-12-26T20:00:00.000000Z", "Orchard")
    assert miss["window_end"] == row["window_end"]


@pytest.mark.parametrize("outcome", [None, "refused"])
def test_a_feeding_nobody_gave_is_missed_whatever_became_of_the_one_it_replaced(client, morning, outcome):
    if outcome:
        morning.record(client, morning.seven, outcome)
    assert _swept(client, AFTER_EIGHT) == [morning.eight]
    assert morning.stands()[1] == TO_DO and morning.task(morning.eight)["missed_at"]


# ---------------------------------------------------------------- a withdrawal that stopped, finished by the sweep (G-142)

BEFORE_IT_CLOSED = "2026-12-26T15:00:00.000000Z"


def _withdrawal_stopped(client, morning, monkeypatch, stopped):
    """7:00 is recorded from the old page, which stands 8:00 down, and the server stops as that record is withdrawn."""
    morning.record(client, morning.seven)
    if stopped == "before_its_status":
        async def stops(*args):
            raise RuntimeError("the server stopped here")
        with monkeypatch.context() as patched:
            patched.setattr(task_engine.TaskEngine, "_settle_after_void", stops)
            with pytest.raises(RuntimeError):
                morning.withdraw(client, morning.seven)
        assert morning.stands() == [GIVEN, FED]
    else:
        _day_not_put_right(monkeypatch, lambda: morning.withdraw(client, morning.seven, client_void_id="void-key-1"))
        assert morning.stands() == [REPLACED, FED]
    assert morning.today(client).get(morning.eight) is None and morning.voided() == []


@pytest.mark.parametrize("stopped", ["before_its_status", "before_its_day"])
def test_the_sweep_brings_a_feeding_back_when_the_withdrawal_that_should_have_stopped(client, morning, monkeypatch, stopped):
    _withdrawal_stopped(client, morning, monkeypatch, stopped)
    assert _swept(client, BEFORE_IT_CLOSED) == []
    assert morning.stands() == [REPLACED, TO_DO] and set(morning.today(client)) == {morning.eight}
    [(record, reason)] = morning.voided()   # the withdrawal is finished whole: the owners' counts leave it out too
    withdrawn = morning.db.task_completions.find_one({"id": record})
    assert (withdrawn["voided_by_user_id"], reason) == ("lead", "wrong horse")
    assert morning.db.task_events.find_one({"event_type": "task.voided"})["actor_user_id"] == "lead"


@pytest.mark.parametrize("stopped", ["before_its_status", "before_its_day"])
def test_the_sweep_records_the_miss_when_its_window_closed_meanwhile(client, morning, monkeypatch, stopped):
    _withdrawal_stopped(client, morning, monkeypatch, stopped)
    assert _swept(client, AFTER_EIGHT) == [morning.eight]
    assert morning.stands()[1] == TO_DO and morning.task(morning.eight)["missed_at"] and len(morning.voided()) == 1
    assert morning.db.notifications.count_documents({"miss_ids": care_lifecycle.miss_id(morning.eight)}) == 1


def test_the_sweep_writes_the_event_of_a_withdrawal_that_stopped_just_before_it(client, morning, monkeypatch):
    """Its day is right already, so it holds no change."""
    morning.record(client, morning.seven)

    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(fed, "_tell_withdrawn", stops)
        with pytest.raises(RuntimeError):
            morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO] and morning.voided() == [] and _unfinished(client, morning) is False
    assert _swept(client, BEFORE_IT_CLOSED) == [] and len(morning.voided()) == 1 and morning.stands() == [REPLACED, TO_DO]


@pytest.mark.parametrize("first", ["the_resend", "the_sweep"])
def test_a_withdrawal_finished_twice_does_nothing_twice(client, morning, monkeypatch, first):
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    finish = [lambda: morning.withdraw(client, morning.seven, client_void_id="void-key-1"),
              lambda: _swept(client, BEFORE_IT_CLOSED)]
    for go in finish if first == "the_resend" else reversed(finish):
        go()
        assert morning.stands() == [REPLACED, TO_DO] and len(morning.voided()) == 1
        assert [t["status"] for t in morning.told()] == ["cancelled", "scheduled"]


@pytest.mark.parametrize("swept, missed", [(BEFORE_IT_CLOSED, False), (AFTER_EIGHT, True)], ids=["in_time", "too_late"])
def test_the_sweep_finishes_a_correction_that_stopped_too(client, morning, monkeypatch, swept, missed):
    """7:00 was recorded as given, and is corrected to refused by a server that stops before the day is put right."""
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    assert morning.stands() == [GIVEN, FED]
    _day_not_put_right(monkeypatch, lambda: client.portal.call(
        _correcting(morning.seven, recorded, "refused"), *_connection(morning)))
    assert morning.stands()[1] == FED
    assert _swept(client, swept) == ([morning.eight] if missed else [])
    assert morning.stands()[1] == TO_DO and bool(morning.task(morning.eight).get("missed_at")) == missed


@pytest.mark.parametrize("outcome", ["refused", "partial"])
def test_the_sweep_plans_what_a_change_did_not_when_the_correction_that_should_have_stopped(client, morning, monkeypatch, outcome):
    """Today's 8:00 is on the 27th, where a person moved it, so nothing is stood down for 7:00. The change to 10:00 plans
    nothing today because of 7:00's record, which is then corrected by a server that stops before the day is put right."""
    monkeypatch.setenv(outcomes.ENV, "true")
    _moved(morning, morning.eight, "2026-12-27T17:00:00+00:00")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    _day_not_put_right(monkeypatch, lambda: client.portal.call(
        _correcting(morning.seven, recorded, outcome), *_connection(morning)))
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
    assert _swept(client, BEFORE_IT_CLOSED) == []
    assert morning.at(TEN)["status"] == "scheduled"
    events = morning.db.task_events.count_documents({})
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.db.task_events.count_documents({}) == events


def test_the_sweep_says_a_day_is_put_right_also_where_no_feeding_has_to_change(client, morning, monkeypatch):
    """7:00 and 8:00 are recorded as given when the hay goes to 10:00. 7:00 is corrected to refused by a server that stops
    before the day is put right. 8:00 was given, so nothing comes of it but that the change has had its say that day."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, key="at-eight")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    _day_not_put_right(monkeypatch, lambda: client.portal.call(
        _correcting(morning.seven, recorded, "refused"), *_connection(morning)))
    stood = morning.stands()
    assert fed.PUT_RIGHT not in morning.db.task_templates.find_one({})
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.stands() == stood
    assert "2026-12-26" in morning.db.task_templates.find_one({}).get(fed.PUT_RIGHT, {})


@pytest.mark.parametrize("stopped", ["a_record", "a_correction_to_given"])
def test_the_sweep_takes_off_the_feeding_beside_one_given_when_that_stopped(client, morning, monkeypatch, stopped):
    """7:00 is given from the old page, or is corrected to given, and the server stops before 8:00 comes off the plan."""
    monkeypatch.setenv(outcomes.ENV, "true")
    if stopped == "a_record":
        _day_not_put_right(monkeypatch, lambda: morning.record(client, morning.seven))
    else:
        refused = morning.record(client, morning.seven, "refused")["completion"]["id"]
        _day_not_put_right(monkeypatch, lambda: client.portal.call(
            _correcting(morning.seven, refused, "done"), *_connection(morning)))
    assert morning.stands() == [GIVEN, TO_DO]
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.stands() == [GIVEN, FED]


def test_the_sweep_gives_a_feeding_the_status_that_its_corrected_record_says(client, morning, monkeypatch):
    """8:00 still reads as given, and its record now says that the horse refused it."""
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.eight)["completion"]["id"]

    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(outcomes, "_settle_status", stops)
        with pytest.raises(RuntimeError):
            client.portal.call(_correcting(morning.eight, recorded, "refused"), *_connection(morning))
    assert morning.stands()[1] == ("completed", None)
    assert _swept(client, AFTER_EIGHT) == [] and morning.stands()[1] == ("skipped", None)


def test_the_sweep_gives_a_feeding_the_status_that_its_record_says(client, morning, monkeypatch):
    """The horse refused 8:00. That record is stored, and the server stops before the feeding says so."""
    _stored_and_no_more(client, morning, monkeypatch, morning.eight, "refused")
    assert morning.stands()[1] == TO_DO
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.stands()[1] == ("skipped", None)


class _ReadsOnly:
    """The app's database, for a caller whose every read has to be in its own transaction, and who writes nothing."""
    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        collection, session = self.db[name], self.session

        class Reads:
            def __getattr__(self, method):
                assert method in {"find", "find_one"}, method

                def read(*args, **more):
                    assert more.get("session") is session, (name, method)
                    return getattr(collection, method)(*args, **more)
                return read
        return Reads()
    __getattr__ = __getitem__


def _unfinished(client, morning):
    """Whether a change of this instruction, saved at 6:55, would find a day of it half done."""
    async def go():
        from core.db import db as app_db
        async with await app_db.client.start_session() as session:
            return await fed.unfinished(
                _ReadsOnly(app_db, session), barn_id=BARN, session=session, now=BEFORE_SEVEN + timedelta(minutes=5),
                binding_id=morning.db.task_templates.find_one({})[w1.MARKER])
    return client.portal.call(go)


@pytest.mark.parametrize("stopped", ["a_record", "a_record_before_its_status", "a_withdrawal", "a_withdrawal_before_its_status",
                                     "a_correction"])
def test_a_day_is_unfinished_until_what_stopped_is_finished(client, morning, monkeypatch, stopped):
    monkeypatch.setenv(outcomes.ENV, "true")
    if stopped == "a_record":
        _day_not_put_right(monkeypatch, lambda: morning.record(client, morning.seven))
    elif stopped == "a_record_before_its_status":
        _stored_and_no_more(client, morning, monkeypatch, morning.seven)
    elif stopped == "a_correction":
        recorded = morning.record(client, morning.seven)["completion"]["id"]
        _day_not_put_right(monkeypatch, lambda: client.portal.call(
            _correcting(morning.seven, recorded, "refused"), *_connection(morning)))
    else:
        _withdrawal_stopped(client, morning, monkeypatch, "before_its_status" if "status" in stopped else "before_its_day")
    assert _unfinished(client, morning) is True
    assert _swept(client, BEFORE_IT_CLOSED) == []
    assert _unfinished(client, morning) is False


def _part_recorded_on_another_day(client, morning, monkeypatch):
    """Part of the 27th's 8:00 is recorded on the 26th, where a person had moved it, when the hay goes to 10:00: that plans
    nothing on the 26th. It is moved back."""
    monkeypatch.setenv(outcomes.ENV, "true")
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T18:00:00+00:00")
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {"status": "cancelled", "cancel_reason": change.CANCEL_REASON}})
    morning.record(client, theirs, "partial")
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
    _moved(morning, theirs, "2026-12-27T15:00:00+00:00")
    return theirs


def test_the_sweep_also_finishes_the_day_that_one_was_moved_from(client, morning, monkeypatch):
    """The server stops as that part is withdrawn, before the feeding says so."""
    theirs = _part_recorded_on_another_day(client, morning, monkeypatch)

    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(task_engine.TaskEngine, "_settle_after_void", stops)
        with pytest.raises(RuntimeError):
            morning.withdraw(client, theirs)
    assert morning.task(theirs)["status"] == outcomes.OPEN_STATUS
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.at(TEN)["status"] == "scheduled"
    assert _unfinished(client, morning) is False


def test_a_feeding_looked_at_as_a_miss_also_finishes_the_day_it_was_moved_from(client, morning, monkeypatch):
    """That part is withdrawn just after the sweep looked for what stopped, and the server stops before any day is put
    right. The window of the 27th's 8:00 has closed by then, and it gives way to that day's 10:00."""
    theirs = _part_recorded_on_another_day(client, morning, monkeypatch)
    _day_not_put_right(monkeypatch, lambda: morning.withdraw(client, theirs))

    async def too_early(*args, **which):
        return []
    monkeypatch.setattr(fed, "finish_stopped", too_early)
    assert _swept(client, "2026-12-28T12:00:00.000000Z") == [morning.at("2026-12-27T16:00:00.000000Z")["id"]]
    assert morning.task(theirs)["status"] == "cancelled" and morning.at(TEN)["status"] == "scheduled"
    assert _unfinished(client, morning) is False


def test_a_day_whose_records_were_written_whole_is_not_unfinished(client, morning, monkeypatch):
    """Else no change could be saved after one of them."""
    monkeypatch.setenv(outcomes.ENV, "true")
    assert _unfinished(client, morning) is False
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    assert _unfinished(client, morning) is False
    client.portal.call(_correcting(morning.seven, recorded, "refused"), *_connection(morning))
    assert _unfinished(client, morning) is False
    morning.withdraw(client, morning.seven)
    assert _unfinished(client, morning) is False


def _put(client, morning, task_id, when):
    """A person moves it, and confirms that another feeding is near."""
    got = client.patch(f"/api/tasks/{task_id}", headers=morning.headers,
                       json={"scheduled_at": when, "allow_schedule_conflict": True})
    assert got.status_code == 200, got.text


@pytest.mark.parametrize("since", ["nothing", "it_is_sent_again", "another_device_sends_it", "nobody_gives_it"])
def test_a_feeding_that_a_person_puts_back_on_a_day_already_given_stays_work(client, morning, since):
    """The 27th's 8:00 is moved to the 26th, the 27th's 7:00 is given from the old page, and 8:00 is put back on the 27th,
    at 2:30. Nothing stopped: it is not taken off by a sweep, or when that record is sent again or kept as a double, and holds
    no change."""
    old, theirs = morning.at(seven(27))["id"], morning.at(eight(27))["id"]
    _put(client, morning, theirs, "2026-12-26T16:30:00+00:00")
    morning.record(client, old)
    _put(client, morning, theirs, "2026-12-27T20:30:00+00:00")
    assert _unfinished(client, morning) is False
    if since == "it_is_sent_again":
        assert morning.record(client, old)["deduped"] is True
    if since == "another_device_sends_it":   # kept as the task engine keeps a double: voided, by nobody
        given = morning.db.task_completions.find_one({"task_id": old}, {"_id": 0, fed.SETTLED: 0})
        morning.db.task_completions.insert_one({**given, "id": "the-double", "client_completion_id": "another-device",
                                                "voided": True})
        assert _unfinished(client, morning) is False
    missed = _swept(client, "2026-12-28T12:00:00.000000Z" if since == "nobody_gives_it" else BEFORE_IT_CLOSED)
    now = morning.task(theirs)
    assert (now["status"], now.get("cancel_reason")) == ("scheduled", None)
    assert (theirs in missed) is (since == "nobody_gives_it")


def test_the_sweep_leaves_a_day_that_nothing_owes_as_a_person_left_it(client, morning, monkeypatch):
    """The 27th's 7:00 is given from the old page and its 8:00 put back on at 2:30 since. As the sweep runs, the 26th's 7:00
    is recorded, and its day is not put right yet: the 27th's own is missed all the same."""
    old, theirs = morning.at(seven(27))["id"], morning.at(eight(27))["id"]
    _put(client, morning, theirs, "2026-12-26T16:30:00+00:00")
    morning.record(client, old)
    _put(client, morning, theirs, "2026-12-27T20:30:00+00:00")
    finish = fed.finish_stopped

    async def then_one_is_recorded(db, **which):
        failed = await finish(db, **which)
        given = await db.task_completions.find_one({"task_id": old}, {"_id": 0, fed.SETTLED: 0})
        await db.task_completions.insert_one({**given, "id": "just-now", "task_id": morning.seven,
                                              "client_completion_id": "just-now"})
        return failed
    monkeypatch.setattr(fed, "finish_stopped", then_one_is_recorded)
    assert theirs in _swept(client, "2026-12-28T12:00:00.000000Z")
    assert morning.task(theirs)["status"] == "scheduled" and _unfinished(client, morning) is True


def test_a_feeding_that_a_person_moved_here_stays_work_after_a_change_gave_it_its_hay(client, morning):
    """The 25th's is on the 26th at 8:00 when the 26th's 7:00 is given from the old page. It stays, as a person put it
    there. So it does once a change has given it the new hay: the record of 7:00 was dealt with before that."""
    moved = morning.at(seven(25))["id"]
    _moved(morning, moved, "2026-12-26T14:00:00+00:00")
    morning.record(client, morning.seven)
    morning.change_again(minutes=8, local_time="08:00", hay_type="Clover", hay_lbs=3.5)
    assert (morning.task(moved)["status"], morning.task(moved)["payload"]["hay_type"]) == ("scheduled", "Clover")
    assert _unfinished(client, morning) is False
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.task(moved)["status"] == "scheduled"


def test_a_change_finishes_what_stopped_of_its_own_instruction_only(client, morning, monkeypatch):
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")

    async def finish(binding):
        from core.db import db as app_db
        return await fed.finish_stopped(app_db, tenant_id="default", now=BEFORE_SEVEN, barn_id=BARN, binding_id=binding)
    assert client.portal.call(finish, "another-instruction") == [] and morning.stands()[1] == FED
    own = morning.db.task_templates.find_one({})[w1.MARKER]
    assert client.portal.call(finish, own) == [] and morning.stands() == [REPLACED, TO_DO] and len(morning.voided()) == 1


def test_one_barn_that_cannot_be_read_stops_no_other(client, morning, monkeypatch):
    """Whichever is read first. The sweep still says that it failed."""
    eight_ = morning.db.tasks.find_one({"id": morning.eight})
    morning.db.tasks.insert_one({**eight_, "_id": "elsewhere", "id": "elsewhere", "barn_id": "another-barn"})
    read, barns = fed._stopped, []

    async def reads(db, here, feedings):
        barns.append(here["barn_id"])
        if len(barns) == 1:
            raise RuntimeError("it could not be read")
        return await read(db, here, feedings)
    monkeypatch.setattr(fed, "_stopped", reads)
    with pytest.raises(RuntimeError):
        _swept(client, BEFORE_IT_CLOSED)
    assert sorted(barns) == sorted([BARN, "another-barn"])


def test_one_day_that_cannot_be_put_right_stops_no_other(client, morning, monkeypatch):
    """The day before's feeding reads as given and no record says so. The sweep still says that it failed."""
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    before = morning.at(seven(25))["id"]
    morning.db.tasks.update_one({"id": before}, {"$set": {"status": "completed"}})
    settle_once, tried = fed._settle_once, []

    async def fails(db, scope, task_id, *rest):
        tried.append(task_id)
        if task_id == (before if tried[0] == before else morning.seven):   # the first of the two, whichever that is
            raise RuntimeError("the day could not be put right")
        return await settle_once(db, scope, task_id, *rest)
    monkeypatch.setattr(fed, "_settle_once", fails)
    with pytest.raises(RuntimeError):
        _swept(client, BEFORE_IT_CLOSED)
    assert {before, morning.seven} <= set(tried)


@pytest.mark.parametrize("module, step", [(fed, "finish_stopped"), (notices, "ask_again")], ids=["stopped", "reviews"])
def test_a_failed_read_of_every_barns_hay_stops_no_miss(client, morning, monkeypatch, module, step):
    """Both go before the rest of the sweep, which still says that it failed."""
    async def fails(*args, **more):
        raise RuntimeError("the read failed")
    with monkeypatch.context() as patched:
        patched.setattr(module, step, fails)
        with pytest.raises(RuntimeError):
            _swept(client, AFTER_EIGHT)
    assert [m["task_id"] for m in morning.db.care_misses.find({"scheduled_at": {"$gte": "2026-12-26"}})] == [morning.eight]


def test_a_person_sweeping_their_own_barn_asks_about_no_other_barns_hay(client, morning, monkeypatch):
    asked = []

    async def ask_again(db, *, barn_id=None):
        asked.append(barn_id)
    monkeypatch.setattr(notices, "ask_again", ask_again)
    _swept(client, AFTER_EIGHT, barn_id=BARN)
    _swept(client, AFTER_EIGHT)
    assert asked == [BARN, None]


def test_a_feeding_on_the_plan_whose_withdrawal_stopped_is_missed_too(client, morning, monkeypatch):
    """8:00 still reads as given, and the only record that says so is withdrawn."""
    morning.record(client, morning.eight)
    _withdrawn_and_no_more(client, morning, monkeypatch, morning.eight)
    assert morning.stands()[1] == ("completed", None)
    assert _swept(client, AFTER_EIGHT) == [morning.eight]
    assert morning.stands()[1] == TO_DO and len(morning.voided()) == 1


def test_a_person_sweeping_their_own_barn_finishes_nothing_in_another(client, morning, monkeypatch):
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    assert _swept(client, BEFORE_IT_CLOSED, barn_id="another-barn") == [] and morning.stands()[1] == FED
    assert _swept(client, BEFORE_IT_CLOSED, barn_id=BARN) == [] and morning.stands()[1] == TO_DO


@pytest.mark.parametrize("now, finished", [
    ("2026-12-24T13:00:00.000000Z", False), ("2026-12-24T13:00:00.000001Z", True),    # two days before the 7:00
    ("2027-01-02T13:00:00.000000Z", True), ("2027-01-02T13:00:00.000001Z", False)],   # a week after it
    ids=["further_ahead", "two_days_ahead", "a_week_ago", "longer_ago"])
def test_the_sweep_looks_a_week_back_and_two_days_ahead(client, morning, monkeypatch, now, finished):
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    _swept(client, now)
    assert morning.stands()[1] == (TO_DO if finished else FED) and len(morning.voided()) == finished


def test_a_day_too_long_ago_for_any_sweep_holds_no_change(client, morning, monkeypatch):
    """Else nothing would finish it, and no change could be saved."""
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    assert _unfinished(client, morning) is True
    for one in morning.db.tasks.find({"scheduled_at": {"$gte": "2026-12-26", "$lt": "2026-12-27"}}):
        long_ago = w1.stamp(w1.utc(one["scheduled_at"]) - timedelta(days=9))
        morning.db.tasks.update_one({"_id": one["_id"]}, {"$set": {"scheduled_at": long_ago}})
    assert _unfinished(client, morning) is False


def test_a_change_looks_at_every_day_ahead(client, morning, monkeypatch):
    """The 30th's 7:00 is recorded on the 26th by mistake, and the server stops as that is withdrawn. No sweep looks that
    far ahead yet; a change of its instruction finds it, and finishes it."""
    far, its_own = morning.at(seven(30))["id"], morning.at(eight(30))["id"]
    morning.record(client, far)
    _day_not_put_right(monkeypatch, lambda: morning.withdraw(client, far))
    _swept(client, BEFORE_IT_CLOSED)
    assert morning.task(its_own)["status"] == "cancelled" and _unfinished(client, morning) is True

    async def finish():
        from core.db import db as app_db
        return await fed.finish_stopped(app_db, tenant_id="default", now=BEFORE_SEVEN, barn_id=BARN,
                                        binding_id=morning.db.task_templates.find_one({})[w1.MARKER])
    assert client.portal.call(finish) == [] and morning.task(its_own)["status"] == "scheduled"
    assert _unfinished(client, morning) is False


def test_nothing_is_looked_for_where_no_hay_instruction_was_ever_saved(client, morning, monkeypatch):
    """The index that read needs comes with the switch, and tasks is a barn's largest collection."""
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    kept = list(morning.db.care_instruction_selections.find({}))
    morning.db.care_instruction_selections.delete_many({})
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.stands()[1] == FED
    morning.db.care_instruction_selections.insert_many(kept)
    assert _swept(client, BEFORE_IT_CLOSED) == [] and morning.stands()[1] == TO_DO


@pytest.mark.parametrize("given_again", ["by_the_same", "by_another"])
def test_the_sweep_leaves_a_withdrawal_that_was_finished_and_a_record_that_stands(client, morning, monkeypatch, given_again):
    """Nothing is written again: a hay change being saved then would find its instruction written, and be refused."""
    morning.record(client, morning.seven)
    morning.withdraw(client, morning.seven)
    if given_again == "by_another":   # one of the day before, moved to this morning and then replaced too
        other = morning.at(seven(25))["id"]
        morning.db.tasks.update_one({"id": other}, {"$set": {
            "scheduled_at": "2026-12-26T13:10:00+00:00", "status": "cancelled", "cancel_reason": change.CANCEL_REASON}})
        morning.record(client, other, key="given-after-all")
    else:
        morning.record(client, morning.seven, key="given-after-all")
    _swept(client, BEFORE_IT_CLOSED)   # the day before's is missed

    def stored():
        return [list(morning.db[name].find({}).sort("_id", 1)) for name in ("tasks", "task_templates", "task_events")]
    before = stored()
    assert _swept(client, BEFORE_IT_CLOSED) == [] and stored() == before
    assert morning.stands() == [GIVEN if given_again == "by_the_same" else REPLACED, FED]


def test_one_withdrawal_that_cannot_be_finished_stops_no_miss(client, morning, monkeypatch):
    """The sweep still says that it failed, and the next one finishes both."""
    other = {"id": "plain", "tenant_id": "default", "barn_id": BARN, "title": "Grain", "category": "feed",
             "status": "scheduled", "scheduled_at": "2026-12-26T14:30:00+00:00", "window_end": eight(DAY),
             "missed_at": None, "linked_horse_ids": [HORSE]}
    morning.db.tasks.insert_one(dict(other, _id="plain"))
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    _day_not_put_right(monkeypatch, lambda: _swept(client, AFTER_EIGHT))
    assert [m["task_id"] for m in morning.db.care_misses.find({})] == ["plain"]
    assert sorted(_swept(client, AFTER_EIGHT)) == sorted(["plain", morning.eight])


def test_a_feeding_that_cannot_be_put_right_stops_no_other_tasks_miss(client, morning, monkeypatch):
    """The sweep goes over every barn. It still says that it failed, as with any claim that does."""
    other = {"id": "plain", "tenant_id": "default", "barn_id": BARN, "title": "Grain", "category": "feed",
             "status": "scheduled", "scheduled_at": "2026-12-26T14:30:00+00:00", "window_end": eight(DAY),
             "missed_at": None, "linked_horse_ids": [HORSE]}
    morning.db.tasks.insert_one(dict(other, _id="plain"))
    _day_not_put_right(monkeypatch, lambda: morning.record(client, morning.seven))
    assert morning.stands() == [GIVEN, TO_DO]
    _day_not_put_right(monkeypatch, lambda: _swept(client, AFTER_EIGHT))
    assert [m["task_id"] for m in morning.db.care_misses.find({})] == ["plain"]
    assert _swept(client, AFTER_EIGHT) == ["plain"] and morning.stands() == [GIVEN, FED]   # and then the day is put right


def test_one_already_open_when_the_change_was_saved_stays_as_it_was(client, morning):
    """Its window opened at 7:30, the hay changes at 7:35 and its record is withdrawn after that."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=45, local_time="09:00", hay_type="Orchard", hay_lbs=1.5)
    before = morning.task(morning.eight)
    morning.withdraw(client, morning.eight)
    after = morning.task(morning.eight)
    assert after["status"] in fed.WAITING and after["payload"] == before["payload"]
    assert set(morning.today(client)) == {morning.eight}


def test_one_moved_later_that_day_comes_back_with_the_hay_of_the_time_it_stands_at(client, morning):
    """A person moves 8:00 to 10:00, and the hay changes from 8:30 on: 8:00 is still that day's planned time."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.record(client, morning.seven)
    morning.change_again(local_time="08:00", hay_type="Orchard", hay_lbs=1.5, effective_from="2026-12-26T14:30:00.000000Z")
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO]
    assert morning.task(morning.eight)["payload"] == morning.at(eight(27))["payload"]
    assert morning.task(morning.eight)["scheduled_at"] == "2026-12-26T16:00:00+00:00"


@pytest.mark.parametrize("outcome", ["done", "partial"])
@pytest.mark.parametrize("asks", [{"local_time": "09:00", "hay_type": "Orchard", "hay_lbs": 1.5}, {"ends": True}],
                         ids=["a_change", "an_end"])
def test_a_moved_feeding_that_was_given_stays_as_given_whatever_the_instruction_does_next(
        client, morning, monkeypatch, asks, outcome):
    """A person moves 8:00 to 10:00 and records it. Its planned time then goes: it keeps its record and its own hay,
    its day gets no other, and the 7:00 one recorded as well takes nothing off."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {
        "scheduled_at": "2026-12-26T16:00:00+00:00", "window_start": "2026-12-26T15:30:00+00:00"}})
    morning.record(client, morning.eight, outcome)
    given, day = morning.task(morning.eight), {"scheduled_at": {"$regex": "^2026-12-26"}}
    assert given["status"] == {"done": "completed", "partial": outcomes.OPEN_STATUS}[outcome]
    feedings = morning.db.tasks.count_documents(day)
    morning.change_again(**asks)
    assert morning.task(morning.eight) == given and morning.db.tasks.count_documents(day) == feedings
    morning.record(client, morning.seven, key="from-the-old-page")
    assert morning.task(morning.eight) == given and morning.stands()[0] == GIVEN
    assert morning.db.tasks.count_documents(day) == feedings


@pytest.mark.parametrize("recorded", ["eight", "seven"], ids=["it_was_given_ahead", "it_was_stood_down"])
def test_the_first_save_that_took_its_time_is_the_one_that_counts_however_they_are_read(client, morning, recorded):
    """8:00 is not work: it is recorded ahead, or 7:00 was given. A change before its window opened took its time, and
    another followed at 7:35."""
    recorded = getattr(morning, recorded)
    morning.record(client, recorded)
    morning.change_again(minutes=5, local_time="09:00")
    morning.change_again(minutes=45, local_time="10:00")
    proofs = sorted(morning.db.care_assignment_proofs.find({}), key=lambda p: p["created_at"], reverse=True)
    for proof in proofs:
        morning.db.care_assignment_proofs.replace_one({"_id": proof["_id"]}, {**proof, "result": {}})
    for n, proof in enumerate(proofs):
        morning.db.care_assignment_proofs.insert_one({**proof, "_id": f"latest-first-{n}", "id": f"latest-first-{n}"})
    morning.withdraw(client, recorded)
    assert morning.stands()[1] == REPLACED
    assert set(morning.today(client)) == {morning.at("2026-12-26T16:00:00.000000Z")["id"]}


def test_what_staff_wrote_on_it_is_there_when_it_comes_back(client, morning):
    """Its version is still the one in force, so nothing of it is written again."""
    payload = {**morning.task(morning.eight)["payload"], "instructions": "Soak for ten minutes"}
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {"payload": payload}})
    morning.record(client, morning.seven)
    morning.withdraw(client, morning.seven)
    assert morning.stands()[1] == TO_DO and morning.task(morning.eight)["payload"] == payload


def test_one_whose_record_stands_is_never_replaced(client, morning, monkeypatch):
    """It still reads as work, but the horse had it: a resend after the change must not plan another."""
    early = morning.at(eight(27))["id"]
    _stored_and_no_more(client, morning, monkeypatch, early)
    morning.change_again(local_time="09:00", hay_type="Orchard", hay_lbs=1.5, effective_from="2026-12-27T06:00:00.000000Z")
    before = {t["id"]: t for t in morning.db.tasks.find({})}
    assert morning.record(client, early)["deduped"] is True
    after = {t["id"]: t for t in morning.db.tasks.find({})}
    assert after.pop(early)["status"] == "completed" and before.pop(early)["status"] == "scheduled" and after == before


def test_one_recorded_after_it_was_stood_down_keeps_its_record(client, morning):
    morning.record(client, morning.seven)
    morning.record(client, morning.eight, key="at-eight")
    assert morning.stands() == [GIVEN, ("completed", change.FED_REASON)]
    morning.withdraw(client, morning.eight)
    assert morning.stands() == [GIVEN, FED]   # the horse still had its hay at seven


@pytest.mark.parametrize("asks", [{"local_time": "09:00"}, {"local_time": "08:00", "hay_type": "Orchard", "hay_lbs": 1.5}],
                         ids=["another_time", "other_hay"])
def test_one_stood_down_as_its_own_record_was_withdrawn_is_what_a_change_before_that_made_of_it(client, morning, asks):
    """8:00 is recorded ahead, so a change leaves it. Then 7:00 is recorded too, and both records were mistakes."""
    morning.record(client, morning.eight, key="at-eight")
    morning.change_again(**asks)
    morning.record(client, morning.seven)
    morning.withdraw(client, morning.eight)
    assert morning.stands() == [GIVEN, FED]
    morning.withdraw(client, morning.seven)
    if "hay_type" in asks:
        assert set(morning.today(client)) == {morning.eight} and morning.task(morning.eight)["payload"]["hay_type"] == "Orchard"
    else:
        assert morning.stands()[1] == REPLACED
        assert set(morning.today(client)) == {morning.at("2026-12-26T15:00:00.000000Z")["id"]}


@pytest.mark.parametrize("also_seven", [False, True], ids=["by_itself", "with_seven_recorded_too"])
def test_one_an_end_left_open_has_the_hay_of_the_last_change_before_it(client, morning, also_seven):
    """8:00 is recorded ahead, so a change of hay leaves it. The instruction ends at 7:35, when it is open. That record
    was a mistake, and so was one of 7:00 made after that."""
    morning.record(client, morning.eight, key="at-eight")
    morning.change_again(local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    morning.change_again(minutes=45, ends=True)
    if also_seven:
        morning.record(client, morning.seven)
    morning.withdraw(client, morning.eight)
    if also_seven:
        assert morning.stands() == [GIVEN, FED]
        morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {morning.eight} and morning.task(morning.eight)["payload"]["hay_type"] == "Orchard"


@pytest.mark.parametrize("still_here", [True, False], ids=["still_here", "account_ended"])
def test_its_note_and_its_person_are_there_when_it_comes_back(client, morning, still_here):
    kept = {"notes": "Soak it first", "assignee_user_id": "groom-1"}
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": kept})
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED]
    if not still_here:
        morning.db.users.update_one({"id": "groom-1"}, {"$set": {"account_status": "suspended"}})
    morning.withdraw(client, morning.seven)
    back = morning.task(morning.eight)
    assert (back["status"], back["notes"]) == ("scheduled", kept["notes"])
    assert back["assignee_user_id"] == ("groom-1" if still_here else None)


def test_it_comes_back_to_the_horse_its_template_is_on(client, morning):
    """A merge between the record and its withdrawal moved the template, and left what was cancelled by then."""
    morning.record(client, morning.seven)
    morning.db.horses.insert_one({**HORSE_ROW, "_id": "h2", "id": "horse-2"})
    morning.db.task_templates.update_one({}, {"$set": {"feed_horse_id": "horse-2", "linked_horse_ids": ["horse-2"]}})
    assert morning.task(morning.eight)["linked_horse_ids"] == [HORSE]
    morning.withdraw(client, morning.seven)
    assert morning.stands()[1] == TO_DO and morning.task(morning.eight)["linked_horse_ids"] == ["horse-2"]


def test_it_stays_off_when_the_instruction_was_ended_meanwhile(client, morning):
    morning.record(client, morning.seven)
    morning.change_again(minutes=30, ends=True)   # at 7:20
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, ENDED]   # and says why: that day's hay was not given after all


# ---------------------------------------------------------------- each change as it would have found the day

def _moved(morning, task_id, when, closes=None):
    morning.db.tasks.update_one({"id": task_id}, {"$set": {
        "scheduled_at": when, "window_start": w1.stamp(w1.utc(when) - timedelta(minutes=30)),
        "window_end": closes or w1.stamp(w1.utc(when) + timedelta(minutes=120))}})   # as a move writes them


@pytest.mark.parametrize("minutes", [5, 45], ids=["before_it_opened", "while_it_was_open"])
def test_one_refused_while_it_was_stood_down_is_the_days_own_once_the_mistake_is_withdrawn(client, morning, minutes):
    """A change leaves one that was refused, and plans nothing beside it. If that record is withdrawn as well, it is what
    the change would have made of it."""
    was = morning.task(morning.eight)["payload"]
    morning.record(client, morning.seven)
    morning.record(client, morning.eight, "refused", key="at-eight")
    morning.change_again(minutes=minutes, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, ("skipped", None)]
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
    morning.withdraw(client, morning.eight)
    if minutes == 45:
        assert set(morning.today(client)) == {morning.eight} and morning.task(morning.eight)["payload"] == was
    else:
        assert morning.stands()[1] == REPLACED and set(morning.today(client)) == {morning.at(TEN)["id"]}


def test_one_refused_after_a_change_that_took_its_place_leaves_the_new_one_as_work(client, morning):
    morning.record(client, morning.seven)
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.record(client, morning.eight, "refused", key="at-eight")
    morning.withdraw(client, morning.seven)
    ten = morning.at(TEN)
    assert morning.stands()[1] == ("skipped", change.CANCEL_REASON) and ten["status"] == "scheduled"
    morning.withdraw(client, morning.eight)
    assert morning.stands()[1] == REPLACED and set(morning.today(client)) == {ten["id"]}


def test_one_a_change_took_off_does_not_come_back_beside_one_a_person_moved_there(client, morning):
    """8:20 today is another day's feeding, moved here after 10:00 had taken the place of 8:00. Without the mistake today
    has both, as here once it is withdrawn."""
    morning.record(client, morning.seven)
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    moved = morning.at("2026-12-27T16:00:00.000000Z")["id"]
    _moved(morning, moved, "2026-12-26T14:20:00+00:00")
    morning.withdraw(client, morning.seven)
    ten = morning.at("2026-12-26T16:00:00.000000Z")["id"]
    assert set(morning.today(client)) == {moved, ten} and morning.stands()[1] == REPLACED
    morning.change_again(minutes=65, local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    before = set(morning.today(client)) - {morning.seven}
    morning.record(client, morning.seven, "refused", key="once-more")
    assert set(morning.today(client)) - {morning.seven} == before == {moved}


def test_one_a_person_moved_gives_way_to_another_moved_to_its_own_time(client, morning):
    """Today's 8:00 is at 10:00 and tomorrow's is at 8:00 today, so a change at 8:05 takes off the one at 10:00."""
    _moved(morning, morning.eight, "2026-12-26T16:00:00+00:00")
    morning.record(client, morning.seven)
    there = morning.at(eight(27))["id"]
    _moved(morning, there, "2026-12-26T14:00:00+00:00")
    morning.change_again(minutes=75, local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {there} and morning.stands()[1] == REPLACED


@pytest.mark.parametrize("then", ["08:00", "10:00"], ids=["other_hay", "another_time"])
@pytest.mark.parametrize("recorded", ["seven", "eight"], ids=["it_was_stood_down", "it_was_given_ahead"])
def test_it_has_the_hay_of_the_last_change_saved_before_it_opened(client, morning, recorded, then):
    """The change at 6:55 would have given 8:00 its hay. The one at 7:35 would have found it open, and left it."""
    recorded = getattr(morning, recorded)
    morning.record(client, recorded)
    morning.change_again(minutes=5, local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    morning.change_again(minutes=45, local_time=then, hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, recorded)
    assert set(morning.today(client)) == {morning.eight}
    assert morning.task(morning.eight)["payload"]["hay_type"] == "Orchard"


def test_nothing_comes_back_when_the_feeding_that_took_its_place_would_have_been_ended(client, morning):
    """8:00 would have given way to 10:00, and the end, at 8:05, would have taken that off."""
    morning.record(client, morning.seven)
    morning.change_again(minutes=3, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=75, ends=True)
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, REPLACED] and morning.today(client) == {}


@pytest.mark.parametrize("again", ["refused", "given_by_mistake"])
@pytest.mark.parametrize("left", ["already_open", "taken"])
def test_a_day_a_person_moved_the_hay_away_from_gets_no_other(client, morning, left, again):
    """The change to 10:00 planned nothing today: 8:00 was open, or it took one that stood at that time. A person then
    moves that one to tomorrow. Nothing had been recorded, so no record is why today has no other."""
    if left == "already_open":
        away = morning.eight
        morning.change_again(minutes=45, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    else:
        away = _taken(morning)
    _moved(morning, away, "2026-12-27T18:00:00+00:00")
    morning.record(client, morning.seven, "refused" if again == "refused" else "done")
    if again != "refused":
        morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) - {morning.seven} == set()
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0


def test_one_given_in_part_while_it_was_stood_down_keeps_its_hay(client, morning, monkeypatch):
    """A change leaves one somebody has started."""
    monkeypatch.setenv(outcomes.ENV, "true")
    was = morning.task(morning.eight)["payload"]
    morning.record(client, morning.seven)
    morning.record(client, morning.eight, "partial", key="at-eight")
    morning.change_again(local_time="08:00", hay_type="Orchard", hay_lbs=1.5)
    morning.withdraw(client, morning.seven)
    row = morning.task(morning.eight)
    assert (row["status"], row.get("cancel_reason"), row["payload"]) == (outcomes.OPEN_STATUS, None, was)


def test_one_recorded_where_a_person_moved_it_is_off_once_its_instruction_ended_before_then(client, morning):
    _moved(morning, morning.eight, "2026-12-26T17:00:00+00:00")
    morning.record(client, morning.eight)
    morning.change_again(ends=True, effective_from="2026-12-26T15:30:00.000000Z")
    morning.withdraw(client, morning.eight)
    assert morning.stands()[1] == ENDED and morning.today(client) == {}


@pytest.mark.parametrize("then", ["withdrawn", "refused", "partial"])
def test_a_day_a_change_passed_over_for_one_that_was_not_given_gets_that_changes_feeding(client, morning, monkeypatch, then):
    """Today's 8:00 is on the 27th, where a person moved it, so nothing is stood down when 7:00 is recorded. The change
    to 10:00 plans nothing today because of that record."""
    monkeypatch.setenv(outcomes.ENV, "true")
    _moved(morning, morning.eight, "2026-12-27T17:00:00+00:00")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
    if then == "withdrawn":
        morning.withdraw(client, morning.seven)
    else:
        corrected(client, morning.db, morning.seven, recorded, then)
    ten = morning.at(TEN)
    assert (ten["status"], ten["payload"]["hay_type"]) == ("scheduled", "Brome")


def test_a_day_whose_own_feeding_was_given_gets_no_other_when_the_mistake_is_withdrawn(client, morning):
    """7:00 is recorded by mistake, the hay goes to 10:00, and 8:00, stood down by then, is given."""
    morning.record(client, morning.seven)
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.record(client, morning.eight, key="at-eight")
    morning.withdraw(client, morning.seven)
    assert morning.today(client) == {morning.eight: "completed"}
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
    morning.withdraw(client, morning.eight)
    assert set(morning.today(client)) == {morning.at(TEN)["id"]}


def test_a_day_two_mistakes_kept_a_change_from_gets_its_feeding_with_the_last(client, morning):
    """The 27th's 8:00 is at 10:00 today and recorded, so the change to 9:00 plans nothing today. Then today's 8:00 is
    recorded too. Neither was given: the first withdrawal takes the 27th's off, and the second plans 9:00."""
    moved = morning.at(eight(27))["id"]
    _moved(morning, moved, TEN)
    morning.record(client, moved)
    morning.change_again(local_time="09:00", hay_type="Brome", hay_lbs=2.5)
    morning.record(client, morning.eight, key="at-eight")
    morning.withdraw(client, moved)
    assert morning.today(client) == {morning.eight: "completed"}
    morning.withdraw(client, morning.eight)
    nine = morning.at("2026-12-26T15:00:00.000000Z")
    assert set(morning.today(client)) == {nine["id"]} and nine["payload"]["hay_type"] == "Brome"


def test_nothing_is_made_twice_of_a_feeding_a_person_moved_far_away(client, morning):
    """Today's 8:00 is on the 31st, where a person moved it. The hay is changed while 7:00 is recorded by mistake: its
    own feeding is there still, so this day gets no other with its id."""
    _moved(morning, morning.eight, "2026-12-31T17:00:00+00:00")
    morning.record(client, morning.seven)
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.seven)
    assert morning.today(client) == {} and morning.db.tasks.count_documents({"id": morning.eight}) == 1
    assert morning.task(morning.eight)["scheduled_at"] == "2026-12-31T17:00:00+00:00"


def test_a_day_is_put_right_once_for_each_change(client, morning):
    """8:00 is open when the hay goes to 10:00, and comes back as it was. A person then moves it to tomorrow. Another
    record of 7:00 doesn't have that change plan today over again."""
    tomorrows = morning.at(eight(27))["id"]
    morning.record(client, morning.seven)
    morning.record(client, tomorrows, key="a-day-early")
    morning.change_again(minutes=45, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.seven)
    morning.withdraw(client, tomorrows)
    assert set(morning.today(client)) == {morning.eight}
    assert morning.db.task_templates.find_one({})[fed.PUT_RIGHT] == dict.fromkeys(
        ["2026-12-26", morning.seven, morning.eight, "2026-12-27", tomorrows], w1.stamp(BEFORE_SEVEN + timedelta(minutes=45)))
    _moved(morning, morning.eight, "2026-12-27T17:00:00+00:00")
    morning.record(client, morning.seven, "refused", key="once-more")
    assert set(morning.today(client)) - {morning.seven} == set()
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0


ASKS = pytest.mark.parametrize("asks", [{"ends": True}, {"local_time": "09:00", "hay_type": "Brome", "hay_lbs": 2.5}],
                               ids=["an_end", "a_change"])


@pytest.mark.parametrize("then", ["another_is_refused", "the_sweep"])
@ASKS
def test_one_a_person_moves_once_the_day_is_put_right_stays_there(client, morning, asks, then):
    """8:00 is open and recorded by mistake when the hay changes. Withdrawn, it is as that change leaves an open one, and
    nothing about it has to be written. A person then moves it to noon. That change has no second say in it."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=45, **asks)
    morning.withdraw(client, morning.eight)
    _moved(morning, morning.eight, "2026-12-26T18:00:00+00:00", "2026-12-26T19:00:00.000000Z")
    if then == "the_sweep":
        assert _swept(client, "2026-12-26T21:00:00.000000Z") == [morning.eight]
    else:
        morning.record(client, morning.seven, "refused", key="once-more")
    eight_ = morning.task(morning.eight)
    assert (eight_["status"], eight_["payload"]["hay_type"], eight_["scheduled_at"][:16]) == (
        "scheduled", "Alfalfa", "2026-12-26T18:00")
    assert set(morning.today(client)) - {morning.seven} == {morning.eight}


@pytest.mark.parametrize("to", ["2026-12-26T18:00:00+00:00", "2026-12-27T18:00:00+00:00"], ids=["that_day", "the_next"])
@ASKS
def test_one_a_person_moves_while_a_mistake_stands_stays_there_too(client, morning, monkeypatch, asks, to):
    """8:00 is open and a part of it recorded by mistake when the hay changes, and a person moves it before that record
    is withdrawn. The change found it at 8:00, and open."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, "partial")
    morning.change_again(minutes=45, **asks)
    _moved(morning, morning.eight, to)
    morning.withdraw(client, morning.eight)
    eight_ = morning.task(morning.eight)
    assert (eight_["status"], eight_["payload"]["hay_type"], eight_["scheduled_at"]) == ("scheduled", "Alfalfa", to)


def test_a_day_a_feeding_was_planned_for_again_is_not_given_the_one_before(client, morning):
    """Today's 8:00 is on the 27th, and 7:00 is recorded by mistake while the hay goes to 10:00 and then to 11:00.
    Withdrawn, today gets 11:00, which a person moves to the 27th. Refusing 7:00 plans no 10:00 instead."""
    _moved(morning, morning.eight, "2026-12-27T17:00:00+00:00")
    morning.record(client, morning.seven)
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=10, local_time="11:00", hay_type="Clover", hay_lbs=2)
    morning.withdraw(client, morning.seven)
    eleven = morning.at("2026-12-26T17:00:00.000000Z")["id"]
    _moved(morning, eleven, "2026-12-27T21:00:00+00:00")
    morning.record(client, morning.seven, "refused", key="once-more")
    assert set(morning.today(client)) - {morning.seven} == set() and morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0


def test_one_that_is_on_the_plan_again_and_moved_since_keeps_its_hay(client, morning):
    """7:00 is recorded by mistake, and the hay goes to 7:00 and, once that has gone by, to 8:00. Withdrawn, today has the
    7:00 of the first. A person moves it to the afternoon, and refusing 8:00 doesn't have the second plan it over."""
    morning.record(client, morning.seven)
    morning.change_again(minutes=10, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=180, local_time="08:00", hay_type="Clover", hay_lbs=2)
    morning.withdraw(client, morning.seven)
    assert (morning.task(morning.seven)["status"], morning.task(morning.seven)["payload"]["hay_type"]) == ("scheduled", "Brome")
    _moved(morning, morning.seven, "2026-12-26T19:00:00+00:00")
    morning.record(client, morning.eight, "refused", key="once-more")
    assert (morning.task(morning.seven)["status"], morning.task(morning.seven)["payload"]["hay_type"]) == ("scheduled", "Brome")


@pytest.mark.parametrize("mistake,time,minutes,hay", [
    ("eight", "08:00", 5, "Brome"), ("seven", "07:00", 5, "Brome"), ("eight", "08:00", 42, "Alfalfa")],
    ids=["on_the_plan", "off_it", "open_already"])
def test_a_change_that_left_one_put_right_before_it_is_not_asked_about_it_later(client, morning, mistake, time, minutes, hay):
    """One is recorded by mistake, the hay changes at its time, and the record is withdrawn. The next change finds it
    open and leaves it, and a person moves it to noon. No record kept that change from it."""
    its, other = getattr(morning, mistake), {"eight": morning.seven, "seven": morning.eight}[mistake]
    morning.record(client, its)
    morning.change_again(minutes=minutes, local_time=time, hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, its)
    morning.change_again(minutes=45, local_time="10:00", hay_type="Clover", hay_lbs=2)
    _moved(morning, its, "2026-12-26T18:00:00+00:00")
    morning.record(client, other, "refused", key="once-more")
    assert (morning.task(its)["status"], morning.task(its)["payload"]["hay_type"]) == ("scheduled", hay)


@pytest.mark.parametrize("next_hour", ["11:00", "10:00"], ids=["at_none_of_its_times", "at_one_of_its_times"])
def test_nor_about_another_days_while_today_was_given(client, morning, next_hour):
    """The 27th's 8:00 is at 10:00 today, open and recorded by mistake when the hay changes. 7:00 was given today. The next
    change finds it open, and leaves it."""
    moved = morning.at(eight(27))["id"]
    _moved(morning, moved, TEN)
    morning.record(client, morning.seven)
    morning.record(client, moved, key="at-ten")
    morning.change_again(minutes=175, local_time="09:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, moved)
    morning.change_again(minutes=180, local_time=next_hour, hay_type="Clover", hay_lbs=2)
    _moved(morning, moved, "2026-12-26T19:00:00+00:00")
    morning.record(client, morning.eight, "refused", key="once-more")
    assert (morning.task(moved)["status"], morning.task(moved)["payload"]["hay_type"]) == ("scheduled", "Alfalfa")


def test_the_same_mistake_made_and_withdrawn_twice_leaves_the_day_as_once_does(client, morning):
    """8:00 is given by mistake, and the hay goes to 9:00, open from 5:00, and then to 8:00. With that withdrawn, today has
    the 9:00 that the last change would have found open. It has only that one after the same mistake once more."""
    morning.record(client, morning.eight)
    morning.change_again(local_time="09:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=240)
    morning.change_again(minutes=8, local_time="08:00", hay_type="Clover", hay_lbs=2)
    morning.withdraw(client, morning.eight)
    nine = morning.at("2026-12-26T15:00:00.000000Z")
    assert set(morning.today(client)) == {nine["id"]} and nine["payload"]["hay_type"] == "Brome"
    morning.record(client, morning.eight, key="once-more")
    morning.withdraw(client, morning.eight)
    assert set(morning.today(client)) == {nine["id"]}


def test_one_a_change_left_open_is_still_the_only_one_after_the_next(client, morning):
    """8:00 is given by mistake and open when the hay goes to 11:00 and then to noon, so it stays with its hay once that is
    withdrawn. The next change, to 10:00, finds it open and plans nothing. Nor does it once 7:00, off the plan, is refused."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=42, local_time="11:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=44, local_time="12:00", hay_type="Timothy", hay_lbs=2.5)
    morning.withdraw(client, morning.eight)
    morning.change_again(minutes=75, local_time="10:00", hay_type="Clover", hay_lbs=2)
    assert set(morning.today(client)) == {morning.eight} and morning.task(morning.eight)["payload"]["hay_type"] == "Alfalfa"
    morning.record(client, morning.seven, "refused", key="once-more")
    assert {one for one, status in morning.today(client).items() if status != "skipped"} == {morning.eight}
    assert morning.task(morning.eight)["payload"]["hay_type"] == "Alfalfa"


def test_a_change_waits_on_while_a_part_of_one_off_the_plan_stands_as_given(client, morning, monkeypatch):
    """The hay goes to 10:00. 8:00, off the plan, is recorded as given, and corrected to a part once the hay had gone to 8:00
    and then to 9:00. When that part is withdrawn too, today has what the last change planned: the hay of 9:00."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.change_again(local_time="10:00", hay_type="Orchard", hay_lbs=2.5, window_minutes_before=60)
    recorded = morning.record(client, morning.eight)["completion"]["id"]
    morning.change_again(minutes=10, local_time="08:00", hay_type="Orchard", hay_lbs=2.5, window_minutes_before=0)
    morning.change_again(minutes=13, local_time="09:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    client.portal.call(_correcting(morning.eight, recorded, "partial"), *_connection(morning))
    morning.withdraw(client, morning.eight)
    nine = morning.at("2026-12-26T15:00:00.000000Z")
    assert set(morning.today(client)) == {nine["id"]} and nine["payload"]["hay_type"] == "Clover"


@pytest.mark.parametrize("then", [{"ends": True}, {"local_time": "10:00", "hay_type": "Clover", "hay_lbs": 2}],
                         ids=["it_ends", "it_goes_to_ten"])
@pytest.mark.parametrize("outcome", ["partial", "refused"])
def test_one_the_next_change_would_have_found_open_stays_also_after_a_correction(client, morning, monkeypatch, outcome, then):
    """7:00, off the plan, is given by mistake. At 6:55 the hay changes to Brome at 7:00, open from 6:30, and once more at
    6:58. That one would have found the Brome open and left it. The record is corrected first, and only then withdrawn."""
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=8, **then)
    client.portal.call(_correcting(morning.seven, recorded, outcome), *_connection(morning))
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {morning.seven} and morning.task(morning.seven)["payload"]["hay_type"] == "Brome"


def test_one_the_next_change_would_have_found_not_open_yet_goes_also_after_a_correction(client, morning, monkeypatch):
    """The other way round. At 7:42 the old hay of 8:00 was open, from 7:30. The Brome it would have had by then was not."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.change_again(local_time="10:00", hay_type="Orchard", hay_lbs=2.5, window_minutes_before=60)
    recorded = morning.record(client, morning.eight)["completion"]["id"]
    morning.change_again(minutes=10, local_time="08:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=0)
    morning.change_again(minutes=52, local_time="09:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    client.portal.call(_correcting(morning.eight, recorded, "partial"), *_connection(morning))
    morning.withdraw(client, morning.eight)
    nine = morning.at("2026-12-26T15:00:00.000000Z")
    assert set(morning.today(client)) == {nine["id"]} and nine["payload"]["hay_type"] == "Clover"


@pytest.mark.parametrize("moves", [["14:30"], ["14:30", "14:00"]], ids=["away", "away_and_back"])
def test_where_a_person_moves_it_after_the_correction_does_not_say_whether_it_was_open(client, morning, monkeypatch, moves):
    """8:00 would have had the Brome, open from 6:00, when the hay went to 9:00 at 7:03. A move opens it half an hour before."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.change_again(local_time="10:00", hay_type="Orchard", hay_lbs=2.5, window_minutes_before=60)
    recorded = morning.record(client, morning.eight)["completion"]["id"]
    morning.change_again(minutes=10, local_time="08:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    morning.change_again(minutes=13, local_time="09:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    client.portal.call(_correcting(morning.eight, recorded, "partial"), *_connection(morning))
    for to in moves:
        _moved(morning, morning.eight, f"2026-12-26T{to}:00+00:00")
    morning.withdraw(client, morning.eight)
    assert set(morning.today(client)) == {morning.eight} and morning.task(morning.eight)["payload"]["hay_type"] == "Brome"


def test_one_a_person_moved_before_it_was_recorded_opens_when_that_move_says(client, morning):
    """The hay goes to Brome at 8:00, open from 6:00. It is moved to 8:30, open from 8:00, and recorded by mistake. At 7:03
    the hay goes to 9:00: that would have found it not open yet."""
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    _moved(morning, morning.eight, "2026-12-26T14:30:00+00:00")
    morning.record(client, morning.eight)
    morning.change_again(minutes=13, local_time="09:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    morning.withdraw(client, morning.eight)
    nine = morning.at("2026-12-26T15:00:00.000000Z")
    assert set(morning.today(client)) == {nine["id"]} and nine["payload"]["hay_type"] == "Clover"


@pytest.mark.parametrize("moved", [False, True], ids=["where_it_was", "moved_between_the_changes"])
def test_the_second_of_two_mistakes_withdrawn_leaves_what_the_last_change_would_have(client, morning, monkeypatch, moved):
    """7:00 is given by mistake when the hay changes to Brome at 8:00, open from 6:00. 8:00 is refused by mistake too, and
    the hay goes to 9:00. That would have found the Brome open, or, moved to 8:30 before, not open until 8:00."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.seven)
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    morning.record(client, morning.eight, "refused", key="refused-it")
    if moved:
        there = client.patch(f"/api/tasks/{morning.eight}", headers=morning.headers, json={
            "scheduled_at": "2026-12-26T14:30:00+00:00"})
        assert there.status_code == 200, there.text[:300]
    morning.change_again(minutes=8, local_time="09:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    morning.withdraw(client, morning.seven)
    morning.withdraw(client, morning.eight)
    stays = morning.at("2026-12-26T15:00:00.000000Z") if moved else morning.task(morning.eight)
    assert set(morning.today(client)) == {stays["id"]} and stays["payload"]["hay_type"] == ("Clover" if moved else "Brome")


@pytest.mark.parametrize("ends", [False, True], ids=["it_goes_to_ten", "it_ends"])
@pytest.mark.parametrize("outcome", ["refused", "partial"])
def test_one_off_the_plan_with_a_record_of_its_own_waits_on_too_once_it_is_back(client, morning, monkeypatch, outcome, ends):
    """8:00 is given by mistake, and 7:00, off the plan, is refused by mistake. The hay goes to 7:00, open from then, and
    at 6:58 to 10:00. Once 8:00 is withdrawn 7:00 is back, still refused. Once that is too, the last change has its say."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight)
    morning.record(client, morning.seven, outcome, key="by-mistake")
    morning.change_again(local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=0)
    morning.change_again(minutes=8, **({"ends": True} if ends else {"local_time": "10:00", "hay_type": "Clover", "hay_lbs": 2}))
    morning.withdraw(client, morning.eight)
    assert morning.task(morning.seven)["payload"]["hay_type"] == "Brome" and set(morning.today(client)) <= {morning.seven}
    morning.withdraw(client, morning.seven)
    assert [morning.task(one)["payload"]["hay_type"] for one in morning.today(client)] == ([] if ends else ["Clover"])


NINE = "2026-12-26T15:00:00.000000Z"


def _hay(morning, task_id):
    now = morning.task(task_id)
    return now["status"], now.get("cancel_reason"), now["payload"]["hay_type"]


def test_one_off_the_plan_and_moved_to_another_day_since_leaves_the_day_its_hay(client, morning):
    """8:00 is given by mistake, and 7:00, off the plan, is refused. The hay goes to 7:00, and a person then moves that
    7:00 to the 27th. Once 8:00 is withdrawn it is the 26th's again, with the new hay: 7:00 is no feeding of that day."""
    morning.record(client, morning.eight)
    morning.record(client, morning.seven, "refused", key="at-seven")
    morning.change_again(local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.seven, "2026-12-27T15:15:00+00:00")
    morning.withdraw(client, morning.eight)
    assert _hay(morning, morning.eight) == ("scheduled", None, "Brome")


def test_one_refused_since_a_change_is_as_that_change_would_have_found_it(client, morning):
    """8:00 is given by mistake when the hay goes to 7:00. Then 7:00 is refused, and moved to 7:30. That change found no
    record on it, so once 8:00 is withdrawn 7:00 is that day's own, and refused: nothing is to give beside it."""
    morning.record(client, morning.eight)
    morning.change_again(local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    morning.record(client, morning.seven, "refused", key="at-seven")
    _moved(morning, morning.seven, "2026-12-26T13:30:00+00:00")
    morning.withdraw(client, morning.eight)
    assert morning.stands() == [("skipped", None), REPLACED]


def test_one_moved_later_since_a_change_is_as_that_change_would_have_found_it(client, morning):
    """8:00 is given by mistake, and at 7:05 the hay goes to 7:00, which had gone by. Then 7:00 is refused, and moved to
    7:30. It was at 7:00 when that change was saved, so once 8:00 is withdrawn that day has it to give, as the change says."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=15, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    morning.record(client, morning.seven, "refused", key="at-seven")
    _moved(morning, morning.seven, "2026-12-26T13:30:00+00:00")
    morning.withdraw(client, morning.eight)
    assert morning.stands()[0][0] == "skipped" and _hay(morning, morning.eight) == ("scheduled", None, "Brome")


@pytest.mark.parametrize("first", ["eight", "seven"], ids=["the_one_given_first", "the_one_refused_first"])
def test_one_open_at_an_end_and_moved_later_since_is_still_that_days_hay(client, morning, first):
    """8:00 is given by mistake, the hay goes to 7:00, open from 6:30, and the instruction ends. 7:00 is then refused by
    mistake, and moved to 9:15. That end had found it open, so with both withdrawn it is to be given there."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=8, ends=True)
    morning.record(client, morning.seven, "refused", key="at-seven")
    _moved(morning, morning.seven, "2026-12-26T15:15:00+00:00")
    for one in (first, "seven" if first == "eight" else "eight"):
        morning.withdraw(client, getattr(morning, one))
    assert _hay(morning, morning.seven) == ("scheduled", None, "Brome") and morning.stands()[1][0] == "cancelled"


def test_one_open_by_the_next_change_and_refused_since_leaves_no_other_to_give(client, morning):
    """8:00 is given by mistake, the hay goes to 7:00, and at 7:10 back to 8:00. Then 7:00 is refused, and moved to 7:30.
    The second change had found it open, and that day's own: nothing is to give beside it once 8:00 is withdrawn."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=0)
    morning.change_again(minutes=20, local_time="08:00", hay_type="Clover", hay_lbs=3.0)
    morning.record(client, morning.seven, "refused", key="at-seven")
    _moved(morning, morning.seven, "2026-12-26T13:30:00+00:00")
    morning.withdraw(client, morning.eight)
    assert morning.stands()[0] == ("skipped", None) and morning.stands()[1][0] == "cancelled"


def test_one_refused_since_the_last_of_three_changes_has_that_ones_hay(client, morning):
    """8:00 is refused by mistake when the hay goes to 7:00, and is moved to the 27th. Two more changes give the 26th's
    7:00 their hay, and it is then refused by mistake too. With both withdrawn it still has that of the last."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=0)
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    morning.change_again(minutes=6, local_time="07:00", hay_type="Clover", hay_lbs=2.5, window_minutes_before=0)
    morning.change_again(minutes=8, local_time="07:00", hay_type="Fescue", hay_lbs=2.5, window_minutes_before=0)
    assert _hay(morning, morning.seven) == ("scheduled", None, "Fescue")
    morning.record(client, morning.seven, "refused", key="at-seven")
    morning.withdraw(client, morning.eight)
    morning.withdraw(client, morning.seven)
    assert _hay(morning, morning.seven) == ("scheduled", None, "Fescue")


def test_one_the_second_change_gave_back_has_the_hay_the_first_had_opened_it_with(client, morning):
    """8:00 is refused by mistake when the hay goes to 7:00, open from 5:00, and is moved to the 27th. The next change
    puts 7:00 back with its own hay. Without the mistake the first had, and 7:00 was open by the second."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    morning.change_again(minutes=6, local_time="07:00", hay_type="Clover", hay_lbs=3.0)
    assert _hay(morning, morning.seven) == ("scheduled", None, "Clover")
    morning.withdraw(client, morning.eight)
    assert _hay(morning, morning.seven) == ("scheduled", None, "Brome") and morning.task(morning.eight)["status"] == "cancelled"


def test_one_refused_and_moved_away_since_a_change_leaves_its_day_no_other(client, morning):
    """8:00 is given by mistake when the hay goes to 7:00. 7:00 is refused then, and moved to the 27th. Without the mistake
    7:00 was the day's own, and nothing took its place either."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    morning.record(client, morning.seven, "refused")
    _moved(morning, morning.seven, "2026-12-27T15:15:00+00:00")
    morning.withdraw(client, morning.eight)
    assert morning.task(morning.eight)["status"] == "cancelled"


def test_one_moved_between_two_changes_has_the_window_of_that_move_also_when_the_first_found_it_off(client, morning):
    """8:00 is given by mistake when the hay goes to 7:00, open from 5:00. 7:00 is refused by mistake and moved to 9:15, and
    the hay goes to 8:00. Without the mistakes 7:00 opened later than that, and 8:00 is the day's."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    morning.record(client, morning.seven, "refused")
    _moved(morning, morning.seven, "2026-12-26T15:15:00+00:00")
    morning.change_again(minutes=25, local_time="08:00", hay_type="Clover", hay_lbs=3.0, window_minutes_before=30)
    morning.withdraw(client, morning.eight)
    morning.withdraw(client, morning.seven)
    assert _hay(morning, morning.eight) == ("scheduled", None, "Clover") and morning.task(morning.seven)["status"] == "cancelled"


@pytest.mark.parametrize("first", ["seven", "eight"])
def test_a_feeding_that_a_change_brought_back_stays_beside_one_moved_there(client, morning, first):
    """7:00 is given and 8:00 refused, both by mistake, when the hay goes to 7:00 at 7:35. That brings back the 27th's own
    7:00, and a person moves the 26th's 8:00 there. Without the mistakes the 27th has both."""
    its_own = morning.at(seven(27))["id"]
    morning.record(client, morning.seven)
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=45, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    assert _hay(morning, its_own) == ("scheduled", None, "Brome")
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    for one in ("seven", "eight") if first == "seven" else ("eight", "seven"):
        morning.withdraw(client, getattr(morning, one))
    assert _hay(morning, its_own) == ("scheduled", None, "Brome") and morning.task(morning.eight)["status"] == "scheduled"


def test_a_feeding_that_a_second_change_brought_back_stays_beside_one_moved_there(client, morning):
    """8:00 is refused by mistake. The hay goes to 9:00, and three minutes on to 8:00, which brings back the 27th's own. A
    person moves the 26th's 8:00 there. Without the mistake the 27th has both."""
    its_own = morning.at(eight(27))["id"]
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=5, local_time="09:00", hay_type="Brome", hay_lbs=2.5)
    assert morning.task(its_own)["status"] == "cancelled"
    morning.change_again(minutes=8, local_time="08:00", hay_type="Clover", hay_lbs=3.0)
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    morning.withdraw(client, morning.eight)
    assert _hay(morning, its_own) == ("scheduled", None, "Clover") and morning.task(morning.eight)["status"] == "scheduled"


@pytest.mark.parametrize("outcome", ["done", "partial"])
def test_one_moved_to_a_day_stays_there_when_another_feedings_record_is_withdrawn(client, morning, monkeypatch, outcome):
    """8:00 is recorded and the 27th's refused, and the hay goes to 7:00, which has gone by. With its record withdrawn,
    today keeps its 8:00, with the Brome, and a person moves it to the 27th. There it stays once the 27th's refusal is
    withdrawn, beside the 27th's own 7:00."""
    monkeypatch.setenv(outcomes.ENV, "true")
    its_own = morning.at(eight(27))["id"]
    morning.record(client, morning.eight, outcome)
    morning.record(client, its_own, "refused", key="the-27th")
    morning.change_again(minutes=25, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=0)
    morning.withdraw(client, morning.eight)
    assert _hay(morning, morning.eight) == ("scheduled", None, "Brome")
    _moved(morning, morning.eight, "2026-12-27T15:30:00+00:00")
    morning.withdraw(client, its_own)
    assert _hay(morning, morning.eight) == ("scheduled", None, "Brome")
    assert _hay(morning, morning.at(seven(27))["id"]) == ("scheduled", None, "Brome")
    assert morning.task(its_own)["status"] == "cancelled"


def test_one_stood_down_for_the_one_given_stays_on_the_day_a_person_moved_it_to(client, morning, monkeypatch):
    """The 27th's 9:00 is moved here, where it is recorded and the next change finds it. The 27th's 8:00 is recorded as given
    by mistake. A person moves the 9:00 back to the 27th, where it is stood down once its own record is withdrawn. Nothing is
    owed for it: with the mistake withdrawn too it is there again at 9:45, beside the 7:00."""
    monkeypatch.setenv(outcomes.ENV, "true")
    mistaken = morning.at(eight(27))["id"]
    morning.change_again(minutes=3, local_time="09:00", hay_type="Fescue", hay_lbs=2.0, window_minutes_before=0)
    moved = morning.at("2026-12-27T15:00:00.000000Z")["id"]
    _moved(morning, moved, "2026-12-26T15:30:00+00:00")
    morning.record(client, moved, "partial")
    morning.record(client, mistaken, "done", key="by-mistake")
    morning.change_again(minutes=25, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=0)
    morning.withdraw(client, moved)
    _moved(morning, moved, "2026-12-27T15:45:00+00:00")
    morning.record(client, moved, "refused", key="and-refused-there")
    morning.withdraw(client, moved)
    assert morning.task(moved)["cancel_reason"] == change.FED_REASON
    morning.withdraw(client, mistaken)
    assert _hay(morning, moved) == ("scheduled", None, "Brome")
    assert _hay(morning, morning.at(seven(27))["id"]) == ("scheduled", None, "Brome")


@pytest.mark.parametrize("first", ["seven", "eight"])
def test_a_day_keeps_the_feeding_a_change_brought_back_when_the_one_it_took_off_was_moved(client, morning, first):
    """8:00 is refused and, once the hay has gone to 7:00, 7:00 given, both by mistake. A person moves 8:00 to the 27th.
    With both withdrawn, each day has its own 7:00."""
    its_own = morning.at(seven(27))["id"]
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="07:00", hay_type="Orchard", hay_lbs=2.5)
    morning.record(client, morning.seven)
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    for one in ("seven", "eight") if first == "seven" else ("eight", "seven"):
        morning.withdraw(client, getattr(morning, one))
    assert [_hay(morning, one) for one in (morning.seven, its_own)] == [("scheduled", None, "Orchard")] * 2
    assert morning.task(morning.eight)["status"] == "cancelled"


@pytest.mark.parametrize("first", [None, "seven", "eight"], ids=["one_mistake", "seven_first", "eight_first"])
def test_a_day_that_has_its_hay_again_leaves_the_next_day_no_other(client, morning, first):
    """8:00 is refused by mistake. The hay goes to 7:00, and at 7:00 back to 8:00: 7:00 is open, so it stays the 26th's.
    With ``first``, 7:00 is then given by mistake too. A person moves the 26th's 8:00 to the 27th. Once all of it is
    withdrawn, each day has one: the 26th its 7:00, the 27th its own 8:00."""
    its_own = morning.at(eight(27))["id"]
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=10, local_time="08:00", hay_type="Clover", hay_lbs=3.0)
    if first:
        morning.record(client, morning.seven)
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    for one in {None: ["eight"], "seven": ["seven", "eight"], "eight": ["eight", "seven"]}[first]:
        morning.withdraw(client, getattr(morning, one))
    assert _hay(morning, morning.seven) == ("scheduled", None, "Brome") and _hay(morning, its_own) == ("scheduled", None, "Clover")
    assert morning.task(morning.eight)["status"] == "cancelled"


@pytest.mark.parametrize("first", ["seven", "eight"])
@pytest.mark.parametrize("its_own_too", [False, True], ids=["beside_its_own", "in_place_of_its_own"])
def test_one_brought_to_a_day_is_there_whichever_mistake_is_put_right_first(client, morning, first, its_own_too):
    """8:00 is refused by mistake, the hay goes to 13:00 and back to 8:00, and 7:00, off the plan, is given by mistake. A
    person moves the 26th's 8:00 to the 27th, and with ``its_own_too`` the 27th's to the 26th. No change took the one that
    was brought there: once both are withdrawn it is work on the 27th, with the hay of the last."""
    its_own = morning.at(eight(27))["id"]
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=5, local_time="13:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=60)
    morning.change_again(minutes=10, local_time="08:00", hay_type="Clover", hay_lbs=3.0, window_minutes_before=60)
    morning.record(client, morning.seven)
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    if its_own_too:
        _moved(morning, its_own, "2026-12-26T15:15:00+00:00")
    for one in sorted(("seven", "eight"), key=lambda one: one != first):
        morning.withdraw(client, getattr(morning, one))
    assert [_hay(morning, one) for one in (morning.eight, its_own)] == [("scheduled", None, "Clover")] * 2


@pytest.mark.parametrize("next_hour", [8, 9])
def test_a_day_filled_by_the_record_of_one_moved_from_it_is_looked_at_again_without_that_record(client, morning, next_hour):
    """8:00 is given by mistake, the hay goes to 7:00, 7:00 is refused by mistake, and before 7:00 the hay goes to
    ``next_hour``. A person moves 7:00 to the 27th. With 8:00 withdrawn, the 26th's feeding is that refused 7:00. With 7:00
    withdrawn too, nobody refused anything: the 26th has the hay of the last change."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=0)
    morning.record(client, morning.seven, "refused")
    morning.change_again(minutes=8, local_time=f"0{next_hour}:00", hay_type="Clover", hay_lbs=3.0)
    _moved(morning, morning.seven, "2026-12-27T15:15:00+00:00")
    morning.withdraw(client, morning.eight)

    def todays():
        return [(t["scheduled_at"][11:16], t["payload"]["hay_type"]) for t in morning.db.tasks.find({})
                if t["scheduled_at"][:10] == "2026-12-26" and t["status"] == "scheduled"]
    assert todays() == []
    morning.withdraw(client, morning.seven)
    assert todays() == [(f"{next_hour + 6}:00", "Clover")] and morning.task(morning.seven)["status"] == "cancelled"


def _still_to_give(morning, day="2026-12-26"):
    return [t["scheduled_at"][11:16] for t in morning.db.tasks.find({})
            if t["scheduled_at"][:10] == day and t["status"] == "scheduled"]


@pytest.mark.parametrize("moved_too", [False, True], ids=["it_stays", "it_is_moved_too"])
def test_a_day_with_a_refusal_on_it_is_put_right_once(client, morning, moved_too):
    """8:00 is given by mistake, 7:00 is refused, and the hay goes to 9:00. With 8:00 withdrawn the 26th gets 9:00, which a
    person moves to the 27th. With that refusal withdrawn too, 8:00 doesn't come back in its place."""
    morning.record(client, morning.eight)
    morning.record(client, morning.seven, "refused")
    morning.change_again(minutes=3, local_time="09:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    if moved_too:
        _moved(morning, morning.seven, "2026-12-27T21:00:00+00:00")
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["15:00"]
    _moved(morning, morning.at("2026-12-26T15:00:00.000000Z")["id"], "2026-12-27T17:00:00+00:00")
    morning.withdraw(client, morning.seven)
    assert _still_to_give(morning) == []


def _is_put_right(morning, day="2026-12-26"):
    return day in (morning.db.task_templates.find_one({}).get(fed.PUT_RIGHT) or {})


def test_a_day_with_its_own_refusal_back_on_the_plan_is_put_right(client, morning):
    """8:00 is given by mistake, 7:00 is refused off the plan, and the hay goes to 7:00. With 8:00 withdrawn, that refused
    7:00 is the 26th's feeding, and the day waits for nothing."""
    morning.record(client, morning.eight)
    morning.record(client, morning.seven, "refused")
    morning.change_again(minutes=3, local_time="07:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    morning.withdraw(client, morning.eight)
    assert morning.stands() == [("skipped", None), REPLACED] and _is_put_right(morning)


def test_a_day_waits_only_for_a_record_that_can_still_be_withdrawn(client, morning):
    """8:00 is refused by mistake, the hay goes to 10:00, and a person moves 8:00 to the 27th. With that withdrawn no record
    is left to wait for."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="10:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, morning.eight, "2026-12-27T21:00:00+00:00")
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["16:00"] and _is_put_right(morning)


def test_a_day_one_was_moved_from_is_put_right_once_that_one_has_no_record(client, morning):
    """7:00 is given by mistake, the hay goes to 9:00, 8:00 is refused by mistake, and the hay goes to 11:00. A person moves
    8:00 to the 27th. With both withdrawn the 26th gets 11:00, which a person moves to the 27th too. Refusing 7:00 after
    that plans no 9:00 in its place."""
    morning.record(client, morning.seven)
    morning.change_again(minutes=5, local_time="09:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=120)
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=8, local_time="11:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=120)
    _moved(morning, morning.eight, "2026-12-27T15:15:00+00:00")
    morning.withdraw(client, morning.seven)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["17:00"]
    _moved(morning, morning.at("2026-12-26T17:00:00.000000Z")["id"], "2026-12-27T21:00:00+00:00")
    morning.record(client, morning.seven, "refused", key="once-more")
    assert _still_to_give(morning) == []


def test_one_moved_here_from_another_day_keeps_the_hay_of_the_last_change(client, morning):
    """7:00 is given by mistake, and the hay goes to 9:00, then to 8:00 twice. A person moves the 27th's 8:00 to 7:30 on the
    26th. With 7:00 withdrawn it still has the hay of the last change: that one found it on the plan again."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, morning.seven)
    for minutes, hour, hay in ((45, "09:00", "Brome"), (48, "08:00", "Clover"), (52, "08:00", "Orchard")):
        morning.change_again(minutes=minutes, local_time=hour, hay_type=hay, hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-26T13:30:00+00:00")
    morning.withdraw(client, morning.seven)
    assert _hay(morning, theirs) == ("scheduled", None, "Orchard")


def test_one_moved_here_since_does_not_fill_the_day_for_the_changes_before(client, morning):
    """7:00 is given by mistake, the hay goes to 7:00, open two hours before, and then back to 8:00. A person moves the
    27th's 8:00 to 9:30 on the 26th. With 7:00 withdrawn, the 26th has what the first of the two would have left open: 7:00.
    The 27th's was on the 27th when the second found it."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, morning.seven)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=120)
    morning.change_again(minutes=8, local_time="08:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-26T15:30:00+00:00")
    morning.withdraw(client, morning.seven)
    assert _hay(morning, morning.seven) == ("scheduled", None, "Brome")
    assert sorted(_still_to_give(morning)) == ["13:00", "15:30"] and _hay(morning, theirs) == ("scheduled", None, "Clover")


@pytest.mark.parametrize("minutes, more", [(45, {}), (3, {"effective_from": "2026-12-27T06:00:00.000000Z"})],
                         ids=["open_already", "on_a_day_before_its_first"])
def test_one_a_change_left_as_it_was_does_not_fill_the_day_a_person_moves_it_to(client, morning, minutes, more):
    """The 27th's 8:00 is refused ahead by mistake, and the hay goes to 11:00: from today, with today's 8:00 open already, or
    from the 27th. A person moves today's 8:00 to the 27th. With the refusal withdrawn the 27th has its own 11:00 too, so it
    is not left without hay when the other is moved on."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, theirs, "refused", key="refused-ahead")
    morning.change_again(minutes=minutes, local_time="11:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=0, **more)
    _moved(morning, morning.eight, "2026-12-27T21:00:00+00:00")
    morning.withdraw(client, theirs)
    assert sorted(_still_to_give(morning, "2026-12-27")) == ["17:00", "21:00"]


@pytest.mark.parametrize("day", [27, 30])
def test_one_a_change_left_open_had_filled_the_day_a_person_moves_it_from(client, morning, day):
    """The 27th's 8:00 is moved to 7:10 today, and today's 8:00 is given by mistake. The hay goes to 11:00 with 7:10 open
    already, and a person moves that one to another day. With the mistake withdrawn today has nothing, as it would without
    it: the change planned no 11:00 beside 7:10."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T13:10:00+00:00")
    morning.record(client, morning.eight)
    morning.change_again(minutes=3, local_time="11:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, f"2026-12-{day}T15:15:00+00:00")
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == [] and morning.stands()[1] == REPLACED


@pytest.mark.parametrize("later", [{"ends": True}, {"local_time": "07:00", "hay_type": "Clover", "hay_lbs": 2,
                                                      "window_minutes_before": 0}], ids=["ended", "changed"])
def test_a_day_one_left_open_had_filled_keeps_no_other_once_that_one_is_gone(client, morning, later):
    """The 27th's 8:00 is moved to 7:15 today, today's 8:00 is refused by mistake, and the hay goes to 11:00 with 7:15 open
    already. A person moves that one to the 28th, and a later change takes it off there. With the mistake withdrawn today
    has nothing, as it would without it: the first change took 8:00 off, and planned no 11:00, for 7:15 was there."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T13:15:00+00:00")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="11:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-28T21:15:00+00:00")
    morning.change_again(minutes=78, **later)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == [] and morning.task(morning.eight)["status"] == "cancelled"


@pytest.mark.parametrize("on, hour", [("13:15", "07:15"), ("15:00", "09:00")], ids=["open_already", "not_open_yet"])
@pytest.mark.parametrize("since", [28, 30])
def test_one_a_change_gave_its_hay_had_filled_the_day_however_far_a_person_moves_it(client, morning, on, hour, since):
    """The 27th's 8:00 is moved to today, and today's 8:00 is refused by mistake. The hay goes to the very time the other was
    moved to, and a person moves that one days on. With the mistake withdrawn today has nothing, as it would without it."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, f"2026-12-26T{on}:00+00:00")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time=hour, hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, f"2026-12-{since}T21:15:00+00:00")
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == [] and morning.task(morning.eight)["status"] == "cancelled"


def test_one_a_change_gave_its_hay_was_work_then_though_a_later_change_took_it_off(client, morning):
    """The 27th's 8:00 is moved to 9:00 on the 28th, and today's 8:00 is refused by mistake. The hay goes to 9:00. A person
    moves the other to 8:45 today, and the next change takes it off there. With the mistake withdrawn today has its own 8:00
    and no other, as it would without it."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-28T15:00:00+00:00")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=70, local_time="09:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=60)
    _moved(morning, theirs, "2026-12-26T14:45:00+00:00")
    morning.change_again(minutes=73, local_time="09:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    assert morning.task(theirs)["status"] == "cancelled"
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["14:00"] and morning.task(theirs)["status"] == "cancelled"


def test_one_of_another_day_that_a_later_change_brought_back_was_off_until_then(client, morning):
    """The 27th's 8:00 is refused ahead by mistake. The hay goes to 10:00 from the 27th, then back to 8:00. A person moves that
    8:00 to 8:52 today, and the hay goes to 7:00. With the refusal withdrawn today has both, as it would without it."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, theirs, "refused", key="refused-ahead")
    morning.change_again(minutes=70, local_time="10:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0,
                         effective_from="2026-12-27T06:00:00.000000Z")
    morning.change_again(minutes=115, local_time="08:00", hay_type="Orchard", hay_lbs=2, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-26T14:52:00+00:00")
    morning.change_again(minutes=118, local_time="07:00", hay_type="Fescue", hay_lbs=2.5, window_minutes_before=30)
    morning.withdraw(client, theirs)
    assert sorted(_still_to_give(morning)) == ["14:00", "14:52"] and _hay(morning, theirs) == ("scheduled", None, "Orchard")


def test_one_a_person_moved_opens_as_the_move_says_and_not_as_its_hay(client, morning):
    """8:00 is refused by mistake, and the hay goes to 7:00, open four hours before. A person moves the 28th's 7:00 to 10:00
    today, where it opens at 9:30. The next change takes it off, for it is not open yet. With the mistake withdrawn it stays
    off: today has the 7:00 that was open."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="07:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=240)
    theirs = morning.at("2026-12-28T13:00:00.000000Z")["id"]
    _moved(morning, theirs, "2026-12-26T16:00:00+00:00")
    morning.change_again(minutes=48, local_time="11:00", hay_type="Clover", hay_lbs=2, window_minutes_before=60)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["13:00"] and morning.task(theirs)["status"] == "cancelled"


def test_also_where_that_is_the_time_of_todays_own(client, morning):
    """The hay goes to 9:00, 7:00 is recorded by mistake, and the hay goes to 11:00 and back to 9:00, open two hours before. A
    person moves the 28th's 9:00 to 9:00 today, where it opens at 8:30. The instruction ends at 8:11, which takes it off.
    With the mistake withdrawn it stays off: today has the 8:00 that was open."""
    for n, (minutes, hour, hay, opens) in enumerate([
            (70, "09:00", "Brome", 0), (73, "11:00", "Clover", 120), (78, "09:00", "Orchard", 120)]):
        morning.change_again(minutes=minutes, local_time=hour, hay_type=hay, hay_lbs=1.5, window_minutes_before=opens)
        if n == 0:
            morning.record(client, morning.seven)
    theirs = morning.at("2026-12-28T15:00:00.000000Z")["id"]
    _moved(morning, theirs, "2026-12-26T15:00:00+00:00")
    morning.change_again(minutes=81, ends=True)
    morning.withdraw(client, morning.seven)
    assert _still_to_give(morning) == ["14:00"] and morning.task(theirs)["status"] == "cancelled"


def test_one_moved_since_a_change_opens_as_that_move_says_once_it_has_its_hay(client, morning):
    """The 27th's 8:00 is refused ahead by mistake, and 8:00 gets another hay, open from two hours before to a quarter of an
    hour after. A person moves it to 10:00 today, open from 9:30 to 12:00. With the refusal withdrawn it has the new hay
    there, and is still open from 9:30 to 12:00."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, theirs, "refused", key="refused-ahead")
    morning.change_again(minutes=3, local_time="08:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=120,
                         window_minutes_after=15)
    _moved(morning, theirs, TEN)
    morning.withdraw(client, theirs)
    assert _hay(morning, theirs) == ("scheduled", None, "Brome")
    assert morning.task(theirs)["window_start"] == "2026-12-26T15:30:00.000000Z"
    assert morning.task(theirs)["window_end"] == "2026-12-26T18:00:00.000000Z"


def test_one_moved_to_where_it_would_have_been_open_has_the_last_changes_hay(client, morning):
    """8:00 is refused by mistake, the hay goes to 7:00, and a person moves 8:00 to the 30th. Two more changes give 7:00
    their hay. Then they move it to 7:20, where it is open from 6:50, before the last change was saved. With the mistake
    withdrawn it still has the last change's hay: it stood at 7:00 then, and was not open."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="07:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, morning.eight, "2026-12-30T21:00:00+00:00")
    morning.change_again(minutes=6, local_time="07:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    morning.change_again(minutes=8, local_time="07:00", hay_type="Orchard", hay_lbs=2.5, window_minutes_before=0)
    _moved(morning, morning.seven, "2026-12-26T13:20:00+00:00")
    assert _hay(morning, morning.seven) == ("scheduled", None, "Orchard")
    morning.withdraw(client, morning.eight)
    assert _hay(morning, morning.seven) == ("scheduled", None, "Orchard")


def test_one_that_a_change_took_off_and_the_next_brought_back_was_off_in_between(client, morning):
    """7:00 is recorded by mistake, and the hay goes to 7:00, 9:00, 7:00 and 9:00 again. Before the last of these a person
    moves the 27th's 7:00 to 8:36 today, open by then. The 27th's 9:00, off the plan while that one was on it, does not
    keep it from its day. So with the mistake withdrawn today has both, as it would without it."""
    morning.record(client, morning.seven)
    for n, (minutes, hour, opens) in enumerate([(3, "07:00", 30), (28, "09:00", 0), (73, "07:00", 0)]):
        morning.change_again(minutes=minutes, local_time=hour, hay_type=("Brome", "Clover", "Orchard")[n], hay_lbs=1.5,
                             window_minutes_before=opens)
    theirs = morning.at("2026-12-27T13:00:00.000000Z")["id"]
    _moved(morning, theirs, "2026-12-26T14:36:00+00:00")
    morning.change_again(minutes=98, local_time="09:00", hay_type="Fescue", hay_lbs=2, window_minutes_before=240)
    morning.withdraw(client, morning.seven)
    assert sorted(_still_to_give(morning)) == ["13:00", "14:36"] and _hay(morning, theirs) == ("scheduled", None, "Orchard")


@pytest.mark.parametrize("hour", ["09:00", "11:00"], ids=["at_a_new_time", "at_the_first_ones_time"])
def test_one_a_later_change_planned_was_not_there_for_the_change_before(client, morning, hour):
    """The 27th's 8:00 is refused ahead by mistake, and the hay goes to 11:00, then back to 8:00. A person moves that 8:00 to
    8:02 today, a third change is saved, and they move today's own 8:00 to the 30th. With the refusal withdrawn today has
    the 8:02, as it would without it. The feeding the third change planned for the 27th was not there when the hay went back
    to 8:00: also where the first had wanted that time, since that change takes such a one off again."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, theirs, "refused", key="refused-ahead")
    morning.change_again(minutes=45, local_time="11:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    morning.change_again(minutes=48, local_time="08:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-26T14:02:00+00:00")
    morning.change_again(minutes=51, local_time=hour, hay_type="Orchard", hay_lbs=2.5, window_minutes_before=0)
    _moved(morning, morning.eight, "2026-12-30T21:00:00+00:00")
    morning.withdraw(client, theirs)
    assert _still_to_give(morning) == ["14:02"]


@pytest.mark.parametrize("later", [{"ends": True}, {"local_time": "09:00", "hay_type": "Clover", "hay_lbs": 2,
                                                      "effective_from": "2026-12-28T06:00:00.000000Z"}],
                         ids=["ended", "changed_from_the_28th"])
@pytest.mark.parametrize("again", [False, True], ids=["gone", "recorded_again"])
@pytest.mark.parametrize("outcome", ["refused", "partial"])
def test_one_a_record_of_its_own_kept_had_filled_its_day_once_that_is_withdrawn_and_it_is_gone(
        client, morning, monkeypatch, later, outcome, again):
    """The 27th's 8:00 is moved to 7:15 today and recorded, today's 8:00 is refused by mistake, and the hay goes to 11:00,
    open from 7:00. The other's record is withdrawn, a person moves it to the 28th, and a later change takes it off there,
    where it may be recorded once more. With the mistake withdrawn today has nothing, as it would without it: the first
    change planned no 11:00 beside 7:15."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T13:15:00+00:00")
    morning.record(client, theirs, outcome, key="their-own")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="11:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=240)
    morning.withdraw(client, theirs)
    _moved(morning, theirs, "2026-12-28T19:00:00+00:00")
    morning.change_again(minutes=78, **later)
    assert morning.task(theirs)["status"] == "cancelled"
    if again:
        monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN + timedelta(minutes=80))
        morning.record(client, theirs, outcome, key="their-second")
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == [] and morning.task(morning.eight)["status"] == "cancelled"


@pytest.mark.parametrize("since", ["still_work", "taken_off", "recorded_again"])
@pytest.mark.parametrize("outcome", ["refused", "partial"])
def test_one_a_record_of_its_own_kept_had_not_filled_a_day_it_was_not_open_on(client, morning, monkeypatch, outcome, since):
    """The 27th's 8:00 is moved to 7:45 today and recorded, today's 8:00 is refused by mistake, and the hay goes to 11:00. A
    person moves the other to the 28th, the hay goes to 9:00 from there on, and that record is withdrawn. The next change
    may take it off there, where it may be recorded once more. With the mistake withdrawn too today has the 11:00, as it
    would without it: 7:45 was not open yet, so the first change would have taken it off."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T13:45:00+00:00")
    morning.record(client, theirs, outcome, key="their-own")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="11:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-28T15:00:00+00:00")
    morning.change_again(minutes=6, local_time="09:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0,
                         effective_from="2026-12-28T06:00:00.000000Z")
    morning.withdraw(client, theirs)
    if since != "still_work":
        morning.change_again(minutes=9, local_time="10:00", hay_type="Orchard", hay_lbs=2.5, window_minutes_before=0,
                             effective_from="2026-12-28T06:00:00.000000Z")
    assert morning.task(theirs)["status"] == ("scheduled" if since == "still_work" else "cancelled")
    if since == "recorded_again":
        monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN + timedelta(minutes=10))
        morning.record(client, theirs, outcome, key="their-second")
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["17:00"]


def test_one_a_record_of_its_own_kept_had_filled_its_day_also_when_the_next_change_gave_it_its_hay(client, morning):
    """The 27th's 8:00 is moved to 7:15 today and refused, today's 8:00 is refused by mistake, and the hay goes to 11:00,
    open from 7:00. The other's record is withdrawn, a person moves it back, and the next change gives it its hay there.
    The instruction ends, and with the mistake withdrawn today has nothing: no change planned an 11:00 beside 7:15."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T13:15:00+00:00")
    morning.record(client, theirs, "refused", key="their-own")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="11:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=240)
    morning.withdraw(client, theirs)
    _moved(morning, theirs, "2026-12-27T14:00:00+00:00")
    morning.change_again(minutes=6, local_time="08:00", hay_type="Clover", hay_lbs=2, window_minutes_before=0,
                         effective_from="2026-12-27T06:00:00.000000Z")
    assert _hay(morning, theirs) == ("scheduled", None, "Clover")
    morning.change_again(minutes=81, ends=True)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == []


def test_the_day_keeps_its_last_one_where_the_other_is_on_another_day_since(client, morning):
    """The 27th's 8:00 is moved to 8:20 today and refused, today's 8:00 is refused by mistake, and at 7:15 the hay goes to
    7:00, which has gone by. A person moves the other to the 28th, the hay goes to 10:00 from there on, and that record is
    withdrawn. With the mistake withdrawn too today keeps its 8:00, with the hay of 7:00."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T14:20:00+00:00")
    morning.record(client, theirs, "refused", key="their-own")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=25, local_time="07:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=240)
    _moved(morning, theirs, "2026-12-28T16:00:00+00:00")
    morning.change_again(minutes=28, local_time="10:00", hay_type="Clover", hay_lbs=2, window_minutes_before=120,
                         effective_from="2026-12-28T06:00:00.000000Z")
    morning.withdraw(client, theirs)
    assert _hay(morning, theirs)[0] == "scheduled"
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["14:00"] and _hay(morning, morning.eight) == ("scheduled", None, "Brome")


def test_one_made_as_its_day_was_put_right_was_there_for_the_next_change(client, morning):
    """8:00 is refused by mistake, and the hay goes to 11:00, open from 10:30. The 27th's is moved to noon today and refused,
    and at 10:38 the hay goes to 13:00. With the mistake withdrawn today has its 11:00, which that change would have found
    open: it has only that one also once the other record is withdrawn."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=3, local_time="11:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=30)
    theirs = morning.at("2026-12-27T17:00:00.000000Z")["id"]
    _moved(morning, theirs, "2026-12-26T18:00:00+00:00")
    morning.record(client, theirs, "refused", key="their-own")
    morning.change_again(minutes=228, local_time="13:00", hay_type="Clover", hay_lbs=2, window_minutes_before=30)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["17:00"]
    morning.withdraw(client, theirs)
    assert _still_to_give(morning) == ["17:00"]


def test_one_refused_off_the_plan_had_fed_nobody_also_when_it_is_corrected_to_given_on_another_day(
        client, morning, monkeypatch):
    """7:00, off the plan, is refused, 8:00 is refused by mistake, and the hay goes to 11:00. A person moves 7:00 to the
    27th, where its record is corrected to given. With the mistake withdrawn today has the 11:00: nobody was fed at 7:00."""
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven, "refused", key="their-own")["completion"]["id"]
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=25, local_time="11:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=30)
    _moved(morning, morning.seven, "2026-12-27T15:20:00+00:00")
    client.portal.call(_correcting(morning.seven, recorded, "done"), *_connection(morning))
    assert morning.task(morning.seven)["status"] == "completed"
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["17:00"]


@pytest.mark.parametrize("outcome", ["refused", "partial"])
def test_a_second_mistake_withdrawn_asks_every_change_again(client, morning, outcome):
    """8:00 is given by mistake, and the hay goes to 7:00, open from 5:00, and then to 8:00. The 27th's 8:00 is moved to 9:30
    today, where it is recorded by mistake as well, and the hay goes to 10:00. With both withdrawn today has only the 7:00,
    as it would without them: the first change planned it, and the last would have found it open."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=120)
    morning.change_again(minutes=8, local_time="08:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-26T15:30:00+00:00")
    morning.record(client, theirs, outcome, key="their-own")
    morning.change_again(minutes=12, local_time="10:00", hay_type="Orchard", hay_lbs=1.5, window_minutes_before=0)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["13:00"]
    morning.withdraw(client, theirs)
    assert _still_to_give(morning) == ["13:00"] and _hay(morning, morning.seven) == ("scheduled", None, "Brome")


def _play(client, morning, monkeypatch, acts, mistaken):
    """What today has once ``acts`` are done, still to give or given: [(time, hay, status)]. A feeding goes by the time it
    was planned for: "8:00", or "8:00/27" for another day's. The ``mistake`` and its being ``undone`` are left out unless
    ``mistaken``. Every act has its own moment, and the first after a change is a minute after that."""
    clock, ids, records, last = ZoneInfo(ZONE), {}, {}, morning.now

    def at(when):
        time, _, day = when.partition("/")
        hour, minute = map(int, time.split(":"))
        return w1.stamp(datetime(2026, 12, int(day or DAY), hour, minute, tzinfo=clock).astimezone(timezone.utc))

    def name(when):
        local = w1.utc(when).astimezone(clock)
        return f"{local.hour}:{local.minute:02d}" + ("" if local.day == DAY else f"/{local.day}")
    monkeypatch.setenv(outcomes.ENV, "true")
    for n, (act, *said) in enumerate(acts):
        for task in morning.db.tasks.find({}):
            if task["id"] not in ids.values():
                ids[name(task["scheduled_at"])] = task["id"]
        if act in {"mistake", "undone"} and not mistaken:
            continue
        morning.now = last + timedelta(minutes=1, seconds=2 * n)
        monkeypatch.setattr(task_engine, "now_utc", lambda at=morning.now: at)
        if act == "change":
            minutes, time, hay, opens, *first_day = said
            morning.change_again(minutes=minutes, local_time=time, hay_type=hay, hay_lbs=1.5, window_minutes_before=opens,
                                 **{"effective_from": at(f"0:00/{day}") for day in first_day})
            last = morning.now
        elif act == "end":
            morning.change_again(minutes=said[0], ends=True, effective_from=at(f"0:00/{said[1]}"))
            last = morning.now
        elif act == "move":
            _moved(morning, ids[said[0]], at(said[1]))
        elif act in {"record", "mistake"}:
            records[said[0]] = morning.record(client, ids[said[0]], said[1], key=f"record-{n}")["completion"]["id"]
        elif act == "written":
            morning.db.tasks.update_one({"id": ids[said[0]]}, {"$set": said[1]})
        elif act == "double":   # a second person's record, while the first one stands
            assert morning.record(client, ids[said[0]], said[1], key=f"record-{n}")["completion"]["id"] == records[said[0]]
        elif act == "correct":
            client.portal.call(_correcting(ids[said[0]], records[said[0]], said[1], n), *_connection(morning))
        else:
            assert act in {"withdraw", "undone"}
            morning.withdraw(client, ids[said[0]])
    return sorted((name(t["scheduled_at"]), t["payload"]["hay_type"], t["status"]) for t in morning.db.tasks.find({})
                  if not t.get("cancel_reason") and t["status"] != "skipped" and "/" not in name(t["scheduled_at"]))


ORDERS = {
    # A record of its own had kept one from two changes: the second is asked about it as the first would have left it.
    "two_changes_after_two_refusals": ([
        ("move", "8:00/28", "12:00"), ("record", "8:00", "refused"), ("mistake", "8:00/28", "refused"),
        ("change", 3, "08:00", "Brome", 0), ("change", 45, "09:00", "Clover", 0), ("withdraw", "8:00"),
        ("undone", "8:00/28")], [("9:00", "Clover", "scheduled")]),
    "and_the_first_is_moved_away": ([
        ("move", "8:00/28", "9:15"), ("record", "8:00", "refused"), ("mistake", "8:00/28", "refused"),
        ("change", 3, "08:00", "Brome", 120), ("change", 13, "09:00", "Clover", 0), ("withdraw", "8:00"),
        ("move", "8:00", "13:00/29"), ("change", 16, "09:00", "Orchard", 0, 27), ("undone", "8:00/28")], []),
    # What staff wrote on one after three changes is nothing that any of them found, also on one that they never kept.
    "a_note_since_three_changes": ([
        ("mistake", "8:00", "refused"), ("change", 5, "07:00", "Brome", 0), ("change", 8, "08:00", "Clover", 120),
        ("move", "8:00/27", "9:30"), ("change", 12, "08:00", "Orchard", 0), ("written", "8:00/27", {"notes": "Soak it"}),
        ("undone", "8:00")], [("8:00", "Clover", "scheduled"), ("9:30", "Orchard", "scheduled")]),
    "a_report_since_three_changes": ([
        ("mistake", "8:00", "refused"), ("change", 5, "07:00", "Brome", 0), ("change", 8, "08:00", "Clover", 120),
        ("move", "8:00/27", "9:30"), ("change", 12, "08:00", "Orchard", 0),
        ("written", "8:00/27", {"community_review_state": "pending"}), ("undone", "8:00")],
        [("8:00", "Clover", "scheduled"), ("9:30", "Orchard", "scheduled")]),
    # Nor where a mistaken record of its own kept a later change from it. It has the hay it had when they wrote that.
    "a_note_since_on_one_a_mistake_kept_later": ([
        ("mistake", "8:00", "refused"), ("change", 5, "07:00", "Brome", 0), ("change", 8, "08:00", "Clover", 120),
        ("move", "8:00/27", "9:30"), ("change", 78, "08:00", "Fescue", 120), ("written", "8:00/27", {"notes": "Soak it"}),
        ("mistake", "8:00/27", "partial"), ("change", 82, "08:00", "Orchard", 0), ("undone", "8:00"), ("undone", "8:00/27")],
        [("8:00", "Clover", "scheduled"), ("9:30", "Fescue", "scheduled")]),
    "a_report_since_on_one_a_mistake_kept_later": ([
        ("mistake", "8:00", "refused"), ("change", 5, "07:00", "Brome", 0), ("change", 8, "08:00", "Clover", 120),
        ("move", "8:00/27", "9:30"), ("change", 78, "08:00", "Fescue", 120),
        ("written", "8:00/27", {"community_review_state": "pending"}), ("mistake", "8:00/27", "partial"),
        ("change", 82, "08:00", "Orchard", 0), ("undone", "8:00"), ("undone", "8:00/27")],
        [("8:00", "Clover", "scheduled"), ("9:30", "Fescue", "scheduled")]),
    # Tomorrow's 7:00, which a person moved here, is no feeding of this day for the change that found it on the 27th.
    "one_moved_here_did_not_fill_the_day_for_the_change_before": ([
        ("record", "7:00", "done"), ("mistake", "8:00", "refused"), ("change", 25, "07:00", "Brome", 30), ("withdraw", "7:00"),
        ("move", "7:00/27", "9:30"), ("change", 70, "13:00", "Fescue", 60), ("record", "7:00/27", "refused"),
        ("undone", "8:00")], [("8:00", "Brome", "scheduled")]),
    # Tomorrow's 7:00 gets the second change's hay once its own record is withdrawn, and then a person moves it here. Here it
    # stays with that hay, though both changes found it on the 27th.
    "one_put_right_and_moved_here_stays": ([
        ("move", "8:00/27", "10:00/28"), ("change", 3, "07:00", "Brome", 0), ("record", "7:00/27", "done"),
        ("mistake", "7:00", "refused"), ("change", 25, "08:00", "Clover", 0), ("withdraw", "7:00/27"),
        ("move", "7:00/27", "9:30"), ("undone", "7:00")],
        [("7:00", "Brome", "scheduled"), ("9:30", "Clover", "scheduled")]),
    # An ending from tomorrow on finds nothing of today's: the 28th's that a person moved here has what the first change gave.
    "one_an_ending_from_tomorrow_says_nothing_of": ([
        ("move", "8:00/27", "8:20"), ("record", "8:00/27", "partial"), ("move", "8:00/28", "10:00"),
        ("mistake", "8:00", "partial"), ("change", 25, "07:00", "Brome", 240), ("end", 35, 27), ("move", "8:00/27", "9:00/28"),
        ("change", 45, "10:00", "Clover", 0), ("withdraw", "8:00/27"), ("undone", "8:00")],
        [("10:00", "Brome", "scheduled")]),
    # Tomorrow's, which the change brought back there, and which a person has brought here since, is not the day's last.
    "one_with_a_day_of_its_own_is_not_the_last_of_this_one": ([
        ("record", "7:00", "done"), ("mistake", "8:00", "done"), ("change", 25, "07:00", "Brome", 0), ("withdraw", "7:00"),
        ("move", "7:00/27", "9:30"), ("undone", "8:00")],
        [("8:00", "Brome", "scheduled"), ("9:30", "Brome", "scheduled")]),
    # Nor is one that is off the plan for good, though a person has moved it here.
    "nor_is_one_off_the_plan_brought_here_since": ([
        ("record", "8:00/27", "refused"), ("record", "7:00", "done"), ("mistake", "8:00", "refused"),
        ("change", 25, "07:00", "Brome", 240), ("withdraw", "7:00"), ("move", "8:00/27", "15:00"), ("withdraw", "8:00/27"),
        ("undone", "8:00")], [("8:00", "Brome", "scheduled")]),
    "nor_is_one_the_change_gave_its_hay_there": ([
        ("move", "8:00/27", "7:00/27"), ("record", "7:00", "done"), ("mistake", "8:00", "refused"),
        ("change", 25, "07:00", "Brome", 30), ("withdraw", "7:00"), ("move", "8:00/27", "9:30"), ("undone", "8:00")],
        [("8:00", "Brome", "scheduled"), ("9:30", "Brome", "scheduled")]),
    # One that would have been open by the second change, had the first not taken it off.
    "open_by_the_second_change": ([
        ("move", "8:00/27", "9:15"), ("record", "8:00/27", "refused"), ("mistake", "8:00", "refused"),
        ("change", 3, "11:00", "Brome", 0), ("change", 120, "13:00", "Clover", 0), ("move", "8:00/27", "9:00/28"),
        ("change", 123, "09:00", "Orchard", 0, 28), ("withdraw", "8:00/27"), ("undone", "8:00")],
        [("13:00", "Clover", "scheduled")]),
    # The record that stands on one now was made after the change: another one had kept it.
    "recorded_again_where_it_was_moved": ([
        ("move", "8:00/27", "9:30"), ("record", "8:00/27", "refused"), ("mistake", "8:00", "refused"),
        ("change", 3, "11:00", "Brome", 30), ("move", "8:00/27", "9:00/28"), ("change", 6, "09:00", "Clover", 30, 28),
        ("withdraw", "8:00/27"), ("record", "8:00/27", "done"), ("undone", "8:00")], [("11:00", "Brome", "scheduled")]),
    "refused_and_corrected_since": ([
        ("mistake", "8:00", "refused"), ("record", "7:00", "done"), ("change", 25, "11:00", "Brome", 30),
        ("withdraw", "7:00"), ("record", "7:00", "refused"), ("move", "7:00", "9:20/27"), ("correct", "7:00", "done"),
        ("undone", "8:00")], [("11:00", "Brome", "scheduled")]),
    "refused_again_since": ([
        ("record", "8:00", "refused"), ("mistake", "7:00", "done"), ("change", 3, "11:00", "Brome", 0),
        ("withdraw", "8:00"), ("record", "8:00", "refused"), ("undone", "7:00")], [("11:00", "Brome", "scheduled")]),
    # One made as the day was put right was there for the next change, also once a later one gave it its hay.
    "made_as_the_day_was_put_right": ([
        ("mistake", "8:00", "refused"), ("change", 3, "11:00", "Brome", 30), ("move", "11:00/27", "12:00"),
        ("record", "11:00/27", "refused"), ("change", 228, "13:00", "Clover", 30), ("undone", "8:00"),
        ("move", "11:00", "16:00"), ("change", 378, "16:00", "Orchard", 30), ("withdraw", "11:00/27")],
        [("16:00", "Orchard", "scheduled")]),
    # Withdrawn and recorded again: the day keeps the one it would have kept, and that has the record it has now.
    "the_last_of_the_day_recorded_again": ([
        ("move", "8:00/27", "9:30"), ("record", "8:00/27", "refused"), ("mistake", "8:00", "refused"),
        ("change", 25, "07:00", "Brome", 0), ("withdraw", "8:00/27"), ("record", "8:00/27", "partial"),
        ("undone", "8:00")], [("9:30", "Brome", "in_progress")]),
    "off_the_plan_and_recorded_again": ([
        ("move", "8:00/27", "7:45"), ("record", "8:00/27", "refused"), ("mistake", "8:00", "partial"),
        ("change", 5, "09:00", "Brome", 0), ("withdraw", "8:00/27"), ("record", "8:00/27", "partial"),
        ("change", 50, "10:00", "Clover", 0), ("undone", "8:00")], [("10:00", "Clover", "scheduled")]),
    "given_after_the_changes": ([
        ("move", "8:00/27", "12:00"), ("record", "8:00/27", "refused"), ("mistake", "8:00", "partial"),
        ("change", 25, "07:00", "Brome", 30, 27), ("change", 30, "07:00", "Orchard", 240), ("move", "8:00/27", "12:30"),
        ("change", 33, "07:00", "Clover", 10), ("withdraw", "8:00/27"), ("record", "8:00/27", "done"),
        ("undone", "8:00")], [("12:30", "Clover", "completed")]),
    # Put right once, and again while another stands as given: once that is withdrawn too, the day has its hay.
    "put_right_while_another_was_given": ([
        ("move", "8:00/27", "9:20"), ("record", "8:00", "refused"), ("mistake", "8:00/27", "refused"),
        ("change", 25, "13:00", "Clover", 10), ("change", 28, "11:00", "Brome", 240), ("withdraw", "8:00"),
        ("record", "8:00", "done"), ("undone", "8:00/27"), ("withdraw", "8:00")], [("11:00", "Brome", "scheduled")]),
    # The day keeps the one it was given back when it was put right before, and no other beside it.
    "put_right_twice_around_a_record": ([
        ("move", "8:00/27", "10:30"), ("mistake", "8:00/27", "partial"), ("record", "8:00", "refused"),
        ("change", 25, "07:00", "Brome", 240), ("withdraw", "8:00"), ("record", "8:00", "done"), ("undone", "8:00/27"),
        ("withdraw", "8:00")], [("10:30", "Brome", "scheduled")]),
    "put_right_for_the_change_before": ([
        ("move", "8:00/27", "9:15"), ("record", "8:00/27", "partial"), ("mistake", "8:00", "done"),
        ("change", 25, "07:00", "Brome", 240), ("withdraw", "8:00/27"), ("record", "8:00/27", "partial"),
        ("change", 28, "07:00", "Clover", 240), ("undone", "8:00"), ("withdraw", "8:00/27")],
        [("9:15", "Brome", "scheduled")]),
    "put_right_and_begun_before_the_next_change": ([
        ("move", "8:00/27", "9:30"), ("record", "8:00/27", "done"), ("mistake", "8:00", "refused"),
        ("change", 25, "07:00", "Brome", 60), ("withdraw", "8:00/27"), ("undone", "8:00"), ("record", "8:00/27", "partial"),
        ("mistake", "8:00", "done"), ("change", 50, "10:00", "Clover", 60), ("undone", "8:00")],
        [("9:30", "Brome", "in_progress")]),
    # One that a person moved here with the hay of another day is not that one.
    "moved_back_with_a_later_changes_hay": ([
        ("move", "8:00/27", "8:20"), ("record", "8:00/27", "refused"), ("mistake", "8:00", "refused"),
        ("change", 25, "07:00", "Brome", 240), ("move", "8:00/27", "10:00/28"), ("change", 28, "10:00", "Clover", 120, 28),
        ("withdraw", "8:00/27"), ("move", "8:00/27", "9:30"), ("undone", "8:00")],
        [("8:00", "Brome", "scheduled"), ("9:30", "Clover", "scheduled")]),
    # Given off the plan before the next change: that change found the day given.
    "given_off_the_plan_before_the_next_change": ([
        ("move", "8:00/27", "10:30"), ("record", "8:00", "partial"), ("mistake", "8:00/27", "done"),
        ("change", 25, "07:00", "Brome", 0), ("withdraw", "8:00"), ("undone", "8:00/27"), ("record", "8:00", "done"),
        ("change", 45, "09:00", "Clover", 0), ("mistake", "8:00/27", "done"), ("undone", "8:00/27")], []),
    # Back on the plan with one change's hay, and owed for the next: that one finds it as it is now.
    "put_right_then_refused_by_mistake_again": ([
        ("move", "8:00/27", "9:20"), ("record", "8:00", "refused"), ("mistake", "8:00/27", "refused"),
        ("change", 25, "07:00", "Brome", 240), ("undone", "8:00/27"), ("mistake", "8:00/27", "refused"),
        ("change", 30, "11:00", "Clover", 0), ("withdraw", "8:00"), ("record", "8:00", "refused"), ("withdraw", "8:00"),
        ("undone", "8:00/27")], [("9:20", "Brome", "scheduled")]),
    # A second record was made while the first still stood: no change is asked about a feeding that one always stood on.
    "a_second_record_before_the_first_is_withdrawn": ([
        ("move", "8:00/27", "9:15"), ("record", "8:00", "partial"), ("mistake", "8:00/27", "refused"),
        ("change", 10, "09:00", "Orchard", 0), ("record", "8:00", "partial"), ("withdraw", "8:00"), ("undone", "8:00/27")],
        [("8:00", "Alfalfa", "in_progress")]),
    "recorded_while_it_was_stood_down": ([
        ("move", "8:00/27", "10:30"), ("mistake", "8:00/27", "refused"), ("record", "8:00", "refused"),
        ("change", 3, "11:00", "Brome", 60), ("undone", "8:00/27"), ("mistake", "8:00/27", "done"), ("withdraw", "8:00"),
        ("record", "8:00", "partial"), ("undone", "8:00/27")], [("11:00", "Brome", "scheduled")]),
    # The change before had taken one off, and the next would have it back: not while the day is given off the plan.
    "given_when_the_next_change_has_one_back": ([
        ("move", "8:00/27", "10:00"), ("move", "8:00/28", "12:00"), ("change", 3, "11:00", "Clover", 0),
        ("mistake", "8:00/28", "done"), ("change", 28, "10:00", "Brome", 60), ("record", "8:00", "done"),
        ("undone", "8:00/28")], []),
    # The first change's own mistake is gone when the second's is put right, and a later record stands there: it is asked.
    "put_right_while_an_earlier_changes_is_recorded_again": ([
        ("move", "8:00/27", "10:00"), ("mistake", "8:00", "partial"), ("change", 5, "07:00", "Brome", 10),
        ("mistake", "8:00/27", "done"), ("change", 8, "10:00", "Clover", 240), ("undone", "8:00"),
        ("mistake", "8:00", "refused"), ("undone", "8:00/27"), ("undone", "8:00")], [("7:00", "Brome", "scheduled")]),
    # The day kept its last once: the next change finds that one there, open, also when the day is put right again.
    "the_last_of_the_day_was_open_by_the_next_change": ([
        ("move", "8:00/27", "10:00"), ("move", "8:00/28", "10:30"), ("mistake", "8:00", "refused"),
        ("record", "8:00/27", "done"), ("change", 25, "07:00", "Brome", 240), ("withdraw", "8:00/27"),
        ("record", "8:00/27", "done"), ("change", 70, "09:00", "Orchard", 0), ("undone", "8:00"),
        ("withdraw", "8:00/27")], [("10:30", "Brome", "scheduled")]),
    # The day kept its last while the next change was still owed one: that one stays its last for the first change.
    "the_last_of_the_day_is_owed_for_the_next_change_only": ([
        ("move", "8:00/27", "9:30"), ("move", "8:00/28", "9:45"), ("record", "8:00/27", "done"),
        ("change", 25, "07:00", "Clover", 60), ("mistake", "8:00/28", "done"), ("change", 100, "09:00", "Orchard", 60),
        ("withdraw", "8:00/27"), ("record", "8:00/27", "refused"), ("undone", "8:00/28")],
        [("9:00", "Orchard", "scheduled")]),
    # The last that change took, not the last still marked as its own: the next one has taken that since.
    "the_last_of_the_day_was_taken_by_the_next_change_too": ([
        ("move", "8:00/27", "9:30"), ("move", "8:00/28", "9:45"), ("record", "8:00/27", "done"),
        ("change", 25, "07:00", "Clover", 60), ("mistake", "8:00/28", "done"), ("change", 100, "09:00", "Orchard", 60),
        ("withdraw", "8:00/27"), ("record", "8:00/27", "refused"), ("mistake", "8:00", "done"), ("undone", "8:00/28"),
        ("undone", "8:00")], [("9:00", "Orchard", "scheduled")]),
    # The next change had given that last one its own hay, so the day needs no other. (Nothing here was a mistake.)
    "the_last_of_the_day_has_the_next_changes_hay": ([
        ("move", "8:00/27", "8:20"), ("record", "8:00/27", "partial"), ("move", "8:00/28", "10:00"),
        ("change", 25, "07:00", "Brome", 120), ("move", "8:00/27", "9:00/28"), ("change", 35, "10:00", "Clover", 0),
        ("withdraw", "8:00/27")], [("10:00", "Clover", "scheduled")]),
    # Which was the last goes by when each was then, not by where a person has put one since.
    "one_moved_since_was_not_the_last_of_the_day": ([
        ("move", "8:00/28", "9:45"), ("move", "8:00/27", "9:30"), ("record", "8:00/27", "done"),
        ("mistake", "8:00/28", "done"), ("change", 25, "07:00", "Clover", 60), ("change", 100, "09:00", "Orchard", 60),
        ("withdraw", "8:00/27"), ("record", "8:00/27", "refused"), ("move", "8:00/27", "10:00"),
        ("mistake", "8:00", "done"), ("undone", "8:00/28"), ("undone", "8:00")], [("9:00", "Orchard", "scheduled")]),
    # One that was on another day when a change took it is no last of this one, though it is here again.
    "one_taken_off_another_day_was_not_the_last_of_this_one": ([
        ("move", "8:00/27", "7:05"), ("mistake", "8:00", "refused"), ("change", 10, "10:00", "Brome", 30),
        ("move", "8:00/27", "9:20/29"), ("change", 13, "07:00", "Clover", 240), ("record", "8:00/27", "refused"),
        ("move", "8:00/27", "7:35"), ("change", 16, "10:00", "Fescue", 0), ("undone", "8:00")],
        [("10:00", "Fescue", "scheduled")]),
    # The hay goes back to 8:00, whose own feeding is off the plan, moved that day and once recorded by mistake.
    "the_days_own_was_moved_and_once_recorded": ([
        ("move", "8:00", "8:10"), ("mistake", "8:00", "partial"), ("change", 5, "09:00", "Clover", 30),
        ("undone", "8:00"), ("move", "9:00", "13:00/28"), ("mistake", "7:00", "done"),
        ("change", 8, "08:00", "Orchard", 30), ("undone", "7:00")], [("8:10", "Orchard", "scheduled")]),
    # One that a person brought here since, and then gave a part of, is as much on the plan as one nobody recorded.
    "one_brought_here_since_was_given_in_part": ([
        ("record", "8:00/28", "partial"), ("mistake", "8:00", "refused"), ("change", 45, "10:00", "Brome", 60, 27),
        ("move", "8:00/28", "15:00"), ("withdraw", "8:00/28"), ("record", "8:00/28", "partial"),
        ("change", 90, "11:00", "Clover", 0), ("undone", "8:00")],
        [("15:00", "Brome", "in_progress"), ("8:00", "Alfalfa", "scheduled")]),
    # A change from the 28th on says nothing of this day's own 8:00, so that one doesn't fill the day for it. The 28th's,
    # which a person moved here since, stays as the day's last, with the new hay.
    "one_of_a_changes_first_day_was_moved_here_since": ([
        ("record", "8:00/28", "partial"), ("mistake", "8:00", "refused"), ("change", 3, "10:00", "Fescue", 0, 28),
        ("move", "8:00/28", "9:30"), ("withdraw", "8:00/28"), ("undone", "8:00")],
        [("8:00", "Alfalfa", "scheduled"), ("9:30", "Fescue", "scheduled")]),
    "nor_with_the_days_own_refused": ([
        ("record", "8:00", "refused"), ("record", "8:00/28", "partial"), ("change", 3, "10:00", "Fescue", 0, 28),
        ("move", "8:00/28", "9:30"), ("withdraw", "8:00/28")], [("9:30", "Fescue", "scheduled")]),
    # The first change took tomorrow's 8:00 off its day, and the second gave it back before a person moved it here. The first
    # one's last feeding of today is today's own, not that one.
    "one_given_back_and_moved_here_was_no_last_of_today": ([
        ("record", "7:00", "done"), ("mistake", "8:00", "refused"), ("change", 25, "07:00", "Brome", 0),
        ("change", 55, "08:00", "Clover", 0, 27), ("move", "8:00/27", "9:30"), ("record", "8:00/27", "partial"),
        ("change", 135, "10:00", "Fescue", 0), ("withdraw", "8:00/27"), ("undone", "8:00"), ("withdraw", "7:00")],
        [("8:00", "Brome", "scheduled"), ("9:30", "Clover", "scheduled")]),
    # Off the plan when the change found it, by an ending: with its record gone it is no work for that change either.
    "an_ending_had_taken_it_off": ([
        ("end", 3, 27), ("record", "8:00/27", "refused"), ("move", "8:00/27", "7:15"), ("mistake", "8:00", "refused"),
        ("change", 6, "11:00", "Brome", 0), ("withdraw", "8:00/27"), ("undone", "8:00")],
        [("11:00", "Brome", "scheduled")]),
    # What a record says since, of a feeding that stands on another day by now, gave this day nothing.
    "refused_here_and_corrected_on_another_day": ([
        ("mistake", "7:00", "done"), ("change", 3, "11:00", "Brome", 0), ("record", "8:00", "refused"),
        ("change", 6, "13:00", "Clover", 0), ("move", "8:00", "9:00/28"), ("correct", "8:00", "done"),
        ("undone", "7:00")], [("13:00", "Clover", "scheduled")]),
    "also_once_that_other_day_was_put_right": ([
        ("mistake", "7:00", "done"), ("change", 3, "11:00", "Brome", 0), ("record", "8:00", "refused"),
        ("change", 6, "13:00", "Clover", 0), ("move", "8:00", "9:00/28"), ("mistake", "8:00/28", "done"),
        ("undone", "8:00/28"), ("correct", "8:00", "done"), ("undone", "7:00")], [("13:00", "Clover", "scheduled")]),
    # The record of one that stands on another day by now still stands, and says what the change found.
    "a_record_that_stands_on_another_day": ([
        ("record", "8:00/27", "partial"), ("mistake", "8:00", "refused"), ("move", "8:00", "10:00/28"),
        ("change", 45, "10:00", "Brome", 0, 27), ("move", "8:00/27", "15:00"), ("withdraw", "8:00/27"),
        ("undone", "8:00")], [("15:00", "Brome", "scheduled")]),
    # The day was put right for the first change, and is asked about it again: it keeps the one that it kept then, though
    # that one has the next change's hay, or stands on another day, or was taken off there.
    "put_right_with_the_next_changes_hay": ([
        ("move", "8:00/27", "9:30"), ("record", "8:00/27", "done"), ("change", 25, "07:00", "Brome", 30),
        ("change", 45, "07:00", "Timothy", 0), ("withdraw", "8:00/27"), ("record", "8:00/27", "partial"),
        ("mistake", "8:00", "done"), ("change", 70, "10:00", "Clover", 0), ("undone", "8:00")],
        [("9:30", "Timothy", "in_progress")]),
    "put_right_and_then_moved_away": ([
        ("move", "8:00/27", "9:30"), ("record", "8:00/27", "done"), ("change", 25, "07:00", "Brome", 30),
        ("withdraw", "8:00/27"), ("move", "8:00/27", "9:30/27"), ("record", "8:00/27", "done"), ("mistake", "8:00", "done"),
        ("change", 50, "10:00", "Clover", 0), ("undone", "8:00")], [("10:00", "Clover", "scheduled")]),
    "put_right_and_then_taken_off_another_day": ([
        ("move", "8:00/27", "9:30"), ("record", "8:00/27", "refused"), ("change", 25, "07:00", "Brome", 30),
        ("withdraw", "8:00/27"), ("move", "8:00/27", "9:30/27"), ("mistake", "8:00", "done"),
        ("change", 50, "10:00", "Clover", 0), ("undone", "8:00")], [("10:00", "Clover", "scheduled")]),
    # A feeding brought back on another day is none of this day's: it keeps its last.
    "one_back_on_another_day_does_not_fill_this_one": ([
        ("record", "8:00/28", "partial"), ("mistake", "8:00", "refused"), ("move", "8:00", "10:00/27"),
        ("change", 45, "10:00", "Brome", 0, 27), ("move", "8:00/28", "15:00"), ("undone", "8:00"),
        ("withdraw", "8:00/28")], [("15:00", "Brome", "scheduled")]),
    # Tomorrow's, which that change gave its hay, and which a person has brought here since: it has that hay here too.
    "one_brought_here_since_has_the_new_hay": ([
        ("mistake", "8:00/27", "refused"), ("change", 3, "08:00", "Brome", 30, 27), ("move", "8:00/27", "9:30"),
        ("undone", "8:00/27")], [("8:00", "Alfalfa", "scheduled"), ("9:30", "Brome", "scheduled")]),
    # Withdrawn and recorded again after the change: that new record had kept nothing from it.
    "recorded_again_after_the_change": ([
        ("record", "8:00", "refused"), ("change", 3, "11:00", "Brome", 30), ("mistake", "7:00", "done"),
        ("withdraw", "8:00"), ("record", "8:00", "refused"), ("undone", "7:00")], [("11:00", "Brome", "scheduled")]),
    "and_the_other_way_round": ([
        ("move", "8:00/27", "9:15"), ("mistake", "8:00", "refused"), ("change", 3, "09:00", "Clover", 0),
        ("record", "8:00/27", "done"), ("undone", "8:00"), ("record", "8:00", "refused"), ("withdraw", "8:00/27")],
        [("9:00", "Clover", "scheduled")]),
    # A person moved it to where it stood after the hay changed: it opens as that move says, not as its hay does.
    "moved_again_to_the_same_time": ([
        ("move", "8:00", "9:30"), ("change", 3, "08:00", "Brome", 240), ("mistake", "8:00", "refused"),
        ("move", "8:00", "9:30"), ("change", 13, "11:00", "Clover", 0), ("undone", "8:00")],
        [("11:00", "Clover", "scheduled")]),
    # One off the plan at a change that a later one gave back: the record made on it after that is none it had by then.
    "refused_once_a_later_change_gave_it_back": ([
        ("move", "8:00", "8:30"), ("change", 5, "09:00", "Brome", 30), ("move", "9:00", "9:15/27"),
        ("mistake", "7:00", "done"), ("change", 80, "08:00", "Clover", 30), ("mistake", "8:00", "refused"),
        ("undone", "7:00"), ("undone", "8:00")], [("8:30", "Clover", "scheduled")]),
    # One of the 27th was off the plan until the third change gave it back, though it is on today by now.
    "given_back_on_its_own_day_and_then_moved_here": ([
        ("mistake", "8:00/27", "refused"), ("change", 70, "10:00", "Brome", 0, 27), ("change", 95, "11:00", "Clover", 0),
        ("change", 140, "08:00", "Orchard", 0), ("move", "8:00/27", "7:45"), ("change", 143, "07:00", "Fescue", 30),
        ("undone", "8:00/27")], [("7:45", "Orchard", "scheduled"), ("8:00", "Alfalfa", "scheduled")]),
    # Another day's, that a person had brought here before both changes, stays here for each of them.
    "brought_here_before_two_changes": ([
        ("move", "8:00/28", "7:45"), ("move", "8:00", "9:30"), ("mistake", "7:00", "done"), ("change", 3, "08:00", "Brome", 240),
        ("undone", "7:00"), ("mistake", "8:00", "refused"), ("change", 13, "11:00", "Clover", 0), ("undone", "8:00")],
        [("7:45", "Brome", "scheduled"), ("9:30", "Brome", "scheduled")]),
    # An end had taken the 27th's off, and a change that found it here since, as it is off for that one, leaves it off.
    "off_since_an_end_and_moved_here": ([
        ("record", "8:00/27", "refused"), ("end", 3, 27), ("move", "8:00/27", "7:15"), ("mistake", "8:00", "refused"),
        ("change", 6, "11:00", "Brome", 0), ("withdraw", "8:00/27"), ("undone", "8:00")],
        [("11:00", "Brome", "scheduled")]),
    # A change after an end: one of the 27th that the end took off had a record by then.
    "recorded_between_an_end_and_a_change": ([
        ("end", 3, 27), ("record", "8:00/27", "done"), ("mistake", "8:00", "refused"), ("change", 6, "13:00", "Brome", 0),
        ("withdraw", "8:00/27"), ("undone", "8:00")], [("13:00", "Brome", "scheduled")]),
    # One made when a day was put right stands at the time it was planned for, not at the first of any change's.
    "one_made_when_a_day_was_put_right": ([
        ("mistake", "8:00/27", "partial"), ("change", 3, "13:00", "Orchard", 0), ("record", "13:00", "done"),
        ("change", 48, "09:00", "Fescue", 120), ("change", 53, "11:00", "Orchard", 60), ("mistake", "8:00", "done"),
        ("withdraw", "13:00"), ("record", "13:00", "refused"), ("undone", "8:00/27"), ("undone", "8:00")],
        [("9:00", "Fescue", "scheduled")]),
    # Refused off the plan before the second change, and given on another day by now: today was fed nothing by it.
    "refused_off_the_plan_and_given_on_another_day": ([
        ("mistake", "7:00", "done"), ("change", 3, "09:00", "Brome", 0), ("record", "8:00", "refused"),
        ("change", 6, "13:00", "Clover", 0), ("move", "8:00", "9:00/28"), ("correct", "8:00", "done"),
        ("undone", "7:00")], [("13:00", "Clover", "scheduled")]),
    # A second person's record of the first is kept as a double, and says nothing of how long the later one has stood.
    "a_double_of_the_first_record": ([
        ("record", "8:00", "refused"), ("double", "8:00", "refused"), ("change", 3, "11:00", "Brome", 30),
        ("mistake", "7:00", "done"), ("withdraw", "8:00"), ("record", "8:00", "refused"), ("undone", "7:00")],
        [("11:00", "Brome", "scheduled")]),
}


@pytest.mark.parametrize("mistaken", [False, True], ids=["never_made", "made_and_undone"])
@pytest.mark.parametrize("acts, left", ORDERS.values(), ids=ORDERS)
def test_a_day_is_as_if_the_mistake_had_never_been_made(client, morning, monkeypatch, acts, left, mistaken):
    assert _play(client, morning, monkeypatch, acts, mistaken) == left


def test_one_a_change_planned_had_filled_its_own_day_wherever_a_person_moves_it(client, morning):
    """The 27th's 8:00 is refused ahead by mistake, and the hay goes to 9:00. A person moves that 8:00 to the 29th, and the
    28th's 9:00 to the 27th. The change to 10:00 takes that one off and plans the 27th's own, which they move to the 30th.
    With the refusal withdrawn the 27th still has nothing: the one taken off does not come back."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, theirs, "refused", key="refused-ahead")
    morning.change_again(minutes=3, local_time="09:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-29T21:00:00+00:00")
    taken_off = morning.at("2026-12-28T15:00:00.000000Z")["id"]
    _moved(morning, taken_off, "2026-12-27T15:30:00+00:00")
    morning.change_again(minutes=6, local_time="10:00", hay_type="Clover", hay_lbs=2.5, window_minutes_before=0)
    assert _still_to_give(morning, "2026-12-27") == ["16:00"] and morning.task(taken_off)["status"] == "cancelled"
    _moved(morning, morning.at("2026-12-27T16:00:00.000000Z")["id"], "2026-12-30T21:00:00+00:00")
    morning.withdraw(client, theirs)
    assert _still_to_give(morning, "2026-12-27") == [] and morning.task(taken_off)["status"] == "cancelled"


def test_one_a_change_planned_does_not_fill_the_day_a_person_moved_it_to_for_that_change(client, morning):
    """8:00 is given by mistake, and the hay goes to 9:00. A person moves the 27th's 9:00 to the 26th, where it is refused,
    and moves it back after the hay has changed once more. With 8:00 withdrawn the 26th has its own 9:00: the change that
    planned the other had planned it on the 27th."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=3, local_time="09:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    theirs = morning.at("2026-12-27T15:00:00.000000Z")["id"]
    _moved(morning, theirs, "2026-12-26T15:30:00+00:00")
    morning.record(client, theirs, "refused", key="real-refusal")
    morning.change_again(minutes=6, local_time="09:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-27T15:15:00+00:00")
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["15:00"]
    assert morning.at("2026-12-26T15:00:00.000000Z")["payload"]["hay_type"] == "Clover"


def test_one_a_later_change_planned_does_not_fill_the_day_for_the_change_before_it(client, morning):
    """8:00 is given by mistake, and the hay goes to 9:00, open two hours before. At 7:35 it goes to 7:30, which has gone by
    that day, and a person moves the 27th's 7:30 to 11:15 on the 26th. With 8:00 withdrawn, 9:00 is work: there was no 7:30
    yet when the first change was saved."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=3, local_time="09:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=120)
    morning.change_again(minutes=48, local_time="07:30", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, morning.at("2026-12-27T13:30:00.000000Z")["id"], "2026-12-26T17:15:00+00:00")
    morning.withdraw(client, morning.eight)
    assert sorted(_still_to_give(morning)) == ["15:00", "17:15"]


def test_one_made_as_a_day_was_put_right_does_not_fill_the_day_it_is_moved_to_for_the_change_before(client, morning):
    """7:00 is given by mistake, the 27th's 8:00 is refused ahead, and the hay goes to 11:00. With 7:00 withdrawn the 26th
    gets its 11:00, which a person moves to 12:30 on the 27th. With the refusal withdrawn too the 27th gets its own 11:00:
    the other was still the 26th's when the change was saved."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, morning.seven)
    morning.record(client, theirs, "refused", key="refused-ahead")
    morning.change_again(minutes=3, local_time="11:00", hay_type="Orchard", hay_lbs=1.5, window_minutes_before=0)
    morning.withdraw(client, morning.seven)
    _moved(morning, morning.at("2026-12-26T17:00:00.000000Z")["id"], "2026-12-27T18:30:00+00:00")
    morning.withdraw(client, theirs)
    assert sorted(_still_to_give(morning, "2026-12-27")) == ["17:00", "18:30"]


def test_one_a_change_planned_and_an_end_took_off_does_not_come_back(client, morning):
    """8:00 is partly given by mistake, the hay goes to 9:00, open two hours before, and a person moves the 27th's 9:00 to
    7:30 on the 26th. The hay instruction ends. With 8:00 withdrawn nothing is work."""
    morning.record(client, morning.eight, "partial")
    morning.change_again(minutes=3, local_time="09:00", hay_type="Clover", hay_lbs=1.5, window_minutes_before=120)
    theirs = morning.at("2026-12-27T15:00:00.000000Z")["id"]
    _moved(morning, theirs, "2026-12-26T13:30:00+00:00")
    morning.change_again(minutes=6, ends=True)
    assert morning.task(theirs)["cancel_reason"] == change.END_REASON
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == [] and morning.task(theirs)["cancel_reason"] == change.END_REASON


def test_a_day_a_real_refusal_was_moved_from_is_put_right_once(client, morning):
    """A person moves the 27th's 8:00 to the 26th, where it is refused, and 8:00 is given by mistake. The hay goes to 8:00
    with other hay; the refused one is moved back, and the hay goes to 10:00. With 8:00 withdrawn the 26th gets 10:00, which
    a person moves to the 27th. Refusing 7:00 after that brings no 8:00 back."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T15:30:00+00:00")
    morning.record(client, theirs, "refused", key="real-refusal")
    morning.record(client, morning.eight)
    morning.change_again(minutes=3, local_time="08:00", hay_type="Brome", hay_lbs=1.5, window_minutes_before=0)
    _moved(morning, theirs, "2026-12-27T15:15:00+00:00")
    morning.change_again(minutes=6, local_time="10:00", hay_type="Orchard", hay_lbs=1.5, window_minutes_before=0)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["16:00"]
    _moved(morning, morning.at("2026-12-26T16:00:00.000000Z")["id"], "2026-12-27T18:30:00+00:00")
    morning.record(client, morning.seven, "refused", key="another-refusal")
    assert _still_to_give(morning) == []


def test_one_on_the_plan_at_the_change_before_opened_as_that_hay_says(client, morning):
    """A person has moved the 27th's 8:00 to 9:30 on the 26th, and 8:00 is given by mistake. At 7:00 the hay goes to 6:30,
    open two hours before, and takes 9:30 off. 9:30 is refused by mistake, and at 7:40 the hay goes to 10:00. Without the
    mistakes 6:30 has gone by, so 9:30 keeps the day with that first hay, and is open at 7:40."""
    moved = morning.at(eight(27))["id"]
    _moved(morning, moved, "2026-12-26T15:30:00+00:00")
    morning.record(client, morning.eight)
    morning.change_again(minutes=10, local_time="06:30", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    assert morning.task(moved)["status"] == "cancelled"
    morning.record(client, moved, "refused", key="at-nine")
    morning.change_again(minutes=50, local_time="10:00", hay_type="Clover", hay_lbs=3.0)
    morning.withdraw(client, morning.eight)
    morning.withdraw(client, moved)
    assert _hay(morning, moved) == ("scheduled", None, "Brome")
    assert morning.db.tasks.count_documents({"scheduled_at": TEN, "status": "scheduled"}) == 0


@pytest.mark.parametrize("then", ["another_hay", "an_end"])
def test_a_record_made_since_two_changes_is_none_that_they_found(client, morning, monkeypatch, then):
    """Part of 8:00 is recorded by mistake, the hay goes to 7:00, and then back to 8:00, or ends. Part of 7:00 is recorded
    after that, by mistake too. With both withdrawn, the second change took 7:00 off, as it would have on any day."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, "partial")
    morning.change_again(minutes=3, local_time="07:00", hay_type="Orchard", hay_lbs=2.0, window_minutes_before=0)
    morning.change_again(minutes=5, **({"ends": True} if then == "an_end" else {
        "local_time": "08:00", "hay_type": "Clover", "hay_lbs": 3.0, "window_minutes_before": 60}))
    morning.record(client, morning.seven, "partial", key="at-seven")
    morning.withdraw(client, morning.eight)
    morning.withdraw(client, morning.seven)
    if then == "an_end":
        assert [status for status, _ in morning.stands()] == ["cancelled", "cancelled"]
    else:
        assert morning.stands()[0] == REPLACED and _hay(morning, morning.eight) == ("scheduled", None, "Clover")


def test_a_day_keeps_its_hay_when_one_a_person_moved_was_refused_only_after_the_change(client, morning):
    """8:00 stands at 8:30, and the 9:00 that a change planned in its place is on the 27th, where a person moved it. 7:00
    is given by mistake, the hay goes back to 8:00, and 8:00 is refused by mistake. With both withdrawn it is work again."""
    _moved(morning, morning.eight, "2026-12-26T14:30:00+00:00")
    morning.change_again(minutes=5, local_time="09:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.at(NINE)["id"], "2026-12-27T15:15:00+00:00")
    morning.record(client, morning.seven)
    morning.change_again(minutes=10, local_time="08:00", hay_type="Clover", hay_lbs=3.0)
    morning.record(client, morning.eight, "refused", key="at-eight")
    morning.withdraw(client, morning.seven)
    morning.withdraw(client, morning.eight)
    assert _hay(morning, morning.eight) == ("scheduled", None, "Clover")


def test_one_the_change_before_found_off_the_plan_opened_as_its_hay_says(client, morning):
    """8:00 is given by mistake and the hay goes to 7:00, which can be given from 5:00. 7:00 is refused by mistake, and at
    6:58 the hay goes to 9:00: 7:00 was open by then, and is that day's own whichever is withdrawn first."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="07:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=120)
    morning.record(client, morning.seven, "refused", key="at-seven")
    morning.change_again(minutes=8, local_time="09:00", hay_type="Clover", hay_lbs=3.0)
    morning.withdraw(client, morning.eight)
    morning.withdraw(client, morning.seven)
    assert _hay(morning, morning.seven) == ("scheduled", None, "Brome")
    assert morning.db.tasks.count_documents({"scheduled_at": NINE}) == 0


def test_a_day_whose_own_feeding_is_on_another_day_gets_none_back_for_one_that_was_off_the_plan(client, morning):
    """7:00 is refused by mistake when the hay goes to 10:00, and a person moves the 26th's 10:00 to the 27th. That
    record, on one off the plan, had kept nothing from the 26th: with it withdrawn, 8:00 stays off."""
    morning.record(client, morning.seven, "refused")
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.at(TEN)["id"], "2026-12-27T17:30:00+00:00")
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, REPLACED]


def test_one_an_end_left_open_stays_when_another_mistake_is_withdrawn(client, morning):
    """7:00 is given by mistake. At 6:53 the hay changes to Brome at 7:00, open from 6:30, and at 6:58 the instruction is
    ended. Without the mistake that end had left the Brome. So it still does once a mistaken 8:00 is withdrawn too."""
    morning.record(client, morning.seven)
    morning.change_again(minutes=3, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=8, ends=True)
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {morning.seven} and morning.task(morning.seven)["payload"]["hay_type"] == "Brome"
    morning.record(client, morning.eight, key="once-more")
    morning.withdraw(client, morning.eight)
    assert set(morning.today(client)) == {morning.seven} and morning.task(morning.seven)["payload"]["hay_type"] == "Brome"


def test_a_change_its_own_record_kept_from_one_is_asked_once_no_record_of_it_stands(client, morning, monkeypatch):
    """7:00 is recorded by mistake, and a part of 8:00 while the hay changes to Brome, which is withdrawn. The next change
    finds 8:00 open, and it is refused. Without the 7:00 it is still refused. Without that too, it has the Brome."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.seven)
    morning.record(client, morning.eight, "partial", key="a-part")
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.eight)
    morning.change_again(minutes=45, local_time="10:00", hay_type="Clover", hay_lbs=2)
    morning.record(client, morning.eight, "refused", key="refused-it")
    morning.withdraw(client, morning.seven)
    assert morning.task(morning.eight)["status"] == "skipped"
    morning.withdraw(client, morning.eight)
    assert (morning.task(morning.eight)["status"], morning.task(morning.eight)["payload"]["hay_type"]) == ("scheduled", "Brome")


@ASKS
def test_one_recorded_by_mistake_while_it_was_open_and_moved_since_is_planned_like_any_other(client, morning, monkeypatch, asks):
    """8:00 is open, recorded and withdrawn, and a person moves it to noon. The hay changes: noon is still to come, so it
    is taken off the plan as if nobody had recorded it."""
    monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN + timedelta(minutes=45))
    morning.record(client, morning.eight)
    morning.withdraw(client, morning.eight)
    assert morning.stands()[1] == TO_DO and morning.today(client) == {morning.eight: "due"}
    _moved(morning, morning.eight, "2026-12-26T18:00:00+00:00")
    morning.change_again(minutes=50, **asks)
    assert morning.stands()[1] == (ENDED if "ends" in asks else REPLACED)


@pytest.mark.parametrize("seven", [None, "withdrawn_last", "withdrawn_first", "had_stood_it_down"], ids=[
    "by_itself", "with_seven_given_by_mistake", "with_seven_put_right_before_it", "once_stood_down_by_seven"])
def test_the_day_a_feeding_was_moved_from_has_what_a_change_would_have_planned_there(client, morning, seven):
    """8:00 is refused by mistake, the hay goes to 10:00, and a person moves 8:00 to the 27th. That record kept the change
    from it, and from planning today's 10:00. So did 7:00's, that it was given: nothing is planned while either stands."""
    if seven == "had_stood_it_down":
        morning.record(client, morning.seven, key="at-seven")
    morning.record(client, morning.eight, "refused")
    if seven in {"withdrawn_last", "withdrawn_first"}:
        morning.record(client, morning.seven, key="at-seven")
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.eight, "2026-12-27T20:00:00+00:00")
    if seven in {"withdrawn_first", "had_stood_it_down"}:
        morning.withdraw(client, morning.seven)
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
    morning.withdraw(client, morning.eight)
    assert morning.stands()[1] == REPLACED
    if seven == "withdrawn_last":
        assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
        morning.withdraw(client, morning.seven)
    ten = morning.at(TEN)
    assert set(morning.today(client)) == {ten["id"]}
    assert (ten["status"], ten["payload"]["hay_type"]) == ("scheduled", "Brome") and morning.stands()[1] == REPLACED


def test_the_day_that_another_days_feeding_was_moved_from_has_its_hay_however_far_that_one_is_now(client, morning):
    """A person swaps today's 8:00 and the 27th's. The one that is here now is refused by mistake, the hay goes to 10:00,
    and a person moves it on to the 30th."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, morning.eight, "2026-12-27T15:00:00+00:00")
    _moved(morning, theirs, "2026-12-26T15:00:00+00:00")
    morning.record(client, theirs, "refused")
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, theirs, "2026-12-30T20:00:00+00:00")
    assert morning.db.tasks.count_documents({"scheduled_at": TEN}) == 0
    morning.withdraw(client, theirs)
    assert morning.at(TEN)["status"] == "scheduled" and morning.task(theirs)["cancel_reason"] == change.CANCEL_REASON


def test_one_put_right_for_two_changes_at_once_is_asked_nothing_by_the_second_again(client, morning):
    """8:00 is refused by mistake, and gets new hay, and then goes to 7:20 at 7:25: it is today's last, so today keeps it.
    A person moves it to the 27th. Another mistake there, withdrawn, takes nothing from where they put it."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(local_time="08:00", hay_type="Clover", hay_lbs=2)
    morning.change_again(minutes=35, local_time="07:20", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.eight)
    assert (morning.stands()[1], morning.task(morning.eight)["payload"]["hay_type"]) == (TO_DO, "Brome")
    _moved(morning, morning.eight, "2026-12-27T20:00:00+00:00")
    morning.record(client, morning.eight, "refused", key="at-eight-again")
    morning.withdraw(client, morning.eight)
    assert (morning.stands()[1], morning.task(morning.eight)["payload"]["hay_type"]) == (TO_DO, "Brome")


def test_the_day_a_feeding_was_on_when_the_hay_changed_has_its_own_when_a_person_has_moved_it_here_since(client, morning):
    """Today's 8:00 is on the 27th, and refused there by mistake, when the hay goes to 7:00 at 7:10. That record kept the
    27th's 7:00 from being planned. A person has moved the 8:00 back to today, where it is all there is."""
    _moved(morning, morning.eight, "2026-12-27T15:00:00+00:00")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=20, local_time="07:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.eight, "2026-12-26T16:00:00+00:00")
    seven = {"scheduled_at": "2026-12-27T13:00:00.000000Z", "status": "scheduled"}
    assert morning.db.tasks.count_documents(seven) == 0
    morning.withdraw(client, morning.eight)
    assert morning.db.tasks.count_documents(seven) == 1 and set(morning.today(client)) == {morning.eight}


@pytest.mark.parametrize("before", [False, True], ids=["refused_since", "refused_by_mistake_before"])
def test_one_that_a_later_change_took_off_where_a_person_had_moved_it_stays_off(client, morning, before):
    """7:00 is given by mistake when the hay of 8:00 changes. That is put right, a person moves 8:00 to the 27th, and the
    instruction ends at 7:40, when 8:00 would have been open here. The 27th's own is refused after that, or was by mistake
    before all of it. Neither is about today's 8:00."""
    theirs = morning.at(eight(27))["id"]
    if before:
        morning.record(client, theirs, "refused", key="at-theirs")
    morning.record(client, morning.seven)
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.seven)
    assert (morning.stands()[1], morning.task(morning.eight)["payload"]["hay_type"]) == (TO_DO, "Brome")
    _moved(morning, morning.eight, "2026-12-27T17:00:00+00:00")
    morning.change_again(minutes=50, ends=True)
    ended = ("cancelled", change.END_REASON)
    assert morning.stands()[1] == ended
    if before:
        morning.withdraw(client, theirs)
    else:
        morning.record(client, theirs, "refused", key="at-theirs")
    assert morning.stands()[1] == ended


def test_a_day_is_asked_nothing_for_one_a_change_found_on_another(client, morning):
    """7:00 is given by mistake when the hay of 8:00 changes. That is put right, a person moves 8:00 to the 27th, and the hay
    goes to 10:00, which takes it off there. They move the 27th's 10:00 to the 28th, and what they did stands."""
    morning.record(client, morning.seven)
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.seven)
    _moved(morning, morning.eight, "2026-12-27T17:00:00+00:00")
    morning.change_again(minutes=10, local_time="10:00", hay_type="Clover", hay_lbs=2)
    assert morning.stands()[1] == REPLACED
    ten = morning.at("2026-12-27T16:00:00.000000Z")["id"]
    _moved(morning, ten, "2026-12-28T20:00:00+00:00")
    tomorrow = {"scheduled_at": {"$gte": "2026-12-27T06", "$lt": "2026-12-28T06"}, "status": "scheduled"}
    seven = morning.at("2026-12-27T13:00:00.000000Z")["id"]
    morning.record(client, seven, "refused", key="at-theirs")
    morning.withdraw(client, seven)
    assert morning.db.tasks.count_documents(tomorrow) == 0 and morning.task(ten)["status"] == "scheduled"


def test_a_day_whose_hay_a_person_moved_away_once_it_was_put_right_gets_none_for_another_mistake(client, morning):
    """8:00 is refused and 7:00 given, both by mistake, when the hay of 8:00 changes. A person moves 8:00 to the 27th. Once
    neither stands, it is there with the new hay. That was today's, so today gets no other."""
    morning.record(client, morning.eight, "refused")
    morning.record(client, morning.seven, key="at-seven")
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.eight, "2026-12-27T17:00:00+00:00")
    for one, listed in ((morning.eight, {morning.seven}), (morning.seven, set())):
        morning.withdraw(client, one)
        assert (morning.stands()[1], morning.task(morning.eight)["payload"]["hay_type"]) == (TO_DO, "Brome")
        assert set(morning.today(client)) == listed


def test_nor_when_the_hay_they_moved_away_was_another_days_that_the_change_took_as_todays(client, morning):
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T15:00:00+00:00")
    morning.record(client, theirs, "refused")
    morning.record(client, morning.seven, key="at-seven")
    morning.change_again(local_time="09:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, theirs, "2026-12-28T17:00:00+00:00")
    for one, listed in ((theirs, {morning.seven}), (morning.seven, set())):
        morning.withdraw(client, one)
        assert (morning.task(theirs)["status"], morning.task(theirs)["payload"]["hay_type"]) == ("scheduled", "Brome")
        assert set(morning.today(client)) == listed and morning.stands()[1] in {FED, REPLACED}


def test_a_mistake_on_another_day_asks_no_change_about_this_one(client, morning):
    """The 27th's 7:00 is recorded ahead by mistake, and the hay goes to 10:00. A person moves today's 10:00 to the 28th. A
    mistake at today's 7:00 is withdrawn: no record kept that change from today, so what the person did stands."""
    theirs = morning.at("2026-12-27T13:00:00.000000Z")["id"]
    morning.record(client, theirs, key="recorded-ahead")
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    ten = morning.at(TEN)["id"]
    _moved(morning, ten, "2026-12-28T20:00:00+00:00")
    before = list(morning.db.tasks.find({}))
    morning.record(client, morning.seven, "refused")
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == set() and morning.task(ten)["status"] == "scheduled"
    assert len(list(morning.db.tasks.find({}))) == len(before)


def test_a_day_is_put_right_though_the_same_change_found_a_record_on_another_day(client, morning):
    """The 27th's 7:00 is recorded ahead and stands. Today's was refused by mistake when the hay went to 10:00. With that
    withdrawn today is done: it waits for no record of the 27th's."""
    morning.record(client, morning.at("2026-12-27T13:00:00.000000Z")["id"], key="recorded-ahead")
    morning.record(client, morning.eight, "refused")
    morning.change_again(local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    morning.withdraw(client, morning.eight)
    assert _still_to_give(morning) == ["16:00"] and _is_put_right(morning)


def test_only_the_days_that_feeding_was_on_are_put_right(client, morning, monkeypatch):
    """Two are refused by mistake on two days when the hay changes, and each is withdrawn by itself."""
    theirs, real, days = morning.at(eight(27))["id"], fed._settle_day_of, []

    async def noted(db, scope, row, at, *rest):
        days.append((row["id"], w1.stamp(at)))
        return await real(db, scope, row, at, *rest)
    morning.record(client, morning.eight, "refused")
    morning.record(client, theirs, "refused", key="theirs")
    morning.change_again(local_time="10:00")
    _moved(morning, theirs, "2026-12-28T20:00:00+00:00")
    monkeypatch.setattr(fed, "_settle_day_of", noted)
    morning.withdraw(client, morning.eight)
    assert set(days) == {(morning.eight, EIGHT)}
    days.clear()
    morning.withdraw(client, theirs)
    assert set(days) == {(theirs, eight(27)), (theirs, "2026-12-28T20:00:00.000000Z")}


def test_a_day_a_person_moved_the_hay_from_since_a_change_gets_none_that_change_took_off(client, morning):
    """The 27th's 8:00 is here at 9:00, and today's is open and refused by mistake when the hay goes to 10:00. That takes
    the 9:00 off, since today has its 8:00 still. A person moves the 8:00 to the 27th, so today has none: they did that."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, theirs, "2026-12-26T15:00:00+00:00")
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=45, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.eight, "2026-12-27T20:00:00+00:00")
    morning.withdraw(client, morning.eight)
    assert morning.stands()[1] == TO_DO and set(morning.today(client)) == set()
    assert (morning.task(theirs)["status"], morning.task(theirs)["cancel_reason"]) == REPLACED


@pytest.mark.parametrize("note", [None, "Soak it"], ids=["as_it_was", "with_a_note"])
def test_one_planned_for_again_and_moved_to_another_day_stays_there(client, morning, note):
    """8:00 is refused by mistake. The hay goes to 9:00 and back to 8:00, and a person moves it to the 27th. The first would
    have taken it off the plan and the second put it back, so it is there, with the hay of the second."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {"notes": note}})
    morning.record(client, morning.eight, "refused")
    morning.change_again(local_time="09:00", hay_type="Clover", hay_lbs=2)
    morning.change_again(minutes=10, local_time="08:00", hay_type="Brome", hay_lbs=2.5)
    _moved(morning, morning.eight, "2026-12-27T20:00:00+00:00")
    morning.withdraw(client, morning.eight)
    assert (morning.stands()[1], morning.task(morning.eight)["payload"]["hay_type"]) == (TO_DO, "Brome")
    assert set(morning.today(client)) == set()


def test_a_change_that_starts_later_has_no_say_in_one_that_was_on_a_day_before_it(client, morning):
    """8:00 is open and refused by mistake when the hay goes to 9:00, and then to 10:00 from the 27th. A person moves it to
    the 27th after both. Neither took it: the first found it open, and the second found it on the 26th."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(minutes=45, local_time="09:00", hay_type="Brome", hay_lbs=2.5)
    morning.change_again(minutes=50, local_time="10:00", hay_type="Clover", hay_lbs=2,
                         effective_from="2026-12-27T06:00:00.000000Z")
    _moved(morning, morning.eight, "2026-12-27T20:00:00+00:00")
    morning.withdraw(client, morning.eight)
    assert (morning.stands()[1], morning.task(morning.eight)["payload"]["hay_type"]) == (TO_DO, "Alfalfa")


@pytest.mark.parametrize("first, then, theirs_is, tomorrow", [
    ("08:00", "10:00", ("scheduled", "Brome"), [(16, "Clover")]), ("08:00", "08:00", ("scheduled", "Brome"), []),
    ("10:00", "08:00", ("cancelled", "Alfalfa"), [(16, "Clover")])], ids=[
        "to_another_time", "to_the_time_it_was_planned_for", "back_to_the_time_it_was_planned_for"])
def test_nor_in_one_a_person_had_moved_to_a_day_before_its_first(client, morning, first, then, theirs_is, tomorrow):
    """The 27th's 8:00 is refused by mistake when the hay changes. A person moves it to today, and then the hay changes from
    the 27th. If that is to 8:00 it stands for the 27th's here, and there is no second feeding with its id."""
    theirs = morning.at(eight(27))["id"]
    morning.record(client, theirs, "refused")
    morning.change_again(local_time=first, hay_type="Brome", hay_lbs=2.5)
    _moved(morning, theirs, "2026-12-26T18:00:00+00:00")
    morning.change_again(minutes=10, local_time=then, hay_type="Clover", hay_lbs=2,
                         effective_from="2026-12-27T06:00:00.000000Z")
    morning.withdraw(client, theirs)
    assert (morning.task(theirs)["status"], morning.task(theirs)["payload"]["hay_type"]) == theirs_is
    assert [(w1.utc(t["scheduled_at"]).hour, t["payload"]["hay_type"]) for t in morning.db.tasks.find(
        {"scheduled_at": {"$gte": "2026-12-27T06", "$lt": "2026-12-28T06"}, "status": "scheduled"})] == tomorrow


def test_one_refused_after_two_changes_does_not_keep_the_second_from_its_day(client, morning):
    """7:00 is recorded by mistake while the hay goes to 9:00, and at 7:40 to 2:00 PM. 8:00 was open by then, and the first
    had taken its place already. It is refused after both, and that keeps neither from the day."""
    morning.record(client, morning.seven)
    morning.change_again(local_time="09:00", hay_type="Clover", hay_lbs=2)
    morning.change_again(minutes=50, local_time="14:00", hay_type="Orchard", hay_lbs=1.5)
    morning.record(client, morning.eight, "refused", key="at-eight")
    morning.withdraw(client, morning.seven)
    two = morning.at("2026-12-26T20:00:00.000000Z")
    assert set(morning.today(client)) - {morning.eight} == {two["id"]} and two["payload"]["hay_type"] == "Orchard"


def test_a_change_goes_by_the_window_a_person_gave_one_they_moved_after_the_change_before(client, morning):
    """8:00 is refused by mistake. The hay goes to 8:00 with an hour before it, a person moves 8:00 to 9:00, half an hour
    before it, and at 8:10 the hay changes again. At 9:00 it was not open yet, so it has the hay of that change."""
    morning.record(client, morning.eight, "refused")
    morning.change_again(local_time="08:00", hay_type="Brome", hay_lbs=2.5, window_minutes_before=60)
    _moved(morning, morning.eight, "2026-12-26T15:00:00+00:00")
    morning.change_again(minutes=80, local_time="08:00", hay_type="Clover", hay_lbs=2)
    morning.withdraw(client, morning.eight)
    assert (morning.task(morning.eight)["status"], morning.task(morning.eight)["payload"]["hay_type"]) == ("scheduled", "Clover")


def test_a_day_whose_last_a_change_itself_took_off_keeps_it(client, morning):
    """Today's 8:00 is on the 28th, and the 27th's is here at 3:00 PM. 7:00 is recorded by mistake. The hay goes to 10:00
    once that has gone by, which takes the 3:00 PM off: with nothing given today, that change would have been refused."""
    theirs = morning.at(eight(27))["id"]
    _moved(morning, morning.eight, "2026-12-28T20:00:00+00:00")
    _moved(morning, theirs, "2026-12-26T21:00:00+00:00")
    morning.record(client, morning.seven)
    morning.change_again(minutes=205, local_time="10:00", hay_type="Brome", hay_lbs=2.5)
    assert (morning.task(theirs)["status"], morning.task(theirs)["cancel_reason"]) == REPLACED
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {theirs} and morning.task(theirs)["payload"]["hay_type"] == "Brome"


@ASKS
def test_another_days_feeding_recorded_through_a_change_is_taken_off_though_the_day_was_given(client, morning, asks):
    """The 27th's 8:00 is at 10:00 today and recorded by mistake, so the change leaves it. 7:00 was given today."""
    moved = morning.at(eight(27))["id"]
    _moved(morning, moved, TEN)
    morning.record(client, morning.seven)
    morning.record(client, moved, key="at-ten")
    morning.change_again(**asks)
    morning.withdraw(client, moved)
    assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == (ENDED if "ends" in asks else REPLACED)
    assert morning.today(client) == {morning.seven: "completed"}


def test_a_change_being_saved_now_and_this_cannot_both_go_by_the_day_as_it_was(client, morning, monkeypatch):
    """Every change writes its template, and so does this: whichever is second starts again from what the first left."""
    real, refused = fed.decide, []

    def meanwhile(*args, **more):
        code = None
        try:
            with morning.db.client.start_session() as session, session.start_transaction():
                morning.db.task_templates.update_one({}, {"$set": {"updated_at": "now"}}, session=session)
        except OperationFailure as error:
            code = error.code
        refused.append(code)
        return real(*args, **more)
    monkeypatch.setattr(fed, "decide", meanwhile)
    morning.record(client, morning.seven)
    assert refused == [112] and morning.stands() == [GIVEN, FED]   # 112: a write conflict


def test_any_other_task_is_recorded_and_withdrawn_as_before(client, morning, monkeypatch):
    """Nothing is looked at for another task, nor when a feeding on the plan is recorded. Withdrawing one is, and
    changes nothing: its version is the one in force."""
    plain = {"id": "plain", "tenant_id": "default", "barn_id": BARN, "title": "Grain", "category": "feed",
             "status": "scheduled", "scheduled_at": seven(DAY), "linked_horse_ids": [HORSE], "priority": "standard"}
    morning.db.tasks.insert_one(dict(plain, _id="plain"))
    settle, once, asked, looked = fed.settle, fed._settle_once, [], []

    async def asks(engine, task, **who):
        asked.append(task["id"])
        return await settle(engine, task, **who)

    async def looks(db, scope, task_id, *rest):
        looked.append(task_id)
        await once(db, scope, task_id, *rest)
    monkeypatch.setattr(fed, "settle", asks)
    monkeypatch.setattr(fed, "_settle_once", looks)
    for task_id in ("plain", morning.eight):
        morning.record(client, task_id, key=f"done-{task_id}")
        assert morning.task(task_id)["status"] == "completed" and looked == []
    assert asked == [morning.eight]
    for task_id in ("plain", morning.eight):
        morning.withdraw(client, task_id)
        assert morning.task(task_id)["status"] in fed.WAITING
    assert looked == [morning.eight] and morning.told() == []
    for task_id in ("plain", morning.eight):
        morning.withdraw(client, task_id, expect=404)
    assert len(morning.voided()) == 2
