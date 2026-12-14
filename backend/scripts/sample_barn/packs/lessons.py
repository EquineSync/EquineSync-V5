"""Lessons: a rider record for each person who rides, and their weekly lessons with the trainer the cast names.

- Each person the cast says rides gets a rider record, made by the barn's keeper on the app's own route
  (``POST /riders``) with the file's age. No date of birth is sent, and no age the file does not give. A minor
  rider's record is tied to the child's profile (``people`` made it, under the guardian's account).
- An adult who rides and signs in is linked to their own record (``PUT /riders/{id}/account``), so their own
  lessons page shows it, and they may act for it as a family.
- A minor rider's lessons need the guardian's consent to the lesson workflow. The barn's keeper (its manager,
  where the cast has one) records it on the app's route for it
  (``POST /student-profiles/{id}/guardian-consents``), for that workflow only, with an evidence reference that
  says the row is sample data. A minor rider the app bands under 13 gets a rider record and no lessons: the staff
  route for a profile refuses the under-13 band, so ``people`` makes the profile without one, and the lesson guard
  refuses a minor whose band it cannot read.
- The trainer of the part ``lesson_trainer`` books each rider one lesson a week (``POST /lessons``), on the
  rider's own day and hour, from ``WEEKS_BEFORE`` weeks before the anchor's week to ``WEEKS_AFTER`` weeks after.
  Days and hours go to the riders who have lessons, in the file's order. A cast with more of them than
  ``casting.MOST_RIDERS_IN_LESSONS`` stops before anything is written: every lesson, the group date's among them,
  then fits the trainer's operating-centre list, and the last hour ends on its own day.
  A rider who owns horses rides the first of them in the file; one who owns none rides no named horse. Each
  lesson that had ended when the run was anchored is then marked complete (``POST /lessons/{id}/complete``): every
  lesson of an earlier day, and one on the anchor's own day once its end had passed (``done``). The trainer's own
  screen lists every lesson not complete as upcoming, so a lesson on the anchor's day that is still to end when the
  run starts stays upcoming, and the run's report says so and from what hour a run would have it done
  (``still_to_end_note``).

No amount is sent: no package, no purchase, no price. Lesson notices, where ``TRAINING_FEATURES=lesson_notices``
is on, are the app's in-app notices only.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

from scripts.sample_barn import cast as casting
from scripts.sample_barn.packs import Switch, people

NAME = "lessons"
ROWS = (5,)
PARTS = (casting.LESSON_TRAINER,)
SWITCHES = ()
NEEDS = ("people", "herd")
PRODUCTION_BRANCHES = ()

#: The weeks of lessons around the anchor's week: this many whole weeks before it, the anchor's week, and this
#: many after.
WEEKS_BEFORE = 3
WEEKS_AFTER = 1
#: A rider's lesson day is one of the first ``LESSON_DAYS`` days of the week (Monday first), and their hour starts
#: at ``FIRST_HOUR``; riders past the days take the next hour.
LESSON_DAYS = 5
FIRST_HOUR = 15
LESSON_MINUTES = 45
#: What each week's lesson works on, in turn.
FOCUS = ("Flatwork: transitions and bend", "Pole work and rhythm", "Position without stirrups",
         "Grid work", "Hacking out: confidence in the open")

#: The workflow a minor rider's lessons need the guardian's consent to (``core/minor_safety.WORKFLOW_LESSON_READY``),
#: and the policy the lesson guard asks for (``routes/operations.py``).
LESSON_WORKFLOW = "lesson_ready"
LESSON_POLICY = "lesson-ready-v1"
#: What a consent row the seed records says of itself, so nobody reading it takes it for a person's consent.
CONSENT_EVIDENCE = "Sample data: recorded by the sample barn seed; no guardian gave this consent."
#: The switch under which the app writes an in-app notice for each lesson change (``core/lesson_notices``). The
#: pack does not need it: with it on, the notices are the app's own and in-app only.
NOTICES_SWITCH = Switch("TRAINING_FEATURES", "lesson_notices")
#: How the run's report begins the line about lessons on the anchor's day that were still to end.
STILL_TO_END = "Lessons on the anchor's day still to end when the run was anchored, so upcoming on the trainer's screen:"


def _request_id() -> str:
    return uuid.uuid4().hex


def slot(index: int) -> Tuple[int, int]:
    """The ``index``-th rider who has lessons, in the file's order: their lesson's day of the week (0 is Monday) and
    hour."""
    return index % LESSON_DAYS, FIRST_HOUR + index // LESSON_DAYS


def done(anchor, offset: int, hour: int) -> bool:
    """Whether a lesson ``offset`` days from the anchor, starting at ``hour``, had ended when the run was anchored."""
    return anchor.passed(offset, hour, LESSON_MINUTES)


def taught(cast) -> List[Any]:
    """The riders who have weekly lessons, in the file's order: the ``index`` of ``slot`` and ``lesson_days``. None
    where the cast leaves the trainer out."""
    if cast.part_person(casting.LESSON_TRAINER) is None:
        return []
    return [person for person in cast.riders() if not under_13(person)]


def still_to_end(anchor, cast) -> List[int]:
    """The hours of the lessons on the anchor's own day that had not ended when the run was anchored."""
    weekday = anchor.today.weekday()
    return [hour for day, hour in (slot(index) for index in range(len(taught(cast))))
            if day == weekday and not done(anchor, 0, hour)]


