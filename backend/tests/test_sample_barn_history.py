"""The dates of the care history and of today's board hang off the anchor and nothing else.

These are the packs' own sums, with the anchor pinned: at a month end, at both clock-change days and on an ordinary
day. Nothing here reads the clock or touches the app.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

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


@pytest.fixture(scope="module")
def herd():
    """The fixture's horses, built: some carry ``hooves`` and most do not."""
    built = cast.load(FIXTURE).horses
    assert [horse for horse in built if horse.hooves] and [horse for horse in built if not horse.hooves]
    return built


#: Every interval the cast may give, in days: a week to the longest.
CYCLES = [weeks * history.DAYS_A_WEEK for weeks in range(1, cast.MAX_FARRIER_WEEKS + 1)]


# ---- the vet's work ---------------------------------------------------------------------------------------

def test_the_vets_calendar_starts_where_the_barns_history_starts():
    assert max(work.months_back for work in history.VET_CALENDAR) == clock.HISTORY_MONTHS
    assert [work.months_back for work in history.VET_CALENDAR] == sorted(
        (work.months_back for work in history.VET_CALENDAR), reverse=True), "oldest first"


def test_every_horse_has_at_least_the_care_entries_the_screen_asks_for():
    assert len(history.VET_CALENDAR) >= screens.CARE_ENTRIES_MINIMUM
    assert {"vaccination", "coggins", "dental", "deworming"} <= {work.kind for work in history.VET_CALENDAR}


def test_each_vet_day_is_the_anchor_less_whole_months_and_is_in_the_past(anchor, horses):
    """Each piece of the calendar falls in the week before the anchor less its months, the same for every piece
    of one horse, and horses at neighbouring places in the barn are seen on different days."""
    for index in range(horses):
        days = history.vet_days(anchor, index)
        assert [work for _, work in days] == list(history.VET_CALENDAR)
        early = {(anchor.months_ago(work.months_back) - day).days for day, work in days}
        assert len(early) == 1 and 0 <= early.pop() < history.VET_DAYS, f"horses[{index}]"
        assert all(day < anchor.day() for day, _ in days)
        assert [day for day, _ in days] == sorted(day for day, _ in days)
    firsts = {history.vet_days(anchor, index)[0][0] for index in range(min(horses, history.VET_DAYS))}
    assert len(firsts) == min(horses, history.VET_DAYS)


def test_the_oldest_vet_day_is_eighteen_months_back(anchor):
    oldest, _ = history.vet_days(anchor, 0)[0]
    assert oldest == anchor.history_start() == anchor.months_ago(clock.HISTORY_MONTHS)
    months = (anchor.day().year - oldest.year) * 12 + anchor.day().month - oldest.month
    assert months == clock.HISTORY_MONTHS


# ---- the farrier's visits ---------------------------------------------------------------------------------

def test_the_farrier_comes_every_cycle_back_to_the_start_of_the_history(anchor, horses):
    """Every eight weeks, the earliest visit on or before the start of the history and less than a cycle before
    it, so the farrier's history reaches as far back as the vet's. Horses at neighbouring places in the barn are
    seen on different days."""
    start = anchor.offset_of(anchor.history_start())
    cycle = history.FARRIER_CYCLE_DAYS
    for index in range(horses):
        offsets = history.farrier_offsets(anchor, index)
        assert offsets == sorted(offsets) and all(offset < 0 for offset in offsets)
        assert {later - earlier for earlier, later in zip(offsets, offsets[1:])} == {cycle}
        assert offsets[0] <= start < offsets[0] + cycle, f"horses[{index}]"
        assert anchor.day(offsets[0]) <= anchor.months_ago(clock.HISTORY_MONTHS)
    latest = {history.farrier_offsets(anchor, index)[-1] for index in range(history.FARRIER_DAYS_A_CYCLE)}
    assert len(latest) == history.FARRIER_DAYS_A_CYCLE


def test_the_next_farrier_day_is_one_cycle_after_the_latest_and_is_still_to_come(anchor, horses):
    for index in range(horses):
        latest = anchor.day(history.farrier_offsets(anchor, index)[-1])
        coming = history.next_farrier_day(anchor, index)
        assert coming - latest == dt.timedelta(days=history.FARRIER_CYCLE_DAYS)
        assert coming > anchor.day()


def test_a_horse_the_cast_says_nothing_about_keeps_the_seeds_eight_weeks(herd):
    plain = [horse for horse in herd if not horse.hooves]
    assert {history.cycle_days(horse) for horse in plain} == {history.FARRIER_CYCLE_DAYS} == {8 * history.DAYS_A_WEEK}


