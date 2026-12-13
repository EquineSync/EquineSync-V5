"""The screens the sample barn is for, as data: who signs in, which read
routes sit behind the screen, and what each answer must hold.

``SCREENS`` has one entry per row of the capture list. A row's ``reads`` are
filled in by the change that supplies the row; until then they are empty and
the row is not checked. ``HOMES`` is the read behind each sign-in's first
screen.

``problems`` is the check itself: it signs in as every sample person a read
names, calls the route, and reports an error answer, an empty list or a
missing value. It names roles and routes, never a person. A read behind a
switch that is off where the check runs is not made; ``reads_off`` lists it
as a gap. ``outdoor_problems`` checks where the horses that live outdoors
are shown.

Nothing here imports from the app.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from scripts.sample_barn import layout
from scripts.sample_barn.packs import Switch


#: Which horses a read's ``{horse}`` stands for: every horse the signed-in
#: person can list, each horse of the owner who signs in, each horse the
#: cast gives a care quirk, or (any other word) the horse the cast names for
#: that part.
EVERY_HORSE = "every"
OWN_HORSES = "own"
QUIRK_HORSES = "with a care quirk"


@dataclass(frozen=True)
class Read:
    """One read route behind a screen.

    ``role`` is the cast role of the person who signs in. ``path`` is a GET
    under ``/api``; where it holds ``{horse}`` the read is made once for each
    horse ``horses`` names. ``present`` are dotted paths into the answer that
    must each hold a value; ``any_of`` are paths of which at least one must.
    ``at_least`` pairs a path with the fewest entries its list may hold;
    ``matching`` names a path, the fields an entry of its list must hold
    and the fewest such entries; and ``equals`` pairs a path with the value
    it must be. The empty path is the
    answer itself, and a number in a path is a place in a list. A value is
    held when it is a non-empty list, object or text, a number other than
    zero, or true. ``needs`` are the switches the route sits behind: where
    one is off the read cannot be made, and the check says so.

    ``part`` is the cast's part the piece behind the read depends on; a read
    whose ``{horse}`` is a part's horse depends on that part. Where the cast
    leaves the part out the piece was not built, so the read is not made and
    the check says so. ``at_today`` marks a read whose answer follows the
    app's own clock (what is due now): it holds on the day the barn was
    seeded for, and is not made on any other.
    """
    role: str
    path: str
    present: Tuple[str, ...] = ()
    any_of: Tuple[str, ...] = ()
    at_least: Tuple[Tuple[str, int], ...] = ()
    matching: Tuple[Tuple[str, Tuple[Tuple[str, Any], ...], int], ...] = ()
    equals: Tuple[Tuple[str, Any], ...] = ()
    horses: str = ""
    part: str = ""
    at_today: bool = False
    needs: Tuple[Switch, ...] = ()


@dataclass(frozen=True)
class Screen:
    row: int
    name: str
    shows: str
    reads: Tuple[Read, ...] = ()


#: An owner's feed holds at least this many updates (row 2), and every horse
#: at least this many care entries (the capture list's own numbers).
FEED_MINIMUM = 10
CARE_ENTRIES_MINIMUM = 6
#: Today's board holds two overdue jobs and one urgent one (row 3): jobs a person entered on the task form
#: (category ``custom``), told apart from the feed tasks the app lays out, which also crowd the same group.
OVERDUE_JOBS = 2
URGENT_JOBS = 1
JOB_CATEGORY = "custom"
PENDING_MINIMUM = OVERDUE_JOBS + URGENT_JOBS
#: The parts rows 2 and 4 depend on, and the switch the passport read sits behind.
HELD_UPDATE_HORSE = "held_update_horse"
SALE_HORSE = "sale_horse"
PASSPORT_SWITCH = Switch("HLC_FEATURES", "passport_projection")
#: The app mounts a horse's staff notes, where a care quirk is kept, only where this is on.
STAFF_NOTES_SWITCH = Switch("CARE_STAFF_NOTES_ENABLED")
#: The switch the facility map's reads sit behind.
LOCATIONS_SWITCH = Switch("FACILITY_FEATURES", "locations")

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
    Screen(2, "Owner's update feed", "ten or more updates from barn entries, one sensitive update held", (
        Read("horse_owner", "/owner-updates", at_least=(("", FEED_MINIMUM),)),
        Read("barn_manager", "/owner-updates?status=pending_review", present=("",), part=HELD_UPDATE_HORSE),
    )),
    Screen(3, "Task list with pending items", "today's tasks with two overdue and one urgent (data only)", (
        # The board puts an overdue job that is not critical, and a job that is due, in one group: the two
        # overdue jobs and the urgent one are there all of the seeded day. Feed tasks share the group, so the
        # jobs are looked for by what they are, not counted among everything due.
        *(Read(role, "/tasks/today", at_today=True, matching=(
            ("groups.due_now", (("category", JOB_CATEGORY), ("status", "overdue")), OVERDUE_JOBS),
            ("groups.due_now", (("category", JOB_CATEGORY), ("priority", "critical")), URGENT_JOBS)))
          for role in ("barn_manager", "barn_staff")),
    )),
    Screen(4, "Horse passport and ledger", "18 months of care, vaccinations, Coggins, farrier, vet visits, a sale in "
                                           "progress with its transfer step", (
        Read("barn_manager", "/vet-records?horse_id={horse}", horses=EVERY_HORSE, at_least=(("", CARE_ENTRIES_MINIMUM),)),
        Read("barn_manager", "/farrier-history?horse_id={horse}", horses=EVERY_HORSE, present=("",)),
        Read("barn_manager", "/horse-ledger/{horse}", horses=SALE_HORSE,
             present=("identity.name", "health.vet_records_recent"), equals=(("listing", "for_sale"),)),
        Read("barn_manager", "/horse-moves", present=("",), part=SALE_HORSE),
        Read("barn_manager", "/horses/{horse}/passport", horses=SALE_HORSE, present=("fields.name.value",),
             needs=(PASSPORT_SWITCH,)),
        Read("horse_owner", "/horse-ledger/{horse}/owner-summary", horses=OWN_HORSES, present=("summary_cards",)),
        Read("horse_owner", "/horses/{horse}/passport", horses=OWN_HORSES, present=("fields.name.value",),
             needs=(PASSPORT_SWITCH,)),
        # The staff notes on the ledger's care tab: each horse the cast gives a care quirk has its note.
        Read("barn_manager", "/horses/{horse}/staff-notes", horses=QUIRK_HORSES, present=("items.0.text",),
             needs=(STAFF_NOTES_SWITCH,)),
    )),
    Screen(5, "Lesson calendar and show entries", "a week of lessons, some full, one waitlisted, packages with "
                                                  "credits, a show with entries, ride times, hauling and costs"),
    Screen(6, "AI suggestion awaiting review", "one proposal with Accept and Edit"),
    Screen(7, "Feed chart and turnout board", "feed plans for every horse, two changes this week acknowledged, the "
                                              "turnout groups, one incompatibility flagged"),
    Screen(8, "Upcoming care", "vaccinations, deworming, farrier and dental over 60 days, two overdue"),
    Screen(9, "Medication log", "a twice-daily course, given and initialled, one dose coming up"),
    Screen(10, "Shift handoff", "a morning-to-evening note, open work claimed by a groom"),
    Screen(11, "Staff schedule", "staff over two weeks, one swap request"),
    Screen(12, "Facility map and arena bookings", "the barn's places and the arenas' bookings", (
        Read("barn_manager", "/facility-locations", present=("",), needs=(LOCATIONS_SWITCH,)),
        Read("barn_manager", "/barn-location-share", present=("planned_occupancy.places",),
             needs=(LOCATIONS_SWITCH,)),
    )),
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
    # The second barn holds no horse until the transfer, so its summary is all zeros: the summary must answer,
    # and the barn's own name is the value its manager's home shows.
    "second_barn_manager": (Read("second_barn_manager", "/dashboard/summary"),
                            Read("second_barn_manager", "/barn", present=("name",))),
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
    """The value at a dotted path of an answer, or None where the path ends
    early. A number in the path is a place in a list."""
    value = answer
    for part in (path.split(".") if path else ()):
        if isinstance(value, list) and part.isdigit():
            if int(part) >= len(value):
                return None
            value = value[int(part)]
        elif isinstance(value, dict) and part in value:
            value = value[part]
        else:
            return None
    return value


def holds(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return bool(value)


def answer_problems(answer: Any, read: Read, where: str) -> List[str]:
    """What an answer lacks of what its read asks for."""
    found = [f"{where}: {path or 'the answer'} is empty" for path in read.present if not holds(value_at(answer, path))]
    if read.any_of and not any(holds(value_at(answer, path)) for path in read.any_of):
        found.append(f"{where}: none of {', '.join(read.any_of)} holds anything")
    for path, fewest in read.at_least:
        value = value_at(answer, path)
        if not isinstance(value, list) or len(value) < fewest:
            found.append(f"{where}: {path or 'the answer'} holds fewer than {fewest}")
    for path, fields, fewest in read.matching:
        value = value_at(answer, path)
        entries = value if isinstance(value, list) else []
        if sum(1 for entry in entries if isinstance(entry, dict)
               and all(entry.get(field) == wanted for field, wanted in fields)) < fewest:
            said = " and ".join(f"{field} {wanted}" for field, wanted in fields)
            found.append(f"{where}: {path or 'the answer'} holds fewer than {fewest} with {said}")
    for path, wanted in read.equals:
        if value_at(answer, path) != wanted:
            found.append(f"{where}: {path or 'the answer'} is not {wanted}")
    return found


def read_problems(session, read: Read, label: str, horse_id: Optional[str] = None) -> List[str]:
    """What is wrong with one read as one signed-in person. The route is
    named as the read writes it: a horse's id is never printed."""
    path = read.path.replace("{horse}", horse_id) if horse_id else read.path
    response = session.request("GET", path, expect=())
    where = f"{label}: {read.role} GET {read.path}"
    if response.status_code != 200:
        return [f"{where} answered {response.status_code}"]
    return answer_problems(response.json(), read, where)


