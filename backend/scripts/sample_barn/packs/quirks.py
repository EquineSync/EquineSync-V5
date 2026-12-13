"""Care quirks: what the cast says about looking after one horse, kept as a note for the barn's staff.

Where the cast gives a horse a ``care_quirk``, the barn's manager writes it
on the horse as one staff note, in the cast's words
(``POST /horses/{id}/staff-notes``). It goes nowhere else: not into the
horse's care profile and not onto a care item. The app keeps a staff note
from the horse's owner side, so the quirk shows on no owner's screen.

The app mounts that route only where ``SETTING`` is on. Where it is off the
pack is not built: no quirk is recorded, the run says how many were not
(``not_built``), and goes on. The note shows to the barn's staff on the
horse's ledger (row 4); the rest of that row is the ``history`` pack's.

A horse never gets a second note. Before writing, the manager reads the
horse's notes (``GET /horses/{id}/staff-notes``) and leaves a note with the
same words by the same author as it is. The app's answer does not show the
seed's tag, so the seed knows its own note by its words and its author. The
write also carries a request id made from the horse and the words, which the
app answers as a replay of the first.

A quirk longer than a staff note holds is not written and not shortened: the
run says how many were left out.

This module names the app's store of staff notes nowhere, and imports
nothing of it: the app allows no reader of that store but its own routes.
"""
from __future__ import annotations

import hashlib
import json
from typing import List

from scripts.sample_barn import screens

NAME = "quirks"
ROWS = (4,)                                   # the staff notes on the horse's ledger, for the barn's staff
PARTS = ()
PRODUCTION_BRANCHES = ()
SWITCHES = (screens.STAFF_NOTES_SWITCH,)
SETTING = screens.STAFF_NOTES_SWITCH.setting
NEEDS = ("people", "herd")

#: The longest text a staff note holds (the app's own limit; a test holds the two together).
LONGEST = 2000


def request_id(horse_id: str, text: str) -> str:
    """The id a write carries. The same horse and the same words always give
    the same id, so the app answers a second write as a replay of the first."""
    return "sample-barn-quirk-" + hashlib.sha256(json.dumps([horse_id, text]).encode()).hexdigest()[:32]


def with_quirk(cast) -> List:
    """The cast's horses that carry a care quirk, in the file's order."""
    return [horse for horse in cast.horses if horse.care_quirk]


def not_built(cast) -> List[str]:
    """What the run says when the pack is not built: how many quirks were not
    recorded, and why. Nothing where no horse carries one."""
    count = len(with_quirk(cast))
    if not count:
        return []
    return [f"Care quirks not recorded: staff notes are off on this target ({SETTING}): {count} of "
            f"{len(cast.horses)} horses carry one."]


def too_long(count: int) -> str:
    return (f"Care quirks not recorded: longer than the {LONGEST} characters a staff note holds: {count}. "
            "Nothing was shortened.")


def build(run) -> None:
    keeper = run.driver.as_(run.made["keeper"])
    written = kept = long = 0
    for horse in with_quirk(run.cast):
        words = horse.care_quirk
        if len(words) > LONGEST:
            long += 1
            continue
        horse_id = run.made["horses"][horse.name]
        path = f"/horses/{horse_id}/staff-notes"
        own = [note for note in keeper.get(path)["items"]
               if note.get("text") == words and (note.get("written_by") or {}).get("user_id") == keeper.user_id]
        if own:
            kept += 1
            continue
        keeper.post(path, {"request_id": request_id(horse_id, words), "text": words})
        written += 1
    if long:
        run.note(too_long(long))
    run.made["quirks"] = {"written": written, "kept": kept, "too_long": long}
