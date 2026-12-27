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
    return {"_id": name, "status": status, "scheduled_at": f"2026-12-26T{hour}:00:00.000000Z",
            **({"cancel_reason": reason} if reason else {})}


SEVEN_GIVEN = row("seven", "completed", change.CANCEL_REASON)
OWN = {"seven", "eight", "nine"}


def _picked(rows, planned="eight", elsewhere=None, old=None, **more):
    """``planned``: the feeding the instruction has for the day now. ``elsewhere``: that one, moved to another day.
    ``old``: the id of the one that outlived its version. A create names no feeding: there is none yet."""
    given, steps = fed.decide(rows, OWN, planned, next((r for r in rows if r["_id"] == planned), elsewhere),
                              old=next((r for r in rows if r["_id"] == old), None), **more)
    return {**({"given": given["_id"]} if given else {}), **{how: feeding and feeding["_id"] for how, feeding in steps}}


# ---------------------------------------------------------------- what is picked

@pytest.mark.parametrize("status", sorted(fed.WAITING))
def test_the_days_own_feeding_stops_being_work_once_one_off_the_plan_was_given(status):
    assert _picked([SEVEN_GIVEN, row("eight", status, hour=14)]) == {"given": "seven", "down": "eight"}


@pytest.mark.parametrize("off", [
    row("seven", "skipped", change.CANCEL_REASON), row("seven", "cancelled", change.CANCEL_REASON),
    row("seven", "completed")], ids=["refused", "not_recorded", "on_the_plan"])
def test_nothing_stops_while_nothing_off_the_plan_was_given(off):
    assert _picked([off, row("eight", hour=14)]) == {}


@pytest.mark.parametrize("status", ["completed", "skipped", "in_progress"])
def test_one_someone_started_or_recorded_stands_beside_it(status):
    assert _picked([SEVEN_GIVEN, row("eight", status, hour=14)]) == {"given": "seven"}


def test_another_days_feeding_that_a_person_moved_here_is_left_where_they_put_it():
    assert _picked([SEVEN_GIVEN, row("the-27ths", hour=20)]) == {"given": "seven"}


STOOD_DOWN = row("eight", "cancelled", change.FED_REASON, hour=14)


def test_it_comes_back_once_nothing_off_the_plan_stands_as_given():
    withdrawn = row("seven", "cancelled", change.CANCEL_REASON)
    assert _picked([withdrawn, STOOD_DOWN]) == {"back": "eight"}
    assert _picked([withdrawn, STOOD_DOWN, row("the-27ths", hour=20)]) == {"back": "eight"}


WITHDRAWN = row("seven", "cancelled", change.CANCEL_REASON)


@pytest.mark.parametrize("rows,planned", [
    ([STOOD_DOWN, row("nine", hour=15)], "nine"),
    ([STOOD_DOWN, row("nine", "completed", hour=15)], "eight"), ([{**STOOD_DOWN, "cancel_reason": None}], "eight"),
    ([{**STOOD_DOWN, "cancel_reason": "merged_duplicate"}], "eight")],
    ids=["a_later_change_planned_another", "another_of_its_own_was_given", "the_barn_cancelled_it",
         "a_merge_did"])
def test_it_stays_off_when_the_day_no_longer_needs_it(rows, planned):
    assert _picked([WITHDRAWN, *rows], planned) == {}


def test_it_comes_back_when_nothing_can_be_planned_unless_the_instruction_ended():
    """A later change's own time had gone by that day: the horse still needs its hay."""
    assert _picked([WITHDRAWN, STOOD_DOWN], None) == {"back": "eight"}
    assert _picked([WITHDRAWN, STOOD_DOWN], None, over=frozenset({"eight"})) == {}
    assert _picked([WITHDRAWN, STOOD_DOWN], "nine", taken=True) == {"back": "eight"}
    assert _picked([WITHDRAWN, STOOD_DOWN, row("the-27ths", hour=20)], None) == {}
    assert _picked([WITHDRAWN, STOOD_DOWN, row("nine", "skipped", hour=15)], None) == {}
    # A person had moved the one planned now to another day; this one was still to do when it was stood down.
    assert _picked([WITHDRAWN, STOOD_DOWN], "nine", elsewhere=row("nine", hour=20)) == {"back": "eight"}
    assert _picked([WITHDRAWN, {**STOOD_DOWN, "cancel_reason": change.CANCEL_REASON}], "nine",
                   elsewhere=row("nine", hour=20)) == {}
    assert _picked([WITHDRAWN, {**STOOD_DOWN, "_id": "the-27ths"}], None) == {}


