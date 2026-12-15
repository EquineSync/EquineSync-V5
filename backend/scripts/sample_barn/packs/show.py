"""The show: one training event of kind ``show``, with entries, a full division with a waitlist, ride times and
the trailer there and back.

Everything is the trainer of the part ``lesson_trainer``'s work, on the app's own training-event routes, under
``TRAINING_FEATURES=events``:

- the event (``POST /training-events``), ``SHOW_DAYS`` days long, with one division, which is opened
  (``POST /training-events/{id}/status``). It starts on the first day after every weekly lesson can fall
  (``start_offset``) from which none of its days is the group lesson's weekday, so the trainer who drives the
  trailer teaches no lesson on a show day, and no entered rider has one;
- an entry for each adult rider on each horse of their own, in the file's order, at most ``MOST_ENTRIES``
  (``POST /training-events/{id}/entries``). The division holds one entry fewer than there are, so the app enters
  all but the last and puts the last on the division's waitlist. Where the file has more, the rest are not entered
  and the run's report says how many;
- the ride times, composed here as the show office's list and imported (``POST .../ride-time-imports``), then
  applied to the rows the app matched (``POST .../ride-time-imports/{id}/apply``). Ride times are never written
  any other way;
- one trailer trip to the show and one home (``POST /training-events/{id}/trips``), each carrying every entered
  horse (at most ``MOST_ON_A_TRIP``, the app's most for one trip) and driven by the trainer.

No amount is sent: the event's cost estimate is not built (no prices on the sample barn's screens). A minor
rider is not entered: the app enters a minor once a current guardian with event-signup authority has given consent
for that event (``core/training_event_guardians.require_entry_authority``), and the seed records a guardian's
consent for the lesson workflow only. A rider with no horse of their own is not entered either:
the app would take one on no horse or on another horse of the barn, and the seed enters riders on their own horses.
Event changes send no notices (``core/training_events.HELD_LANES``).

Where the cast has fewer than two entries, the division has no cap and nobody waits: the run's report says so.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, List, Optional, Tuple

from scripts.sample_barn import cast as casting
from scripts.sample_barn.packs import Switch, group, lessons

NAME = "show"
ROWS = (5,)
PARTS = (casting.LESSON_TRAINER,)
SWITCHES = (Switch("TRAINING_FEATURES", "events"),)
NEEDS = ("lessons",)
PRODUCTION_BRANCHES = ()

#: The event's kind (``core/training_events``: show, clinic, schooling, other).
KIND = "show"
TITLE = "Schooling show"
DIVISION = "Novice"
SHOW_DAYS = 2
#: The show office's list, as the seed composes it.
SOURCE_NAME = "Show office ride times"
SOURCE_VERSION = "1"
RING = "Main ring"
FIRST_RIDE = (8, 0)
RIDE_EVERY_MINUTES = 20
RIDES_A_DAY = 24
#: The trailer's two trips: (direction, label, departs, arrives) on the first and the last day of the show.
TRIPS = (("to_event", "Trailer to the show", (6, 30), (7, 30)),
         ("return", "Trailer home", (16, 0), (17, 0)))
#: An entry's place once the app has placed it, and a ride-time row the app matched to an entry
#: (``core/training_events``, ``core/training_event_ride_times``).
ENTERED = "entered"
MATCHED = "matched"
#: The most horses one trip carries (``core/training_event_logistics.MAX_LOAD``).
MOST_ON_A_TRIP = 12
#: The most entries the show takes: as many as one trip carries are entered, and one more waits.
MOST_ENTRIES = MOST_ON_A_TRIP + 1


def start_offset(anchor) -> int:
    """The days from the anchor to the show's first day: the first day after the last day of the week a weekly
    lesson can fall on in the last week of lessons (``lessons.WEEKS_AFTER``, ``lessons.LESSON_DAYS``), from which
    none of the show's ``SHOW_DAYS`` days is the group lesson's weekday (``group.weekday``)."""
    first = anchor.offset_of(anchor.week_start()) + 7 * lessons.WEEKS_AFTER + lessons.LESSON_DAYS
    grouped = group.weekday(anchor)
    while any(anchor.day(first + day).weekday() == grouped for day in range(SHOW_DAYS)):
        first += 1
    return first


def _request_id() -> str:
    return uuid.uuid4().hex


def all_pairs(cast) -> List[Tuple[Any, Any]]:
    """Every adult rider on each horse of their own: riders in the file's order and each rider's horses in the
    file's order."""
    return [(person, horse) for person in cast.riders() if person.role != "minor_rider"
            for horse in cast.horses_of(person.key)]


