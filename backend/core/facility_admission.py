"""Admission of approved dated placements and occupying stall assignments under the barn fence."""

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone

from fastapi import HTTPException

from core import facility_locations as fl, location_ids


def _reject(code, **details):
    message = {
        "horse_already_housed": "This horse already has an overlapping placement.",
        "location_full": "This location would exceed its capacity during the placement.",
    }[code]
    raise HTTPException(409, {"code": code, "message": message, **details})


async def _approved_intervals(db, query, session, current, placement_id=None):
    from core.facility_placements import _placement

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
        member = current.current(interval.horse_id)
        if member and interval.start < interval.end:
            yield replace(interval, horse_id=member)


def _check_peak(capacity, here, events, *, identify_commitment=False):
    if len(here) > capacity:
        _reject("location_full")
    # Ends sort before starts. Multiple rows for a horse use one place.
    for _, change, member, placement_id in sorted(events, key=lambda event: (event[0], event[1])):
        here[member] += change
        if not here[member]:
            del here[member]
        if len(here) > capacity:
            if identify_commitment:
                _reject("location_full", placement_id=placement_id)
            _reject("location_full")


async def check_location_edit(db, place, occupying, capacity, retiring, session):
    """Protect still-effective commitments under the same fence as an admission."""
    barn = place["barn_id"]
    now = datetime.now(timezone.utc)
    here = Counter()
    current = await location_ids.index(db, barn, unbounded=True, session=session)
    if occupying:
        if retiring:
            _occupied()
        for index, row in enumerate(occupying):
            data = row.get("data") or {}
            member = current.stored(
                row.get("horse_id") or data.get("horse_id"), data.get("horse_name")
            )
            here[member or ("assignment", index)] += 1

    events = []
    query = {"barn_id": barn, "state": "approved", "location_id": place["id"]}
    async for interval in _approved_intervals(db, query, session, current):
        if interval.end <= now:
            continue
        if retiring:
            _occupied(interval.placement_id)
        events.extend(
            [
                (max(now, interval.start), 1, interval.horse_id, interval.placement_id),
                (interval.end, -1, interval.horse_id, interval.placement_id),
            ]
        )
    if capacity is not None:
        _check_peak(capacity, here, events, identify_commitment=True)


def _occupied(placement_id=None):
    detail = {
        "code": "location_occupied",
        "message": "End or move the commitments here before retiring this location.",
    }
    if placement_id:
        detail["placement_id"] = placement_id
    raise HTTPException(409, detail)


def _assignment_start(row, observed_at):
    # For older assignments the last recorded occupied version is the earliest
    # evidence available here. A missing timestamp establishes only current occupancy.
    raw = row.get("occupying_since") or row.get("updated_at") or row.get("created_at")
    try:
        began = datetime.fromisoformat(raw)
        if began.utcoffset() is not None:
            return began
    except (TypeError, ValueError, OverflowError):
        pass
    return observed_at