def test_a_horse_with_hooves_is_seen_as_often_as_the_cast_says(anchor, herd):
    for index, horse in enumerate(herd):
        if not horse.hooves:
            continue
        cycle = history.cycle_days(horse)
        assert cycle == horse.hooves.farrier_weeks * 7
        offsets = history.farrier_offsets(anchor, index, cycle)
        assert {later - earlier for earlier, later in zip(offsets, offsets[1:])} == {cycle}, f"horses[{index}]"
        assert history.next_farrier_day(anchor, index, cycle) - anchor.day(offsets[-1]) == dt.timedelta(days=cycle)


def test_whatever_the_interval_the_latest_visit_is_past_and_the_next_is_still_to_come(anchor, horses):
    """From a week to the longest interval, for a horse at any place in the barn: the visits reach back to the
    start of the history, none is today, and the next one is after today, so nothing is seeded overdue."""
    start = anchor.offset_of(anchor.history_start())
    for cycle in CYCLES:
        for index in range(min(horses, 2 * history.FARRIER_DAYS_A_CYCLE)):
            offsets = history.farrier_offsets(anchor, index, cycle)
            assert offsets and offsets == sorted(offsets) and all(offset < 0 for offset in offsets)
            assert {later - earlier for earlier, later in zip(offsets, offsets[1:])} <= {cycle}
            assert -cycle < offsets[-1], "the latest visit is less than one interval back"
            assert offsets[0] <= start < offsets[0] + cycle, "the history reaches its start, and no further"
            assert history.next_farrier_day(anchor, index, cycle) > anchor.day()
            assert history.next_farrier_day(anchor, index, cycle) == anchor.day(offsets[-1] + cycle)


def test_the_feet_the_app_marks_as_shod_are_the_ones_the_cast_names():
    assert set(history.SHOES_ON) == set(cast.SHOD) == set(history.OWN_COST)
    assert history.SHOES_ON["none"] == ()
    assert history.SHOES_ON["front"] == ("LF", "RF") and history.SHOES_ON["hind"] == ("LH", "RH")
    assert history.SHOES_ON["all"] == ("LF", "RF", "LH", "RH")


def test_the_casts_wording_heads_every_visit_and_its_note_follows_on_the_latest(herd):
    with_note = without_note = 0
    for index, horse in enumerate(herd):
        if not horse.hooves:
            continue
        visits = history.farrier_visits(horse, index, 5)
        assert len(visits) == 5
        assert {visit.title for visit in visits} == {history.OWN_TITLE} == {"Farrier visit"}
        assert {visit.shoes_on for visit in visits} == {history.SHOES_ON[horse.hooves.shod]}
        assert all(visit.notes == horse.hooves.shoes for visit in visits[:-1]), "as written, and nothing after it"
        latest = visits[-1].notes
        if horse.hooves.note:
            with_note += 1
            assert latest.startswith(horse.hooves.shoes) and latest.endswith(horse.hooves.note)
            between = latest[len(horse.hooves.shoes):-len(horse.hooves.note)]
            assert between in (" ", ". "), "the two are joined on one line and neither is changed"
        else:
            without_note += 1
            assert latest == horse.hooves.shoes
    assert with_note and without_note, "the fixture has a horse with a note and one without"


def test_wording_that_ends_a_sentence_is_not_given_a_second_full_stop():
    assert history._after("Shod in front.", "Stands well") == "Shod in front. Stands well"
    assert history._after("Shod in front", "Stands well") == "Shod in front. Stands well"


def test_nothing_is_read_out_of_the_casts_wording(herd):
    """Two horses with the same wording and different ``shod`` get the feet ``shod`` names, not the wording's."""
    index, horse = next((index, horse) for index, horse in enumerate(herd) if horse.hooves)
    for shod in cast.SHOD:
        own = cast.Hooves(shod=shod, shoes=horse.hooves.shoes, farrier_weeks=horse.hooves.farrier_weeks)
        visits = history.farrier_visits(cast.Horse(name="x", owner="x", lives_in="stall", hooves=own), index, 2)
        assert {visit.shoes_on for visit in visits} == {history.SHOES_ON[shod]}
        assert {visit.notes for visit in visits} == {horse.hooves.shoes}


def test_a_horse_without_hooves_gets_one_of_the_seeds_services_by_its_place(herd):
    for index, horse in enumerate(herd):
        if horse.hooves:
            continue
        service = history.FARRIER_SERVICES[index % len(history.FARRIER_SERVICES)]
        visits = history.farrier_visits(horse, index, 4)
        assert {visit.title for visit in visits} == {service.title}
        assert [visit.notes for visit in visits] == [service.notes[n % len(service.notes)] for n in range(4)]
        assert {visit.shoes_on for visit in visits} == {service.shoes_on}


