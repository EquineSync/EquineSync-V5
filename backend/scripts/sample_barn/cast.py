"""The cast: the people, horses and skit moments a sample barn is built from.

The cast is input to the seed, not source. It is a JSON file named when the
seed is run, and it is read from nowhere else: no cast is written into this
package. The repository holds one cast, a fixture with working names that only
the tests read.

Nothing is counted here or anywhere else in the package. How many people,
horses and skit moments there are, which stalls are filled and which are on
hold, is whatever the file says.

``load`` checks the whole file before the seed writes anything, and reports
every problem it finds at once. A problem names the place in the file
(``horses[3].owner``), never the value found there: the cast used on staging
describes real people, and nothing about them belongs in a terminal or a log.

Nothing here imports from the app.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from scripts.sample_barn import clock, layout

#: A skit moment's ``horse`` is one string; one that names several horses
#: separates them with this.
SKIT_HORSE_SEPARATOR = ", "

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


#: The parts a horse may play. Which horse plays one is said by the cast's
#: optional ``parts`` object (part name -> the horse's name), never chosen by
#: position or read out of prose. A part the file leaves out is played by
#: nobody: the pack that needs it leaves that piece out and says so. A part
#: that is not here stops the run, like an unknown role.
PARTS: Dict[str, str] = {
    "sale_horse": "the horse being sold, on its way to the second barn",
    "held_update_horse": "the horse whose sensitive owner update is held for review",
}


class CastError(RuntimeError):
    """The cast file is missing, unreadable or wrong. ``problems`` names each
    place that is wrong, never what was found there."""

    def __init__(self, problems: List[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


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

    @property
    def arrives(self) -> str:
        """How this person comes to exist in the app."""
        role = ROLES[self.role]
        return role.signs_in if self.signs_in else role.no_sign_in

    @property
    def app_role(self) -> Optional[str]:
        return ROLES[self.role].app_role


@dataclass(frozen=True)
class Horse:
    name: str
    owner: str
    stall: str
    barn_name: Optional[str] = None
    breed: Optional[str] = None
    colour: Optional[str] = None
    markings: Optional[str] = None
    age: Optional[float] = None
    height_hh: Optional[float] = None
    sex: Optional[str] = None
    discipline: Optional[str] = None
    story: Optional[str] = None


@dataclass(frozen=True)
class SkitMoment:
    skit: str
    horses: Tuple[str, ...]
    screen: Optional[str]
    data: Optional[str]
    exact_text: Optional[str]
    text_kind: Optional[str]

    @property
    def typed(self) -> bool:
        """A phrase a person types: promised word for word. Anywhere else the
        screen's own words stand."""
        return self.text_kind == "typed" and bool(self.exact_text)


@dataclass(frozen=True)
class Cast:
    barn_name: str
    second_barn_name: str
    time_zone: str
    people: Tuple[Person, ...]
    horses: Tuple[Horse, ...]
    skit_moments: Tuple[SkitMoment, ...]
    holds: Tuple[Tuple[str, str], ...]          # (stall, reason)
    parts: Tuple[Tuple[str, str], ...] = ()     # (part, the horse's name), as the file says
    town: Optional[str] = None                  # barn.town, as written
    address: Optional[str] = None               # barn.address, where the file has one
    state: Optional[str] = None                 # barn.state, where the file has one
    country: Optional[str] = None               # barn.country, where the file has one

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

    def private_words(self) -> Tuple[str, ...]:
        """Every word of this cast that must never reach a terminal or a log:
        names (whole, and each part of three letters or more), addresses,
        phone numbers, horse and barn names."""
        words = {self.barn_name, self.second_barn_name}
        for person in self.people:
            words.update(value for value in (person.display_name, person.email, person.phone, person.practice,
                                             person.business) if value)
        for horse in self.horses:
            words.update(value for value in (horse.name, horse.barn_name) if value)
        for whole in list(words):
            words.update(part for part in whole.replace(",", " ").split() if len(part) >= 3)
        return tuple(sorted(words))

    # ---- horses and stalls -----------------------------------------------
    def horse(self, name: str) -> Horse:
        for entry in self.horses:
            if entry.name == name:
                return entry
        raise KeyError(name)

    def part_horse(self, part: str) -> Optional[Horse]:
        """The horse that plays ``part``, or None where the file names none.
        A part that is not in ``PARTS`` is a mistake in the code."""
        if part not in PARTS:
            raise KeyError(part)
        for name, horse in self.parts:
            if name == part:
                return self.horse(horse)
        return None

    def horses_of(self, owner_key: str) -> List[Horse]:
        return [entry for entry in self.horses if entry.owner == owner_key]

    def stalls_filled(self) -> List[str]:
        return [entry.stall for entry in self.horses]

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
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


_STALL_NAME = re.compile(r"[A-Za-z]{1,3}[0-9]{1,3}")


def _not_a_stall(where: str, stall: Any) -> str:
    """A stall the building does not have. The stall is named when what the
    file holds reads as one (a letter or two and a number): a stall is part
    of the building, not of anyone's details. Anything else is not quoted."""
    if isinstance(stall, str) and _STALL_NAME.fullmatch(stall):
        return f"{where} names a stall the building does not have: {stall}"
    return f"{where} is not a stall of the building"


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