def test_one_moved_past_the_end_of_its_instruction_does_not_come_back():
    """Its planned time was before the end and the time a person moved it to was after, so the end took it off."""
    ended = row("eight", "cancelled", change.END_REASON, hour=16)
    assert _picked([ended], "eight", over=frozenset({"eight"})) == {}
    assert _picked([ended], "eight") == {"back": "eight"}


def test_after_another_change_the_day_has_the_feeding_planned_now_and_not_the_one_stood_down():
    assert _picked([WITHDRAWN, STOOD_DOWN], "nine") == {"create": None}   # that change passed the day over: it was fed
    assert _picked([WITHDRAWN, STOOD_DOWN], "seven") == {"back": "seven"}   # its own time again
    replaced = {**STOOD_DOWN, "cancel_reason": change.CANCEL_REASON}
    assert _picked([WITHDRAWN, replaced], "eight") == {"back": "eight"}


@pytest.mark.parametrize("planned", ["seven", "nine"])
def test_beside_one_a_person_moved_here_nothing_is_added(planned):
    """A change plans nothing on a day that has another day's feeding, so neither does this."""
    assert _picked([WITHDRAWN, STOOD_DOWN, row("the-27ths", hour=20)], planned) == {}
    assert _picked([WITHDRAWN, STOOD_DOWN, row("the-27ths", "cancelled", None, hour=20)], planned) != {}


def test_one_a_person_moved_to_another_day_is_not_made_twice():
    assert _picked([WITHDRAWN], "eight", elsewhere=row("eight", hour=20)) == {}
    assert _picked([WITHDRAWN], "eight", elsewhere=STOOD_DOWN) == {}


def test_nothing_is_made_at_a_time_another_feeding_holds():
    assert _picked([WITHDRAWN], "nine", taken=True) == {}


OLD = row("seven")   # recorded before the change, and its record withdrawn after it


def test_one_that_outlived_its_version_is_what_the_change_would_have_made_of_it():
    assert _picked([OLD], "seven", old="seven") == {"renew": "seven"}
    assert _picked([OLD], "eight", old="seven") == {"replace": "seven", "create": None}
    assert _picked([OLD, STOOD_DOWN], "eight", old="seven") == {"replace": "seven", "back": "eight"}
    assert _picked([OLD], None, old="seven", over=frozenset({"seven"})) == {"replace": "seven"}
    assert _picked([OLD, row("the-27ths", hour=20)], "eight", old="seven") == {"replace": "seven"}
    assert _picked([OLD, row("eight", "completed", hour=14)], "eight", old="seven") == {"replace": "seven"}


def test_it_stays_with_the_new_hay_while_nothing_can_take_its_place():
    """The new version has no time left that day, or its feeding can't be made: a day is not left with none."""
    assert _picked([OLD], None, old="seven") == {"renew": "seven"}
    assert _picked([OLD], "nine", old="seven", taken=True) == {"renew": "seven"}
    assert _picked([OLD], "eight", old="seven", elsewhere=row("eight", hour=20)) == {"renew": "seven"}


def test_one_given_off_the_plan_stands_it_down_like_any_other():
    given = row("eight", "completed", change.CANCEL_REASON, hour=14)
    assert _picked([OLD, given], "nine", old="seven") == {"given": "eight", "down": "seven"}


def _outlived(due=seven(DAY), saves=(("2026-12-26T12:00:00.000000Z", "2026-12-26T06:00:00.000000Z"),), **more):
    """7:00 AM's feeding, its window open from 6:30, of a version saved on the 25th. The change that took its time was
    saved at 6:00, from that day on."""
    feeding = {**row("seven"), "window_start": "2026-12-26T12:30:00.000000Z", **more}
    return fed.outlived(feeding, due, "2026-12-25T06:00:00.000000Z", list(saves))


def test_which_feedings_outlived_their_version():
    assert all(_outlived(status=status) for status in fed.WAITING)
    assert not _outlived(saves=()) and not _outlived(due=None)
    assert not _outlived(saves=[("2026-12-25T06:00:00.000000Z", "2026-12-25T06:00:00.000000Z")])   # its own save
    assert not _outlived(saves=[("2026-12-26T12:00:00.000000Z", "2026-12-26T13:30:00.000000Z")])   # from 7:30 on
    assert _outlived(saves=[("2026-12-26T12:00:00.000000Z", seven(DAY))])   # from its very time on
    assert not _outlived(scheduled_at=eight(DAY)) and not _outlived(due=seven(25))   # a person moved it
    assert not _outlived(status="in_progress") and not _outlived(status="completed")
    assert not _outlived(status="cancelled", cancel_reason=change.CANCEL_REASON)
    assert not _outlived(window_start=None)


