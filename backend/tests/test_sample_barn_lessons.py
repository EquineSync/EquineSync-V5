"""The lessons, the group lesson and the show (screen row 5), seeded whole and read back.

Two seed runs against the app's test database, the training packs' switches on:

1. the fixture as it is, anchored at a month end on a weekday, at an hour when that day's lesson has ended:
   every rider has a rider record and a lesson a week, done up to that hour and to come after it, a minor
   rider's lessons rest on a consent the barn's manager records, the group lesson's next date is full with one
   rider waitlisted, and the show has its entries, a full division, ride times and a trailer each way;
2. the same cast with the child who rides made younger than the app gives lessons to, and fewer families than a
   full group date needs, anchored at a clock-change day, with the show's switch off: the child has a rider record
   and no lessons, the group date is not filled, the show is not built, and the report says each.

What each run stored is read back before the next. The group date is the app's next date, by its own clock, at
any anchor, so its reads are made right after the first run. A script run is anchored on today, which puts that
date at least two days ahead; this module's anchors are pinned on other days, so the opening's weekday is counted to
land where a run on today would put it (``_days_on_from_today``), whatever the hour the module runs at. Every body
the three packs send in the first run is kept, and none holds an amount.

People are named by role or by their place in the cast, never by name. Nothing here counts the cast.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.sample_barn import cast as casting
from scripts.sample_barn import clock, locks, screens, settings, tags, teardown
from scripts.sample_barn import run as running
from scripts.sample_barn.driver import Driver
from scripts.sample_barn.packs import all_packs, group, lessons, messages, show

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
#: The domains of the fixture's own addresses, as the run's setting names them.
FIXTURE_DOMAINS = ",".join(sorted({row["email"].rpartition("@")[2]
                                   for row in json.loads(FIXTURE.read_text(encoding="utf-8"))["people"]
                                   if row.get("email")}))
PASSWORD = "not-a-real-password-" + uuid.uuid4().hex[:6]
MONTH_END = dt.date(2027, 3, 31)            # a Wednesday: a rider has a lesson on the anchor's own day
#: The first run is anchored at this hour at the barn on that day, when the day's lesson has ended.
FIRST_RUN_AT = clock.local_instant(MONTH_END, 16, 0)
CLOCK_CHANGE_DAY = dt.date(2027, 3, 14)      # clocks go forward at the barn

#: The one setting the training packs' switches share; the value that turns every one of them on, and the same
#: with the show's switch off.
TRAINING_SETTING = screens.LESSONS_SWITCH.setting
TRAINING = sorted({switch.feature for pack in all_packs() for switch in pack.SWITCHES
                   if switch.setting == TRAINING_SETTING})
TRAINING_ON = ",".join(TRAINING)
EVENTS_OFF = ",".join(feature for feature in TRAINING if feature != screens.EVENTS_SWITCH.feature)
TRAINING_PACKS = (lessons, group, show)

#: Words that would make a key of a body an amount of money.
MONEY = {"price", "amount", "cost", "fee", "cents", "currency", "rate", "total", "charge", "payment", "balance"}


def _emptied(database) -> None:
    """The app's database with no row in it, the way the suite's own ``isolated_app_database`` leaves it: the
    session's app keeps its background jobs running, and a comparison of every collection needs a database nobody
    else has work in. Only on this machine: the seed's own two locks must pass for the database, and it must not be
    the one remote database they let the seed write to."""
    env = {**os.environ, "DB_NAME": database.name, locks.SECOND_SETTING: database.name}
    assert locks.refusal(env) is None and database.name != locks.STAGING_DATABASE, (
        "this module empties the app's database, so it runs only against a MongoDB on this machine")
    # And of the server itself, before any row is deleted: a port on this machine can lead to a server elsewhere.
    locks.require_server_unlocked(env, database.client.list_database_names())
    for name in database.list_collection_names():
        if not name.startswith("system."):
            database[name].delete_many({})


def _tagged(database, collection, **where):
    return list(database[collection].find({**tags.TAG_FILTER, **where}, {"_id": 0}))


@contextlib.contextmanager
def _bodies_by_pack(sent):
    """Every request the training packs make while they build, with its body: (pack, method, path, body)."""
    from scripts.sample_barn import driver as driving
    asking = driving.Session.request
    building = []

    def request(self, method, path, *, expect=(200, 201), **kwargs):
        if building:
            sent.append((building[-1], method, path, kwargs.get("json")))
        return asking(self, method, path, expect=expect, **kwargs)

    def wrapped(pack):
        build = pack.build

        def build_and_say(run):
            building.append(pack.NAME)
            try:
                return build(run)
            finally:
                building.pop()
        return build_and_say

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(driving.Session, "request", request)
        for pack in TRAINING_PACKS:
            patch.setattr(pack, "build", wrapped(pack))
        yield


def _keys(value):
    """Every key of a body, at any depth."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield str(key)
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def _fewer_families(sheet):
    """The fixture changed so that its first child who rides is younger than the app gives lessons to, and then,
    family by family from the last, until there are fewer than a full group date needs: an adult who rides for
    themselves stops riding, and a guardian's child is made as young."""
    changed = copy.deepcopy(sheet)
    rows = {row["key"]: row for row in changed["people"]}
    child = next(row for row in changed["people"] if row["role"] == "minor_rider" and row.get("rides"))
    child["age"] = casting.YOUNGEST_IN_LESSONS - 1
    while len(families := casting.build(changed).families()) >= group.families_needed():
        adult, rider = families[-1]
        if rider is adult:
            rows[adult.key]["rides"] = False
            rows[adult.key].pop("age", None)
        else:
            rows[rider.key]["age"] = casting.YOUNGEST_IN_LESSONS - 1
    return changed, child["key"]


