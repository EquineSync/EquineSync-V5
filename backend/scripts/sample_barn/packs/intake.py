"""The horse that has just arrived: its arrival recorded, its checklist part done, and its medications imported.

Which horse it is comes from the cast (``parts.intake_horse``). Where the cast leaves that part out, nothing here is
built and the run's report says so.

The barn's manager opens the horse's arrival on the app's own checklist (``POST /horse-stays``, kind ``arrival``),
expected ``EXPECTED_DAYS_AGO`` days ago, and marks each item before arrival done (``POST
/horse-stays/{id}/items/{key}``) but those in ``LEFT_OPEN``. The app lets the barn's management mark any item it
can see, whoever answers for it, so the manager marks the owner's items too: an owner who does not sign in could
not. The manager then records the arrival (``POST /horse-stays/{id}/arrival``) ``ARRIVED_DAYS_AGO`` days ago at
``ARRIVAL_HOUR`` at the barn, where the horse lives (its stall, or its pasture or dry lot), and marks the isolation
decision and the reviews of each day since the arrival up to yesterday done. Today's review and the days after it
stay open, which is the progress the screen shows.

The horse's medications come in through the app's own import (``POST /onboarding/csv-preview``, then ``POST
/onboarding/csv-commit``), the way a barn brings a new horse's records over. Each course in ``IMPORTED`` ended before
the horse arrived, so none puts a dose on today's lists. The import has no kind for vet records (a gap).

Every date hangs off the anchor. The app refuses an arrival time later than its own clock, so the arrival is always
in the past.
"""
from __future__ import annotations

import csv
import io
import uuid
from typing import Any, Dict, List, Tuple

from scripts.sample_barn import layout, screens

NAME = "intake"
ROWS = (19,)
PARTS = ("intake_horse",)
PRODUCTION_BRANCHES = ()
#: The arrival checklist sits behind this switch (``core/hlc_features``); every route answers 404 without it.
SWITCHES = (screens.ARRIVALS_SWITCH,)
NEEDS = ("people", "herd")

PART = screens.INTAKE_HORSE
ARRIVAL = "arrival"
DONE = "done"
#: The checklist's stages and the review of each day after arrival (``core/horse_stays``).
BEFORE_ARRIVAL, AT_ARRIVAL = "pre_arrival", "arrival"
DAY_KEYS = tuple(f"day_{n}" for n in range(1, 6))
#: Items before arrival the barn has not finished: the agreement is still with the owner.
LEFT_OPEN = ("agreement",)
EXPECTED_DAYS_AGO = 3
ARRIVED_DAYS_AGO = 2
ARRIVAL_HOUR = 10
OBSERVATIONS = "Travelled well. Drank on arrival and settled in the stall within the hour."
OBSERVATIONS_OUTDOORS = "Travelled well. Drank on arrival and settled in with the others within the hour."
BELONGINGS = "Two rugs, a headcollar and a lead rope, a fly mask."

#: The import's columns, and the courses it brings in: name, dosage, frequency, and the days from today each
#: course started and ended. Every course ended before the arrival.
COLUMNS = ("horse", "name", "dosage", "frequency", "start_date", "end_date", "notes")
IMPORTED: Tuple[Tuple[str, str, str, int, int, str], ...] = (
    ("Omeprazole", "10 ml", "once daily", -45, -17, "Course from the previous barn's records."),
    ("Electrolytes", "2 scoops", "once daily", -10, -3, "Given in the evening feed before travel."),
)


def _request() -> str:
    return f"sample_barn_{uuid.uuid4().hex}"


def where(horse) -> str:
    """Where the horse arrived: its stall, or the place it lives."""
    return f"Stall {horse.stall}" if horse.lives_in == layout.STALL else horse.place


def _items(stay: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {item["key"]: item for stage in stay.get("stages") or [] for item in stage.get("items") or []}


def _mark(keeper, stay: Dict[str, Any], key: str) -> Dict[str, Any]:
    item = _items(stay)[key]
    return keeper.post(f"/horse-stays/{stay['id']}/items/{key}",
                       {"request_id": _request(), "rev": item.get("rev", 0), "status": DONE})


def csv_text(horse, anchor) -> str:
    """The import's file: a header, then one course a line."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for name, dosage, frequency, start, end, notes in IMPORTED:
        writer.writerow((horse.name, name, dosage, frequency, anchor.date_iso(start), anchor.date_iso(end), notes))
    return out.getvalue()


def build(run) -> None:
    horse = run.cast.part_horse(PART)
    if horse is None:                        # left out by the cast: the run's report says so
        return
    keeper = run.driver.as_(run.made["keeper"])
    horse_id = run.made["horses"][horse.name]

    stay = keeper.post("/horse-stays", {"horse_id": horse_id, "kind": ARRIVAL, "request_id": _request(),
                                        "expected_date": run.anchor.date_iso(-EXPECTED_DAYS_AGO)})
    before = [key for key, item in _items(stay).items() if item.get("stage") == BEFORE_ARRIVAL]
    for key in before:
        if key not in LEFT_OPEN:
            stay = _mark(keeper, stay, key)
    stay = keeper.post(f"/horse-stays/{stay['id']}/arrival", {
        "request_id": _request(), "version": stay["version"],
        "actual_at": run.anchor.iso(-ARRIVED_DAYS_AGO, ARRIVAL_HOUR), "location": where(horse),
        "observations": OBSERVATIONS if horse.lives_in == layout.STALL else OBSERVATIONS_OUTDOORS,
        "belongings_received": BELONGINGS})
    at_arrival = [key for key, item in _items(stay).items() if item.get("stage") == AT_ARRIVAL]
    reviewed = DAY_KEYS[:ARRIVED_DAYS_AGO]   # day 1 is the arrival's own day; today's review stays open
    for key in at_arrival + list(reviewed):
        stay = _mark(keeper, stay, key)

    preview = keeper.post("/onboarding/csv-preview", {"kind": "medications", "csv_text": csv_text(horse, run.anchor)})
    committed = keeper.post("/onboarding/csv-commit", {"kind": "medications", "rows": preview["rows"],
                                                       "reviewed": True})
    if committed.get("created") != len(IMPORTED):
        run.note(f"The import of the arriving horse's medications made {committed.get('created')} of "
                 f"{len(IMPORTED)} courses.")
    done: List[str] = [key for key, item in _items(stay).items() if item.get("status") == DONE]
    run.made["intake"] = {"horse": horse.name, "stay": stay["id"], "done": done, "imported": committed.get("created")}