def _horse_ids(session, cast, read: Read) -> Tuple[List[str], Optional[str]]:
    """The ids ``{horse}`` stands for in ``read`` for this person, or why there are none."""
    if read.horses == OWN_HORSES:
        answer = session.request("GET", "/owner/horses", expect=())
        rows = (answer.json().get("items") or []) if answer.status_code == 200 else []
        ids = [row.get("id") for row in rows if row.get("id")]
        return ids, None if ids else "the person has no horse of their own"
    answer = session.request("GET", "/horses", expect=())
    rows = answer.json() if answer.status_code == 200 and isinstance(answer.json(), list) else []
    if read.horses == EVERY_HORSE:
        ids = [row.get("id") for row in rows if row.get("id")]
        return ids, None if ids else "the person can list no horse"
    if read.horses == QUIRK_HORSES:
        names = {horse.name for horse in cast.horses if horse.care_quirk}
        ids = [row.get("id") for row in rows if row.get("name") in names and row.get("id")]
        # A cast with no care quirk has nothing to read here, and that is not a problem.
        return ids, None if len(ids) == len(names) else "a horse with a care quirk is not among the person's horses"
    horse = cast.part_horse(read.horses)
    if horse is None:
        return [], f"the cast names no horse for the part {read.horses}"
    ids = [row.get("id") for row in rows if row.get("name") == horse.name and row.get("id")]
    return ids, None if ids else f"the horse of the part {read.horses} is not among the person's horses"


