"""Read-only occupancy from dated, horse-linked observations on the location board."""

from collections import Counter, defaultdict
from datetime import datetime, timezone

from core import barn_clock, care_views, hlc_features, horse_stays, turnout_plans
from core.location_ids import key as location_key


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


def _roster_change(before, after):
    def members(roster):
        return (
            {h for h in roster if isinstance(h, str) and h}
            if isinstance(roster, list)
            else set()
        )

    old, new = members(before), members(after)
    if any(
        not isinstance(r, list) or not all(isinstance(h, str) and h for h in r)
        for r in (before, after)
    ):
        return old | new
    return old ^ new


def roster_evidence(existing, members, now, data):
    """Preserve when a roster change lost an observation, even if the horse rejoins."""
    if (existing.get("data") or {}).get("status") != "active":
        return existing.get("roster_changes") or []
    prior = existing.get("horse_ids")
    stamps = {v["horse_id"]: v.get("at") for v in existing.get("roster_changes") or []}
    history = existing.get("move_history") or []
    if "roster_changes" not in existing:
        if history and history[-1].get("to") == "active":
            for horse in _roster_change(history[-1].get("horse_ids"), prior):
                stamps[horse] = existing.get("updated_at")
    if history and history[-1].get("to") == "active" and "pasture" in existing["data"]:
        last_move = history[-1]
        if location_key(existing["data"]["pasture"]) != location_key(
            last_move.get("pasture")
        ):
            for horse in _roster_change(None, last_move.get("horse_ids")):
                stamps.setdefault(horse, existing.get("updated_at"))
    if data.get("status") == "active" and location_key(
        data.get("pasture")
    ) != location_key(existing["data"].get("pasture")):
        for horse in _roster_change(None, prior) | _roster_change(None, members):
            stamps[horse] = now
    if prior != members:
        for horse in _roster_change(prior, members):
            stamps[horse] = now
    return [{"horse_id": horse, "at": at} for horse, at in sorted(stamps.items())]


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
        stamps = {v["horse_id"]: v.get("at") for v in block.get("roster_changes") or []}
        seen_out = False
        last_start = None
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
                for horse in last_ids - ids:
                    changed = _instant(stamps.get(horse))
                    if (
                        changed
                        and last_start
                        and timestamp
                        and last_start <= changed <= timestamp
                    ):
                        continue  # Already lost at the roster edit, not again at close.
                    observe([horse], move.get("at"), "unknown")
            if status == "active":
                last_ids = ids
                last_start = timestamp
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
                seen_out = False
        if seen_out and data.get("status") == "active":
            uncertain = _roster_change(list(last_ids), block.get("horse_ids"))
            if (
                "pasture" in data
                and active_place
                and location_key(data["pasture"]) != location_key(active_place)
            ):
                uncertain |= last_ids
            for horse in uncertain:
                prior_change = _instant(stamps.get(horse))
                if horse not in stamps or (
                    prior_change and last_start and prior_change < last_start
                ):
                    stamps[horse] = block.get("updated_at")
            if active_place:
                for horse in last_ids & visible_ids:
                    changed = _instant(stamps.get(horse))
                    if horse not in stamps or (
                        changed and last_start and changed < last_start
                    ):
                        open_blocks[horse].add(active_place)
        for horse, stamp in stamps.items():
            observe([horse], stamp, "unknown")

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
                    {"roster_changes.horse_id": {"$in": ids}},
                ],
            },
            {
                "id": 1,
                "move_history": 1,
                "data.status": 1,
                "data.pasture": 1,
                "data.start_time": 1,
                "data.end_time": 1,
                "horse_ids": 1,
                "archived_at": 1,
                "updated_at": 1,
                "roster_changes": 1,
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
