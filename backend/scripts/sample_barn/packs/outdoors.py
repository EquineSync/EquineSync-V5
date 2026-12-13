"""Where a horse that lives outdoors lives: its pasture or its dry lot.

The app records where a horse is placed as a dated placement at a location
(``POST /facility-locations/placements``, ``core/facility_placements``). The
barn's manager places each outdoor horse of the cast at the place the cast
names, from the first day of the barn's history to a year past the anchor.
Both dates hang off the anchor.

The path is behind ``FACILITY_FEATURES=locations``. Where that is off this
pack is not built and where these horses live is a gap: the seed never puts
such a horse in a stall, and never writes an outdoor place into a stall
field.

The app approves a placement the manager saves when the barn holds standing
care authority for the horse, which a horse with no answer from its owner
starts with. One that it saves as waiting for approval is reported, not
forced.
"""
from __future__ import annotations

import uuid

from scripts.sample_barn.packs import Switch

NAME = "outdoors"
ROWS = (12,)
PARTS = ()
PRODUCTION_BRANCHES = ()
SWITCHES = (Switch("FACILITY_FEATURES", "locations"),)
NEEDS = ("people", "places", "herd")

#: A placement runs from the first day of the barn's history to this many
#: days past the anchor.
PLACED_UNTIL_DAYS = 365
#: The state of a placement the app has approved (core/facility_placements).
APPROVED = "approved"


def interval(anchor):
    """The start and end of an outdoor horse's placement, as the app takes
    them: the start of the first day of the barn's history, and the start of
    the day ``PLACED_UNTIL_DAYS`` past the anchor."""
    return anchor.iso(anchor.offset_of(anchor.history_start())), anchor.iso(PLACED_UNTIL_DAYS)


def build(run) -> None:
    keeper = run.driver.as_(run.made["keeper"])
    start, end = interval(run.anchor)
    placed = run.made.setdefault("outdoors", {})
    for horse in run.cast.outdoors():
        answer = keeper.post("/facility-locations/placements", {
            # request_id is the route's retry key: a fresh one per placement. revision 0 is a new placement.
            "request_id": uuid.uuid4().hex, "revision": 0, "horse_id": run.made["horses"][horse.name],
            "location_id": run.made["places"][horse.place], "start": start, "end": end})
        placed[horse.name] = answer["placement_id"]
        if answer["state"] != APPROVED:
            run.note("A placement of a horse that lives outdoors was saved as waiting for approval, not approved.")