def check(sheet: Any) -> List[str]:
    """Every problem with a cast, each named by its place in the file. An
    empty list means the seed can be built from it."""
    problems: List[str] = []
    if not isinstance(sheet, Mapping):
        return ["the cast is not a JSON object"]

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

    people = _rows(sheet, "people", problems)
    keys: Dict[str, int] = {}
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
        if signs_in and not _text(row.get("email")):
            problems.append(f"{where}.email is missing for a person who signs in")
        if role.no_sign_in == GUARDED_RIDER and not _text(row.get("guardian")):
            problems.append(f"{where}.guardian is missing")
    for index, row in enumerate(people):
        guardian = row.get("guardian")
        if guardian is None:
            continue
        where = f"people[{index}].guardian"
        if guardian not in keys:
            problems.append(f"{where} does not name a person")
        elif keys[guardian] == index:
            problems.append(f"{where} names the person themselves")
        else:
            other = people[keys[guardian]]
            if other.get("signs_in") is not True or ROLES.get(other.get("role"), Role(None, None)).no_sign_in == GUARDED_RIDER:
                problems.append(f"{where} names a person who does not sign in")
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
    for index, row in enumerate(_rows(sheet, "horses", problems)):
        where = f"horses[{index}]"
        name = _text(row.get("name"))
        if not name:
            problems.append(f"{where}.name is missing")
        elif name in names:
            problems.append(f"{where}.name repeats horses[{names[name]}].name")
        else:
            names[name] = index
        if row.get("owner") not in keys:
            problems.append(f"{where}.owner does not name a person")
        else:
            owner = people[keys[row["owner"]]]
            role = ROLES.get(owner.get("role") if isinstance(owner.get("role"), str) else None, Role(None, None))
            how = role.signs_in if owner.get("signs_in") is True else role.no_sign_in
            if how in (GUARDED_RIDER, CREATES_SECOND_BARN, None):
                # The app takes a member of the barn or one of its owner records as a horse's owner.
                problems.append(f"{where}.owner names a person who cannot own a horse of the first barn")
        stall = row.get("stall")
        if not isinstance(stall, str) or stall not in building:
            problems.append(_not_a_stall(f"{where}.stall", stall))
        elif stall in stalls:
            problems.append(f"{where}.stall repeats horses[{stalls[stall]}].stall")
        elif stall in held:
            problems.append(f"{where}.stall is on hold")
        else:
            stalls[stall] = index
        for field in ("age", "height_hh"):
            if row.get(field) is not None and _number(row.get(field)) is None:
                problems.append(f"{where}.{field} is not a number or null")

    for index, row in enumerate(_rows(sheet, "skit_moments", problems)):
        where = f"skit_moments[{index}]"
        horse = row.get("horse")
        if not isinstance(horse, str) or not horse.strip():
            problems.append(f"{where}.horse is missing")
            continue
        for position, name in enumerate(horse.split(SKIT_HORSE_SEPARATOR)):
            if name not in names:
                problems.append(f"{where}.horse names a horse that is not in horses (name {position + 1})")

    parts = sheet.get("parts")
    if parts is not None and not isinstance(parts, Mapping):
        problems.append("parts is not an object")
    elif parts:
        if any(part not in PARTS for part in parts):
            # The name is the file's own text, so it is not echoed.
            problems.append("parts holds a part the seed does not know")
        for part in sorted(PARTS):
            if part in parts and (not isinstance(parts[part], str) or parts[part] not in names):
                problems.append(f"parts.{part} does not name a horse")
    return problems


def build(sheet: Any) -> Cast:
    """The cast a checked sheet describes. Raises ``CastError`` naming every
    problem when the sheet is wrong."""
    problems = check(sheet)
    if problems:
        raise CastError(problems)
    people = tuple(
        Person(key=row["key"].strip(), display_name=row["display_name"].strip(), role=row["role"],
               signs_in=row["signs_in"], email=_text(row.get("email")), phone=_text(row.get("phone")),
               shift=_text(row.get("shift")), note=_text(row.get("note")), guardian=row.get("guardian"),
               practice=_text(row.get("practice")), business=_text(row.get("business")))
        for row in sheet["people"])
    horses = tuple(
        Horse(name=row["name"].strip(), owner=row["owner"], stall=row["stall"],
              barn_name=_text(row.get("barn_name")), breed=_text(row.get("breed")), colour=_text(row.get("colour")),
              markings=_text(row.get("markings")), age=_number(row.get("age")),
              height_hh=_number(row.get("height_hh")), sex=_text(row.get("sex")),
              discipline=_text(row.get("discipline")), story=_text(row.get("story")))
        for row in sheet["horses"])
    moments = tuple(
        SkitMoment(skit=_text(row.get("skit")) or "", horses=tuple(row["horse"].split(SKIT_HORSE_SEPARATOR)),
                   screen=_text(row.get("screen")), data=_text(row.get("data")),
                   exact_text=_text(row.get("exact_text")), text_kind=_text(row.get("text_kind")))
        for row in sheet["skit_moments"])
    holds = tuple((row["stall"], _text(row.get("reason")) or "") for row in sheet["stalls_on_hold"])
    barn = sheet["barn"]
    parts = tuple(sorted((part, name) for part, name in (sheet.get("parts") or {}).items()))
    return Cast(barn_name=barn["name"].strip(), second_barn_name=barn["second_barn"].strip(),
                time_zone=barn["time_zone"], people=people, horses=horses, skit_moments=moments, holds=holds,
                parts=parts,
                town=_text(barn.get("town")), address=_text(barn.get("address")), state=_text(barn.get("state")),
                country=_text(barn.get("country")))


def load(path: Any) -> Cast:
    """Read and check the cast file at ``path``. Raises ``CastError`` when no
    file is named, when it cannot be read, or when it is wrong."""
    if not path or not str(path).strip():
        raise CastError(["no cast file was named"])
    try:
        text = Path(str(path)).read_text(encoding="utf-8")
    except OSError:
        raise CastError(["the cast file could not be read"]) from None
    try:
        sheet = json.loads(text)
    except ValueError:
        raise CastError(["the cast file is not valid JSON"]) from None
    return build(sheet)