def test_one_already_open_when_the_first_such_change_was_saved_stays_whenever_that_change_starts():
    opened, later = "2026-12-26T12:30:00.000000Z", ("2026-12-26T12:45:00.000000Z", "2026-12-26T06:00:00.000000Z")
    assert not _outlived(saves=[(opened, "2026-12-26T06:00:00.000000Z")]) and not _outlived(saves=[later])
    assert _outlived(saves=[("2026-12-25T18:00:00.000000Z", "2026-12-26T12:45:00.000000Z")])   # open before its first
    assert _outlived(saves=[("2026-12-25T18:00:00.000000Z", "2026-12-26T06:00:00.000000Z"), later])   # moment, or since


@pytest.mark.parametrize("stored,outcomes_standing,says", [
    (("cancelled", change.CANCEL_REASON), ["done"], "completed"), (("scheduled", None), ["done"], "completed"),
    (("scheduled", None), ["refused"], "skipped"), (("scheduled", None), ["skipped", "done"], "completed"),
    (("completed", None), ["refused"], "skipped"), (("completed", None), [], "due"), (("skipped", None), [], "due"),
    (("completed", change.CANCEL_REASON), [], "cancelled"), (("skipped", change.FED_REASON), [], "cancelled"),
    (("in_progress", None), [], "due"), (("overdue", None), [], "overdue"),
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


def test_the_newest_version_with_a_time_that_day_is_the_one_planned():
    def between(start, end, name):
        return {"from": f"2026-12-26T{start}:00:00.000000Z", "until": f"2026-12-26T{end}:00:00.000000Z", "version_id": name}
    times = {"v1": seven(DAY), "v2": eight(DAY), "v3": "2026-12-26T15:00:00.000000Z", "never": None}
    early, middle, late = between(10, 13, "v1"), between(13, 15, "v2"), between(15, 20, "v3")
    assert fed.planned_now([early], times) is None   # it ended as its own time came
    assert fed.planned_now([early, middle], times) == "v2"
    assert fed.planned_now([late, middle, early], times) == "v3"
    assert fed.planned_now([middle, {**late, "version_id": "never"}], times) == "v2"
    assert fed.planned_now([between(14, 15, "v2")], times) == "v2"
    assert fed.planned_now([], times) is None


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
    return Morning(db)


class Morning:
    def __init__(self, db):
        self.db = db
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

    def record(self, client, task_id, outcome="done", key="from-the-stall", expect=200):
        made = client.post(f"/api/tasks/{task_id}/complete", headers=self.headers, json={
            "client_completion_id": key, "outcome": outcome, "notes": "Recorded at the stall"})
        assert made.status_code == expect, made.text[:300]
        return made.json()

    def withdraw(self, client, task_id, expect=200, **more):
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


def _stored_and_no_more(client, morning, monkeypatch, task_id):
    """The server stops after storing the record and before marking the feeding done."""
    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(task_engine.TaskEngine, "_record_task_evidence", stops)
        with pytest.raises(RuntimeError):
            morning.record(client, task_id)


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
    assert morning.stands() == [TO_DO, FED] and len(morning.voided()) == 1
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
    assert morning.stands() == [("completed", None), FED] and answers[0]["task_status"] == "completed"


def test_two_corrections_of_one_record_at_once_leave_what_the_record_says(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="07:00")
    answers = _at_once(client, morning, _correcting(morning.seven, recorded, "refused", 2),
                       _correcting(morning.seven, recorded, "partial"), once_read=True)
    assert morning.stands() == [("skipped", None), FED] and answers[0]["task_status"] == "skipped"
    assert answers[1]["task_status"] == outcomes.OPEN_STATUS   # as the day has it, not as the change had left it


def test_a_correction_applied_twice_at_once_puts_it_back_on_the_plan(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    morning.change_again(local_time="07:00")
    answers = _at_once(client, morning, _correcting(morning.seven, recorded, "partial"))
    assert [a["task_status"] for a in answers] == [outcomes.OPEN_STATUS] * 2
    assert morning.db.task_outcome_corrections.find_one({})["task_status"] == outcomes.OPEN_STATUS
    assert morning.stands() == [(outcomes.OPEN_STATUS, None), FED]


def test_withdrawing_what_nobody_recorded_is_not_said_to_have_gone_through(client, morning, monkeypatch):
    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(fed, "_settle_once", stops)
        with pytest.raises(RuntimeError):
            morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, TO_DO]
    morning.withdraw(client, morning.eight, expect=404)
    assert morning.stands() == [GIVEN, FED]   # the day is put right all the same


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
    takes the moved one as today's too. Then 7:00 is recorded: neither is work, and only the one planned now comes back."""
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
    assert set(morning.today(client)) == {moved}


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
    assert moved in morning.today(client)
    for _ in range(2):   # a resend changes nothing more
        morning.record(client, morning.seven)
        assert morning.today(client) == {morning.seven: "completed"}
        assert (morning.task(moved)["status"], morning.task(moved)["cancel_reason"]) == FED
    morning.withdraw(client, morning.seven)
    assert set(morning.today(client)) == {moved}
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


@pytest.mark.parametrize("left_as_it_was", [False, True], ids=["updated", "left_as_it_was"])
def test_one_a_change_took_and_a_later_change_found_elsewhere_is_left_where_a_person_puts_it_next(
        client, morning, left_as_it_was):
    """One change took it for today. A person moved it back to the 27th, where the change to 8:00 found it. Moved to that
    time today once more, it is a feeding they put there beside today's own."""
    moved = _kept(client, morning, "already_open")[0] if left_as_it_was else _taken(morning)
    ten = {k: morning.task(moved)[k] for k in ("scheduled_at", "window_start", "window_end")}
    morning.db.tasks.update_one({"id": moved}, {"$set": {
        "scheduled_at": "2026-12-27T14:00:00+00:00", "window_start": "2026-12-27T13:30:00+00:00"}})
    morning.change_again(minutes=80 if left_as_it_was else 15, local_time="08:00", hay_type="Brome", hay_lbs=2.5)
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


def test_one_barn_that_cannot_be_read_stops_no_other(client, morning, monkeypatch):
    """Whichever is read first. The sweep still says that it failed."""
    eight_ = morning.db.tasks.find_one({"id": morning.eight})
    morning.db.tasks.insert_one({**eight_, "_id": "elsewhere", "id": "elsewhere", "barn_id": "another-barn"})
    read, barns = fed._may_have_stopped, []

    async def reads(db, tenant_id, barn_id, feedings):
        barns.append(barn_id)
        if len(barns) == 1:
            raise RuntimeError("it could not be read")
        return await read(db, tenant_id, barn_id, feedings)
    monkeypatch.setattr(fed, "_may_have_stopped", reads)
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


@pytest.mark.parametrize("now, finished", [("2026-12-25T12:00:00.000000Z", True), ("2027-01-01T12:00:00.000000Z", True),
                                           ("2027-01-03T12:00:00.000000Z", False)],
                         ids=["the_day_before", "within_the_week", "after_it"])
def test_the_sweep_looks_a_week_back_and_at_what_can_be_recorded_ahead(client, morning, monkeypatch, now, finished):
    _withdrawal_stopped(client, morning, monkeypatch, "before_its_day")
    _swept(client, now)
    assert morning.stands()[1] == (TO_DO if finished else FED) and len(morning.voided()) == finished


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
    _day_not_put_right(monkeypatch, lambda: _swept(client, AFTER_EIGHT))
    assert [m["task_id"] for m in morning.db.care_misses.find({})] == ["plain"]
    assert sorted(_swept(client, AFTER_EIGHT)) == sorted(["plain", morning.eight])   # and the next sweep has the rest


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


def test_the_first_save_that_took_its_time_is_the_one_that_counts_however_they_are_read(client, morning):
    """8:00 is recorded ahead. A change before its window opened took its time, and another followed at 7:35."""
    morning.record(client, morning.eight)
    morning.change_again(minutes=5, local_time="09:00")
    morning.change_again(minutes=45, local_time="10:00")
    proofs = sorted(morning.db.care_assignment_proofs.find({}), key=lambda p: p["created_at"], reverse=True)
    for proof in proofs:
        morning.db.care_assignment_proofs.replace_one({"_id": proof["_id"]}, {**proof, "result": {}})
    for n, proof in enumerate(proofs):
        morning.db.care_assignment_proofs.insert_one({**proof, "_id": f"latest-first-{n}", "id": f"latest-first-{n}"})
    morning.withdraw(client, morning.eight)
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
    assert morning.stands() == [REPLACED, FED]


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