async def check(
    db, barn, horse, place, start, end, assignments, session, *, placement_id=None
):
    """Check [start, end) using stable identities and count the peak simultaneous horses."""
    place_id = (place or {}).get("id")
    capacity = (place or {}).get("capacity")
    here = Counter()
    events = []
    # Names on older stall rows are usable as identities only when unique in this barn.
    current = await location_ids.index(db, barn, unbounded=True, session=session)

    def horse_key(data):
        return current.stored(data.get("horse_id"), data.get("horse_name"))

    observed_at = datetime.now(timezone.utc)
    subject = horse_key(horse)
    here[subject or ("applicant",)] = 1
    for index, row in enumerate(assignments):
        if not fl._occupying(row):
            continue
        began = _assignment_start(row, observed_at)
        if end <= began:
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
            occupant = member or ("assignment", index)
            if began <= start:
                here[occupant] += 1
            elif capacity:
                events.append((began, 1, occupant, ""))

    candidate_ids = {subject} if subject else set()
    if not subject and current:
        candidate_ids = current.by_name.get(
            location_ids.key(horse.get("horse_name")), set()
        )
    query = {
        "barn_id": barn,
        "state": "approved",
        "$or": [
            {"horse_id": {"$in": list(current.recorded_ids(candidate_ids))}},
            {"location_id": place_id},
        ],
    }
    async for interval in _approved_intervals(
        db, query, session, current, placement_id
    ):
        left, right = max(start, interval.start), min(end, interval.end)
        if left >= right:
            continue
        if interval.horse_id in candidate_ids and (
            placement_id is not None or interval.location_id != place_id
        ):
            _reject("horse_already_housed")
        if capacity and interval.location_id == place_id:
            events.extend(
                [
                    (left, 1, interval.horse_id, interval.placement_id),
                    (right, -1, interval.horse_id, interval.placement_id),
                ]
            )
    if capacity:
        _check_peak(capacity, here, events)


async def check_merge(db, barn, source, target, session):
    """The two current horses will become one. Check their exact approved intervals before linking them."""
    approved = {"barn_id": barn, "state": "approved"}
    live = {"barn_id": barn, "archived_at": {"$exists": False}}
    if (not await db.facility_placements.find_one(approved, {"_id": 1}, session=session)
            and not await db[fl.ASSIGNMENTS].find_one(live, {"_id": 1}, session=session)):
        return
    current = await location_ids.index(db, barn, unbounded=True, session=session)
    approved["horse_id"] = {"$in": list(current.recorded_ids({source, target}))}
    intervals = [row async for row in _approved_intervals(db, approved, session, current)]
    ends = {}
    for row in sorted(intervals, key=lambda interval: interval.start):
        other = target if row.horse_id == source else source
        if other in ends and row.start < ends[other]:
            _reject("horse_already_housed")
        ends[row.horse_id] = max(ends.get(row.horse_id, row.end), row.end)

    places = {row["id"]: row async for row in db.facility_locations.find(
        {"barn_id": barn, "id": {"$in": list({r.location_id for r in intervals})}}, session=session)}
    now = datetime.now(timezone.utc)
    stalls = {source: [], target: []}
    async for row in db[fl.ASSIGNMENTS].find(live, session=session):
        if not fl._occupying(row):
            continue
        data = row.get("data") or {}
        member = current.stored(row.get("horse_id") or data.get("horse_id"), data.get("horse_name"))
        if member not in (source, target):
            continue
        stalls[member].append(data)
        began = _assignment_start(row, now)
        for interval in intervals:
            if interval.horse_id != member and interval.end > began:
                place = places.get(interval.location_id)
                if not place or not fl._on_location(row, place):
                    _reject("horse_already_housed")

    if not stalls[source] or not stalls[target]:
        return
    # Older rows can carry just the stall name. A live configured place joins
    # those rows to newer rows that already carry its stable location ID.
    names = {fl.name_key(stall.get("stall_id")) for rows in stalls.values() for stall in rows}
    configured = {place["name_key"]: place["id"] async for place in db.facility_locations.find(
        {"barn_id": barn, "live": True, "name_key": {"$in": list(names)}}, {"name_key": 1, "id": 1}, session=session)}
    distinct = {}
    for rows in stalls.values():
        for stall in rows:
            name = fl.name_key(stall.get("stall_id"))
            place_id = stall.get("location_id") or configured.get(name)
            if place_id or name:
                key = ("id", place_id) if place_id else ("name", name)
                distinct.setdefault(key, fl.display_name(stall.get("stall_id")) or place_id)
    if len(distinct) > 1:
        first, second = sorted(distinct.values())[:2]
        _reject("horse_already_housed", message=(
            f"These profiles have open stall assignments in {first} and {second}. "
            "A staff member authorized to end stall assignments must end one before retrying the merge."
        ))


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
