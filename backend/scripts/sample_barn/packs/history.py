"""Care history: eighteen months of vet and farrier work for every horse.

Each entry is recorded the way the barn records it:

- a vet record (vaccines, a Coggins test, a dental float, deworming) is
  entered by the barn's manager on the app's own form (``POST /vet-records``),
  dated the day the work was done;
- a farrier visit is a farrier task the manager schedules for the day of the
  visit and marks done with the time it was done (``POST /tasks``, then
  ``POST /tasks/{id}/complete``). The app writes the visit into the farrier
  history itself. Each task is closed before the next is opened, so nothing
  is left open in the past. The latest visit names the next one, and the app
  schedules that follow-up itself.

Where the cast says how a horse is shod (its ``hooves``), the visits are that
horse's own: they come as often as the cast says, the feet the app marks as
shod are the ones the cast names (``SHOES_ON``), the cast's wording stands at
the head of each visit's notes as written, and its note follows on the latest
visit. Nothing is read out of the wording. A horse the cast says nothing
about keeps the seed's eight weeks and one of the seed's own services, by its
place in the barn.

The app tells people when a visit is marked done. When the history is in,
those notices are delivered in the app and each person marks theirs read
(``POST /notifications/read-all``).

Every date hangs off the anchor: a visit is the anchor minus so many months
or days, and the next farrier visit due is one interval after the latest,
which can fall after the anchor. Nothing here reads the clock. The vet and the farrier are the cast's; where the cast has none,
the entry names nobody.

What the app does with work entered late: its Activity & History list
believes a reported time only within thirty days of the entry, so older
visits are listed there under the day they were entered. The health lists
(vet records, farrier history) carry each visit's own date.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

NAME = "history"
ROWS = (4,)
PARTS = ()
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people", "herd")


@dataclass(frozen=True)
class VetWork:
    months_back: int
    kind: str          # the record's type, as the health page labels it
    title: str
    notes: str
    cost: float


#: The vet's calendar for one horse, as months back from the anchor. The
#: first entry sits at the start of the barn's history (clock.HISTORY_MONTHS).
VET_CALENDAR: Tuple[VetWork, ...] = (
    VetWork(18, "vaccination", "Core vaccines",
            "Eastern and Western encephalitis, tetanus, West Nile and rabies. No reaction.", 165),
    VetWork(16, "deworming", "Fecal egg count and deworming", "Low count. Dewormed with ivermectin.", 48),
    VetWork(14, "coggins", "Coggins test", "Negative. Certificate on file.", 45),
    VetWork(13, "dental", "Dental float", "Routine float. Sharp points on the upper molars taken down.", 140),
    VetWork(12, "vaccination", "Flu and rhino booster", "Booster given. No reaction.", 85),
    VetWork(10, "deworming", "Fecal egg count and deworming", "Low count. Dewormed with pyrantel.", 48),
    VetWork(6, "vaccination", "Core vaccines",
            "Eastern and Western encephalitis, tetanus, West Nile and rabies. No reaction.", 165),
    VetWork(4, "deworming", "Fecal egg count and deworming", "Low count. Dewormed with ivermectin.", 48),
    VetWork(2, "coggins", "Coggins test", "Negative. Certificate on file.", 45),
    VetWork(1, "dental", "Dental float", "Routine float. No sharp points.", 140),
)

#: The vet works through the barn over a few days: a horse's entries fall
#: this many days before the calendar's day, by its place in the barn.
VET_DAYS = 3

#: The farrier comes every eight weeks to a horse the cast says nothing
#: about, on one of four farrier days a cycle.
FARRIER_CYCLE_DAYS = 56
FARRIER_DAYS_A_CYCLE = 4
FARRIER_FIRST_DAY_BACK = 7
FARRIER_DAY_GAP = 14
FARRIER_HOUR = (10, 0)
FARRIER_DONE = (10, 45)
#: A farrier task has no member of staff to it, so the app weighs it against
#: every open task in the barn at that hour. Where one is open (a feed, on a
#: day near the day the seed runs) the app asks whoever schedules the visit
#: to say why it may go ahead. This is what the manager says.
FARRIER_ALONGSIDE = "The farrier works alongside the day's feeds and turnout."


@dataclass(frozen=True)
class FarrierService:
    title: str
    shoes_on: Tuple[str, ...]
    cost: float
    notes: Tuple[str, ...]


#: What the farrier does for a horse the cast says nothing about. A horse
#: keeps its service from visit to visit.
FARRIER_SERVICES: Tuple[FarrierService, ...] = (
    FarrierService("Farrier: trim", (), 55,
                   ("Trimmed all four. Feet in good shape.", "Trimmed. Rolled the toes in front.",
                    "Trimmed. Slight flare on the outside, taken back.")),
    FarrierService("Farrier: front shoes", ("LF", "RF"), 135,
                   ("Reset the fronts, trimmed behind.", "New front shoes. Stood well.",
                    "Reset the fronts. Good growth since the last visit.")),
    FarrierService("Farrier: full set", ("LF", "RF", "LH", "RH"), 210,
                   ("Full reset. Stood well.", "New shoes all round.", "Full reset. Clips in front.")),
)

#: The feet the app marks as shod, for each value of a horse's
#: ``hooves.shod`` (cast.SHOD). This is the one place the cast's word becomes
#: the app's.
SHOES_ON: Dict[str, Tuple[str, ...]] = {
    "none": (),
    "front": ("LF", "RF"),
    "hind": ("LH", "RH"),
    "all": ("LF", "RF", "LH", "RH"),
}
#: What a visit costs, by the feet that are shod.
OWN_COST: Dict[str, float] = {"none": 55, "front": 135, "hind": 135, "all": 210}
#: The title of a visit to a horse whose shoeing the cast words itself.
OWN_TITLE = "Farrier visit"
DAYS_A_WEEK = 7


@dataclass(frozen=True)
class Visit:
    """One farrier visit, as the manager enters it."""
    title: str
    shoes_on: Tuple[str, ...]
    cost: float
    notes: str


def vet_days(anchor, index: int) -> List[Tuple[date, VetWork]]:
    """The vet's work for the horse at ``index``, oldest first, each with its day."""
    shift = timedelta(days=index % VET_DAYS)
    return [(anchor.months_ago(work.months_back) - shift, work) for work in VET_CALENDAR]