def pairs(cast) -> List[Tuple[Any, Any]]:
    """Each entry the show takes: the first ``MOST_ENTRIES`` of ``all_pairs``."""
    return all_pairs(cast)[:MOST_ENTRIES]


def why_no_event(cast) -> Optional[str]:
    """Why the show is not made from ``cast``, or None where it is."""
    if cast.part_person(casting.LESSON_TRAINER) is None:
        return "the cast leaves out the trainer who teaches (parts.lesson_trainer)"
    return None


def why_not_full(cast) -> Optional[str]:
    """Why the show's division is not full with one entry waitlisted, or None where it is."""
    why = why_no_event(cast)
    if why:
        return why
    have = len(pairs(cast))
    if have < 2:
        return (f"the cast has {have} adult {'rider' if have == 1 else 'riders'} on a horse of their own, and a full "
                f"division with one entry waitlisted needs 2")
    return None


def _local(day, hour: int, minute: int) -> str:
    return f"{day.isoformat()}T{hour:02d}:{minute:02d}"


def ride_time(start, index: int) -> str:
    """The ``index``-th entered ride's time: ``RIDES_A_DAY`` a day from the first ride, ``RIDE_EVERY_MINUTES``
    apart."""
    day, place = divmod(index, RIDES_A_DAY)
    minutes = FIRST_RIDE[0] * 60 + FIRST_RIDE[1] + place * RIDE_EVERY_MINUTES
    return _local(start + timedelta(days=day), *divmod(minutes, 60))


def build(run) -> None:
    cast = run.cast
    teacher = cast.part_person(casting.LESSON_TRAINER)
    if teacher is None:
        return
    trainer = run.driver.as_(teacher.key)
    riders = run.made["lessons"]["riders"]
    entering = pairs(cast)
    offset = start_offset(run.anchor)
    start, end = run.anchor.day(offset), run.anchor.day(offset + SHOW_DAYS - 1)
    why = why_not_full(cast)
    capacity = None if why else len(entering) - 1
    if why:
        run.note(f"The show's division is not full and nobody waits: {why}.")
    more = len(all_pairs(cast)) - len(entering)
    if more > 0:
        run.note(f"Adult riders' horses not entered in the show: {more}. One trailer trip carries at most "
                 f"{MOST_ON_A_TRIP} horses, so the show takes {MOST_ON_A_TRIP} entries and one waiting.")
    event = trainer.post("/training-events", {
        "request_id": _request_id(), "title": TITLE, "kind": KIND, "start_date": start.isoformat(),
        "end_date": end.isoformat(), "divisions": [{"name": DIVISION, "capacity": capacity, "waitlist": True}]})
    event = trainer.post(f"/training-events/{event['id']}/status", {
        "request_id": _request_id(), "version": event["version"], "status": "open"})
    division = event["divisions"][0]["id"]
    run.made["show"] = {"event": event["id"]}

    for person, horse in entering:
        # The answer is the event as it now stands; the entry's place is read back below.
        trainer.post(f"/training-events/{event['id']}/entries", {
            "request_id": _request_id(), "intent": "enter", "rider_id": riders[person.key],
            "horse_id": run.made["horses"][horse.name], "division_id": division})
    states = {(row.get("rider_id"), row.get("horse_id")): row.get("state")
              for row in trainer.get(f"/training-events/{event['id']}").get("entries") or []}
    entered: List[Tuple[Any, Any]] = [(person, horse) for person, horse in entering
                                      if states.get((riders[person.key], run.made["horses"][horse.name])) == ENTERED]

    rides = entered[:RIDES_A_DAY * SHOW_DAYS]
    if rides:
        imported = trainer.post(f"/training-events/{event['id']}/ride-time-imports", {
            "request_id": _request_id(), "source_name": SOURCE_NAME, "source_version": SOURCE_VERSION,
            "rows": [{"rider_name": person.display_name, "horse_name": horse.name, "division_name": DIVISION,
                      "ride_time": ride_time(start, index), "ring": RING}
                     for index, (person, horse) in enumerate(rides)]})
        matched = [row["row"] for row in imported.get("rows") or [] if row.get("state") == MATCHED]
        trainer.post(f"/training-events/{event['id']}/ride-time-imports/{imported['id']}/apply", {
            "request_id": _request_id(), "import_version": imported["import_version"], "rows": matched})

    load = [run.made["horses"][horse.name] for _, horse in entered]
    for direction, label, departs, arrives in TRIPS:
        day = start if direction == "to_event" else end
        trainer.post(f"/training-events/{event['id']}/trips", {
            "request_id": _request_id(), "kind": "trailer", "direction": direction, "label": label,
            "responsible_user_id": run.made["people"][teacher.key],
            "planned_departure_at": _local(day, *departs), "planned_arrival_at": _local(day, *arrives),
            "load": load})