def needed_part(read: Read) -> str:
    """The cast's part ``read`` depends on, or the empty text."""
    return read.part or (read.horses if read.horses not in ("", EVERY_HORSE, OWN_HORSES, QUIRK_HORSES) else "")


def reads_left_out(reads: Iterable[Tuple[str, Read]], cast) -> List[str]:
    """The reads that are not made because the cast leaves their part out
    on purpose: one line each, naming the row, the role, the route and the
    part."""
    return [f"{label}: {read.role} GET {read.path}: left out by the cast: parts.{part}"
            for label, read in reads for part in (needed_part(read),) if part and cast.left_out(part)]


def reads_another_day(reads: Iterable[Tuple[str, Read]]) -> List[str]:
    """The reads that hold only on the day the barn was seeded for: one line
    each. A check made for another day does not make them."""
    return [f"{label}: {read.role} GET {read.path}: follows the app's clock, so it is read on the seeded day only"
            for label, read in reads if read.at_today]


def _off(read: Read, env: Optional[Mapping[str, str]]) -> List[str]:
    """The switches ``read`` sits behind that are off in ``env``. With no
    environment given, none is counted off."""
    return [] if env is None else [str(switch) for switch in read.needs if not switch.on(env)]


def reads_off(reads: Iterable[Tuple[str, Read]], env: Mapping[str, str]) -> List[str]:
    """The reads that cannot be made in ``env`` because a switch they sit
    behind is off there: one line each, naming the row, the role, the route
    and the switch. They are gaps, listed and never faked."""
    return [f"{label}: {read.role} GET {read.path}: off or missing in this environment: {', '.join(off)}"
            for label, read in reads for off in (_off(read, env),) if off]


