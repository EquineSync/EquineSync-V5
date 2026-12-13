"""Who rides in lessons, who may act for a rider, and who teaches: read from the cast and checked before anything
is written.

A person who rides carries ``rides: true`` and an ``age`` in whole years: an adult rider 18 or more, a minor rider
under 18. A rider without an age stops the run, and the seed sends no date of birth and no age the file does not
give. The part ``lesson_trainer`` names the trainer who teaches; it must be a trainer who signs in.

Nothing here counts people: every expectation is read from the fixture itself. People are named by their place in
the file or by role, never by name.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.sample_barn import cast
from scripts.sample_barn.packs import group, lessons

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample_barn_cast.json"
MARKER = "DO-NOT-ECHO-THIS-VALUE"
AGE_WORDS = f"age is not a whole number of years from 0 to {cast.OLDEST_RIDER}"


@pytest.fixture
def sheet():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _index(rows, **where):
    for index, row in enumerate(rows):
        if all(row.get(key) == value for key, value in where.items()):
            return index
    raise AssertionError(f"the fixture has no row with {sorted(where)}")


def _stops(sheet, expected):
    assert expected in cast.check(sheet)
    with pytest.raises(cast.CastError) as stopped:
        cast.build(sheet)
    assert expected in stopped.value.problems
    assert MARKER not in str(stopped.value), "a problem names the place, never the value found there"


# ---- the fixture ----------------------------------------------------------------------------------------------

def test_the_fixture_has_the_riders_and_families_the_lessons_need(sheet):
    """The fixture is built for the lesson rows: at least two adults who ride, a child who rides, and more families
    than the group date holds, one of them an adult who rides for themselves and one a guardian for a child."""
    loaded = cast.build(sheet)
    adults = [person for person in loaded.riders() if person.role != "minor_rider"]
    assert len(adults) >= 2
    assert any(person.role == "minor_rider" for person in loaded.riders())
    families = loaded.families()
    assert len(families) >= group.GROUP_CAPACITY + 1
    assert any(adult is rider for adult, rider in families)
    assert any(rider.guardian == adult.key for adult, rider in families)


def test_each_rider_and_age_is_the_files_own(sheet):
    loaded = cast.build(sheet)
    rows = {row["key"]: row for row in sheet["people"]}
    assert [person.key for person in loaded.riders()] == [row["key"] for row in sheet["people"] if row.get("rides")]
    for person in loaded.people:
        assert person.age == (rows[person.key]["age"] if rows[person.key].get("rides") else None)


def test_an_age_on_a_person_who_does_not_ride_is_not_read(sheet):
    index = _index(sheet["people"], role="trainer")
    sheet["people"][index]["age"] = MARKER
    loaded = cast.build(sheet)
    assert loaded.people[index].age is None and not loaded.people[index].rides


def test_a_horse_owner_who_rides_may_own_no_horse(sheet):
    loaded = cast.build(sheet)
    owners = {horse.owner for horse in loaded.horses}
    assert [person for person in loaded.riders() if person.role == "horse_owner" and person.key not in owners], (
        "the fixture has a horse owner who owns no horse and rides in lessons")


# ---- families ---------------------------------------------------------------------------------------------------

def test_a_family_is_an_adult_who_signs_in_and_acts_for_themselves_or_their_child(sheet):
    loaded = cast.build(sheet)
    for adult, rider in loaded.families():
        assert adult.signs_in and adult.role == "horse_owner"
        assert rider is adult or rider.guardian == adult.key
        assert rider.rides
    adults = [adult.key for adult, _ in loaded.families()]
    assert len(adults) == len(set(adults)), "each adult is one family"
    assert adults == [person.key for person in loaded.people if person.key in adults], "in the file's order"


def test_an_owner_who_does_not_sign_in_rides_but_is_no_family(sheet):
    index = _index(sheet["people"], role="horse_owner", signs_in=False, rides=True)
    loaded = cast.build(sheet)
    assert loaded.people[index] in loaded.riders()
    assert loaded.people[index].key not in [adult.key for adult, _ in loaded.families()]


def test_a_guardian_whose_child_does_not_ride_is_no_family(sheet):
    child = _index(sheet["people"], role="minor_rider")
    guardian = sheet["people"][child]["guardian"]
    del sheet["people"][child]["rides"]
    loaded = cast.build(sheet)
    assert guardian not in [adult.key for adult, _ in loaded.families()]


def test_an_adult_who_rides_and_stands_guardian_acts_for_themselves(sheet):
    child = _index(sheet["people"], role="minor_rider")
    guardian = _index(sheet["people"], key=sheet["people"][child]["guardian"])
    sheet["people"][guardian].update({"rides": True, "age": cast.ADULT_AGE})
    loaded = cast.build(sheet)
    assert dict((adult.key, rider.key) for adult, rider in loaded.families())[
        sheet["people"][guardian]["key"]] == sheet["people"][guardian]["key"]


def test_a_guardian_whose_child_the_app_bands_under_13_is_no_family(sheet):
    """The child still rides and gets a rider record; the app gives them no lessons, so nobody joins a group date
    for them."""
    child = _index(sheet["people"], role="minor_rider")
    guardian = sheet["people"][child]["guardian"]
    sheet["people"][child]["age"] = cast.YOUNGEST_IN_LESSONS - 1
    loaded = cast.build(sheet)
    assert loaded.people[child] in loaded.riders() and lessons.under_13(loaded.people[child])
    assert guardian not in [adult.key for adult, _ in loaded.families()]


def test_the_casts_ages_are_the_apps_own_bands():
    """The cast is read before the app is loaded, so it keeps the ages the app bands riders by: each is held here
    to the app's own function, at every age it takes and one past."""
    from core.rider_access import minor_status_for_rider_fields as band

    for age in range(0, cast.OLDEST_RIDER + 2):
        status = band(age, None)
        assert (status == "under_13") == (age < cast.YOUNGEST_IN_LESSONS), age
        assert (status == "adult") == (cast.ADULT_AGE <= age <= cast.OLDEST_RIDER), age
        assert (status == "unknown") == (age > cast.OLDEST_RIDER), age


