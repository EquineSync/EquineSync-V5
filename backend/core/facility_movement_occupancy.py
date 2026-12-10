"""Read-only occupancy from dated, horse-linked observations on the location board."""

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from core import barn_clock, hlc_features, horse_stays, location_ids, turnout_plans
from core.location_ids import key as location_key


def _valid_clock(value):
    if not isinstance(value, str):
        return False
    return re.fullmatch(r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]", value.strip()) is not None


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


def _movement_expired(start, end, observed, now, zone):
    """Keep the recorded location through the last second of its barn-local end minute."""
    local = observed.astimezone(zone)
    hour, minute = map(int, end.split(":"))
    end_clock = hour * 60 + minute
    end_day = local.date()
    if start:
        start_hour, start_minute = map(int, start.split(":"))
        if end_clock < start_hour * 60 + start_minute and local.hour * 60 + local.minute > end_clock:
            end_day += timedelta(days=1)
    end_minute = datetime(end_day.year, end_day.month, end_day.day, hour, minute, tzinfo=zone)
    # A move in the second occurrence of a repeated hour uses that occurrence's end.
    if end_day == local.date() and local.fold:
        end_minute = end_minute.replace(fold=1)
    return now >= end_minute.astimezone(timezone.utc) + timedelta(minutes=1)


def _roster_change(before, after, current=None):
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
    if current is None or old == new:
        return old ^ new
    # Compare membership on survivors, but keep the underlying record IDs on evidence.
    identity = {horse: current(horse) or horse for horse in old | new}
    changed = {identity[h] for h in old} ^ {identity[h] for h in new}
    return {horse for horse in old | new if identity[horse] in changed}


async def roster_evidence(db, existing, members, now, data, *, tracking=True):
    """Preserve when a roster change lost an observation, even if the horse rejoins."""
    if (existing.get("data") or {}).get("status") != "active":
        return existing.get("roster_changes") or []
    prior = existing.get("horse_ids")
    stamps = {v["horse_id"]: v.get("at") for v in existing.get("roster_changes") or []}
    history = existing.get("move_history") or []
    observed_members = history[-1].get("horse_ids") if history else None
    current = None
    changed_ids = prior and members and prior != members
    legacy_ids = "roster_changes" not in existing and observed_members and prior and observed_members != prior
    if changed_ids or legacy_ids:
        index = await location_ids.index(db, existing["barn_id"], unbounded=True)
        current = index.current
    if "roster_changes" not in existing:
        if history and history[-1].get("to") == "active":
            for horse in _roster_change(observed_members, prior, current):
                stamps[horse] = existing.get("updated_at")
    if history and history[-1].get("to") == "active" and "pasture" in existing["data"]:
        last_move = history[-1]
        if location_key(existing["data"]["pasture"]) != location_key(
            last_move.get("pasture")
        ):
            for horse in _roster_change(None, last_move.get("horse_ids")):
                stamps.setdefault(horse, existing.get("updated_at"))
    changed_place = location_key(data.get("pasture")) != location_key(existing["data"].get("pasture"))
    changed_legacy_window = history and "end_time" not in history[-1] and any(
        data.get(field) != existing["data"].get(field) for field in ("start_time", "end_time"))
    still_active = data.get("status") == "active"
    if (not tracking and not still_active) or (still_active and (changed_place or changed_legacy_window)):
        for horse in _roster_change(None, prior) | _roster_change(None, members):
            stamps[horse] = now
    if prior != members:
        for horse in _roster_change(prior, members, current):
            stamps[horse] = now
    return [{"horse_id": horse, "at": at} for horse, at in sorted(stamps.items())]


def recorded_occupancy(blocks, stays, visible_ids, now, zone, *, turnout_aliases=None, current=None):
    aliases = turnout_aliases or {}

    def roster(ids):
        if not isinstance(ids, list):
            return ids
        return [aliases.get(h, h) if isinstance(h, str) else h for h in ids]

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
        stamps = {}
        for change in block.get("roster_changes") or []:
            raw_id = change["horse_id"]
            horse = aliases.get(raw_id, raw_id)
            stamp = change.get("at")
            instant = _instant(stamp)
            if instant and instant > now:
                continue
            # Several historical identities can now refer to one horse.
            previous = _instant(stamps.get(horse))
            if (
                horse not in stamps
                or instant is None
                or (previous and previous < instant)
            ):
                stamps[horse] = stamp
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
            horses = roster(move.get("horse_ids"))
            ids = (
                {h for h in horses if isinstance(h, str)}
                if isinstance(horses, list)
                else set()
            )
            if seen_out:
                # A changed group provides no new location for horses left out.
                removed = _roster_change(list(last_ids), list(ids), current)
                for horse in last_ids & removed:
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
                start = move.get("start_time", data.get("start_time"))
                end = move.get("end_time", data.get("end_time"))
                if not _valid_clock(end) or (start not in (None, "") and not _valid_clock(start)):
                    state = "unknown"
                if instant and (
                    block.get("archived_at")
                    or data.get("status") != "active"
                    or (
                        state != "unknown"
                        and _movement_expired(start, end, instant, now, zone)
                    )
                ):
                    state = "stale"
                active_place = place if state == "located" else None
                observe(
                    horses,
                    move.get("at"),
                    state,
                    place if state == "located" else None,
                )
            elif status == "complete" or (
                seen_out and status in {"weather_hold", "planned"}
            ):
                # A bring-in does not record a destination stall.
                observe(horses, move.get("at"), "unknown")
                seen_out = False
        if seen_out and data.get("status") == "active":
            uncertain = _roster_change(list(last_ids), roster(block.get("horse_ids")), current)
            if (
                "pasture" in data
                and active_place
                and location_key(data["pasture"]) != location_key(active_place)
            ):
                uncertain |= last_ids
            inferred_time = _instant(block.get("updated_at"))
            for horse in uncertain:
                if inferred_time and inferred_time > now:
                    continue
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


async def read(db, user, barn, visible_ids, now, identities):
    ids = sorted(identities.recorded_ids(visible_ids))
    turnout_aliases = {}
    blocks = []
    if ids and turnout_plans.enabled():
        # Raw pasture entries use the board's horse audience. Check original
        # owner-side access before attributing an old entry to a visible survivor.
        historical_ids = set(ids) - visible_ids
        if historical_ids and user.get("role") in {"horse_owner", "parent"}:
            from core.facility_placements import board_horse_ids

            historical_ids = await board_horse_ids(db, user, barn, historical_ids)
        turnout_aliases = {hid: identities.current(hid) for hid in historical_ids}
        pasture_ids = sorted(visible_ids | historical_ids)
        blocks = await db.pasture_schedules.find(
            {
                "barn_id": barn,
                "$or": [
                    {"move_history.horse_ids": {"$in": pasture_ids}},
                    {"horse_ids": {"$in": pasture_ids}},
                    {"roster_changes.horse_id": {"$in": pasture_ids}},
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
                stays.append({**case, "horse_id": identities.current(horse_id)})
    return recorded_occupancy(
        blocks,
        stays,
        visible_ids,
        now,
        await barn_clock.barn_zone(db, barn),
        turnout_aliases=turnout_aliases,
        current=identities.current,
    )
