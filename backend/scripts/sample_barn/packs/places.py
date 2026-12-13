"""The same building as places the newer location model knows
(``/facility-locations``): each aisle a barn, its stalls under it, then the
paddocks, the outdoor places a horse can live in, the arenas and the rooms.
Behind ``FACILITY_FEATURES=locations``; where that is off the pack is not
built and the facility map is a gap.

The app has a pasture kind and no dry lot, so the dry lot is recorded as a
paddock under its own name (``layout.OUTDOOR_APP_KIND``).
"""
from __future__ import annotations

import uuid

from scripts.sample_barn import layout
from scripts.sample_barn.packs import Switch
from scripts.sample_barn.packs.grounds import PADDOCK_CAPACITY

NAME = "places"
ROWS = (12,)
PARTS = ()
PRODUCTION_BRANCHES = ()
SWITCHES = (Switch("FACILITY_FEATURES", "locations"),)
NEEDS = ("people",)

#: The location kind for a room that is not a stall, paddock, arena or wash stall.
ROOM_KIND = {"wash_rack": "wash_rack"}
OTHER_ROOM_KIND = "area"


def _place(keeper, name: str, kind: str, **more) -> str:
    # request_id is the route's retry key: a fresh one per place.
    return keeper.post("/facility-locations", {"request_id": uuid.uuid4().hex, "name": name, "kind": kind, **more})["id"]


def build(run) -> None:
    keeper = run.driver.as_(run.made["keeper"])
    places = run.made.setdefault("places", {})
    for aisle in layout.AISLES:
        barn = places[aisle.name] = _place(keeper, aisle.name, "barn")
        for stall in aisle.stall_names():
            places[stall] = _place(keeper, stall, "stall", parent_id=barn, capacity=1)
    for paddock in layout.PADDOCKS:
        places[paddock] = _place(keeper, paddock, "paddock", capacity=PADDOCK_CAPACITY)
    for place in layout.OUTDOOR_PLACES:
        places[place.name] = _place(keeper, place.name, layout.OUTDOOR_APP_KIND[place.kind])
    for arena in layout.ARENAS:
        places[arena] = _place(keeper, arena, "arena")
    for room, kind in layout.ROOMS:
        places[room] = _place(keeper, room, ROOM_KIND.get(kind, OTHER_ROOM_KIND))