# ---- what stops the run ---------------------------------------------------------------------------------------

def _rider(sheet, kind):
    return _index(sheet["people"], role="minor_rider") if kind == "child" else _index(
        sheet["people"], role="horse_owner", signs_in=True, rides=True)


@pytest.mark.parametrize("kind", ["adult", "child"])
def test_a_rider_without_an_age_stops_the_run_and_names_the_place(sheet, kind):
    index = _rider(sheet, kind)
    del sheet["people"][index]["age"]
    _stops(sheet, f"people[{index}].age is missing for a person who rides")


@pytest.mark.parametrize("kind", ["adult", "child"])
def test_a_rider_whose_age_is_null_stops_the_run(sheet, kind):
    index = _rider(sheet, kind)
    sheet["people"][index]["age"] = None
    _stops(sheet, f"people[{index}].age is missing for a person who rides")


@pytest.mark.parametrize("age", [MARKER, 30.5, 30.0, -1, True, cast.OLDEST_RIDER + 1, "30"],
                         ids=["text", "a fraction", "a point", "negative", "true", "past the oldest", "digits"])
def test_an_age_that_is_not_whole_years_stops_the_run(sheet, age):
    index = _rider(sheet, "adult")
    sheet["people"][index]["age"] = age
    _stops(sheet, f"people[{index}].{AGE_WORDS}")


def test_an_adult_rider_under_eighteen_stops_the_run(sheet):
    index = _rider(sheet, "adult")
    sheet["people"][index]["age"] = cast.ADULT_AGE - 1
    _stops(sheet, f"people[{index}].age is under {cast.ADULT_AGE} for an adult who rides")


def test_a_minor_rider_of_eighteen_or_more_stops_the_run(sheet):
    index = _rider(sheet, "child")
    sheet["people"][index]["age"] = cast.ADULT_AGE
    _stops(sheet, f"people[{index}].age is {cast.ADULT_AGE} or more for a minor rider")


@pytest.mark.parametrize("age", [cast.ADULT_AGE, cast.OLDEST_RIDER], ids=["eighteen", "the oldest"])
def test_an_adult_rider_of_eighteen_up_to_the_oldest_is_taken(sheet, age):
    index = _rider(sheet, "adult")
    sheet["people"][index]["age"] = age
    assert cast.build(sheet).people[index].age == age


@pytest.mark.parametrize("value", [MARKER, None, 1, "true"], ids=["text", "null", "a number", "the word true"])
def test_rides_that_is_not_true_or_false_stops_the_run(sheet, value):
    index = _rider(sheet, "adult")
    sheet["people"][index]["rides"] = value
    _stops(sheet, f"people[{index}].rides is not true or false")


@pytest.mark.parametrize("role", sorted(set(cast.ROLES) - set(cast.RIDING_ROLES)))
def test_rides_on_a_role_that_does_not_ride_in_lessons_stops_the_run(sheet, role):
    index = _index(sheet["people"], role=role)
    sheet["people"][index].update({"rides": True, "age": cast.ADULT_AGE})
    _stops(sheet, f"people[{index}].rides is true for a role that does not ride in lessons")


def test_rides_false_reads_as_not_riding(sheet):
    index = _rider(sheet, "adult")
    sheet["people"][index]["rides"] = False
    del sheet["people"][index]["age"]
    assert not cast.build(sheet).people[index].rides


# ---- the trainer who teaches ------------------------------------------------------------------------------------

def test_the_lesson_trainer_is_the_part_the_file_names(sheet):
    loaded = cast.build(sheet)
    assert loaded.part_person(cast.LESSON_TRAINER).key == sheet["parts"][cast.LESSON_TRAINER]