def still_to_end_note(anchor, cast) -> Optional[str]:
    """The run's report line for ``still_to_end``, or None where there are none."""
    hours = still_to_end(anchor, cast)
    if not hours:
        return None
    return (f"{STILL_TO_END} {len(hours)}. A run anchored at or after {max(hours):02d}:{LESSON_MINUTES:02d} at the "
            f"barn has them done.")


def lesson_days(run, index: int) -> List[Tuple[int, int]]:
    """The rider at ``index``'s lessons, as (days from the anchor, hour), earliest first."""
    weekday, hour = slot(index)
    monday = run.anchor.offset_of(run.anchor.week_start())
    return [(monday + 7 * week + weekday, hour) for week in range(-WEEKS_BEFORE, WEEKS_AFTER + 1)]


def own_horse(cast, person) -> Optional[str]:
    """The name of the horse ``person`` rides: the first of their own in the file, or None."""
    horses = cast.horses_of(person.key)
    return horses[0].name if horses else None


def _rider_record(run, keeper, person) -> str:
    body: Dict[str, Any] = {"full_name": person.display_name, "age": person.age}
    if person.role == "minor_rider":
        body["student_profile_id"] = run.made["students"][person.key]
    rider = keeper.post("/riders", body)
    if person.signs_in:
        keeper.put(f"/riders/{rider['id']}/account", {"account_user_id": run.made["people"][person.key]})
    return rider["id"]


def _consent(run, manager, person) -> None:
    """The guardian's consent to the lesson workflow for a minor rider, recorded by the barn's manager."""
    student = run.made["students"][person.key]
    manager.post(f"/student-profiles/{student}/guardian-consents", {
        "guardian_user_id": run.made["people"][person.guardian], "workflow": LESSON_WORKFLOW,
        "scope_reference": f"student:{student}:workflow:{LESSON_WORKFLOW}", "policy_version": LESSON_POLICY,
        "evidence_reference": CONSENT_EVIDENCE})


def _lessons(run, trainer, index: int, person, rider_id: str) -> List[str]:
    horse = own_horse(run.cast, person)
    made = []
    for week, (offset, hour) in enumerate(lesson_days(run, index)):
        body: Dict[str, Any] = {"rider_id": rider_id, "start_time": run.anchor.iso(offset, hour),
                                "duration_min": LESSON_MINUTES, "focus": FOCUS[(index + week) % len(FOCUS)]}
        if horse:
            body["horse_id"] = run.made["horses"][horse]
        # A minor rider's profile comes from the rider record: only barn management may name it on a lesson.
        lesson = trainer.post("/lessons", body)
        made.append(lesson["id"])
        if done(run.anchor, offset, hour):
            trainer.post(f"/lessons/{lesson['id']}/complete", {
                "completed_at": run.anchor.iso(offset, hour, LESSON_MINUTES), "request_id": _request_id()})
    return made


def why_none(cast) -> Optional[str]:
    """Why no weekly lesson is booked from ``cast``, or None where one is."""
    if cast.part_person(casting.LESSON_TRAINER) is None:
        return "the cast leaves out the trainer who teaches (parts.lesson_trainer)"
    if not [person for person in cast.riders() if not under_13(person)]:
        return "the cast has no rider who has lessons"
    return None


def under_13(person) -> bool:
    """A minor rider whose age the app bands under 13. Their profile has no band (``people``), and the lesson guard
    refuses a minor whose band it cannot read, so they get a rider record and no lessons."""
    return person.role == "minor_rider" and people.age_band(person) == people.UNDER_13


def build(run) -> None:
    cast = run.cast
    teacher = cast.part_person(casting.LESSON_TRAINER)
    made = run.made.setdefault("lessons", {"riders": {}, "lessons": {}})
    # The keeper is the barn's manager where the cast has one (``people``).
    keeper = run.driver.as_(run.made["keeper"])
    count = 0                                      # the riders given a day and an hour so far
    for person in cast.riders():
        made["riders"][person.key] = _rider_record(run, keeper, person)
        if under_13(person):
            run.note("A minor rider under 13 has a rider record and no lessons: the staff route for a rider's "
                     "profile refuses a band under 13, so the profile has none, and the lesson guard refuses a minor "
                     "whose band it cannot read.")
            continue
        if person.role == "minor_rider":
            _consent(run, keeper, person)
        # Where the cast leaves the trainer out on purpose, no lesson is booked; the report lists the part.
        if teacher is not None:
            made["lessons"][person.key] = _lessons(run, run.driver.as_(teacher.key), count, person,
                                                   made["riders"][person.key])
            count += 1
    line = still_to_end_note(run.anchor, cast)
    if line:
        run.note(line)
