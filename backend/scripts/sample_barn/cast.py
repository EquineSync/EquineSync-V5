"""The cast: the people, horses and skit moments a sample barn is built from.

The cast is input to the seed, not source. It is a JSON file named when the
seed is run, and it is read from nowhere else: no cast is written into this
package. The repository holds one cast, a fixture with working names that only
the tests read.

Nothing is counted here or anywhere else in the package. How many people,
horses and skit moments there are, which stalls are filled and which are on
hold, and which horses live outdoors and where, is whatever the file says.

Which horse or person a piece of the story is about is said by the file's
``parts`` (the table is ``PARTS``, below), and a skit moment may say which
part it belongs to. A moment's words are reached only through its part,
and only where a person types them (``Cast.typed_text``); no pack in this
change reads a moment's words yet.

``load`` checks the whole file before the seed writes anything, and reports
every problem it finds at once. A problem names the place in the file
(``horses[3].owner``), never the value found there: the cast used on staging
describes real people, and nothing about them belongs in a terminal or a log.

A key the seed does not read is ignored, with one exception: every text in
the file, under any key, must be one the app can be sent, may hold a phone
number only from ``RESERVED_PHONES``, and may hold an address only at a
domain the run's settings name (``settings.ADDRESS_DOMAINS_SETTING``). The
target's own background jobs read what the seed wrote, so no number or
address in the file may reach a person outside the sample barn.

Nothing here imports from the app.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from scripts.sample_barn import clock, layout, settings

#: Where each barn is, as the app's sign-up asks for it: the first barn's
#: keys, then the second's.
BARN_PLACE_FIELDS: Tuple[str, ...] = ("address", "state", "country",
                                      "second_barn_address", "second_barn_state", "second_barn_country")

#: A skit moment's ``horse`` is one string; one that names several horses
#: separates them with this.
SKIT_HORSE_SEPARATOR = ", "

#: The longest a horse goes between farrier visits, in weeks.
MAX_FARRIER_WEEKS = 26

#: The longest care quirk, in characters: the most one staff note holds (the
#: app's own limit, which a test holds this to). A longer one is refused
#: before any write, not shortened and not left out.
LONGEST_CARE_QUIRK = 2000

#: The top-level keys the seed reads. A place in the file is named by these
#: and by a row's number, never by another key: a key the seed does not read
#: can be anything, a name among them.
SECTIONS = ("barn", "people", "horses", "skit_moments", "stalls_on_hold", "outdoor_places", "parts")

#: The reserved fictional numbers a sample person's phone may be: 555-0100 to
#: 555-0199, with or without an area code and the country code 1.
RESERVED_PHONES = "555-0100 to 555-0199"

# How a person comes to exist in the app. Each is a path the app itself has.
CREATES_FIRST_BARN = "creates_first_barn"      # signs up as a barn owner and creates the barn
CREATES_SECOND_BARN = "creates_second_barn"    # the same, for the second barn
INVITED = "invited"                            # invited by the barn's management, and accepts
OWNER_RECORD = "owner_record"                  # an owner the barn keeps on record, with no account
GUARDED_RIDER = "guarded_rider"                # a child rider, under a guardian's account


@dataclass(frozen=True)
class Role:
    """What a cast role means to the seed: how the person arrives when they
    sign in, how when they do not, and the app role an invitation names."""
    signs_in: Optional[str]
    no_sign_in: Optional[str]
    app_role: Optional[str] = None


#: The app roles a guardian may hold in the barn. The app takes ``parent`` too; no cast role gives it.
GUARDIAN_APP_ROLES = ("horse_owner",)

#: Every role a cast may use. A role that is not here stops the run.
ROLES: Dict[str, Role] = {
    "barn_owner": Role(CREATES_FIRST_BARN, None),
    "barn_manager": Role(INVITED, None, "barn_manager"),
    "barn_staff": Role(INVITED, None, "groom"),
    "trainer": Role(INVITED, None, "trainer"),
    "horse_owner": Role(INVITED, OWNER_RECORD, "horse_owner"),
    "minor_rider": Role(None, GUARDED_RIDER),
    "provider_vet": Role(INVITED, None, "veterinarian"),
    "provider_farrier": Role(INVITED, None, "farrier"),
    "second_barn_manager": Role(CREATES_SECOND_BARN, None),
}


#: The roles whose people may ride in lessons (a person's ``rides``). An
#: adult who rides is a horse owner, with a horse of their own or none; a
#: child who rides is a minor rider, under a guardian. A person of any other
#: role who rides stops the run.
RIDING_ROLES = ("horse_owner", "minor_rider")
#: The age from which the app records a rider as an adult (``core/rider_access``,
#: ``minor_status_for_rider_fields``).
ADULT_AGE = 18
#: The oldest age the app takes for a rider: above it a rider's age is unknown
#: to the app (the same function).
OLDEST_RIDER = 120
#: The youngest a minor rider is and still has lessons: the app bands a younger child under 13
#: (``core/rider_access.minor_status_for_rider_fields``), and a profile with that band cannot be made on the staff
#: route, so the lesson guard refuses the child's lessons (``packs/lessons.under_13``). The cast is read before
#: the app is loaded, so the number is kept here; a test holds it to the app's own band.
YOUNGEST_IN_LESSONS = 13
#: The trainer's operating centre lists the trainer's first lessons by start time, this many
#: (``routes/trainer_operating_center.py``: ``limit=100``), and counts the ones still to come among them. The
#: lessons pack books each rider ``LESSONS_A_RIDER`` (``lessons.WEEKS_BEFORE``, the anchor's week and
#: ``lessons.WEEKS_AFTER``: a test holds the two together). The group pack fills the group date, and the app
#: writes a lesson under the opening's trainer for each rider who joins it (``core/lesson_group_bookings``),
#: ``GROUP_DATE_LESSONS`` of them (``packs/group.GROUP_CAPACITY``: a test holds the two together); the date falls
#: before the last weekly lessons, so those lessons take places in the list too. Every lesson is in that list
#: for at most ``MOST_RIDERS_IN_LESSONS`` riders who have lessons. More stop the run where the file names a
#: trainer who teaches.
TRAINER_LESSON_LIST = 100
LESSONS_A_RIDER = 5
GROUP_DATE_LESSONS = 2
MOST_RIDERS_IN_LESSONS = (TRAINER_LESSON_LIST - GROUP_DATE_LESSONS) // LESSONS_A_RIDER


#: A part's kind: what its value in the cast's ``parts`` is.
ONE_HORSE = "one horse"                 # a horse's name
SEVERAL_HORSES = "several horses"       # a list of two or more horses' names
ONE_PERSON = "one person"               # a person's key


@dataclass(frozen=True)
class Part:
    kind: str       # ONE_HORSE, SEVERAL_HORSES or ONE_PERSON
    pack: str       # the pack that uses it
    what: str       # one line on what it is
    role: Optional[str] = None      # for ONE_PERSON: the cast role the person must hold, signing in


#: The parts of the sample barn's story: which horse or person each piece of
#: it is about. This is the whole table. The cast's top-level ``parts``
#: object maps each name here to a value of its kind, and nothing is ever
#: chosen by position or read out of prose:
#:
#: - a part that a pack of the run needs and the file does not have stops
#:   the run before any write, and the part is named;
#: - a part given the value ``null`` is left out on purpose: its pack leaves
#:   that piece out, and the run's report lists it as left out by the cast;
#: - a value of the wrong kind, or a name that is not in this table, stops
#:   the run.
PARTS: Dict[str, Part] = {
    "sale_horse": Part(ONE_HORSE, "sale", "the horse being sold: listed for sale, and its move to the second "
                                          "barn started"),
    "held_update_horse": Part(ONE_HORSE, "updates", "the horse whose sensitive owner update is held for review"),
    "kept_apart": Part(SEVERAL_HORSES, "herd", "horses that are never put in one turnout group; no two of them "
                                               "may be at one outdoor place at one time of day by the file's own "
                                               "lives_in or turnout"),
    "special_feed_horse": Part(ONE_HORSE, "herd", "the horse on the special feed, whatever its place in the file; "
                                                  "where the file gives it a feed of its own, that is the feed"),
    "lesson_trainer": Part(ONE_PERSON, "lessons", "the trainer who teaches the lessons, the group lesson and the "
                                                  "show: a trainer who signs in", role="trainer"),
    "intake_horse": Part(ONE_HORSE, "intake", "the horse that has just arrived: its arrival recorded, its checklist "
                                              "part done and its medications imported"),
    "vet_order_horse": Part(ONE_HORSE, "orders", "the horse the vet writes a medication order for, in their own "
                                                 "words; where its owner signs in, they accept it"),
    "transfer_horse": Part(ONE_HORSE, "transfer", "the horse whose move to the second barn the seed completes, so "
                                                  "the second barn holds its history: a horse no other part uses "
                                                  "and the file does not call a lesson horse, whose owner does not "
                                                  "ride, and not the only horse of an owner who signs in"),
}

#: The part whose horses are kept apart at turnout (``herd``).
KEPT_APART = "kept_apart"
#: The part whose horse leaves the first barn for the second (``transfer``).
TRANSFER_HORSE = "transfer_horse"
#: The word of a horse's ``discipline`` that makes it a lesson horse, which the transfer may not take.
LESSONS_WORD = "lesson"

#: A skit moment's text is promised word for word only where a person types it.
TYPED = "typed"


def parts_table() -> List[Tuple[str, str, str, str]]:
    """The table as rows for a reader: name, kind, pack, what it is."""
    return [(name, part.kind, part.pack, part.what) for name, part in PARTS.items()]


#: The part that names who teaches.
LESSON_TRAINER = "lesson_trainer"


class CastError(RuntimeError):
    """The cast file is missing, unreadable or wrong. ``problems`` names each
    place that is wrong, never what was found there."""

    def __init__(self, problems: List[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


#: The app's colours, one per person who signs in (frontend/src/lib/looks.js; PUT /account/look takes these ids,
#: routes/account.py AccountLookBody). A person whose row names none gets the app's starting look.
LOOKS: Tuple[str, ...] = ("lilac", "blue-grey", "lagoon")
DEFAULT_LOOK = "lilac"


@dataclass(frozen=True)
class Person:
    key: str
    display_name: str
    role: str
    signs_in: bool
    email: Optional[str] = None
    phone: Optional[str] = None
    shift: Optional[str] = None
    note: Optional[str] = None
    guardian: Optional[str] = None
    practice: Optional[str] = None
    business: Optional[str] = None
    rides: bool = False                 # rides in lessons (the file's ``rides``)
    age: Optional[int] = None           # whole years, read for a person who rides only
    look: str = DEFAULT_LOOK            # the app's colours on their account (the file's ``look``), for a sign-in

    @property
    def arrives(self) -> str:
        """How this person comes to exist in the app."""
        role = ROLES[self.role]
        return role.signs_in if self.signs_in else role.no_sign_in

    @property
    def app_role(self) -> Optional[str]:
        return ROLES[self.role].app_role


#: When a stalled horse is turned out (a horse's ``turnout.when``).
TURNOUT_WHEN: Tuple[str, ...] = ("day", "night")


@dataclass(frozen=True)
class Feed:
    """What a horse is fed, in the file's own words (a horse's ``feed``)."""
    hay: str
    morning: str
    evening: str
    supplements: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Turnout:
    """Where a stalled horse is turned out, by day or by night, and the
    horses it goes out with (a horse's ``turnout``; the file's ``with``)."""
    when: str
    place: str
    companions: Tuple[str, ...] = ()


#: Which feet are shod (a horse's ``hooves.shod``). The file states it; the
#: seed reads it from nothing else, and matches nothing against ``shoes``.
SHOD = ("none", "front", "hind", "all")
#: The keys the seed reads under a horse's ``hooves``. Any other key there
#: stops the run, but for one that ends in ``MADE_UP``: that is the keeper's
#: own record of what was invented, true or false, and is written nowhere.
HOOVES_KEYS = ("shod", "shoes", "farrier_weeks", "note")
MADE_UP = "_made_up"


@dataclass(frozen=True)
class Hooves:
    """Which feet are shod, how the file words it, and how often the farrier
    comes (a horse's ``hooves``)."""
    shod: str                           # one of SHOD
    shoes: str                          # the file's wording, kept as written
    farrier_weeks: int                  # weeks between visits, 1 to MAX_FARRIER_WEEKS
    note: Optional[str] = None


@dataclass(frozen=True)
class Horse:
    name: str
    owner: str
    lives_in: str                       # layout.STALL, layout.PASTURE or layout.DRY_LOT
    stall: Optional[str] = None         # its stall, for a horse that lives in one
    place: Optional[str] = None         # its outdoor place, for a horse that does not
    barn_name: Optional[str] = None
    breed: Optional[str] = None
    colour: Optional[str] = None
    markings: Optional[str] = None
    age: int = 0                        # whole years; every horse has one
    height_hh: float = 0.0              # hands notation: 15.2 is 15 hands 2 inches; every horse has one
    sex: Optional[str] = None
    discipline: Optional[str] = None
    story: Optional[str] = None
    # Carried by some horses only. Absent in the file, these are empty or None here.
    personality: Tuple[str, ...] = ()
    nicknames: Tuple[str, ...] = ()
    feed: Optional[Feed] = None
    turnout: Optional[Turnout] = None   # only a horse that lives in a stall has one
    hooves: Optional[Hooves] = None
    care_quirk: Optional[str] = None


@dataclass(frozen=True)
class SkitMoment:
    skit: str
    horses: Tuple[str, ...]
    screen: Optional[str]
    data: Optional[str]
    exact_text: Optional[str]
    text_kind: Optional[str]
    part: Optional[str] = None          # the part this moment belongs to, where the file says

    @property
    def typed(self) -> bool:
        """A phrase a person types: promised word for word. Anywhere else the
        screen's own words stand."""
        return self.text_kind == TYPED and bool(self.exact_text)


@dataclass(frozen=True)
class Cast:
    barn_name: str
    second_barn_name: str
    time_zone: str
    people: Tuple[Person, ...]
    horses: Tuple[Horse, ...]
    skit_moments: Tuple[SkitMoment, ...]
    holds: Tuple[Tuple[str, str], ...]          # (stall, reason)
    parts: Tuple[Tuple[str, Any], ...] = ()     # (part, its value: None, a name or key, or a tuple of names)
    address: str = ""                           # barn.address
    state: str = ""                             # barn.state
    country: str = ""                           # barn.country
    second_address: str = ""                    # barn.second_barn_address
    second_state: str = ""                      # barn.second_barn_state
    second_country: str = ""                    # barn.second_barn_country
    # Every address in the file, read or not: (place, domain, whether the place is a person's own email).
    addresses: Tuple[Tuple[str, str, bool], ...] = ()

    # ---- people ----------------------------------------------------------
    def person(self, key: str) -> Person:
        for entry in self.people:
            if entry.key == key:
                return entry
        raise KeyError(key)

    def sign_ins(self) -> List[Person]:
        """The people who sign in, in the file's order."""
        return [entry for entry in self.people if entry.signs_in]

    def arriving(self, how: str) -> List[Person]:
        return [entry for entry in self.people if entry.arrives == how]

    def riders(self) -> List[Person]:
        """The people who ride in lessons, in the file's order."""
        return [entry for entry in self.people if entry.rides]

    def families(self) -> List[Tuple[Person, Person]]:
        """Each adult who signs in and may act for a rider in lessons, with
        the rider they act for, in the file's order of the adults. An adult
        acts for themselves where they ride, otherwise for the first child
        they stand guardian for who rides and has lessons (a child the app
        bands under 13 has none: ``lessons.under_13``). Each adult is one
        family, however many riders they could act for: the app lets an adult
        who signs in act for their own rider record, and a guardian for their
        child, and refuses the barn's staff."""
        found = []
        for adult in self.people:
            if not adult.signs_in or adult.role != "horse_owner":
                continue
            children = [entry for entry in self.riders() if entry.guardian == adult.key
                        and (entry.age is None or entry.age >= YOUNGEST_IN_LESSONS)]
            rider = adult if adult.rides else (children[0] if children else None)
            if rider is not None:
                found.append((adult, rider))
        return found

    def private_words(self) -> Tuple[str, ...]:
        """Every word of this cast that must never reach a terminal or a log:
        names (whole, and each part of three letters or more), addresses,
        phone numbers, horse and barn names."""
        words = {self.barn_name, self.second_barn_name, self.address, self.second_address}
        # A state or a country is only kept out where it is a word of its own, not a two-letter code that
        # is part of other words.
        words.update(value for value in (self.state, self.country, self.second_state, self.second_country)
                     if value and len(value) >= 3)
        words.discard("")
        for person in self.people:
            words.update(value for value in (person.display_name, person.email, person.phone, person.practice,
                                             person.business) if value)
        for horse in self.horses:
            words.update(value for value in (horse.name, horse.barn_name, *horse.nicknames) if value)
        for whole in list(words):
            words.update(part for part in whole.replace(",", " ").split() if len(part) >= 3)
        return tuple(sorted(words))

    # ---- horses and stalls -----------------------------------------------
    def horse(self, name: str) -> Horse:
        for entry in self.horses:
            if entry.name == name:
                return entry
        raise KeyError(name)

    # ---- parts -----------------------------------------------------------
    def has_part(self, part: str) -> bool:
        """The file has ``part``, with a value or left out on purpose."""
        return part in dict(self.parts)

    def left_out(self, part: str) -> bool:
        """The file has ``part`` with the value null: left out on purpose."""
        return self.has_part(part) and dict(self.parts)[part] is None

    def _part(self, part: str, *kinds: str) -> Any:
        # A part that is not in ``PARTS``, or is asked for as another kind, is a mistake in the code.
        if PARTS[part].kind not in kinds:
            raise KeyError(part)
        return dict(self.parts).get(part)

    def part_horse(self, part: str) -> Optional[Horse]:
        """The horse that plays ``part``, or None where the file leaves it out."""
        name = self._part(part, ONE_HORSE)
        return None if name is None else self.horse(name)

    def part_horses(self, part: str) -> Tuple[Horse, ...]:
        """The horses that play ``part``, in the file's order; none where the file leaves it out."""
        value = self._part(part, ONE_HORSE, SEVERAL_HORSES)
        names = () if value is None else (value,) if isinstance(value, str) else value
        return tuple(self.horse(name) for name in names)

    def part_person(self, part: str) -> Optional[Person]:
        """The person who plays ``part``, or None where the file leaves it out."""
        key = self._part(part, ONE_PERSON)
        return None if key is None else self.person(key)

    def parts_missing(self, needed) -> List[str]:
        """Which of the parts ``needed`` the file does not have at all."""
        return [part for part in needed if not self.has_part(part)]

    def typed_text(self, part: str) -> Optional[str]:
        """The words a person types in the skit moment that carries ``part``,
        to be stored word for word. None where no moment carries the part,
        or where its text is not typed: the screen's own words stand."""
        if part not in PARTS:
            raise KeyError(part)
        for moment in self.skit_moments:
            if moment.part == part:
                return moment.exact_text if moment.typed else None
        return None

    def horses_of(self, owner_key: str) -> List[Horse]:
        return [entry for entry in self.horses if entry.owner == owner_key]

    def stalled(self) -> List[Horse]:
        """The horses that live in a stall, in the file's order."""
        return [entry for entry in self.horses if entry.lives_in == layout.STALL]

    def outdoors(self) -> List[Horse]:
        """The horses that live in a pasture or a dry lot, in the file's order."""
        return [entry for entry in self.horses if entry.lives_in != layout.STALL]

    def stalls_filled(self) -> List[str]:
        """The stalls with a horse in them. A horse that lives outdoors fills none."""
        return [entry.stall for entry in self.stalled()]

    def stalls_on_hold(self) -> List[str]:
        return [stall for stall, _ in self.holds]

    def stalls_empty(self) -> List[str]:
        """Every stall of the building that holds no horse and is not held."""
        taken = set(self.stalls_filled()) | set(self.stalls_on_hold())
        return [stall for stall in layout.stalls() if stall not in taken]


# ---- reading and checking --------------------------------------------------------------------------------

def _text(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _number(value: Any) -> Optional[float]:
    """A finite number. JSON as Python reads it also admits NaN and Infinity, which are not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _whole(value: Any, most: Optional[int] = None) -> Optional[int]:
    """A whole number that is not negative and not more than ``most``, or
    None. True and False are not numbers here, and neither is a number
    written with a point or an exponent: 7.0 is refused, as 7.5 is."""
    number = _number(value)
    if not isinstance(number, int) or number < 0 or (most is not None and number > most):
        return None
    return number


#: The oldest a horse may be said to be, in whole years. A bound, so that a
#: slip of the keys is refused before any write and not by the database part
#: way through.
OLDEST = 99
#: A height in hands as JSON writes it: whole hands (one or two digits, not
#: starting with a nought), then at most a point and the inches over, 0 to 3.
_HANDS = re.compile(r"[1-9][0-9]?(\.[0-3])?")

class _Written(float):
    """A number the file wrote with a point or an exponent: the number JSON
    reads, and the text the file wrote (``text``), which JSON's reading has
    already rounded away."""
    text = ""


class _TooLong:
    """A whole number of the file with more digits than Python reads as one
    (``sys.get_int_max_str_digits``: 4300 unless set otherwise). Not a
    number, so every check refuses it where it is read, and it is ignored
    where it is not; never printed."""


def _read_fraction(text: str) -> float:
    number = _Written(text)
    number.text = text
    return number


def _read_whole(text: str) -> Any:
    try:
        return int(text)
    except ValueError:                    # more digits than Python reads as a whole number
        return _TooLong()


def _parse(text: str) -> Any:
    """The file's JSON, with each number kept as the file wrote it (see
    ``_Written`` and ``_TooLong``)."""
    return json.loads(text, parse_float=_read_fraction, parse_int=_read_whole)


def _hands(value: Any) -> Optional[float]:
    """A height in hands notation, or None: a number written as whole hands,
    a point, and the inches over, which run from 0 to 3 (15.2 is 15 hands 2
    inches; there is no 15.4, and 15.25 is not a height). The number is read
    as it is written, with no rounding: 15.2000001 is not 15.2."""
    number = _number(value)
    if isinstance(number, int):
        return float(number) if 1 <= number <= 99 else None
    if number is None or not _HANDS.fullmatch(getattr(number, "text", "") or repr(number)):
        return None
    return float(number)


def _texts(value: Any) -> Optional[Tuple[str, ...]]:
    """A list of text, each entry holding something, or None where it is anything else."""
    if not isinstance(value, list) or not all(_text(entry) for entry in value):
        return None
    return tuple(entry.strip() for entry in value)


def _feed(where: str, value: Any, problems: List[str]) -> None:
    if not isinstance(value, Mapping):
        problems.append(f"{where} is not an object")
        return
    for field in ("hay", "morning", "evening"):
        if not _text(value.get(field)):
            problems.append(f"{where}.{field} is not text")
    # The list is part of the shape. A horse with no supplement has an empty one: a key left out would also be
    # what a misspelt key looks like.
    if _texts(value.get("supplements")) is None:
        problems.append(f"{where}.supplements is not a list of text")


_KEY_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")


def _key_place(where: str, key: str, sheet: Mapping[str, Any]) -> str:
    """The place of a key the seed has no name for. The key is part of the
    place when it reads as one (lower-case letters, digits and underscores)
    and holds no word of one of the file's own names, alone or run together
    with other letters; otherwise the place is the object it sits in."""
    words = _name_words(sheet)
    # A name run together with other letters ("<name>note") is still a name: a word of two letters or more is
    # looked for anywhere in the key, a single letter only as a word of its own.
    if (_KEY_NAME.fullmatch(key) and not set(re.findall(r"[^\W\d_]+", key)) & words
            and not any(word in key for word in words if len(word) > 1)):
        return f"{where}.{key}"
    return f"a key of {where}"


def _hooves(where: str, value: Any, sheet: Mapping[str, Any], problems: List[str]) -> None:
    """A horse's ``hooves``. This is the one object of the file whose every
    key is accounted for: a key the seed reads (``HOOVES_KEYS``) or a
    made-up mark (true or false, read nowhere). Any other key stops the run
    and is named by its place.

    The two rules meet here. Everywhere else, beside ``hooves`` on the same
    horse and inside ``feed`` and ``turnout`` too, a key the seed does not
    read is ignored: a misspelt one there drops a detail, and nothing is
    written wrongly from it. Each key under ``hooves`` changes a record the
    app writes (which feet are shod, the interval, the next visit due), so a
    misspelt one ignored here would seed a different farrier history with no
    sign of it."""
    if not isinstance(value, Mapping):
        problems.append(f"{where} is not an object")
        return
    for key in value:
        if key.endswith(MADE_UP):
            if not isinstance(value[key], bool):
                problems.append(f"{_key_place(where, key, sheet)} is not true or false")
        elif key not in HOOVES_KEYS:
            problems.append(f"{_key_place(where, key, sheet)} is not a key the seed reads under hooves")
    if not isinstance(value.get("shod"), str) or value["shod"] not in SHOD:
        problems.append(f"{where}.shod is not one of {', '.join(SHOD)}")
    if not _text(value.get("shoes")):
        problems.append(f"{where}.shoes is not text")
    weeks = _whole(value.get("farrier_weeks"))
    if not weeks or weeks > MAX_FARRIER_WEEKS:
        problems.append(f"{where}.farrier_weeks is not a whole number of weeks from 1 to {MAX_FARRIER_WEEKS}")
    if "note" in value and not _text(value["note"]):
        problems.append(f"{where}.note is not text")


def _turnout_shape(where: str, value: Any, sheet: Mapping[str, Any], problems: List[str]) -> bool:
    """Whether a horse's ``turnout`` has its shape: an object, by day or by
    night, at an outdoor place of the building, with a list of names."""
    if not isinstance(value, Mapping):
        problems.append(f"{where} is not an object")
        return False
    before = len(problems)
    if value.get("when") not in TURNOUT_WHEN:
        problems.append(f"{where}.when is not {' or '.join(TURNOUT_WHEN)}")
    place = value.get("place")
    if not isinstance(place, str) or layout.outdoor_kind(place) is None:
        problems.append(_not_an_outdoor_place(f"{where}.place", place, _name_words(sheet)))
    # The list is part of the shape. A horse that goes out alone has an empty one: a key left out would also be
    # what a misspelt key looks like, and would quietly make a horse of a pair go out alone.
    if _texts(value.get("with")) is None:
        problems.append(f"{where}.with is not a list of horses' names")
    return len(problems) == before


def _turnout_groups(horses: List[Mapping[str, Any]], shaped: Mapping[int, Mapping[str, Any]], carrying: set,
                    names: Mapping[str, int], problems: List[str]) -> None:
    """A horse goes out with the horses its ``turnout.with`` names: each of
    them is a horse of the file with a turnout of its own, at the same place
    and time of day, whose own group is the same horses."""
    def own(index: int) -> Any:
        name = horses[index].get("name")
        return name.strip() if isinstance(name, str) else name

    def companions(index: int) -> List[str]:
        return [name.strip() for name in shaped[index].get("with") or []]

    def group(index: int) -> set:
        return {own(index)} | set(companions(index))

    for index, turnout in shaped.items():
        where = f"horses[{index}].turnout.with"
        seen: set = set()
        for position, name in enumerate(companions(index)):
            place = f"(name {position + 1})"
            other = names.get(name)
            if other is None:
                problems.append(f"{where} names a horse that is not in horses {place}")
            elif other == index:
                problems.append(f"{where} names the horse itself {place}")
            elif name in seen:
                problems.append(f"{where} names a horse twice {place}")
            elif other in carrying and other not in shaped:
                # Its turnout is there and has its own problem, already named at its own place.
                pass
            elif other not in shaped:
                problems.append(f"{where} names a horse that has no turnout of its own {place}")
            elif (shaped[other].get("place"), shaped[other].get("when")) != (turnout.get("place"), turnout.get("when")):
                problems.append(f"{where} names a horse that is turned out at another place or time of day {place}")
            elif own(index) not in companions(other):
                problems.append(f"{where} names a horse that does not name this horse back {place}")
            elif group(other) != group(index):
                problems.append(f"{where} names a horse whose own group is not the same horses {place}")
            seen.add(name)


def _key(value: Any, keys: Mapping[str, int]) -> Optional[str]:
    """The person's key ``value`` names, read without the spaces around it
    as the keys themselves are, or None. Anything that is not text names
    nobody."""
    key = value.strip() if isinstance(value, str) else None
    return key if key in keys else None


def _address_the_app_takes(value: Any) -> Optional[str]:
    """The address as the app stores it, or None where the app's own forms
    would refuse it. Judged by the validator those forms use (sign-up, an
    invitation and an owner on record all take pydantic's ``EmailStr``), so
    an address is refused here, before any write, and not by the app part
    way through. ``build`` keeps this form, not the file's spelling, so the
    seed looks a person up by the address the app holds for them."""
    if not isinstance(value, str):
        return None
    import email_validator

    try:
        # The forms strip the spaces around an address, validate it, and the app stores it in lower case.
        return email_validator.validate_email(value.strip(), check_deliverability=False).normalized.lower()
    except email_validator.EmailNotValidError:
        return None


_STALL_NAME = re.compile(r"[A-Za-z]{1,3}[0-9]{1,3}")


def _not_a_stall(where: str, stall: Any) -> str:
    """A stall the building does not have. The stall is named when what the
    file holds reads as one (a letter or two and a number): a stall is part
    of the building, not of anyone's details. Anything else is not quoted."""
    if isinstance(stall, str) and _STALL_NAME.fullmatch(stall):
        return f"{where} names a stall the building does not have: {stall}"
    return f"{where} is not a stall of the building"


_PLACE_NAME = re.compile(r"[A-Za-z]+(?: [A-Za-z]+){0,2}")
_PLACE_WORDS = ("Pasture", "Lot", "Paddock", "Field")


def _not_an_outdoor_place(where: str, place: Any, names: Any = ()) -> str:
    """An outdoor place the building does not have. It is named when what
    the file holds reads as one (a word or two ending in Pasture, Lot,
    Paddock or Field): like a stall, it is part of the building. Anything
    else is not quoted, and neither is a value that holds a word of one of
    the file's own names (``names``): a person can be called Field.
    One of the turnout paddocks is a place of the building, but not a pasture
    or a dry lot: the seed deals the other horses into those."""
    if isinstance(place, str) and place in layout.PADDOCKS:
        return f"{where} names one of the turnout paddocks, which is not a pasture or a dry lot"
    if (isinstance(place, str) and _PLACE_NAME.fullmatch(place) and place.split()[-1] in _PLACE_WORDS
            and not set(place.lower().split()) & set(names)):
        return f"{where} names an outdoor place the building does not have: {place}"
    return f"{where} is not an outdoor place of the building"


def _name_words(sheet: Mapping[str, Any]) -> set:
    """Every word of a name in the file, in lower case: a person's, a horse's
    or a barn's, a practice's or a business's, and a barn's address and town.
    A word is a run of letters, so each half of a hyphenated name is one."""
    found = []
    barn = sheet.get("barn") if isinstance(sheet.get("barn"), Mapping) else {}
    found.extend(barn.get(field) for field in ("name", "second_barn", "town", "address", "second_barn_address"))
    for rows, fields in (("people", ("display_name", "key", "practice", "business")), ("horses", ("name", "barn_name"))):
        for row in sheet.get(rows) if isinstance(sheet.get(rows), list) else []:
            if isinstance(row, Mapping):
                found.extend(row.get(field) for field in fields)
                if isinstance(row.get("nicknames"), list):
                    found.extend(row["nicknames"])
    return {word for value in found if isinstance(value, str) for word in re.findall(r"[^\W\d_]+", value.lower())}


_KIND_WORDS = {layout.PASTURE: "pasture", layout.DRY_LOT: "dry lot"}


def _rows(sheet: Mapping[str, Any], name: str, problems: List[str]) -> List[Mapping[str, Any]]:
    rows = sheet.get(name)
    if not isinstance(rows, list):
        problems.append(f"{name} is not a list")
        return []
    kept = []
    for index, row in enumerate(rows):
        if isinstance(row, Mapping):
            kept.append(row)
        else:
            problems.append(f"{name}[{index}] is not an object")
            kept.append({})
    return kept



# ---- every text in the file, read or not: sendable, and holding no one's address or number --------------------
#
# The two rules below are the one exception to "a key the seed does not read is ignored". The cast on staging
# describes real people, and the target's own background jobs read whatever the seed wrote; so no text in the
# file, under any key, may hold an address outside the named domains or a phone number outside the reserved
# range, and every text must be one the app can be sent. A place is named by its section and row only.

_ADDRESS = re.compile(r"[^\s@<>()\[\]{},;:\"'/\\]+@([^\s@<>()\[\]{},;:\"'/\\]+\.[^\s@<>()\[\]{},;:\"'/\\]+)")
#: Digits written as a phone number is: in groups, with spaces, dots, hyphens or brackets between them. It is
#: taken for one when it has seven digits or more and a group of three or more (so a list of small numbers is not).
_PHONE_SHAPED = re.compile(r"\+?\(?\d[\d().\- ]*\d\)?")
SHORTEST_PHONE = 7
SHORTEST_PHONE_GROUP = 3
#: A date or a time of day is not a phone number.
_DATE_OR_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")
_RESERVED_DIGITS = re.compile(r"1?(?:\d{3})?55501\d{2}")


def _reserved_phone(text: str) -> bool:
    """A phone number written with digits and the usual marks only, that is
    one of ``RESERVED_PHONES``."""
    written = text.strip()
    return (re.fullmatch(r"\+?[\d ().\-]+", written) is not None
            and _RESERVED_DIGITS.fullmatch(re.sub(r"\D", "", written)) is not None)


def _every_text(sheet: Any) -> List[Tuple[Tuple[Any, ...], str, bool]]:
    """Every text in the file, keys among them, in the file's order: the
    first three steps of its path, the text, and whether it is a key. Walked
    without recursion, so a file nested as deep as the reader allows is
    walked too."""
    found: List[Tuple[Tuple[Any, ...], str, bool]] = []
    stack: List[Tuple[Tuple[Any, ...], Any]] = [((), sheet)]
    while stack:
        path, value = stack.pop()
        if isinstance(value, str):
            found.append((path, value, False))
        elif isinstance(value, Mapping):
            children = []
            for key, item in value.items():
                step = (path + (key,))[:3]
                found.append((step, key, True))
                children.append((step, item))
            stack.extend(reversed(children))
        elif isinstance(value, list):
            stack.extend(reversed([((path + (index,))[:3], item) for index, item in enumerate(value)]))
    return found


def _place(path: Tuple[Any, ...]) -> str:
    """Where ``path`` is, by section and row: never by a key the seed does not read."""
    if not path or path[0] not in SECTIONS:
        return "a top-level key the seed does not read"
    if len(path) > 1 and isinstance(path[1], int):
        return f"{path[0]}[{path[1]}]"
    return str(path[0])


def _own_field(path: Tuple[Any, ...], is_key: bool) -> Optional[str]:
    """``email`` or ``phone`` where the text is a person's own email or phone, else None."""
    if is_key or len(path) != 3 or path[0] != "people" or not isinstance(path[1], int):
        return None
    return path[2] if path[2] in ("email", "phone") else None


def _unique(items: List[str]) -> List[str]:
    return list(dict.fromkeys(items))


def _text_problems(sheet: Any) -> List[str]:
    """Text the app cannot be sent, and phone numbers outside the reserved
    range, wherever they are in the file."""
    problems: List[str] = []
    for path, text, is_key in _every_text(sheet):
        place = _place(path)
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            # A lone surrogate escape (\\ud800) reads as text, and fails part way through a run when it is sent.
            problems.append(f"{place} holds text that cannot be written as UTF-8")
            continue
        own = _own_field(path, is_key)
        if own == "phone":
            if text.strip() and not _reserved_phone(text):
                problems.append(f"{place}.phone is not a number from {RESERVED_PHONES}")
            continue
        if own == "email":
            continue
        for found in _PHONE_SHAPED.finditer(_DATE_OR_TIME.sub(" ", text)):
            groups = re.findall(r"\d+", found.group())
            if sum(map(len, groups)) < SHORTEST_PHONE or max(map(len, groups)) < SHORTEST_PHONE_GROUP:
                continue
            if not _RESERVED_DIGITS.fullmatch("".join(groups)):
                problems.append(f"{place} holds a number written as a phone number that is not one of "
                                f"{RESERVED_PHONES}")
                break
    return _unique(problems)


def _addresses(sheet: Any) -> Tuple[Tuple[str, str, bool], ...]:
    """Every address in the file: its place, its domain in lower case, and
    whether the place is a person's own email (judged whole, as the app
    stores it)."""
    found: List[Tuple[str, str, bool]] = []
    for path, text, is_key in _every_text(sheet):
        place = _place(path)
        if _own_field(path, is_key) == "email":
            if text.strip():
                address = _address_the_app_takes(text) or text.strip().lower()
                found.append((f"{place}.email", address.rpartition("@")[2].rstrip("."), True))
            continue
        for match in _ADDRESS.finditer(text):
            found.append((place, match.group(1).rstrip(".").lower(), False))
    return tuple(found)


def address_problems(addresses: Tuple[Tuple[str, str, bool], ...], env: Mapping[str, str]) -> List[str]:
    """Every address must be at a domain ``settings.ADDRESS_DOMAINS_SETTING``
    names; with it unset, any address at all stops the run. Names the
    setting and the places, never an address or a domain."""
    if not addresses:
        return []
    allowed = settings.address_domains(env)
    setting = settings.ADDRESS_DOMAINS_SETTING
    if not allowed:
        return [f"{setting} is not set, and the cast holds addresses: "
                + ", ".join(_unique([place for place, _, _ in addresses]))]
    return _unique([f"{place} is at a domain {setting} does not name" if own
                    else f"{place} holds an address at a domain {setting} does not name"
                    for place, domain, own in addresses if domain not in allowed])


def _placeholder(part: Part) -> Any:
    """What the example in ``no_parts_problem`` gives a part of ``part``'s kind: words in angle brackets, never a name
    from a file."""
    if part.kind == SEVERAL_HORSES:
        return ["<a horse's name>", "<another horse's name>"]
    if part.kind == ONE_PERSON:
        return f"<a {(part.role or 'person').replace('_', ' ')}'s key>"
    return "<a horse's name>"


def no_parts_problem(needed: Iterable[str]) -> str:
    """The one line that says a cast file has no ``parts`` (or an empty one), and gives a one-line example holding
    each part in ``needed``, in that order."""
    example = json.dumps({"parts": {part: _placeholder(PARTS[part]) for part in needed}})[1:-1]
    return ('The cast file has no "parts" (or an empty one): the top-level key that says which horse or person plays '
            f"each part of the story. For example: {example}")


def check(sheet: Any, env: Optional[Mapping[str, str]] = None) -> List[str]:
    """Every problem with a cast, each named by its place in the file. An
    empty list means the seed can be built from it.

    With ``env``, the run's settings, every address is also judged by the
    domains they name (``address_problems``). The seed's run judges them
    again before its first write (``run.require_addresses``), whatever
    built the cast."""
    if not isinstance(sheet, Mapping):
        return ["the cast is not a JSON object"]
    problems: List[str] = _text_problems(sheet)
    if env is not None:
        problems.extend(address_problems(_addresses(sheet), env))

    barn = sheet.get("barn")
    if not isinstance(barn, Mapping):
        problems.append("barn is not an object")
        barn = {}
    for field in ("name", "second_barn"):
        if not _text(barn.get(field)):
            problems.append(f"barn.{field} is missing")
    if _text(barn.get("name")) and _text(barn.get("name")) == _text(barn.get("second_barn")):
        problems.append("barn.second_barn is the same as barn.name")
    if barn.get("time_zone") != clock.BARN_ZONE_NAME:
        problems.append(f"barn.time_zone is not {clock.BARN_ZONE_NAME}")
    # Every value the app's sign-up requires of a barn comes from the file. None is borrowed from another key
    # and none is assumed.
    for field in BARN_PLACE_FIELDS:
        if not _text(barn.get(field)):
            problems.append(f"barn.{field} is missing")

    people = _rows(sheet, "people", problems)
    keys: Dict[str, int] = {}
    addresses: Dict[str, int] = {}
    for index, row in enumerate(people):
        where = f"people[{index}]"
        key = _text(row.get("key"))
        if not key:
            problems.append(f"{where}.key is missing")
        elif key in keys:
            problems.append(f"{where}.key repeats people[{keys[key]}].key")
        else:
            keys[key] = index
        if not _text(row.get("display_name")):
            problems.append(f"{where}.display_name is missing")
        if not isinstance(row.get("signs_in"), bool):
            problems.append(f"{where}.signs_in is not true or false")
        role = ROLES.get(row.get("role")) if isinstance(row.get("role"), str) else None
        if role is None:
            problems.append(f"{where}.role is not a role the seed knows")
            continue
        signs_in = row.get("signs_in") is True
        if signs_in and role.signs_in is None:
            problems.append(f"{where}.signs_in is true for a role that has no sign-in")
        if row.get("signs_in") is False and role.no_sign_in is None:
            problems.append(f"{where}.signs_in is false for a role that needs a sign-in")
        email = row.get("email")
        blank = email is None or (isinstance(email, str) and not email.strip())     # a blank reads as absent
        if signs_in and blank:
            problems.append(f"{where}.email is missing for a person who signs in")
        elif not blank:
            address = _address_the_app_takes(email)
            if address is None:
                problems.append(f"{where}.email is not an address the app takes")
            elif signs_in and address in addresses:
                # An account is its address: two sign-ins cannot share one.
                problems.append(f"{where}.email repeats people[{addresses[address]}].email")
            elif signs_in:
                addresses[address] = index
        if role.no_sign_in == GUARDED_RIDER and "guardian" not in row:
            problems.append(f"{where}.guardian is missing")
        if "look" in row:
            if not isinstance(row["look"], str) or row["look"] not in LOOKS:
                problems.append(f"{where}.look is not a look the app has")
            elif not signs_in:
                problems.append(f"{where}.look is given for a person who does not sign in")
        _check_rider(where, row, problems)
    for index, row in enumerate(people):
        # A guardian that is there names a person, whoever carries it: null, blank or not text names nobody.
        if "guardian" not in row:
            continue
        where = f"people[{index}].guardian"
        guardian = _key(row["guardian"], keys)
        if not guardian:
            problems.append(f"{where} does not name a person")
        elif keys[guardian] == index:
            problems.append(f"{where} names the person themselves")
        else:
            other = people[keys[guardian]]
            role = ROLES.get(other.get("role") if isinstance(other.get("role"), str) else None, Role(None, None))
            if other.get("signs_in") is not True or role.no_sign_in == GUARDED_RIDER:
                problems.append(f"{where} names a person who does not sign in")
            elif role.signs_in == CREATES_SECOND_BARN:
                # A rider's profile is kept by the first barn, under a guardian who belongs to it.
                problems.append(f"{where} names a person who is not of the first barn")
            elif role.app_role not in GUARDIAN_APP_ROLES:
                # The app links a guardian only where their place in the barn is an owner's or a parent's
                # (``routes/student_guardians.py``): staff, a trainer or the barn's own management are refused.
                problems.append(f"{where} names a person whose role the app does not take as a guardian")
    for how, what in ((CREATES_FIRST_BARN, "the first barn"), (CREATES_SECOND_BARN, "the second barn")):
        makers = [index for index, row in enumerate(people)
                  if ROLES.get(row.get("role") if isinstance(row.get("role"), str) else None,
                               Role(None, None)).signs_in == how and row.get("signs_in") is True]
        if len(makers) != 1:
            problems.append(f"people must hold exactly one person who creates {what}")
        for index in makers:
            # The app's sign-up for a barn's owner takes a phone number.
            if not _text(people[index].get("phone")):
                problems.append(f"people[{index}].phone is missing for a person who creates a barn")

    building = set(layout.stalls())
    held: Dict[str, int] = {}
    for index, row in enumerate(_rows(sheet, "stalls_on_hold", problems)):
        where = f"stalls_on_hold[{index}].stall"
        stall = row.get("stall")
        if not isinstance(stall, str) or stall not in building:
            problems.append(_not_a_stall(where, stall))
        elif stall in held:
            problems.append(f"{where} repeats stalls_on_hold[{held[stall]}].stall")
        else:
            held[stall] = index

    names: Dict[str, int] = {}
    stalls: Dict[str, int] = {}
    horse_rows = _rows(sheet, "horses", problems)
    turnouts: Dict[int, Mapping[str, Any]] = {}      # the horses whose turnout has its shape, by place in the file
    for index, row in enumerate(horse_rows):
        where = f"horses[{index}]"
        name = _text(row.get("name"))
        if not name:
            problems.append(f"{where}.name is missing")
        elif name in names:
            problems.append(f"{where}.name repeats horses[{names[name]}].name")
        else:
            names[name] = index
        owner_key = _key(row.get("owner"), keys)
        if not owner_key:
            problems.append(f"{where}.owner does not name a person")
        else:
            owner = people[keys[owner_key]]
            role = ROLES.get(owner.get("role") if isinstance(owner.get("role"), str) else None, Role(None, None))
            how = role.signs_in if owner.get("signs_in") is True else role.no_sign_in
            if how in (GUARDED_RIDER, CREATES_SECOND_BARN, None):
                # The app takes a member of the barn or one of its owner records as a horse's owner.
                problems.append(f"{where}.owner names a person who cannot own a horse of the first barn")
        stall, lives_in = row.get("stall"), row.get("lives_in")
        if not isinstance(lives_in, str) or lives_in not in layout.LIVES_IN:
            # There is no default: a horse with no word on where it lives stops the run.
            problems.append(f"{where}.lives_in is not {', '.join(layout.LIVES_IN[:-1])} or {layout.LIVES_IN[-1]}")
        elif lives_in == layout.STALL:
            if "place" in row:
                problems.append(f"{where}.place is given for a horse that lives in a stall")
            if not isinstance(stall, str) or stall not in building:
                problems.append(_not_a_stall(f"{where}.stall", stall))
            elif stall in stalls:
                problems.append(f"{where}.stall repeats horses[{stalls[stall]}].stall")
            elif stall in held:
                problems.append(f"{where}.stall is on hold")
            else:
                stalls[stall] = index
        else:
            if stall is not None:
                problems.append(f"{where}.stall is not null for a horse that does not live in a stall")
            place = row.get("place")
            if "place" not in row or place is None:
                problems.append(f"{where}.place is missing for a horse that does not live in a stall")
            elif layout.outdoor_kind(place) is None:
                problems.append(_not_an_outdoor_place(f"{where}.place", place, _name_words(sheet)))
            elif layout.outdoor_kind(place) != lives_in:
                problems.append(f"{where}.place names {place}, which is not a {_KIND_WORDS[lives_in]}")
        # Every horse has an age and a height. Neither is left open.
        if _whole(row.get("age"), OLDEST) is None:
            problems.append(f"{where}.age is not a whole number of years from 0 to {OLDEST}")
        if _hands(row.get("height_hh")) is None:
            problems.append(f"{where}.height_hh is not a height in hands (a number: whole hands, a point, then "
                            f"inches from 0 to 3)")
        # What only some horses carry. A key that is there has its shape; one that is absent is simply absent.
        for field in ("personality", "nicknames"):
            if field in row and _texts(row[field]) is None:
                problems.append(f"{where}.{field} is not a list of text")
        if "care_quirk" in row:
            quirk = _text(row["care_quirk"])
            if not quirk:
                problems.append(f"{where}.care_quirk is not text")
            elif len(quirk) > LONGEST_CARE_QUIRK:
                problems.append(f"{where}.care_quirk is longer than the {LONGEST_CARE_QUIRK} characters a staff "
                                f"note holds")
        if "feed" in row:
            _feed(f"{where}.feed", row["feed"], problems)
        if "hooves" in row:
            # The one object whose every key is accounted for; everywhere else an unknown key is ignored (``_hooves``).
            _hooves(f"{where}.hooves", row["hooves"], sheet, problems)
        if "turnout" in row:
            if lives_in in layout.LIVES_IN and lives_in != layout.STALL:
                problems.append(f"{where}.turnout is given for a horse that does not live in a stall")
            # Where the horse lives is not known when ``lives_in`` is wrong (named above): the turnout's own
            # shape is still checked, and it goes out with no group until that is put right.
            elif _turnout_shape(f"{where}.turnout", row["turnout"], sheet, problems) and lives_in == layout.STALL:
                turnouts[index] = row["turnout"]
    carrying = {index for index, row in enumerate(horse_rows) if "turnout" in row}
    _turnout_groups(horse_rows, turnouts, carrying, names, problems)

    # The file may list the outdoor places it means. The building is the authority: an entry must be one of
    # its places, of the building's kind.
    if "outdoor_places" in sheet:
        for index, row in enumerate(_rows(sheet, "outdoor_places", problems)):
            where = f"outdoor_places[{index}]"
            kind = layout.outdoor_kind(row.get("name"))
            if kind is None:
                problems.append(_not_an_outdoor_place(f"{where}.name", row.get("name"), _name_words(sheet)))
            elif row.get("kind") != kind:
                problems.append(f"{where}.kind is not the building's kind for {row['name']}")

    parts = _check_parts(sheet, names, keys, _rows(sheet, "horses", []), problems, people)
    given = sheet.get("parts")
    if isinstance(given, Mapping) and given.get(LESSON_TRAINER) is not None:
        taking = [row for row in _rows(sheet, "people", []) if _has_lessons(row)]
        if len(taking) > MOST_RIDERS_IN_LESSONS:
            problems.append(f"people: {len(taking)} people ride and have lessons, and the trainer's lesson list "
                            f"holds every lesson of at most {MOST_RIDERS_IN_LESSONS}")

    carried: Dict[str, int] = {}
    given = sheet.get("parts")
    unplayed: List[str] = []         # the known parts a moment names, where the file has no parts at all
    for index, row in enumerate(_rows(sheet, "skit_moments", problems)):
        where = f"skit_moments[{index}]"
        part = row.get("part") if "part" in row else None
        if "part" in row:
            if not isinstance(part, str) or part not in PARTS:
                problems.append(f"{where}.part is not a part the seed knows")
                part = None
            elif part in carried:
                problems.append(f"{where}.part repeats skit_moments[{carried[part]}].part")
            else:
                carried[part] = index
                if not isinstance(given, Mapping) or given.get(part) is None:
                    # A moment cannot be about a piece the file leaves out, or does not have.
                    problems.append(f"{where}.part is a part the file's parts leaves out")
                    if not isinstance(given, Mapping) or not given:
                        unplayed.append(part)
                    part = None
        horse = row.get("horse")
        if not isinstance(horse, str) or not horse.strip():
            problems.append(f"{where}.horse is missing")
            continue
        for position, name in enumerate(horse.split(SKIT_HORSE_SEPARATOR)):
            if name.strip() not in names:
                problems.append(f"{where}.horse names a horse that is not in horses (name {position + 1})")
            elif part is not None and name.strip() not in parts.get(part, ()):
                # A moment that carries a part is about that part's horses and no others.
                problems.append(f"{where}.horse names a horse that parts.{part} does not (name {position + 1})")
    if unplayed:
        # Said once, after the moments' problems: the key, and an example with the parts the moments name.
        problems.append(no_parts_problem(unplayed))
    return problems


def _has_lessons(row: Any) -> bool:
    """A row of ``people`` who rides, with an age the seed takes, and is not a child the app bands under 13."""
    if not isinstance(row, Mapping) or row.get("rides") is not True or row.get("role") not in RIDING_ROLES:
        return False
    age = _whole(row.get("age"), OLDEST_RIDER)
    return age is not None and not (row["role"] == "minor_rider" and age < YOUNGEST_IN_LESSONS)


def _check_rider(where: str, row: Mapping[str, Any], problems: List[str]) -> None:
    """A person's ``rides`` and, where they ride, their ``age``. The age is
    read for a person who rides only: the seed sends it to the app's rider
    record, and sends no date of birth and no age the file does not give."""
    if "rides" not in row:
        return
    if not isinstance(row["rides"], bool):
        problems.append(f"{where}.rides is not true or false")
        return
    if not row["rides"]:
        return
    if row.get("role") not in RIDING_ROLES:
        problems.append(f"{where}.rides is true for a role that does not ride in lessons")
        return
    if row.get("age") is None:
        problems.append(f"{where}.age is missing for a person who rides")
        return
    age = _whole(row["age"], OLDEST_RIDER)
    if age is None:
        problems.append(f"{where}.age is not a whole number of years from 0 to {OLDEST_RIDER}")
    elif row["role"] == "minor_rider" and age >= ADULT_AGE:
        problems.append(f"{where}.age is {ADULT_AGE} or more for a minor rider")
    elif row["role"] != "minor_rider" and age < ADULT_AGE:
        problems.append(f"{where}.age is under {ADULT_AGE} for an adult who rides")


def _check_parts(sheet: Mapping[str, Any], names: Mapping[str, int], keys: Mapping[str, int],
                 horses: List[Mapping[str, Any]], problems: List[str],
                 people: Optional[List[Mapping[str, Any]]] = None) -> Dict[str, Tuple[str, ...]]:
    """Check the file's ``parts``. Returns, for each part that names horses
    correctly, those horses' names."""
    parts = sheet.get("parts")
    if parts is None:
        return {}
    if not isinstance(parts, Mapping):
        problems.append("parts is not an object")
        return {}
    for position, name in enumerate(parts):
        if name not in PARTS:
            # The name is the file's own text, so it is not echoed.
            problems.append(f"parts holds a part the seed does not know (entry {position + 1})")
    good: Dict[str, Tuple[str, ...]] = {}
    for name, part in PARTS.items():
        if name not in parts or parts[name] is None:
            continue
        value, where = parts[name], f"parts.{name}"
        # A name is read without the spaces around it, as the horses' own names are.
        if part.kind == ONE_HORSE:
            if not isinstance(value, str):
                problems.append(f"{where} is not one horse's name or null")
            elif value.strip() not in names:
                problems.append(f"{where} does not name a horse")
            else:
                good[name] = (value.strip(),)
        elif part.kind == SEVERAL_HORSES:
            if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
                problems.append(f"{where} is not a list of horses' names or null")
                continue
            seen: Dict[str, int] = {}
            wrong = False
            for index, entry in enumerate(entry.strip() for entry in value):
                if entry not in names:
                    problems.append(f"{where}[{index}] does not name a horse")
                    wrong = True
                elif entry in seen:
                    problems.append(f"{where}[{index}] repeats {where}[{seen[entry]}]")
                    wrong = True
                else:
                    seen[entry] = index
            if not wrong and len(value) < 2:
                problems.append(f"{where} names fewer than two horses")
            elif not wrong:
                good[name] = tuple(entry.strip() for entry in value)
        else:
            key = _key(value, keys)
            if not key:
                problems.append(f"{where} does not name a person")
            elif part.role and not (people and people[keys[key]].get("role") == part.role
                                    and people[keys[key]].get("signs_in") is True):
                problems.append(f"{where} names a person who is not a {part.role} who signs in")

    # Horses kept apart are never together. Those the seed deals into the turnout paddocks (stalled, with no
    # turnout of their own) each need a paddock to themselves among them. And no two may be at one outdoor place
    # at one time of day: a horse that lives outdoors is at its place day and night, and a stalled horse with a
    # turnout of its own is at that turnout's place by day or by night. The file's own turnout is not filler,
    # so a part does not quietly override it: the two disagreeing stops the run.
    apart = good.get(KEPT_APART, ())
    where = f"parts.{KEPT_APART}"
    living = {row["name"].strip(): row for row in horses if isinstance(row.get("name"), str)}
    dealt = [name for name in apart if living.get(name, {}).get("lives_in") == layout.STALL
             and "turnout" not in living.get(name, {})]
    if len(dealt) > len(layout.PADDOCKS):
        problems.append(f"{where} names more stalled horses with no turnout of their own than the building has "
                        f"turnout paddocks")
    placed: List[Tuple[int, str, Tuple[Any, ...], bool]] = []
    for index, name in enumerate(apart):
        row = living.get(name, {})
        if row.get("lives_in") != layout.STALL:
            place, times, lives = row.get("place"), TURNOUT_WHEN, True
        elif isinstance(row.get("turnout"), Mapping) and row["turnout"].get("when") in TURNOUT_WHEN:
            place, times, lives = row["turnout"].get("place"), (row["turnout"]["when"],), False
        else:
            continue                  # no turnout, or one whose time of day is wrong (named where it is checked)
        if not isinstance(place, str):
            continue
        for other, other_place, other_times, other_lives in placed:
            if other_place == place and set(times) & set(other_times):
                problems.append(f"{where}[{index}] lives in the same outdoor place as {where}[{other}]"
                                if lives and other_lives else
                                f"{where}[{index}] is at the same outdoor place as {where}[{other}] at the same "
                                f"time of day")
                break
        placed.append((index, place, tuple(times), lives))
    _check_transfer(good, horses, people or [], keys, problems)
    return good


def _check_transfer(good: Mapping[str, Tuple[str, ...]], horses: List[Mapping[str, Any]],
                    people: List[Mapping[str, Any]], keys: Mapping[str, int], problems: List[str]) -> None:
    """The horse that leaves the first barn (``TRANSFER_HORSE``) is one nothing else at the first barn needs: no
    other part uses it, the file does not call it a lesson horse (its discipline names lessons: the barn's lesson
    programme uses it, whatever horses the seed's own lessons take), its owner does not ride (a rider rides their
    first horse in the lessons, and an adult rider's horses are the show's entries), and it is not the only horse
    of an owner who signs in. The app moves such an owner's account with their last horse
    (``core/horse_moves._settle_owner``), and their own screens would then be the second barn's."""
    moved = good.get(TRANSFER_HORSE)
    if not moved:
        return
    name, where = moved[0], f"parts.{TRANSFER_HORSE}"
    others = [other for other, named in good.items() if other != TRANSFER_HORSE and name in named]
    for other in others:
        problems.append(f"{where} names a horse another part uses: parts.{other}")
    if others:
        return
    row = next((row for row in horses if isinstance(row.get("name"), str) and row["name"].strip() == name), {})
    if LESSONS_WORD in str(row.get("discipline") or "").lower():
        problems.append(f"{where} names a horse the file calls a lesson horse: the lesson programme at the first "
                        f"barn uses it")
    owner = _key(row.get("owner"), keys)
    person = people[keys[owner]] if owner and keys[owner] < len(people) else {}
    if person.get("rides") is True:
        problems.append(f"{where} names a horse whose owner rides: the lessons and the show at the first barn use it")
    elif (person.get("role") == "horse_owner" and person.get("signs_in") is True
          and sum(_key(row.get("owner"), keys) == owner for row in horses) == 1):
        problems.append(f"{where} names the only horse of an owner who signs in: their account would follow it to "
                        f"the second barn")


def _built_feed(value: Any) -> Optional[Feed]:
    if value is None:
        return None
    return Feed(hay=value["hay"].strip(), morning=value["morning"].strip(), evening=value["evening"].strip(),
                supplements=_texts(value.get("supplements", [])))


def _built_turnout(value: Any) -> Optional[Turnout]:
    if value is None:
        return None
    return Turnout(when=value["when"], place=value["place"], companions=_texts(value.get("with", [])))


def _built_hooves(value: Any) -> Optional[Hooves]:
    if value is None:
        return None
    return Hooves(shod=value["shod"], shoes=value["shoes"].strip(), farrier_weeks=_whole(value["farrier_weeks"]),
                  note=_text(value.get("note")))


def build(sheet: Any, env: Optional[Mapping[str, str]] = None) -> Cast:
    """The cast a checked sheet describes. Raises ``CastError`` naming every
    problem when the sheet is wrong (with ``env``, its addresses too)."""
    problems = check(sheet, env)
    if problems:
        raise CastError(problems)
    people = tuple(
        Person(key=row["key"].strip(), display_name=row["display_name"].strip(), role=row["role"],
               signs_in=row["signs_in"], email=_address_the_app_takes(row.get("email")), phone=_text(row.get("phone")),
               shift=_text(row.get("shift")), note=_text(row.get("note")), guardian=_text(row.get("guardian")),
               practice=_text(row.get("practice")), business=_text(row.get("business")),
               rides=row.get("rides") is True,
               age=_whole(row.get("age"), OLDEST_RIDER) if row.get("rides") is True else None,
               look=row.get("look") or DEFAULT_LOOK)
        for row in sheet["people"])
    horses = tuple(
        Horse(name=row["name"].strip(), owner=row["owner"].strip(), lives_in=row["lives_in"], stall=row.get("stall"),
              place=row.get("place"),
              barn_name=_text(row.get("barn_name")), breed=_text(row.get("breed")), colour=_text(row.get("colour")),
              markings=_text(row.get("markings")), age=_whole(row.get("age")),
              height_hh=_hands(row.get("height_hh")), sex=_text(row.get("sex")),
              discipline=_text(row.get("discipline")), story=_text(row.get("story")),
              personality=_texts(row.get("personality", [])), nicknames=_texts(row.get("nicknames", [])),
              feed=_built_feed(row.get("feed")), turnout=_built_turnout(row.get("turnout")),
              hooves=_built_hooves(row.get("hooves")), care_quirk=_text(row.get("care_quirk")))
        for row in sheet["horses"])
    moments = tuple(
        SkitMoment(skit=_text(row.get("skit")) or "", horses=tuple(name.strip() for name in row["horse"].split(SKIT_HORSE_SEPARATOR)),
                   screen=_text(row.get("screen")), data=_text(row.get("data")),
                   exact_text=_text(row.get("exact_text")), text_kind=_text(row.get("text_kind")),
                   part=row.get("part"))
        for row in sheet["skit_moments"])
    holds = tuple((row["stall"], _text(row.get("reason")) or "") for row in sheet["stalls_on_hold"])
    barn = sheet["barn"]
    parts = tuple((part, tuple(entry.strip() for entry in value) if isinstance(value, list)
                   else value.strip() if isinstance(value, str) else value)
                  for part, value in (sheet.get("parts") or {}).items())
    return Cast(barn_name=barn["name"].strip(), second_barn_name=barn["second_barn"].strip(),
                time_zone=barn["time_zone"], people=people, horses=horses, skit_moments=moments, holds=holds,
                parts=parts,
                address=_text(barn["address"]), state=_text(barn["state"]), country=_text(barn["country"]),
                second_address=_text(barn["second_barn_address"]), second_state=_text(barn["second_barn_state"]),
                second_country=_text(barn["second_barn_country"]), addresses=_addresses(sheet))


def load(path: Any, env: Optional[Mapping[str, str]] = None) -> Cast:
    """Read and check the cast file at ``path``. Raises ``CastError`` when no
    file is named, when it cannot be read, or when it is wrong (with ``env``,
    its addresses judged by the run's settings too)."""
    if not path or not str(path).strip():
        raise CastError(["no cast file was named"])
    try:
        text = Path(str(path)).read_text(encoding="utf-8")
    except OSError:
        raise CastError(["the cast file could not be read"]) from None
    except UnicodeError:
        raise CastError(["the cast file is not UTF-8 text"]) from None
    try:
        sheet = _parse(text)
    except ValueError:
        raise CastError(["the cast file is not valid JSON"]) from None
    except RecursionError:
        raise CastError(["the cast file nests too deeply to read"]) from None
    return build(sheet, env)
