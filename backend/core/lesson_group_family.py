"""Upcoming booked group occurrences and the names an enrolled family may see."""
from collections import Counter

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core import barn_clock, lesson_group_bookings as groups, lesson_group_roster as roster, lesson_outcome
from core import lesson_openings as lo
from core.rider_ride_entries import NOT_RIDDEN_ATTENDANCE
from core.schedule_participant_availability import effective_participants
from core.tenancy import resolve_barn_id

# Ended or removed lessons cannot establish a family's present enrollment.
SCHEDULED = {**groups.ACTIVE, "completed": {"$ne": True}, "status": {"$nin": ["completed", "cancelled"]}}
OCCURRENCE_FIELDS = {"_id": 0, **dict.fromkeys(("rider_id", "substitute_rider_id", "start_time", "duration_min", "group_date",
                                                  "horse_id", "substitute_horse_id", "actuals_history"), 1)}
OPENING_FIELDS = {"_id": 0, **dict.fromkeys(("id", "barn_id", "weekday", "start", "duration_min", "valid_from", "valid_to", "show_names"), 1)}


def _start(lesson, opening, zone, now):
    """Bind the recorded lesson to its actual occurrence even on legacy or rescheduled rows."""
    if not opening:
        return None
    try:
        when = lo._instant(lesson.get("start_time"), zone)
        if when is None or when <= now:
            return None
        local = when.astimezone(zone)
    except (ValueError, OverflowError):
        return None
    day = lesson["group_date"]
    duration = lesson.get("duration_min")
    last = opening.get("valid_to")
    if (local.fold or local.date().isoformat() != day or local.weekday() != opening.get("weekday")
            or local.strftime("%H:%M") != opening.get("start") or local.second or local.microsecond
            or type(duration) is not int or duration != opening.get("duration_min") or not 15 <= duration <= 480
            or not isinstance(opening.get("valid_from"), str) or day < opening["valid_from"]
            or (last is not None and (not isinstance(last, str) or day > last))):
        return None
    return when


def _active_openings(barn, ids):
    return {"barn_id": barn, "id": {"$in": list(ids)}, "group": True, "status": "active"}


async def _upcoming(db, user, session, lesson_ids=None):
    store = groups._SessionDB(db, session)
    actor = await groups.current_family_actor(store, user)
    mine = await groups._family_rider_ids(store, actor)
    if not mine:
        return []
    barn = resolve_barn_id(actor)
    zone, now = await barn_clock.barn_zone(store, barn), lo._now()
    scope = {"barn_id": barn, "group_date": {"$gte": now.astimezone(zone).date().isoformat()}, **SCHEDULED,
             "$or": [{"substitute_rider_id": {"$in": mine}}, {"substitute_rider_id": {"$in": [None, ""]}, "rider_id": {"$in": mine}}]}
    if lesson_ids is not None:
        scope["id"] = {"$in": lesson_ids}
    fields = {**OCCURRENCE_FIELDS, "id": 1, "group_opening_id": 1, "trainer_name": 1, "substitute_trainer_id": 1, "substitute_trainer_name": 1}
    rows = await store.lessons.find(scope, fields).to_list(None)
    opening_ids = {r["group_opening_id"] for r in rows if isinstance(r.get("group_opening_id"), str)}
    openings = {o["id"]: o async for o in store[lo.OPENINGS].find(_active_openings(barn, opening_ids), OPENING_FIELDS)}
    bookings = []
    for row in rows:
        opening_id = row.get("group_opening_id")
        if not isinstance(opening_id, str):
            continue
        start = _start(row, openings.get(opening_id), zone, now)
        if start and isinstance(row.get("id"), str):
            trainer = row.get("substitute_trainer_name") if row.get("substitute_trainer_id") else row.get("trainer_name")
            bookings.append({"lesson_id": row["id"], "opening_id": opening_id, "date": row["group_date"],
                             "rider_id": effective_participants(row)["rider"], "start_time": start.isoformat(),
                             "duration_min": row["duration_min"], "trainer_name": roster._short_name(trainer, "Trainer")})
    return bookings