def _days_on_from_today(anchor):
    """The days from ``anchor`` the group opening's weekday is counted (``group.DAYS_ON``) so that it falls on
    the weekday ``group.DAYS_ON`` days after today at the barn, as on a run anchored on today."""
    return (clock.anchor_now().today - anchor).days % 7 + group.DAYS_ON


def _own_horse(cast, person):
    """The name of the first horse the file gives ``person``, or None."""
    return next((horse.name for horse in cast.horses if horse.owner == person.key), None)


def _show_pairs(cast):
    """Every adult who rides, on each horse the file gives them, in the file's order: the first
    ``show.MOST_ENTRIES`` of them, as many as one trip carries and one waiting."""
    return [(person, horse) for person in cast.riders() if person.role != "minor_rider"
            for horse in cast.horses if horse.owner == person.key][:show.MOST_ENTRIES]


def _lesson_notices(database):
    """The in-app notices the app wrote about lessons (``core/lesson_notices``: ``lesson.`` and what changed)."""
    return list(database.notifications.find({"event_type": {"$regex": "^lesson\\."}}, {"_id": 0}))


def _users(database):
    return {str(row.get("email") or "").lower(): row["id"] for row in _tagged(database, "users")}


def _first_run(app_client, database, env, cast, sent):
    with _bodies_by_pack(sent):
        report = running.seed(app_client, database, env, cast, clock.anchor_at(FIRST_RUN_AT))
    hands = Driver(app_client, cast.private_words())
    joining, waiting = group.taking_part(cast)
    manager = next(person for person in cast.sign_ins() if person.role == "barn_manager")
    teacher = cast.part_person(casting.LESSON_TRAINER)
    seen = SimpleNamespace(report=report, cast=cast, joining=joining, waiting=waiting, sent=list(sent),
                           users=_users(database), riders=_tagged(database, "riders"),
                           horses={row["name"]: row["id"] for row in _tagged(database, "horses")},
                           lessons=_tagged(database, "lessons"),
                           consents=_tagged(database, "guardian_workflow_consents"),
                           openings=_tagged(database, "lesson_openings"),
                           waitlist=_tagged(database, "lesson_group_waitlist"),
                           lesson_notices=_lesson_notices(database),
                           # Read while the group opening's weekday is the one this run used.
                           show_start=MONTH_END + dt.timedelta(days=show.start_offset(clock.Anchor(MONTH_END))),
                           group_weekday=group.weekday(clock.Anchor(MONTH_END)))
    with tags.tagging(database.name):            # sign-ins store session rows: tagged, so removed
        for person in cast.sign_ins():
            hands.sign_in(person.key, person.email, PASSWORD)
        families = {}
        for adult, rider in cast.families():
            session = hands.as_(adult.key)
            families[adult.key] = SimpleNamespace(
                dates=session.get(f"/my-lessons/group-lessons?days={group.LOOK_AHEAD_DAYS}")["dates"],
                waitlist=session.get("/my-lessons/group-lessons/waitlist")["entries"],
                mine=session.get("/my-lessons"))
        seen.families = families
        keeper = hands.as_(manager.key)
        opening, day = report_made(seen)
        seen.roster = keeper.get(f"/lesson-openings/{opening}/roster?date={day}")
        # The third family tries again, in the test: the date is still full.
        adult, rider = waiting
        rider_id = _rider_id(seen, rider)
        again = hands.as_(adult.key).request(
            "POST", "/my-lessons/group-lessons/join", expect=(),
            json={"request_id": uuid.uuid4().hex, "opening_id": opening, "date": day, "rider_id": rider_id})
        seen.again = (again.status_code, again.text)
        # Staff are no family: the manager's join for a rider is refused.
        staff = keeper.request(
            "POST", "/my-lessons/group-lessons/join", expect=(),
            json={"request_id": uuid.uuid4().hex, "opening_id": opening, "date": day, "rider_id": rider_id})
        seen.staff_join = (staff.status_code, staff.text)
        # An opening of one place is refused: the group's capacity is the app's least.
        trainer = hands.as_(teacher.key)
        one = trainer.request("POST", "/lesson-openings", expect=(), json={
            "request_id": uuid.uuid4().hex, "trainer_user_id": seen.users[teacher.email.lower()],
            "weekday": 0, "start": group.START, "duration_min": group.MINUTES, "valid_from": MONTH_END.isoformat(),
            "group": True, "capacity": group.GROUP_CAPACITY - 1,
            "eligible": [{"rider_id": rider_id}], "show_names": True})
        seen.one_place = (one.status_code, one.text)
        events = keeper.get("/training-events")["items"]
        seen.events = events
        shows = [row for row in events if row.get("kind") == show.KIND]
        seen.event = keeper.get(f"/training-events/{shows[0]['id']}") if shows else None
        seen.logistics = keeper.get(f"/training-events/{shows[0]['id']}/logistics") if shows else None
        seen.problems = screens.problems(hands, cast, lambda key: PASSWORD, screens.row_reads([5]), env, today=True)
    return seen