def cycle_days(horse) -> int:
    """The days between the horse's farrier visits: the cast's weeks where it
    says, the seed's eight weeks where it does not."""
    return horse.hooves.farrier_weeks * DAYS_A_WEEK if horse.hooves else FARRIER_CYCLE_DAYS


def farrier_offsets(anchor, index: int, cycle: int = FARRIER_CYCLE_DAYS) -> List[int]:
    """The days (as offsets from the anchor, all in the past) the farrier saw
    the horse at ``index``, oldest first, ``cycle`` days apart.

    The latest visit is the horse's farrier day, by its place in the barn,
    brought within one cycle of the anchor: so the next visit, a cycle after
    the latest, is always still to come. The earliest is on or before the
    start of the barn's history, less than a cycle before it, so the farrier
    history reaches eighteen months back whatever the interval."""
    back = FARRIER_FIRST_DAY_BACK + FARRIER_DAY_GAP * (index % FARRIER_DAYS_A_CYCLE)
    latest = -(1 + (back - 1) % (cycle - 1))
    start = anchor.offset_of(anchor.history_start())
    offsets = []
    offset = latest
    while offset > start - cycle:
        offsets.append(offset)
        offset -= cycle
    return sorted(offsets)


def next_farrier_day(anchor, index: int, cycle: int = FARRIER_CYCLE_DAYS) -> date:
    """The day of the horse's next farrier visit: a cycle after the latest."""
    return anchor.day(farrier_offsets(anchor, index, cycle)[-1] + cycle)


