"""The screens the sample barn is for, as data: who signs in, which read
routes sit behind the screen, and what each answer must hold.

``SCREENS`` has one entry per row of the capture list. A row's ``reads`` are
filled in by the change that supplies the row; until then they are empty and
the row is not checked. ``HOMES`` is the read behind each sign-in's first
screen.

``problems`` is the check itself: it signs in as every sample person a read
names, calls the route, and reports an error answer, an empty list or a
missing value. It names roles and routes, never a person.

Nothing here imports from the app.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Tuple


@dataclass(frozen=True)
class Read:
    """One read route behind a screen.

    ``role`` is the cast role of the person who signs in. ``path`` is a GET
    under ``/api``. ``present`` are dotted paths into the answer that must
    each hold a value; ``any_of`` are paths of which at least one must. The
    empty path is the answer itself. A value is held when it is a non-empty
    list, object or text, a number other than zero, or true.
    """
    role: str
    path: str
    present: Tuple[str, ...] = ()
    any_of: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Screen:
    row: int
    name: str
    shows: str
    reads: Tuple[Read, ...] = ()


_TASK_GROUPS = ("groups.overdue_critical", "groups.due_now", "groups.upcoming_next_4h", "groups.later_today",
                "groups.completed_today")

SCREENS: Tuple[Screen, ...] = (
    Screen(1, "Barn dashboard", "the whole barn, today's tasks, alerts, messages", (
        Read("barn_manager", "/dashboard/summary", present=("total_horses", "feed_today_total")),
        Read("barn_manager", "/tasks/today", any_of=_TASK_GROUPS),
        Read("barn_manager", "/horses", present=("",)),
        Read("barn_manager", "/feature-modules/stall-map", present=("records",)),
        Read("barn_owner", "/dashboard/summary", present=("total_horses", "feed_today_total")),
    )),
    Screen(2, "Owner's update feed", "ten or more updates from barn entries, one sensitive update held"),
    Screen(3, "Task list with pending items", "today's tasks with two overdue and one urgent (data only)"),
    Screen(4, "Horse passport and ledger", "18 months of care, vaccinations, Coggins, farrier, vet visits, a sale in "
                                           "progress with its transfer step"),
    Screen(5, "Lesson calendar and show entries", "a week of lessons, some full, one waitlisted, packages with "
                                                  "credits, a show with entries, ride times, hauling and costs"),
    Screen(6, "AI suggestion awaiting review", "one proposal with Accept and Edit"),
    Screen(7, "Feed chart and turnout board", "feed plans for every horse, two changes this week acknowledged, the "
                                              "turnout groups, one incompatibility flagged"),
    Screen(8, "Upcoming care", "vaccinations, deworming, farrier and dental over 60 days, two overdue"),
    Screen(9, "Medication log", "a twice-daily course, given and initialled, one dose coming up"),
    Screen(10, "Shift handoff", "a morning-to-evening note, open work claimed by a groom"),
    Screen(11, "Staff schedule", "staff over two weeks, one swap request"),
    Screen(12, "Facility map and arena bookings", "the barn's places and the arenas' bookings"),
    Screen(13, "Provider visit prepared and done", "a farrier day, a vet visit with notes and results, an order in "
                                                   "the vet's words"),
    Screen(14, "Provider profile and booking", "a provider's profile and a booking"),
    Screen(15, "Conversation and broadcast", "a conversation, and a broadcast showing who will receive it before it "
                                             "goes"),
    Screen(16, "Invoice drafted from work", "board, lessons and farrier lines; two paid, one overdue"),
    Screen(17, "Owner request reviewed to a decision", "an owner's request and the barn's decision"),
    Screen(18, "Monthly summary", "three months of the barn's figures"),
    Screen(19, "Intake", "a new horse's records imported, checklist progress"),
    Screen(20, "Transfer to the second barn", "the transfer as the receiving barn's manager sees it"),
)

#: The read behind each sign-in's first screen, by cast role. ``present`` is
#: filled in as the rows that feed a home are supplied; until then the route
#: must answer.
HOMES: Dict[str, Tuple[Read, ...]] = {
    "barn_owner": (Read("barn_owner", "/dashboard/summary", present=("total_horses",)),),
    "barn_manager": (Read("barn_manager", "/dashboard/summary", present=("total_horses",)),),
    "barn_staff": (Read("barn_staff", "/tasks/today", any_of=_TASK_GROUPS),
                   Read("barn_staff", "/horses", present=("",))),
    "trainer": (Read("trainer", "/trainer/operating-center", present=("trainer",)),),
    "horse_owner": (Read("horse_owner", "/owner/horses", present=("items",)),),
    "provider_vet": (Read("provider_vet", "/service-provider/operating-center", present=("provider",)),),
    "provider_farrier": (Read("provider_farrier", "/service-provider/operating-center", present=("provider",)),),
    "second_barn_manager": (Read("second_barn_manager", "/dashboard/summary"),),
}


def screen(row: int) -> Screen:
    for entry in SCREENS:
        if entry.row == row:
            return entry
    raise KeyError(row)


def supplied_rows() -> List[int]:
    """The rows that have reads to check."""
    return [entry.row for entry in SCREENS if entry.reads]


def value_at(answer: Any, path: str) -> Any:
    """The value at a dotted path of an answer, or None where the path ends early."""
    value = answer
    for part in (path.split(".") if path else ()):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def holds(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return bool(value)


def read_problems(session, read: Read, label: str) -> List[str]:
    """What is wrong with one read as one signed-in person."""
    response = session.request("GET", read.path, expect=())
    where = f"{label}: {read.role} GET {read.path}"
    if response.status_code != 200:
        return [f"{where} answered {response.status_code}"]
    answer = response.json()
    found = [f"{where}: {path or 'the answer'} is empty" for path in read.present if not holds(value_at(answer, path))]
    if read.any_of and not any(holds(value_at(answer, path)) for path in read.any_of):
        found.append(f"{where}: none of {', '.join(read.any_of)} holds anything")
    return found


def problems(driver, cast, password_for: Callable[[str], str], reads: Iterable[Tuple[str, Read]]) -> List[str]:
    """Sign in as every sample person each read names and check it. ``reads``
    pairs a label (``row 1``, ``home``) with a read."""
    found: List[str] = []
    for label, read in reads:
        people = [person for person in cast.sign_ins() if person.role == read.role]
        if not people:
            found.append(f"{label}: the cast has nobody who signs in as {read.role}")
        for person in people:
            session = (driver.as_(person.key) if driver.signed_in(person.key)
                       else driver.sign_in(person.key, person.email, password_for(person.key)))
            found.extend(read_problems(session, read, label))
    return found


def row_reads(rows: Iterable[int]) -> List[Tuple[str, Read]]:
    return [(f"row {row}", read) for row in rows for read in screen(row).reads]


def home_reads(cast) -> List[Tuple[str, Read]]:
    roles = []
    for person in cast.sign_ins():
        if person.role not in roles:
            roles.append(person.role)
    return [("home", read) for role in roles for read in HOMES.get(role, ())]