def report_made(seen):
    """The group lesson's opening and date, as the families were offered and joined them."""
    joined = [entry for family in seen.families.values() for entry in family.dates if entry.get("joined_rider_ids")]
    assert joined, "a family has joined a date"
    return joined[0]["opening_id"], joined[0]["date"]


def _rider_id(seen, person):
    """The rider record the lessons pack made for ``person``: matched by name, as the app stores it."""
    found = [row["id"] for row in seen.riders if row.get("full_name") == person.display_name]
    assert len(found) == 1
    return found[0]


def _second_run(app_client, database, env, cast, child):
    report = running.seed(app_client, database, env, cast, clock.Anchor(CLOCK_CHANGE_DAY))
    hands = Driver(app_client, cast.private_words())
    with tags.tagging(database.name):
        problems = screens.problems(hands, cast, lambda key: PASSWORD, screens.row_reads([5]), env, today=True)
    person = next(entry for entry in cast.people if entry.key == child)
    riders = _tagged(database, "riders")
    return SimpleNamespace(
        report=report, cast=cast, child=person, problems=problems, riders=riders, users=_users(database),
        messages=_tagged(database, "messages"),
        lessons=_tagged(database, "lessons"), consents=_tagged(database, "guardian_workflow_consents"),
        openings=_tagged(database, "lesson_openings"), waitlist=_tagged(database, "lesson_group_waitlist"),
        joins=_tagged(database, "lesson_group_join_receipts"), events=_tagged(database, "training_events"))


@pytest.fixture(scope="module")
def seeded(app_client, mongo_client):
    from core.db import db as app_db

    database = mongo_client[app_db.name]
    sheet = json.loads(FIXTURE.read_text(encoding="utf-8"))
    fewer, child = _fewer_families(sheet)

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(TRAINING_SETTING, TRAINING_ON)
        patch.setattr(group, "DAYS_ON", _days_on_from_today(MONTH_END))
        _emptied(database)
        before = teardown.snapshot(database)
        env = {**os.environ, locks.SECOND_SETTING: database.name, settings.PASSWORD_SETTING: PASSWORD,
               settings.ADDRESS_DOMAINS_SETTING: FIXTURE_DOMAINS}
        try:
            sent = []
            first = _first_run(app_client, database, env, casting.build(sheet), sent)
            first.untagged = teardown.snapshot(database, where={tags.TAG_FIELD: {"$ne": True}})

            patch.setenv(TRAINING_SETTING, EVENTS_OFF)
            env_off = {**env, TRAINING_SETTING: EVENTS_OFF}
            second = _second_run(app_client, database, env_off, casting.build(fewer), child)
            yield SimpleNamespace(database=database, before=before, first=first, second=second, env_off=env_off)
        finally:
            running.remove(database, env, everything=True)
            after = teardown.snapshot(database)
            _emptied(database)
            assert after == before, "the removal left rows behind"


