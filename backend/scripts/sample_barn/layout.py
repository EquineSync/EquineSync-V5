"""The building: what the barn is made of, before anyone is in it.

Two aisles of stalls, six turnout paddocks, the outdoor places a horse can
live in (two pastures and a dry lot), two arenas and three rooms. This is
the property, not the cast: who stands in which stall, who lives outdoors
and where, which stalls are held and which are empty comes from the cast
file (``cast``), never from here.

Nothing here imports from the app.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class Aisle:
    name: str
    letter: str
    stalls: int

    def stall_names(self) -> List[str]:
        return [f"{self.letter}{number}" for number in range(1, self.stalls + 1)]


#: The two aisles, and how their stalls are numbered.
AISLES: Tuple[Aisle, ...] = (Aisle("Main Barn", "A", 14), Aisle("Show Barn", "B", 10))

#: Turnout paddocks, by name.
PADDOCKS: Tuple[str, ...] = ("North Paddock", "South Paddock", "East Paddock", "West Paddock",
                             "Hill Paddock", "Creek Paddock")

#: Where a horse lives (the cast's ``lives_in``).
STALL = "stall"
PASTURE = "pasture"
DRY_LOT = "dry_lot"
LIVES_IN: Tuple[str, ...] = (STALL, PASTURE, DRY_LOT)


@dataclass(frozen=True)
class OutdoorPlace:
    name: str
    kind: str          # PASTURE or DRY_LOT


#: The outdoor places a horse can live in. They are apart from the turnout
#: paddocks: a horse that lives in one is not turned out into a paddock.
OUTDOOR_PLACES: Tuple[OutdoorPlace, ...] = (
    OutdoorPlace("North Pasture", PASTURE),
    OutdoorPlace("South Pasture", PASTURE),
    OutdoorPlace("Dry Lot", DRY_LOT),
)

#: The kind of place the app records for each kind of outdoor place. The app
#: has a pasture and no dry lot (``core/facility_locations.KINDS``), so a dry
#: lot is recorded as a paddock under the building's own name for it. This
#: is the one place that says so.
OUTDOOR_APP_KIND = {PASTURE: "pasture", DRY_LOT: "paddock"}

#: Arenas, by name.
ARENAS: Tuple[str, ...] = ("Indoor Arena", "Outdoor Arena")

#: Rooms that are neither stalls nor arenas: (name, the app's location type).
ROOMS: Tuple[Tuple[str, str], ...] = (("Wash Stall", "wash_rack"), ("Tack Room", "tack_room"), ("Feed Room", "feed_room"))


def stalls() -> List[str]:
    """Every stall of the building, aisle by aisle."""
    return [name for aisle in AISLES for name in aisle.stall_names()]


def aisle_of(stall: str) -> Aisle:
    for aisle in AISLES:
        if stall in aisle.stall_names():
            return aisle
    raise KeyError(stall)


def outdoor_kind(name: object) -> Optional[str]:
    """The kind of the outdoor place called ``name``, or None when the
    building has no such place."""
    for place in OUTDOOR_PLACES:
        if place.name == name:
            return place.kind
    return None
