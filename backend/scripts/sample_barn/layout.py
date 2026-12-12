"""The building: what the barn is made of, before anyone is in it.

Two aisles of stalls, six paddocks, two arenas and three rooms. This is the
property, not the cast: who stands in which stall, which stalls are held and
which are empty comes from the cast file (``cast``), never from here.

Nothing here imports from the app.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple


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