# ---- the riders and their lessons --------------------------------------------------------------------------

def test_every_training_pack_is_built_and_every_row_it_stored_is_tagged(seeded):
    report = seeded.first.report
    assert [pack.NAME for pack in TRAINING_PACKS if pack.NAME in report.built] == [pack.NAME for pack in TRAINING_PACKS]
    assert not set(report.off) & {pack.NAME for pack in TRAINING_PACKS}
    assert seeded.first.untagged == seeded.before
    assert report.held["refused"] == [] and report.notices_waiting == 0


def test_each_rider_has_one_record_with_the_files_age_and_no_date_of_birth(seeded):
    cast = seeded.first.cast
    stored = {row["full_name"]: row for row in seeded.first.riders}
    assert sorted(stored) == sorted(person.display_name for person in cast.riders())
    for index, person in enumerate(cast.riders()):
        row = stored[person.display_name]
        assert row["age"] == person.age and not row.get("birthdate"), f"riders[{index}]"
    sent = [body for pack, method, path, body in seeded.first.sent if path == "/riders"]
    assert len(sent) == len(cast.riders())
    assert all(set(body) <= {"full_name", "age", "student_profile_id"} for body in sent)


def test_an_adult_who_rides_and_signs_in_is_linked_to_their_own_record(seeded):
    cast, users = seeded.first.cast, seeded.first.users
    linked = [person for person in cast.riders() if person.signs_in]
    assert linked, "the fixture has an adult who rides and signs in"
    for person in linked:
        row = next(row for row in seeded.first.riders if row["full_name"] == person.display_name)
        assert row.get("account_user_id") == users[person.email.lower()]
    for person in cast.riders():
        if not person.signs_in:
            row = next(row for row in seeded.first.riders if row["full_name"] == person.display_name)
            assert not row.get("account_user_id")


def test_a_minor_riders_lessons_rest_on_one_consent_the_manager_recorded_as_sample_data(seeded):
    cast, users = seeded.first.cast, seeded.first.users
    minors = [person for person in cast.riders() if person.role == "minor_rider"]
    assert minors
    manager = next(person for person in cast.sign_ins() if person.role == "barn_manager")
    consents = seeded.first.consents
    assert len(consents) == len(minors)
    guardians = {next(entry for entry in cast.people if entry.key == person.guardian).email.lower()
                 for person in minors}
    for row in consents:
        assert row["workflow"] == lessons.LESSON_WORKFLOW and row["policy_version"] == lessons.LESSON_POLICY
        assert row["evidence_reference"] == lessons.CONSENT_EVIDENCE
        assert row["guardian_user_id"] in {users[email] for email in guardians}
        assert row["granted_by_user_id"] == users[manager.email.lower()]


def test_each_rider_has_a_lesson_a_week_with_the_trainer_done_once_ended_and_to_come_after(seeded):
    cast = seeded.first.cast
    teacher = seeded.first.users[cast.part_person(casting.LESSON_TRAINER).email.lower()]
    anchor = clock.anchor_at(FIRST_RUN_AT)
    weekly = [row for row in seeded.first.lessons if not row.get("group_opening_id")]
    weeks = lessons.WEEKS_BEFORE + 1 + lessons.WEEKS_AFTER
    for index, person in enumerate(cast.riders()):
        rider_id = _rider_id(seeded.first, person)
        own = sorted((row for row in weekly if row["rider_id"] == rider_id), key=lambda row: row["start_time"])
        assert len(own) == weeks, f"riders[{index}]"
        assert {row.get("trainer_id") or row.get("trainer_user_id") for row in own} == {teacher}
        for row in own:
            local = dt.datetime.fromisoformat(str(row["start_time"]).replace("Z", "+00:00")).astimezone(
                clock.BARN_ZONE)
            done = lessons.done(anchor, anchor.offset_of(local.date()), local.hour)
            assert bool(row.get("completed")) == done, f"riders[{index}]"
    assert any(row.get("completed") for row in weekly) and any(not row.get("completed") for row in weekly)
    # The anchor's own day has a lesson, ended before the run was anchored: it is done, not upcoming.
    today = [row for row in weekly if dt.datetime.fromisoformat(str(row["start_time"]).replace("Z", "+00:00"))
             .astimezone(clock.BARN_ZONE).date() == MONTH_END]
    assert today and all(row.get("completed") for row in today)
    assert lessons.still_to_end(anchor, cast) == []
    assert not [line for line in seeded.first.report.notes if line.startswith(lessons.STILL_TO_END)]