@pytest.mark.parametrize("who", ["barn_manager", "horse_owner", "minor_rider"])
def test_a_lesson_trainer_who_is_not_a_trainer_stops_the_run(sheet, who):
    sheet["parts"][cast.LESSON_TRAINER] = sheet["people"][_index(sheet["people"], role=who)]["key"]
    _stops(sheet, f"parts.{cast.LESSON_TRAINER} names a person who is not a trainer who signs in")


def test_a_lesson_trainer_who_does_not_sign_in_stops_the_run(sheet):
    index = _index(sheet["people"], key=sheet["parts"][cast.LESSON_TRAINER])
    sheet["people"][index]["signs_in"] = False
    _stops(sheet, f"parts.{cast.LESSON_TRAINER} names a person who is not a trainer who signs in")


def test_a_lesson_trainer_who_is_nobody_stops_the_run(sheet):
    sheet["parts"][cast.LESSON_TRAINER] = MARKER
    _stops(sheet, f"parts.{cast.LESSON_TRAINER} does not name a person")


# ---- how many riders the trainer's week holds -----------------------------------------------------------------

def _taking_lessons(sheet):
    """The file's people who ride and have lessons: every rider but a child the app bands under 13."""
    return [row for row in sheet["people"] if row.get("rides")
            and not (row["role"] == "minor_rider" and row["age"] < cast.YOUNGEST_IN_LESSONS)]


def _more_riders(sheet, how_many):
    """``how_many`` more adults who ride, each a copy of the file's first adult rider who does not sign in."""
    template = next(row for row in sheet["people"] if row.get("rides") and row["role"] == "horse_owner"
                    and not row.get("signs_in"))
    for number in range(how_many):
        sheet["people"].append({**template, "key": f"{template['key']}_{number}",
                                "display_name": f"{template['display_name']} {number}"})


def test_the_lessons_a_rider_has_and_the_most_riders_fit_the_trainers_list_and_the_day():
    """Every lesson the packs book under the trainer, the group date's among them, is in the trainer's
    operating-centre list (it lists the trainer's first lessons by start, ``cast.TRAINER_LESSON_LIST`` of them, and
    counts those still to come); one rider more would not fit; and the last rider's lesson ends on its own day."""
    assert cast.LESSONS_A_RIDER == lessons.WEEKS_BEFORE + 1 + lessons.WEEKS_AFTER
    assert cast.GROUP_DATE_LESSONS == group.GROUP_CAPACITY
    booked = cast.MOST_RIDERS_IN_LESSONS * cast.LESSONS_A_RIDER + cast.GROUP_DATE_LESSONS
    assert booked <= cast.TRAINER_LESSON_LIST < booked + cast.LESSONS_A_RIDER
    weekday, hour = lessons.slot(cast.MOST_RIDERS_IN_LESSONS - 1)
    assert weekday < lessons.LESSON_DAYS and hour * 60 + lessons.LESSON_MINUTES <= 24 * 60


def test_as_many_riders_as_the_trainers_list_holds_are_taken(sheet):
    _more_riders(sheet, cast.MOST_RIDERS_IN_LESSONS - len(_taking_lessons(sheet)))
    assert len(_taking_lessons(sheet)) == cast.MOST_RIDERS_IN_LESSONS
    cast.build(sheet)


def test_one_rider_more_than_the_trainers_list_holds_stops_the_run(sheet):
    _more_riders(sheet, cast.MOST_RIDERS_IN_LESSONS - len(_taking_lessons(sheet)) + 1)
    _stops(sheet, f"people: {cast.MOST_RIDERS_IN_LESSONS + 1} people ride and have lessons, and the trainer's "
                  f"lesson list holds every lesson of at most {cast.MOST_RIDERS_IN_LESSONS}")


def test_with_the_trainer_left_out_any_number_may_ride_and_the_lessons_say_why_none_is_booked(sheet):
    """Only the cast is built here; the care test seeds a cast with the trainer left out and finds no lesson."""
    sheet["parts"][cast.LESSON_TRAINER] = None
    _more_riders(sheet, cast.MOST_RIDERS_IN_LESSONS)
    loaded = cast.build(sheet)
    assert len([person for person in loaded.riders() if not lessons.under_13(person)]) > cast.MOST_RIDERS_IN_LESSONS
    assert lessons.why_none(loaded) == "the cast leaves out the trainer who teaches (parts.lesson_trainer)"


def test_no_problem_quotes_a_name_from_the_file(sheet):
    names = {row["display_name"] for row in sheet["people"]}
    index = _rider(sheet, "adult")
    del sheet["people"][index]["age"]
    sheet["parts"][cast.LESSON_TRAINER] = sheet["people"][_rider(sheet, "child")]["key"]
    text = " ".join(cast.check(sheet))
    assert text and not [name for name in names if name in text]
