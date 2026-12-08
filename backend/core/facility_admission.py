"""Admission of approved dated placements and occupying stall assignments under the barn fence."""

from collections import Counter
from datetime import datetime, timezone

from fastapi import HTTPException

from core import facility_locations as fl, location_ids


def _reject(code):
    message = {
        "horse_already_housed": "This horse already has an overlapping placement.",
        "location_full": "This location would exceed its capacity during the placement.",
    }[code]
    raise HTTPException(409, {"code": code, "message": message})


async def check(
    db, barn, horse, place, start, end, assignments, session, *, placement_id=None
):
    """Check [start, end) using stable identities and count the peak simultaneous horses."""
    place_id = (place or {}).get("id")
    capacity = (place or {}).get("capacity")
    here = Counter()
    events = []
    # Names on older stall rows are usable as identities only when unique in this barn.
    current = None
    if assignments or not horse.get("horse_id"):
        current = await location_ids.index(db, barn, unbounded=True, session=session)

    def horse_key(data):
        if current is None:
            return data.get("horse_id")
        return current.stored(data.get("horse_id"), data.get("horse_name"))

    subject = horse_key(horse)
    here[subject or ("applicant",)] = 1
    for index, row in enumerate(assignments):
        if not fl._occupying(row):
            continue
        data = dict(row.get("data") or {})
        if row.get("horse_id"):
            data["horse_id"] = row["horse_id"]
        member = horse_key(data)
        same_place = place and fl._on_location(row, place)
        if not same_place and (
            (subject and member == subject) or fl._same_horse(horse, data)
        ):
            _reject("horse_already_housed")
        if same_place:
            here[member or ("assignment", index)] += 1

    if capacity and len(here) > capacity:
        _reject("location_full")

    # Products persist normalized UTC ISO strings. Compare as instants as legacy
    # proofs may use an equivalent offset. Unproven revisions do not hold a place.
    from core.facility_placements import _placement

    candidate_ids = {subject} if subject else set()
    if not subject and current:
        candidate_ids = current.by_name.get(
            location_ids.key(horse.get("horse_name")), set()
        )
    query = {
        "barn_id": barn,
        "state": "approved",
        "$or": [{"horse_id": {"$in": list(candidate_ids)}}, {"location_id": place_id}],
    }
    async for row in db.facility_placements.find(query, session=session):
        if placement_id is not None and row.get("_id") == placement_id:
            continue
        proof = row.get("approval") or {}
        try:
            interval = _placement(row)
            if not proof.get("actor_id") or interval != _placement(proof["placement"]):
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        left, right = max(start, interval.start), min(end, interval.end)
        if left >= right:
            continue
        if interval.horse_id in candidate_ids and (
            placement_id is not None or interval.location_id != place_id
        ):
            _reject("horse_already_housed")
        if capacity and interval.location_id == place_id:
            events.extend(
                [(left, 1, interval.horse_id), (right, -1, interval.horse_id)]
            )
    # Ends sort before starts. Multiple rows for a horse use one place.
    for _, change, member in sorted(events):
        here[member] += change
        if not here[member]:
            del here[member]
        if len(here) > capacity:
            _reject("location_full")


async def check_undated(db, barn, horse, place, assignments, session):
    await check(
        db,
        barn,
        horse,
        place,
        datetime.now(timezone.utc),
        datetime.max.replace(tzinfo=timezone.utc),
        assignments,
        session,
    )