def test_a_farrier_visit_is_at_the_same_wall_clock_time_whatever_the_days_length(anchor):
    for offset in history.farrier_offsets(anchor, 0):
        scheduled = dt.datetime.fromisoformat(anchor.iso(offset, *history.FARRIER_HOUR))
        done = dt.datetime.fromisoformat(anchor.iso(offset, *history.FARRIER_DONE))
        local = scheduled.astimezone(clock.BARN_ZONE)
        assert (local.hour, local.minute) == history.FARRIER_HOUR and local.date() == anchor.day(offset)
        assert done > scheduled


def test_a_horse_keeps_its_farrier_service_and_the_services_differ():
    """A horse without ``hooves`` has one of the seed's services on every visit, and two such horses next to each
    other in the file have different ones."""
    assert len({service.title for service in history.FARRIER_SERVICES}) == len(history.FARRIER_SERVICES)
    assert all(service.notes for service in history.FARRIER_SERVICES)
    loaded = cast.load(FIXTURE)
    plain = {index: horse for index, horse in enumerate(loaded.horses) if not horse.hooves}
    assert any(index + 1 in plain for index in plain), "the fixture has two such horses next to each other"
    titles = {}
    for index, horse in plain.items():
        visits = history.farrier_visits(horse, index, 3)
        assert len(visits) == 3 and len({visit.title for visit in visits}) == 1, f"horses[{index}]"
        assert {visit.title for visit in visits} <= {service.title for service in history.FARRIER_SERVICES}
        titles[index] = visits[0].title
    for index in plain:
        if index + 1 in plain:
            assert titles[index] != titles[index + 1], f"horses[{index}] and horses[{index + 1}]"


# ---- today's board ----------------------------------------------------------------------------------------

def test_the_feeds_the_board_calls_overdue_are_ticked_off_by_the_shifts_groom_at_the_meals_time(anchor):
    """The pack's own steps, with a stand-in for the app's board: each feed the board calls overdue is ticked off
    once, by the groom who works that meal's shift, at its time moved by its meal's minutes. A feed that is only
    due, and a job that is not a feed, are left alone."""
    loaded = cast.load(FIXTURE)
    staff = {person.shift: person.key for person in loaded.people
             if person.role == "barn_staff" and person.signs_in and person.shift}
    assert set(today.MEAL_SHIFT.values()) <= set(staff), "the fixture has a groom on each shift"
    feeds = [{"id": f"feed-{meal}", "category": "feed", "status": "overdue", "payload": {"meal": meal},
              "scheduled_at": anchor.iso(0, hour, 0)}
             for meal, hour in (("morning", 6), ("midday", 12), ("evening", 17))]
    board = {"groups": {"due_now": feeds + [
        {"id": "feed-due", "category": "feed", "status": "due", "payload": {"meal": "evening"},
         "scheduled_at": anchor.iso(0, 18, 0)},
        {"id": "job", "category": "custom", "status": "overdue", "scheduled_at": anchor.iso(0, 7, 0)}]}}
    ticked, made = [], iter(range(10))

    class Session:
        def __init__(self, who):
            self.who = who

        def get(self, path):
            assert path == "/tasks/today"
            return board

        def post(self, path, body):
            if path == "/tasks/bulk-complete":
                ticked.extend((self.who, item["task_id"], item["completed_at"]) for item in body["items"])
                return {"succeeded": len(body["items"])}
            assert path == "/tasks"
            return {"task": {"id": f"made-{next(made)}"}}

    class StandIn:
        def as_(self, who):
            return Session(who)

    manager = next(person.key for person in loaded.people if person.role == "barn_manager")
    people = {person.key: f"user-{person.key}" for person in loaded.people}
    run = SimpleNamespace(cast=loaded, anchor=anchor, driver=StandIn(), made={"keeper": manager, "people": people})
    today.build(run)

    expected = []
    for task in feeds:
        meal = task["payload"]["meal"]
        at = dt.datetime.fromisoformat(task["scheduled_at"]) + dt.timedelta(minutes=today.FEED_DONE_MINUTES.get(
            meal, today.DEFAULT_FEED_DONE_MINUTES))
        expected.append((staff[today.MEAL_SHIFT[meal]], task["id"], at))
    assert sorted((who, task_id, dt.datetime.fromisoformat(done)) for who, task_id, done in ticked) == sorted(expected)
    assert run.made["today"]["feeds_ticked_off"] == len(feeds)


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