def test_a_lesson_on_the_anchors_day_is_done_once_it_has_ended_when_the_run_is_anchored():
    hour, minutes = lessons.FIRST_HOUR, lessons.LESSON_MINUTES
    before_end = clock.anchor_at(clock.local_instant(MONTH_END, hour, minutes - 1))
    at_end = clock.anchor_at(clock.local_instant(MONTH_END, hour, minutes))
    assert not lessons.done(before_end, 0, hour) and lessons.done(at_end, 0, hour)
    assert lessons.done(before_end, -1, hour) and not lessons.done(at_end, 1, hour)
    assert not lessons.done(clock.Anchor(MONTH_END), 0, hour), "an anchor of a day alone has no hour passed"


def test_lessons_on_the_anchors_day_still_to_end_are_reported_with_the_hour_the_last_one_ends():
    cast = casting.load(FIXTURE)
    taught = lessons.taught(cast)
    today = [index for index in range(len(taught)) if lessons.slot(index)[0] == MONTH_END.weekday()]
    assert today, "a rider has a lesson on the anchor's weekday"
    still = clock.anchor_at(clock.local_instant(MONTH_END, lessons.FIRST_HOUR, 0))
    assert lessons.still_to_end(still, cast) == [lessons.slot(index)[1] for index in today]
    line = lessons.still_to_end_note(still, cast)
    assert line.startswith(lessons.STILL_TO_END) and f"{len(today)}." in line
    last = max(lessons.slot(index)[1] for index in today)
    assert f"{last:02d}:{lessons.LESSON_MINUTES:02d}" in line
    assert lessons.still_to_end_note(clock.anchor_at(FIRST_RUN_AT), cast) is None


def test_the_training_packs_write_to_no_row_they_did_not_make(seeded):
    assert seeded.first.report.foreign == {} and seeded.second.report.foreign == {}


def test_with_lesson_notices_off_no_lesson_notice_is_written(seeded):
    assert lessons.NOTICES_SWITCH.feature not in TRAINING_ON.split(",")
    assert seeded.first.lesson_notices == []


#: A week of anchors, Monday to Sunday.
WEEK = [dt.date(2027, 3, 29) + dt.timedelta(days=offset) for offset in range(7)]


@pytest.mark.parametrize("day", WEEK, ids=lambda day: day.strftime("%A").lower())
def test_the_show_shares_no_day_with_a_weekly_lesson_or_the_group_lessons_weekday(day):
    anchor = clock.Anchor(day)
    start = show.start_offset(anchor)
    days = [start + offset for offset in range(show.SHOW_DAYS)]
    taught = {offset for index in range(casting.MOST_RIDERS_IN_LESSONS)
              for offset, _ in lessons.lesson_days(SimpleNamespace(anchor=anchor), index)}
    assert start > 0 and not set(days) & taught
    assert all(anchor.day(offset).weekday() != group.weekday(anchor) for offset in days)
    # The first such days from the Saturday after the anchor's week.
    saturday = anchor.offset_of(anchor.week_start()) + 7 + 5
    assert start >= saturday and all(
        any(earlier + offset in taught or anchor.day(earlier + offset).weekday() == group.weekday(anchor)
            for offset in range(show.SHOW_DAYS))
        for earlier in range(saturday, start))


def test_a_rider_rides_the_first_of_their_own_horses_and_one_with_none_rides_no_named_horse(seeded):
    cast = seeded.first.cast
    horses = seeded.first.horses
    without = [person for person in cast.riders() if not cast.horses_of(person.key)]
    assert without, "the fixture has a rider who owns no horse"
    for index, person in enumerate(cast.riders()):
        rider_id = _rider_id(seeded.first, person)
        own = {row.get("horse_id") for row in seeded.first.lessons
               if row["rider_id"] == rider_id and not row.get("group_opening_id")}
        name = _own_horse(cast, person)
        assert own == ({horses[name]} if name else {None}), f"riders[{index}]"


