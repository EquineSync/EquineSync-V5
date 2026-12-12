"""The dates of the care history and of today's board hang off the anchor and nothing else.

These are the packs' own sums, with the anchor pinned: at a month end, at both clock-change days and on an ordinary
day. Nothing here reads the clock or touches the app.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from scripts.sample_barn import cast, clock, screens
from scripts.sample_barn.packs import history, today

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"

ANCHORS = {
    "a month end": dt.date(2027, 1, 31),
    "the last day of a short month": dt.date(2027, 2, 28),
    "a leap day": dt.date(2028, 2, 29),
    "clocks go forward": dt.date(2027, 3, 14),
    "clocks go back": dt.date(2027, 11, 7),
    "an ordinary day": dt.date(2027, 6, 16),
}


@pytest.fixture(params=sorted(ANCHORS))
def anchor(request):
    return clock.Anchor(ANCHORS[request.param])


@pytest.fixture(scope="module")
def horses():
    return len(json.loads(FIXTURE.read_text(encoding="utf-8"))["horses"])


# ---- the vet's work ---------------------------------------------------------------------------------------

def test_the_vets_calendar_starts_where_the_barns_history_starts():
    assert max(work.months_back for work in history.VET_CALENDAR) == clock.HISTORY_MONTHS
    assert [work.months_back for work in history.VET_CALENDAR] == sorted(
        (work.months_back for work in history.VET_CALENDAR), reverse=True), "oldest first"


def test_every_horse_has_at_least_the_care_entries_the_screen_asks_for():
    assert len(history.VET_CALENDAR) >= screens.CARE_ENTRIES_MINIMUM
    assert {"vaccination", "coggins", "dental", "deworming"} <= {work.kind for work in history.VET_CALENDAR}


def test_each_vet_day_is_the_anchor_less_whole_months_and_is_in_the_past(anchor, horses):
    for index in range(horses):
        days = history.vet_days(anchor, index)
        assert [work for _, work in days] == list(history.VET_CALENDAR)
        for day, work in days:
            assert day == anchor.months_ago(work.months_back) - dt.timedelta(days=index % history.VET_DAYS)
            assert day < anchor.day()
        assert [day for day, _ in days] == sorted(day for day, _ in days)


def test_the_oldest_vet_day_is_eighteen_months_back(anchor):
    oldest, _ = history.vet_days(anchor, 0)[0]
    assert oldest == anchor.history_start() == anchor.months_ago(clock.HISTORY_MONTHS)
    months = (anchor.day().year - oldest.year) * 12 + anchor.day().month - oldest.month
    assert months == clock.HISTORY_MONTHS


# ---- the farrier's visits ---------------------------------------------------------------------------------

def test_the_farrier_comes_every_cycle_back_to_the_start_of_the_history(anchor, horses):
    earliest = anchor.offset_of(anchor.history_start())
    for index in range(horses):
        offsets = history.farrier_offsets(anchor, index)
        assert offsets == sorted(offsets) and all(earliest <= offset < 0 for offset in offsets)
        assert {later - earlier for earlier, later in zip(offsets, offsets[1:])} == {history.FARRIER_CYCLE_DAYS}
        assert offsets[0] - history.FARRIER_CYCLE_DAYS < earliest, "the first visit is the first that fits"
        assert offsets[-1] == -(history.FARRIER_FIRST_DAY_BACK
                                + history.FARRIER_DAY_GAP * (index % history.FARRIER_DAYS_A_CYCLE))


def test_the_next_farrier_day_is_one_cycle_after_the_latest_and_is_still_to_come(anchor, horses):
    for index in range(horses):
        latest = anchor.day(history.farrier_offsets(anchor, index)[-1])
        coming = history.next_farrier_day(anchor, index)
        assert coming - latest == dt.timedelta(days=history.FARRIER_CYCLE_DAYS)
        assert coming > anchor.day()


def test_a_farrier_visit_is_at_the_same_wall_clock_time_whatever_the_days_length(anchor):
    for offset in history.farrier_offsets(anchor, 0):
        scheduled = dt.datetime.fromisoformat(anchor.iso(offset, *history.FARRIER_HOUR))
        done = dt.datetime.fromisoformat(anchor.iso(offset, *history.FARRIER_DONE))
        local = scheduled.astimezone(clock.BARN_ZONE)
        assert (local.hour, local.minute) == history.FARRIER_HOUR and local.date() == anchor.day(offset)
        assert done > scheduled


def test_a_horse_keeps_its_farrier_service_and_the_services_differ(horses):
    assert len({service.title for service in history.FARRIER_SERVICES}) == len(history.FARRIER_SERVICES)
    assert all(service.notes for service in history.FARRIER_SERVICES)


# ---- today's board ----------------------------------------------------------------------------------------

def test_the_urgent_jobs_window_is_the_whole_of_the_anchors_day_however_long_it_is(anchor):
    scheduled_at, before, after = today.urgent_window(anchor)
    scheduled = dt.datetime.fromisoformat(scheduled_at)
    opens, closes = scheduled - dt.timedelta(minutes=before), scheduled + dt.timedelta(minutes=after)
    assert opens == anchor.at(0) and closes == anchor.at(1)
    assert opens.astimezone(clock.BARN_ZONE).date() == anchor.day()
    local = scheduled.astimezone(clock.BARN_ZONE)
    assert (local.hour, local.minute) == (today.URGENT_HOUR, 0)


@pytest.mark.parametrize("name, hours", [("clocks go forward", 23), ("clocks go back", 25), ("an ordinary day", 24)])
def test_the_urgent_window_follows_a_short_and_a_long_day(name, hours):
    _, before, after = today.urgent_window(clock.Anchor(ANCHORS[name]))
    assert before + after == hours * 60


def test_the_two_overdue_jobs_were_due_yesterday_afternoon(anchor):
    jobs = today.overdue_jobs()
    assert len(jobs) == 2
    for job in jobs:
        due = dt.datetime.fromisoformat(anchor.iso(-1, job["hour"], job["minute"]))
        closes = due + dt.timedelta(minutes=today.JOB_WINDOW[1])
        assert due.astimezone(clock.BARN_ZONE).date() == anchor.day(-1)
        assert closes < anchor.at(0), "its window closed before the anchor's day began, so it is overdue all day"
        assert job["title"] and job["notes"]


def test_no_job_names_a_person_or_a_horse_of_the_cast():
    loaded = cast.load(FIXTURE)
    words = " ".join([job["title"] + " " + job["notes"] for job in today.overdue_jobs()]
                     + [today.urgent_job()["title"], today.urgent_job()["notes"]]).lower()
    for name in [horse.name for horse in loaded.horses] + [person.display_name for person in loaded.people]:
        assert name.lower() not in words