async def upcoming(db, user):
    """Current substitutes see their booked group without inheriting the original rider's cancellation rights."""
    groups._on()
    try:
        async with await db.client.start_session(snapshot=True) as session:
            bookings = await _upcoming(db, user, session)
        if bookings:
            # Both the family link and the effective place can change during projection.
            async with await db.client.start_session(snapshot=True) as session:
                bookings = await _upcoming(db, user, session, [row["lesson_id"] for row in bookings])
        groups._on()
        return sorted(bookings, key=lambda row: (row["start_time"], row["lesson_id"]))
    except PyMongoError:
        raise HTTPException(503, "Your group schedule is unavailable. Try again.") from None


async def _enrollment(db, user, opening_id, day, rider_id, session):
    store = groups._SessionDB(db, session)
    actor = await groups.current_family_actor(store, user)
    if rider_id not in await groups._family_rider_ids(store, actor):
        raise HTTPException(404, "Group participants unavailable")
    barn = resolve_barn_id(actor)
    opening = await store[lo.OPENINGS].find_one(_active_openings(barn, [opening_id]), OPENING_FIELDS)
    if not opening:
        raise HTTPException(404, "Group participants unavailable")
    zone, now = await barn_clock.barn_zone(store, barn), lo._now()
    scope = {"barn_id": barn, "group_opening_id": opening_id, "group_date": day, **SCHEDULED}
    riders, horses = [], []
    async for row in db.lessons.find(scope, OCCURRENCE_FIELDS, session=session):
        if not _start(row, opening, zone, now):
            continue
        riders.append(effective_participants(row)["rider"])
        # The lesson's horse, by the shared rule; None while none is chosen. A no-show or a late cancel rides no horse.
        if lesson_outcome.attendance(row) not in NOT_RIDDEN_ATTENDANCE:
            horses.append(lesson_outcome.ridden_horse(row))
    if rider_id not in riders:
        raise HTTPException(404, "Group participants unavailable")
    if riders.count(rider_id) != 1:
        raise HTTPException(409, "This group booking needs review.")
    return opening, riders, horses


async def _horse_names(db, session, barn_id, horse_ids):
    """The barn's name for each horse (a horse with no record in this barn isn't named)."""
    if not horse_ids:
        return {}
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(horse_ids)}},
                                {"_id": 0, "id": 1, "name": 1, "barn_name": 1}, session=session).to_list(len(horse_ids))
    return {row["id"]: row.get("barn_name") or row.get("name") for row in rows if row.get("barn_name") or row.get("name")}


async def participants(db, user, opening_id, day, rider_id):
    groups._on()
    day = lo._date(day, "date")
    rider_id = lo._te()._id(rider_id, "rider_id")
    try:
        async with await db.client.start_session(snapshot=True) as session:
            opening, enrolled, horses = await _enrollment(db, user, opening_id, day, rider_id, session)
            shown = opening.get("show_names") is True
            if shown:
                others = [rid for rid in enrolled if rid != rider_id]
                labels = await roster._rider_labels(db, session, opening["barn_id"], others)
            # The horses are shown whether rider names are or not: a horse's owners can always see which horses were
            # together. Only names in name order and a count, never paired with a rider or in booking order.
            names = await _horse_names(db, session, opening["barn_id"], {h for h in horses if h})
        # Re-check in a new snapshot; a cancelled or substituted-out child no longer grants access.
        async with await db.client.start_session(snapshot=True) as session:
            current, latest_riders, latest_horses = await _enrollment(db, user, opening_id, day, rider_id, session)
        groups._on()
        shown = shown and current.get("show_names") is True
        if (shown and Counter(latest_riders) != Counter(enrolled)) or Counter(latest_horses) != Counter(horses):
            raise HTTPException(409, "Group participants changed. Refresh and try again.")
        return {"opening_id": opening_id, "date": day, "rider_id": rider_id, "show_names": shown, "booked_count": len(latest_riders),
                "booked": sorted(labels, key=str.casefold) if shown else [],
                "horses": sorted((names[h] for h in set(horses) if h in names), key=str.casefold),
                "horses_not_chosen": horses.count(None)}
    except PyMongoError:
        raise HTTPException(503, "Group participants are unavailable. Try again.") from None