# ---- the group lesson ------------------------------------------------------------------------------------------

def test_the_group_opening_has_the_apps_least_capacity_and_the_families_riders(seeded):
    first = seeded.first
    assert len(first.openings) == 1 and first.openings[0]["capacity"] == group.GROUP_CAPACITY
    status, text = first.one_place
    assert status == 422 and "capacity" in text, "the app refuses a group of one place"
    riders = {_rider_id(first, rider) for _, rider in first.cast.families()[:group.families_needed()]}
    eligible = {entry.get("rider_id") for entry in first.openings[0].get("eligible") or []}
    assert eligible == riders


def test_the_families_who_joined_see_their_date_full(seeded):
    first = seeded.first
    opening, day = report_made(first)
    assert first.joining and len(first.joining) == group.GROUP_CAPACITY
    for adult, rider in first.joining:
        dates = [entry for entry in first.families[adult.key].dates
                 if entry["opening_id"] == opening and entry["date"] == day]
        assert len(dates) == 1 and dates[0]["places_left"] == 0
        assert _rider_id(first, rider) in dates[0]["joined_rider_ids"]


def test_the_third_familys_join_is_refused_as_full_and_its_rider_waits(seeded):
    first = seeded.first
    opening, day = report_made(first)
    status, text = first.again
    assert status == 409 and group.FULL in text
    adult, rider = first.waiting
    rider_id = _rider_id(first, rider)
    entries = first.families[adult.key].waitlist
    assert [(entry["opening_id"], entry["date"], entry["rider_id"], entry["status"]) for entry in entries] == [
        (opening, day, rider_id, "waiting")]
    assert [row["rider_id"] for row in first.waitlist] == [rider_id]
    for entry in first.families[adult.key].dates:
        assert rider_id not in (entry.get("joined_rider_ids") or [])


def test_staff_are_no_family_and_see_both_counts_on_the_roster(seeded):
    first = seeded.first
    status, text = first.staff_join
    assert status == 403, text
    assert first.roster["booked_count"] == group.GROUP_CAPACITY
    assert first.roster["waitlist_count"] == 1
    assert first.roster["capacity"] == group.GROUP_CAPACITY


def test_each_family_reads_its_riders_lessons(seeded):
    for adult, rider in seeded.first.cast.families():
        mine = seeded.first.families[adult.key].mine
        assert _rider_id(seeded.first, rider) in [row.get("id") for row in mine.get("riders") or []]
        assert mine.get("lessons")


# ---- the show --------------------------------------------------------------------------------------------------

def test_the_show_is_one_training_event_of_kind_show(seeded):
    shows = [row for row in seeded.first.events if row.get("kind") == show.KIND]
    assert len(shows) == 1 and shows[0]["title"] == show.TITLE


def test_the_shows_division_is_full_and_its_last_entry_waits(seeded):
    cast, event = seeded.first.cast, seeded.first.event
    pairs = _show_pairs(cast)
    assert len(pairs) >= 2, "the fixture has two adult riders' horses to enter"
    division = event["divisions"][0]
    assert division["capacity"] == len(pairs) - 1
    states = [entry["state"] for entry in event["entries"]]
    assert states.count(show.ENTERED) == len(pairs) - 1 and len(states) == len(pairs)
    waiting = [entry for entry in event["entries"] if entry["state"] != show.ENTERED]
    horses = seeded.first.horses
    last_rider, last_horse = pairs[-1]
    assert [(entry["rider_id"], entry["horse_id"]) for entry in waiting] == [
        (_rider_id(seeded.first, last_rider), horses[last_horse.name])]
    assert waiting[0].get("waitlist_position") == 1


def test_no_minor_and_no_rider_without_a_horse_is_entered(seeded):
    cast, event = seeded.first.cast, seeded.first.event
    entered = {entry["rider_id"] for entry in event["entries"]}
    for person in cast.riders():
        if person.role == "minor_rider" or not cast.horses_of(person.key):
            assert _rider_id(seeded.first, person) not in entered