def _after(first: str, second: str) -> str:
    """``second`` after ``first`` on one line, each as it is written."""
    return f"{first} {second}" if first[-1] in ".!?:;" else f"{first}. {second}"


def farrier_visits(horse, index: int, count: int) -> List[Visit]:
    """The horse's ``count`` farrier visits, oldest first.

    For a horse with ``hooves``: the cast's wording at the head of each
    visit's notes, its note after that on the latest, and the feet it names.
    For any other horse: one of the seed's services, by its place in the barn."""
    if horse.hooves:
        own = horse.hooves
        visits = [Visit(OWN_TITLE, SHOES_ON[own.shod], OWN_COST[own.shod], own.shoes) for _ in range(count)]
        if own.note and visits:
            latest = visits[-1]
            visits[-1] = Visit(latest.title, latest.shoes_on, latest.cost, _after(own.shoes, own.note))
        return visits
    service = FARRIER_SERVICES[index % len(FARRIER_SERVICES)]
    return [Visit(service.title, service.shoes_on, service.cost, service.notes[visit % len(service.notes)])
            for visit in range(count)]


def _named(cast, role: str) -> Optional[str]:
    """The cast's person in ``role``, by the name they go by, or None."""
    for person in cast.people:
        if person.role == role:
            return person.display_name
    return None


def build(run) -> None:
    cast, anchor = run.cast, run.anchor
    keeper = run.driver.as_(run.made["keeper"])
    vet, farrier = _named(cast, "provider_vet"), _named(cast, "provider_farrier")
    made = run.made.setdefault("history", {})

    for index, horse in enumerate(cast.horses):
        horse_id = run.made["horses"][horse.name]

        for day, work in vet_days(anchor, index):
            record: Dict[str, Any] = {"horse_id": horse_id, "type": work.kind, "title": work.title,
                                      "date": day.isoformat(), "notes": work.notes, "cost": work.cost}
            if vet:
                record["vet_name"] = vet
            keeper.post("/vet-records", record)

        cycle = cycle_days(horse)
        offsets = farrier_offsets(anchor, index, cycle)
        coming = next_farrier_day(anchor, index, cycle)
        for offset, visit in zip(offsets, farrier_visits(horse, index, len(offsets))):
            payload: Dict[str, Any] = {"service": visit.title}
            if farrier:
                payload["farrier_name"] = farrier
            task = keeper.post("/tasks", {
                "category": "farrier", "title": visit.title, "linked_horse_ids": [horse_id],
                "scheduled_at": anchor.iso(offset, *FARRIER_HOUR), "payload": payload,
                "allow_schedule_conflict": True, "conflict_override_reason": FARRIER_ALONGSIDE})["task"]
            actual: Dict[str, Any] = {"cost": visit.cost, "shoes_on": list(visit.shoes_on)}
            if farrier:
                actual["farrier_name"] = farrier
            if offset == offsets[-1]:
                actual["next_visit_due"] = coming.isoformat()
            keeper.post(f"/tasks/{task['id']}/complete", {
                "client_completion_id": f"sample-barn-{task['id']}", "outcome": "done",
                "completed_at": anchor.iso(offset, *FARRIER_DONE), "payload_actual": actual,
                "notes": visit.notes})

        made[horse.name] = {"last_farrier": anchor.day(offsets[-1]), "next_farrier": coming,
                            "farrier_visits": len(offsets), "farrier_cycle_days": cycle,
                            "vet_records": len(VET_CALENDAR)}

    # The app tells the barn's owner and each horse's owner when a farrier visit is marked done. For visits long
    # past that is old news: once those notices are delivered, everyone marks what they have as read, on the app's
    # own route, so nobody's bell opens on eighteen months of them.
    run.settle()
    for person in cast.sign_ins():
        if run.driver.signed_in(person.key):
            run.driver.as_(person.key).post("/notifications/read-all")
