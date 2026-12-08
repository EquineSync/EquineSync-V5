"""Read-only occupancy from dated, horse-linked observations on the location board."""

from collections import Counter, defaultdict
from datetime import datetime, timezone

from core import barn_clock, care_views, hlc_features, horse_stays, turnout_plans


def _instant(value):
    try:
        instant = datetime.fromisoformat(value)
        return (
            instant.astimezone(timezone.utc)
            if instant.utcoffset() is not None
            else None
        )
    except (TypeError, ValueError, OverflowError):
        return None


def recorded_occupancy(blocks, stays, visible_ids, now, zone):
    latest = {}
    undated = set()
    open_blocks = defaultdict(set)

    def observe(horse_ids, at, state, location=None):
        if not isinstance(horse_ids, list):
            return
        instant = _instant(at)
        for horse in horse_ids:
            if not isinstance(horse, str) or horse not in visible_ids:
                continue
            if instant is None:
                undated.add(horse)
                continue
            if instant > now:
                continue
            previous = latest.get(horse)
            if previous is None or previous[0] < instant:
                latest[horse] = (instant, {(state, location)})
            elif previous[0] == instant:
                previous[1].add((state, location))

    for block in blocks:
        data = block.get("data") or {}
        seen_out = False
        last_ids = set()
        active_place = None
        moves = [m for m in (block.get("move_history") or []) if isinstance(m, dict)]
        undated_last = datetime.max.replace(tzinfo=timezone.utc)
        for move in sorted(moves, key=lambda m: _instant(m.get("at")) or undated_last):
            timestamp = _instant(move.get("at"))
            if timestamp and timestamp > now:
                continue
            status = move.get("to")
            horses = move.get("horse_ids")
            ids = (
                {h for h in horses if isinstance(h, str)}
                if isinstance(horses, list)
                else set()
            )
            if seen_out:
                # A changed group provides no new location for horses left out.
                observe(list(last_ids - ids), move.get("at"), "unknown")
            if status == "active":
                last_ids = ids
                seen_out = True
                instant = timestamp
                place = move.get("pasture")
                state = (
                    "located" if isinstance(place, str) and place.strip() else "unknown"
                )
                if care_views._minutes(data.get("end_time")) is None:
                    state = "unknown"
                if instant and (
                    block.get("archived_at")
                    or data.get("status") != "active"
                    or care_views._turnout_over(
                        data.get("start_time"),
                        data.get("end_time"),
                        now.astimezone(zone),
                        instant.astimezone(zone).date(),
                    )
                ):
                    state = "stale"
                active_place = place if state == "located" else None
                observe(
                    move.get("horse_ids"),
                    move.get("at"),
                    state,
                    place if state == "located" else None,
                )
            elif status == "complete" or (
                seen_out and status in {"weather_hold", "planned"}
            ):
                # A bring-in does not record a destination stall.
                observe(move.get("horse_ids"), move.get("at"), "unknown")
                if status == "complete":
                    seen_out = False
        if seen_out and active_place and data.get("status") == "active":
            for horse in last_ids & visible_ids:
                open_blocks[horse].add(active_place)

    for stay in stays:
        kind = stay.get("kind")
        event = stay.get(kind) or {}
        if not event or kind not in {"arrival", "departure"}:
            continue
        if kind == "departure" and stay.get("departure_type") not in {
            horse_stays.PHYSICAL,
            horse_stays.TEMPORARY,
        }:
            continue
        place = event.get("location") if kind == "arrival" else None
        state = "away" if kind == "departure" else ("located" if place else "unknown")
        observe([stay["horse_id"]], event.get("actual_at"), state, place)

    counts = Counter()
    states = Counter()
    for horse in visible_ids:
        _, candidates = latest.get(horse, (None, set()))
        if horse in undated or len(candidates) != 1:
            states["unknown"] += 1
            continue
        state, location = next(iter(candidates))
        if state == "located" and len(open_blocks[horse]) > 1:
            state = "unknown"
        if state == "located":
            counts[location] += 1
        else:
            states[state] += 1
    return {
        "locations": [
            {"location": place, "horses": n} for place, n in sorted(counts.items())
        ],
        "unknown": states["unknown"],
        "stale": states["stale"],
        "away": states["away"],
    }


async def read(db, user, barn, visible_ids, now):
    ids = sorted(visible_ids)
    blocks = []
    if ids and turnout_plans.enabled():
        blocks = await db.pasture_schedules.find(
            {
                "barn_id": barn,
                "$or": [
                    {"move_history.horse_ids": {"$in": ids}},
                    {"horse_ids": {"$in": ids}},
                ],
            },
            {
                "id": 1,
                "move_history": 1,
                "data.status": 1,
                "data.start_time": 1,
                "data.end_time": 1,
                "horse_ids": 1,
                "archived_at": 1,
            },
        ).to_list(None)
    stays = []
    if ids and hlc_features.enabled("arrivals"):
        roles = {}
        async for case in db.horse_stays.find(
            {
                "barn_id": barn,
                "horse_id": {"$in": ids},
                "status": {"$ne": horse_stays.CANCELLED},
            },
            {
                "horse_id": 1,
                "kind": 1,
                "departure_type": 1,
                "arrival.actual_at": 1,
                "arrival.location": 1,
                "departure.actual_at": 1,
            },
        ):
            horse_id = case["horse_id"]
            if horse_id not in roles:
                horse = await db.horses.find_one({"id": horse_id, "barn_id": barn})
                roles[horse_id] = (
                    await horse_stays.acting_roles(db, user, horse, barn)
                    if horse
                    else set()
                )
            if roles[horse_id]:
                stays.append(case)
    return recorded_occupancy(
        blocks, stays, visible_ids, now, await barn_clock.barn_zone(db, barn)
    )