def test_every_entered_ride_has_the_time_the_seeds_list_gave_it_by_import(seeded):
    event, sent = seeded.first.event, seeded.first.sent
    entered = [entry for entry in event["entries"] if entry["state"] == show.ENTERED]
    start = seeded.first.show_start
    assert event["start_date"] == start.isoformat()
    imported = [body for pack, method, path, body in sent if path.endswith("/ride-time-imports")]
    assert len(imported) == 1 and imported[0]["source_name"] == show.SOURCE_NAME
    rows = imported[0]["rows"]
    times = [row["ride_time"] for row in rows]
    assert len(rows) == len(entered) and len(set(times)) == len(times), "one time for each entered ride"
    days = {(start + dt.timedelta(days=offset)).isoformat() for offset in range(show.SHOW_DAYS)}
    assert all(time[:10] in days for time in times), "every ride is on a day of the show"
    # Each entered ride has the time the list gave its rider and horse.
    riders = {row["id"]: row["full_name"] for row in seeded.first.riders}
    horses = {horse_id: name for name, horse_id in seeded.first.horses.items()}
    given = {(row["rider_name"], row["horse_name"]): row["ride_time"] for row in rows}
    assert {(riders[entry["rider_id"]], horses[entry["horse_id"]]): entry["ride_time"]["at"] for entry in entered} \
        == given
    assert {entry["ride_time"]["ring"] for entry in entered} == {show.RING}
    applied = [path for pack, method, path, body in sent if path.endswith("/apply")]
    assert len(applied) == 1 and len({entry["ride_time"].get("source_import_id") for entry in entered}) == 1
    others = [path for pack, method, path, body in sent
              if "ride_time" in json.dumps(body or {}) and not path.endswith("/ride-time-imports")]
    assert others == [], "a ride time is written only by the import"


def _taught_on(row):
    """The day at the barn a lesson row is taught."""
    return dt.datetime.fromisoformat(str(row["start_time"]).replace("Z", "+00:00")).astimezone(clock.BARN_ZONE).date()


def test_no_lesson_and_no_group_lesson_falls_on_a_day_of_the_show(seeded):
    start = seeded.first.show_start
    days = {start + dt.timedelta(days=offset) for offset in range(show.SHOW_DAYS)}
    weekly = {_taught_on(row) for row in seeded.first.lessons if not row.get("group_opening_id")}
    grouped = {_taught_on(row) for row in seeded.first.lessons if row.get("group_opening_id")}
    assert weekly and grouped, "weekly lessons and a group date"
    assert not days & (weekly | grouped), "neither a weekly lesson nor the group date is on a day of the show"
    assert seeded.first.group_weekday not in {day.weekday() for day in days}
    # Only the weekly sequence ends before the show. The group date is the app's next date for the opening's
    # weekday, by the app's own clock (``group._next_date``), not a day counted from the anchor, so it can come
    # after the show.
    assert max(weekly) < start, "the show comes after the last weekly lesson"


def test_one_trailer_trip_each_way_carries_the_entered_horses(seeded):
    event, logistics = seeded.first.event, seeded.first.logistics
    entered = {entry["horse_id"] for entry in event["entries"] if entry["state"] == show.ENTERED}
    trips = logistics["trips"]
    assert sorted(trip["direction"] for trip in trips) == sorted(direction for direction, *_ in show.TRIPS)
    teacher = seeded.first.users[seeded.first.cast.part_person(casting.LESSON_TRAINER).email.lower()]
    for trip in trips:
        assert {item["horse_id"] for item in trip["load"]} == entered and len(trip["load"]) == len(entered)
        assert trip.get("responsible_user_id") == teacher


# ---- what every training pack sent, and the reads behind row 5 --------------------------------------------------

def test_no_body_a_training_pack_sent_holds_an_amount(seeded):
    sent = seeded.first.sent
    assert {pack for pack, *_ in sent} == {pack.NAME for pack in TRAINING_PACKS}
    for pack, method, path, body in sent:
        words = {word for key in _keys(body) for word in key.lower().split("_")}
        assert not words & MONEY, f"{pack} {method} {path}"
    assert not [path for pack, method, path, body in sent if "estimate" in path or "package" in path
                or "purchase" in path or "checkout" in path]


def test_the_reads_behind_row_5_hold_what_their_screens_show(seeded):
    assert seeded.first.problems == []


# ---- fewer families, a child too young for lessons, and the show's switch off ------------------------------------

