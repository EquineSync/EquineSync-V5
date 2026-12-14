"""The group lesson: a weekly group opening, its next date full, and one rider on its waitlist.

The trainer of the part ``lesson_trainer`` publishes a weekly group opening (``POST /lesson-openings``) with the
app's least capacity, open to the riders of the first families of the cast. Then, signed in as each family in turn
and on the family's own routes:

- the first ``GROUP_CAPACITY`` families each join the opening's next date for their rider
  (``POST /my-lessons/group-lessons/join``);
- the next family's join is refused as full, and that family joins the date's waitlist
  (``POST /my-lessons/group-lessons/waitlist``).

Which date is next is the app's to say, by its own clock: the first family asks for the dates it may join
(``GET /my-lessons/group-lessons``) and the joins take the opening's first. The opening's weekday is the
anchor's ``DAYS_ON`` days on. A run is anchored on today by the app's clock (``clock.anchor_now``), so that date is
at least two days ahead when the seed runs, and a family keeps seeing it until the opening's notice before it
starts (the app's default, 24 hours: the seed sends none). The date is not an anchor day, so the reads that show it
full and waitlisted follow the app's clock, as today's board does.

A family is an adult who signs in and may act for a rider: themselves where they ride, or their child
(``cast.families``). Staff are refused by the app. Where the cast has fewer families than a full date with one
rider waitlisted needs, the opening is published and no date is filled: the run's report says so, and nothing is
faked. The joins use only as many families as the date needs.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

from scripts.sample_barn import cast as casting
from scripts.sample_barn.driver import StepFailed
from scripts.sample_barn.packs import Switch

NAME = "group"
ROWS = (5,)
PARTS = (casting.LESSON_TRAINER,)
SWITCHES = (Switch("TRAINING_FEATURES", "lessons"), Switch("TRAINING_FEATURES", "group_lessons"))
NEEDS = ("lessons",)
PRODUCTION_BRANCHES = ()

#: The app's least capacity for a group opening (``core/lesson_openings.py``, ``_validate``: the capacity is read
#: with ``_int(body.get("capacity"), "capacity", 2, GROUP_CAPACITY_MAX)``).
GROUP_CAPACITY = 2
#: The opening's day of the week is the anchor's this many days on; its hour and length.
DAYS_ON = 3
START = "10:00"
MINUTES = 60
#: How far ahead the first family looks for the opening's dates (the app's default).
LOOK_AHEAD_DAYS = 14
#: The refusal of a join to a date that is full (``core/lesson_group_bookings``).
FULL = "group_full"


def weekday(anchor) -> int:
    """The opening's day of the week (0 is Monday): the anchor's ``DAYS_ON`` days on."""
    return anchor.day(DAYS_ON).weekday()


def families_needed() -> int:
    """How many families a full date with one rider waitlisted takes."""
    return GROUP_CAPACITY + 1


def taking_part(cast) -> Tuple[List[Tuple[Any, Any]], Optional[Tuple[Any, Any]]]:
    """The families who join the date, and the one who is waitlisted: the first of the cast's families, in its
    order. None of either where the cast has too few for a full date with one waitlisted."""
    families = cast.families()
    if len(families) < families_needed():
        return [], None
    return families[:GROUP_CAPACITY], families[GROUP_CAPACITY]


def why_no_opening(cast) -> Optional[str]:
    """Why no group opening is published from ``cast``, or None where one is."""
    if cast.part_person(casting.LESSON_TRAINER) is None:
        return "the cast leaves out the trainer who teaches (parts.lesson_trainer)"
    return None


def why_not_full(cast) -> Optional[str]:
    """Why the group date is not full with one rider waitlisted, or None where it is."""
    why = why_no_opening(cast)
    if why:
        return why
    have = len(cast.families())
    if have < families_needed():
        return (f"the cast has {have} {'family' if have == 1 else 'families'} who may join, and a full date with "
                f"one rider waitlisted needs {families_needed()}")
    return None


def _request_id() -> str:
    return uuid.uuid4().hex


def _family_session(run, adult):
    return run.driver.as_(adult.key)


def _next_date(session, opening_id: str, rider_id: str) -> Optional[str]:
    dates = session.get(f"/my-lessons/group-lessons?days={LOOK_AHEAD_DAYS}").get("dates") or []
    for entry in dates:
        if entry.get("opening_id") == opening_id and rider_id in (entry.get("for_rider_ids") or []):
            return entry["date"]
    return None


def build(run) -> None:
    cast = run.cast
    teacher = cast.part_person(casting.LESSON_TRAINER)
    if teacher is None:
        return
    riders = run.made["lessons"]["riders"]
    families = cast.families()
    trainer = run.driver.as_(teacher.key)
    opening = trainer.post("/lesson-openings", {
        "request_id": _request_id(), "trainer_user_id": run.made["people"][teacher.key],
        "weekday": weekday(run.anchor), "start": START, "duration_min": MINUTES,
        "valid_from": run.anchor.history_start().isoformat(), "group": True, "capacity": GROUP_CAPACITY,
        "eligible": [{"rider_id": riders[rider.key]} for _, rider in families[:families_needed()]],
        "show_names": True})
    made: Dict[str, Any] = run.made.setdefault("group", {})
    made["opening"] = opening["id"]

    joining, waiting = taking_part(cast)
    why = why_not_full(cast)
    if why:
        run.note(f"The group lesson's next date is not filled and nobody is waitlisted: {why}.")
        return
    first_adult, first_rider = joining[0]
    day = _next_date(_family_session(run, first_adult), opening["id"], riders[first_rider.key])
    if day is None:
        run.note("The group lesson's next date is not filled and nobody is waitlisted: the app offered the first "
                 "family no date of the opening to join.")
        return
    made["date"] = day
    for adult, rider in joining:
        _family_session(run, adult).post("/my-lessons/group-lessons/join", {
            "request_id": _request_id(), "opening_id": opening["id"], "date": day, "rider_id": riders[rider.key]})
    adult, rider = waiting
    family = _family_session(run, adult)
    body = {"opening_id": opening["id"], "date": day, "rider_id": riders[rider.key]}
    refused = family.request("POST", "/my-lessons/group-lessons/join", json={"request_id": _request_id(), **body},
                             expect=())
    if refused.status_code != 409 or FULL not in refused.text:
        raise StepFailed("POST", "/my-lessons/group-lessons/join", refused.status_code,
                         "a join to the full date was not refused as full")
    family.post("/my-lessons/group-lessons/waitlist", {"request_id": _request_id(), **body})