def problems(driver, cast, password_for: Callable[[str], str], reads: Iterable[Tuple[str, Read]],
             env: Optional[Mapping[str, str]] = None, *, today: bool = True) -> List[str]:
    """Sign in as every sample person each read names and check it. ``reads``
    pairs a label (``row 1``, ``home``) with a read. ``env`` is the
    environment the check runs with: a read behind a switch that is off
    there is not made (``reads_off`` lists it as a gap). A read whose part
    the cast leaves out is not made (``reads_left_out``). ``today`` says the
    barn was seeded for the day the check runs; where it was not, a read
    that follows the app's clock is not made (``reads_another_day``)."""
    found: List[str] = []
    for label, read in reads:
        where = f"{label}: {read.role} GET {read.path}"
        if _off(read, env) or (read.at_today and not today):
            continue
        part = needed_part(read)
        if part and cast.left_out(part):
            continue
        people = [person for person in cast.sign_ins() if person.role == read.role]
        if not people:
            found.append(f"{label}: the cast has nobody who signs in as {read.role}")
        for person in people:
            session = (driver.as_(person.key) if driver.signed_in(person.key)
                       else driver.sign_in(person.key, person.email, password_for(person.key)))
            if "{horse}" not in read.path:
                found.extend(read_problems(session, read, label))
                continue
            ids, why = _horse_ids(session, cast, read)
            if why:
                found.append(f"{where}: {why}")
            for horse_id in ids:
                for problem in read_problems(session, read, label, horse_id):
                    if problem not in found:
                        found.append(problem)
    return found


#: The reads that show where a horse is: the horse list, and the location
#: board with its dated placements.
HORSE_LIST = Read("barn_manager", "/horses", present=("",))
PLACE_BOARD = Read("barn_manager", "/barn-location-share", present=("planned_occupancy.placements",),
                   needs=(LOCATIONS_SWITCH,))
PLACED = "approved"


def outdoor_problems(driver, cast, password_for: Callable[[str], str],
                     env: Optional[Mapping[str, str]] = None) -> List[str]:
    """What is wrong with how the horses that live outdoors are shown. Each
    must be on the manager's horse list with no stall, and (where the
    location board can be read) placed at the place the cast names, with the
    placement approved. A horse is named by its place in the cast's
    ``horses``, never by its name."""
    outdoors = [(index, horse) for index, horse in enumerate(cast.horses) if horse.lives_in != layout.STALL]
    if not outdoors:
        return []
    managers = [person for person in cast.sign_ins() if person.role == HORSE_LIST.role]
    if not managers:
        return [f"outdoors: the cast has nobody who signs in as {HORSE_LIST.role}"]
    person = managers[0]
    session = (driver.as_(person.key) if driver.signed_in(person.key)
               else driver.sign_in(person.key, person.email, password_for(person.key)))
    where = f"outdoors: {HORSE_LIST.role} GET {HORSE_LIST.path}"
    answer = session.request("GET", HORSE_LIST.path, expect=())
    if answer.status_code != 200:
        return [f"{where} answered {answer.status_code}"]
    listed = {row.get("name"): row for row in answer.json()}
    found = []
    for index, horse in outdoors:
        if horse.name not in listed:
            found.append(f"{where}: horses[{index}] is not on the list")
        elif listed[horse.name].get("stall"):
            found.append(f"{where}: horses[{index}] lives outdoors and is shown in a stall")
    if _off(PLACE_BOARD, env):
        return found
    where = f"outdoors: {PLACE_BOARD.role} GET {PLACE_BOARD.path}"
    answer = session.request("GET", PLACE_BOARD.path, expect=())
    if answer.status_code != 200:
        return found + [f"{where} answered {answer.status_code}"]
    board = answer.json().get("planned_occupancy") or {}
    names = {place.get("id"): place.get("name") for place in board.get("places") or []}
    shown = {(entry.get("horse_id"), names.get(entry.get("location_id"))): entry.get("state")
             for entry in board.get("placements") or []}
    for index, horse in outdoors:
        state = shown.get(((listed.get(horse.name) or {}).get("id"), horse.place))
        if state is None:
            found.append(f"{where}: horses[{index}] is not shown at {horse.place}")
        elif state != PLACED:
            found.append(f"{where}: the placement of horses[{index}] at {horse.place} is {state}")
    return found


def row_reads(rows: Iterable[int]) -> List[Tuple[str, Read]]:
    return [(f"row {row}", read) for row in rows for read in screen(row).reads]


def home_reads(cast) -> List[Tuple[str, Read]]:
    roles = []
    for person in cast.sign_ins():
        if person.role not in roles:
            roles.append(person.role)
    return [("home", read) for role in roles for read in HOMES.get(role, ())]
