"""The building: stalls, paddocks, outdoor places, arenas and rooms, as the
barn's setup records them (``/locations``), and the stall board
(``stall-map``).

The building comes from ``layout``; who stands where comes from the cast. A
stall with a horse in it is put on the board by the ``herd`` pack, once the
horse exists; a stall the cast holds goes on the board here. A stall that is
neither has no board entry, which is how the board shows an open stall.
"""
from __future__ import annotations

from typing import Dict, Tuple

from scripts.sample_barn import layout

NAME = "grounds"
ROWS = (1,)
PARTS = ()
PRODUCTION_BRANCHES = ()
SWITCHES = ()
NEEDS = ("people",)

#: The stall board is a grid this many columns wide (the board's own size:
#: frontend/src/pages/StallMap.jsx draws 4 rows of 6).
BOARD_COLUMNS = 6
BOARD_ROWS = 4

def held_label(stall: str) -> str:
    """What the board's "Horse" field says for a stall that is being held.
    The board requires the field and, with locations on, refuses the same
    name in two stalls, so the label names its stall. The reason goes in the
    entry's notes."""
    return f"Reserved ({stall})"

#: How many horses a paddock takes (the setup form's capacity field).
PADDOCK_CAPACITY = 4


def board_position(stall: str) -> Tuple[int, int]:
    """Where a stall sits on the board: stalls fill the grid row by row, in
    the building's order."""
    index = layout.stalls().index(stall)
    if index >= BOARD_COLUMNS * BOARD_ROWS:
        raise ValueError("the building has more stalls than the stall board has places")
    return index // BOARD_COLUMNS + 1, index % BOARD_COLUMNS + 1


def board_entry(stall: str, horse_name: str, status: str, notes: str = "") -> Dict[str, object]:
    row, column = board_position(stall)
    data: Dict[str, object] = {"stall_id": stall, "horse_name": horse_name, "barn_area": layout.aisle_of(stall).name,
                               "row": row, "column": column, "status": status}
    if notes:
        data["notes"] = notes
    return {"data": data}


def build(run) -> None:
    keeper = run.driver.as_(run.made["keeper"])
    for stall in layout.stalls():
        keeper.post("/locations", {"type": "stall", "name": stall, "capacity": 1,
                                   "notes": layout.aisle_of(stall).name})
    for paddock in layout.PADDOCKS:
        keeper.post("/locations", {"type": "paddock", "name": paddock, "capacity": PADDOCK_CAPACITY})
    for place in layout.OUTDOOR_PLACES:
        # No capacity is recorded: the building gives none, and the form's own default is one horse.
        keeper.post("/locations", {"type": layout.OUTDOOR_APP_KIND[place.kind], "name": place.name,
                                   "capacity": None})
    for arena in layout.ARENAS:
        keeper.post("/locations", {"type": "arena", "name": arena})
    for room, kind in layout.ROOMS:
        keeper.post("/locations", {"type": kind, "name": room})
    for stall, reason in run.cast.holds:
        keeper.post("/feature-modules/stall-map/records", board_entry(stall, held_label(stall), "hold", reason))