def test_a_child_younger_than_the_app_gives_lessons_to_has_a_record_and_no_lessons_and_no_consent(seeded):
    second = seeded.second
    assert second.child.age == casting.YOUNGEST_IN_LESSONS - 1
    row = next(row for row in second.riders if row["full_name"] == second.child.display_name)
    assert row["age"] == second.child.age and not row.get("birthdate")
    assert not [lesson for lesson in second.lessons if lesson["rider_id"] == row["id"]]
    assert second.consents == []
    assert any("under 13 has a rider record and no lessons" in note for note in second.report.notes)


def test_with_fewer_families_than_a_full_date_needs_the_opening_is_published_and_no_date_is_filled(seeded):
    second = seeded.second
    have = len(second.cast.families())
    assert have < group.families_needed()
    assert len(second.openings) == 1
    assert second.waitlist == [] and second.joins == []
    assert not [row for row in second.lessons if row.get("group_opening_id")]
    assert f"The group lesson's next date is not filled and nobody is waitlisted: {group.why_not_full(second.cast)}." \
        in second.report.notes
    listed = screens.reads_not_built(screens.row_reads([5]), second.cast)
    assert len(listed) == len([read for read in screen_five() if read.built == screens.GROUP_DATE])


def screen_five():
    return screens.screen(5).reads


def test_with_the_events_switch_off_the_show_is_not_built_and_is_a_gap(seeded):
    second = seeded.second
    assert second.report.off[show.NAME] == [str(switch) for switch in show.SWITCHES]
    assert not {lessons.NAME, group.NAME} & set(second.report.off)
    assert show.NAME not in second.report.built and second.events == []
    off = screens.reads_off(screens.row_reads([5]), seeded.env_off)
    assert len(off) == len([read for read in screen_five() if screens.EVENTS_SWITCH in read.needs])
    assert any(f"{show.NAME}: off or missing in this environment" in line for line in second.report.lines())


def test_with_fewer_families_and_the_show_off_the_reads_that_are_made_still_hold(seeded):
    assert seeded.second.problems == []


def test_the_reports_name_no_person_horse_or_barn(seeded):
    cast = seeded.first.cast
    words = "\n".join(seeded.first.report.lines() + seeded.second.report.lines()).lower()
    names = {cast.barn_name, cast.second_barn_name} | {horse.name for horse in cast.horses}
    names |= {person.display_name for person in cast.people}
    assert not [name for name in names if name.lower() in words]
    assert PASSWORD.lower() not in words


# ---- conversations with a guardian (row 15) ----------------------------------------------------------------

def test_a_guardian_whose_child_the_app_bands_under_13_has_no_conversation_and_the_report_counts_it(seeded):
    """The app's minor-safety gate for messages refuses one that reaches the guardian's account once the child it
    holds a profile for is banded under 13. That conversation stops at the refusal, every other one is written, and
    the report counts the one that stopped. With the child 13 or older (the first run) none stops."""
    second = seeded.second
    guardian = next(person for person in second.cast.people if person.key == second.child.guardian)
    assert guardian in messages.owners(second.cast), "the child's guardian is an owner who signs in"
    guardian_id = second.users[guardian.email.lower()]
    assert not [row for row in second.messages if guardian_id in json.dumps(row)]
    others = [person for person in messages.owners(second.cast) if person is not guardian]
    assert len(second.messages) == (len(others) * len(messages.OWNER_THREAD)
                                    + len(messages.staff(second.cast)) * len(messages.STAFF_THREAD))
    stopped = [note for note in second.report.notes if "COMMUNICATION_BLOCKED" in note]
    total = len(messages.owners(second.cast)) + len(messages.staff(second.cast))
    assert stopped == [f"1 of {total} conversations stopped at the app's minor-safety gate (403 "
                       f"COMMUNICATION_BLOCKED): a guardian's account whose child the app bands under 13."]
    assert not [note for note in seeded.first.report.notes if "COMMUNICATION_BLOCKED" in note]
    # Row 15's read of an owner's conversation is made as the owners whose conversation the app allows: the gap list
    # names the guardian's, and the check does not count it as a problem.
    assert messages.held_back(second.cast) == [guardian] and messages.held_back(seeded.first.cast) == []
    read = next(read for _, read in screens.row_reads([15]) if read.role == "horse_owner")
    assert screens.readers(second.cast, read) == others
