"""A trainer or barn manager reads booked riders and the queue on one group date."""
from datetime import date
from unicodedata import category, normalize

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core import lesson_group_bookings as groups, lesson_group_waitlist as waitlist, lesson_openings as lo


def _short_name(value, fallback="Rider"):
    """Use the canonical barn rider's name. Never fall back to a lesson, email or identifier."""
    if not isinstance(value, str):
        return fallback
    words = normalize("NFC", value).split()
    if len(words) > 2 and words[-1].removesuffix(".").casefold() in {"jr", "sr", "ii", "iii", "iv", "v"}:
        words.pop()
    for index, word in enumerate(words):
        if 0 < index < len(words) - 1 and len(word) == 2 and word.endswith("."):
            word = word[0]
        if not word[0].isalpha() or not all(category(ch)[0] in ("L", "M") or ch in "'’-" for ch in word):
            return fallback
    if not words:
        return fallback
    return words[0] if len(words) == 1 else f"{words[0]} {words[-1][0].upper()[0]}."


async def _opening(db, user, opening_id, day, session=None):
    opening = await lo._opening(db, user, opening_id, session=session)
    if opening.get("group") is not True or opening.get("status") != "active":
        raise HTTPException(404, "Group opening not found")
    lo._require_keeper(user, opening)
    if (date.fromisoformat(day).weekday() != opening["weekday"] or day < opening["valid_from"]
            or (opening.get("valid_to") and day > opening["valid_to"])):
        raise HTTPException(422, "This group does not run on that date.")
    return opening


async def _roster_names(db, session, barn, bookings, queue):
    booked = [row.get("substitute_rider_id") or row.get("rider_id") async for row in
              db.lessons.find(bookings, {"_id": 0, "rider_id": 1, "substitute_rider_id": 1}, session=session)]
    waiting = [row.get("rider_id") async for row in db[waitlist.ENTRIES].find(
        queue, {"_id": 0, "rider_id": 1}, session=session).sort([("sequence", 1), ("id", 1)])]
    labels = await _rider_labels(db, session, barn, booked + waiting)
    return sorted(labels[:len(booked)], key=str.casefold), labels[len(booked):]


async def _rider_labels(db, session, barn, rider_ids):
    ids = {rid for rid in rider_ids if isinstance(rid, str) and rid}
    names = {row["id"]: _short_name(row.get("full_name")) async for row in db.riders.find(
        {"barn_id": barn, "id": {"$in": list(ids)}, "deleted_at": {"$exists": False}},
        {"_id": 0, "id": 1, "full_name": 1}, session=session)}
    def label(rider_id):
        return names.get(rider_id, "Rider") if isinstance(rider_id, str) else "Rider"
    return [label(rid) for rid in rider_ids]


async def roster(db, user, opening_id, day):
    groups._on()
    lo._require_staff(user)
    day = lo._date(day, "date")
    try:
        # A promotion moves a rider from the queue to a booking in one transaction.
        # Both lists must describe the same instant, even when the trainer reads during that move.
        async with await db.client.start_session(snapshot=True) as session:
            opening = await _opening(db, user, opening_id, day, session)
            barn = opening["barn_id"]
            bookings = {"barn_id": barn, "group_opening_id": opening_id, "group_date": day, **groups.ACTIVE}
            queue = {"barn_id": barn, "opening_id": opening_id, "date": day, "status": waitlist.WAITING}
            shown = opening.get("show_names") is True
            if shown:
                booked, waiting = await _roster_names(db, session, barn, bookings, queue)
                booked_count, waitlist_count = len(booked), len(waiting)
            else:
                booked, waiting = [], []
                booked_count = await db.lessons.count_documents(bookings, session=session)
                waitlist_count = await db[waitlist.ENTRIES].count_documents(queue, session=session)
        if shown:
            # A hide or ownership change while names were loading must take effect before disclosure.
            current = await _opening(db, user, opening_id, day)
            shown = current.get("show_names") is True
        groups._on()
    except PyMongoError:
        raise HTTPException(503, "The group roster is unavailable. Try again.") from None
    return {"opening_id": opening_id, "date": day, "capacity": opening["capacity"], "show_names": shown,
            "booked_count": booked_count, "waitlist_count": waitlist_count,
            "booked": booked if shown else [], "waitlist": waiting if shown else []}
