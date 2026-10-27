"""FF-15-R001: trainer-published lesson openings and standing commitments.

Behind ``TRAINING_FEATURES=lessons``.

* An **opening** is a weekly time a trainer publishes: a weekday, a barn-local start
  time and a length, from a date and optionally until one. Its audience is every rider
  in the barn or named riders. ``notice_hours`` (how far ahead at least) and
  ``horizon_days`` (how far ahead at most) bound when a family sees it. Management or
  the opening's own trainer keep it.
* A **standing commitment** holds one rider in an opening every week from a date, so
  nobody rebooks weekly. Changing the notice or horizon never touches it. Changing the
  day, time or length, narrowing the audience past a committed rider, or archiving the
  opening is refused while a commitment stands: end the commitment first.
* **Find a lesson time** lists, for the riders a family member may act for, the coming
  occurrences of openings meant for them, within notice and horizon. An occurrence held
  by someone else's commitment, or overlapping a lesson already on the trainer's
  schedule, is left out without saying whose. The family's own standing times show as
  theirs. Nothing here books: booking is FF-15-R002.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

from core.tenancy import barn_filter

OPENINGS = "lesson_openings"
COMMITMENTS = "lesson_standing_commitments"
MANAGEMENT_ROLES = frozenset({"admin", "barn_manager"})
FIXED = ("weekday", "start", "duration_min", "valid_from")  # what a commitment relies on
DAYS_MAX = 60
LABEL = "Find a lesson time"
NOT_BOOKING = "These are the trainer's published openings. Booking one is not available here yet; ask your trainer."


def _te():
    from core import training_events as te
    return te


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _role(user) -> str:
    return (user.get("role") or "").strip().lower()


def _date(value: Any, field: str, required: bool = True) -> Optional[str]:
    if value is None and not required:
        return None
    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD).")


def _int(value: Any, field: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise HTTPException(422, f"{field} must be a whole number from {low} to {high}.")
    return value


def _start(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise HTTPException(422, "start must be a barn-local time HH:MM.")
    return value


async def _barn_riders(db, barn_id: str, ids: List[str]) -> Set[str]:
    rows = await db.riders.find({"barn_id": barn_id, "id": {"$in": ids}, "deleted_at": {"$exists": False}}, {"_id": 0, "id": 1}).to_list(len(ids))
    return {r["id"] for r in rows}


async def _audience(db, barn_id: str, value: Any) -> Dict[str, Any]:
    if value == {"kind": "all_riders"}:
        return {"kind": "all_riders"}
    if isinstance(value, dict) and value.get("kind") == "riders" and isinstance(value.get("rider_ids"), list):
        ids = sorted({r for r in value["rider_ids"] if isinstance(r, str) and r})
        if not 1 <= len(ids) <= 200 or len(ids) != len(value["rider_ids"]):
            raise HTTPException(422, "audience.rider_ids must list 1 to 200 different riders.")
        if await _barn_riders(db, barn_id, ids) != set(ids):
            raise HTTPException(422, "Every audience rider must be a rider in this barn.")
        return {"kind": "riders", "rider_ids": ids}
    raise HTTPException(422, 'audience must be {"kind": "all_riders"} or {"kind": "riders", "rider_ids": [...]}.')


def _includes(audience: Dict[str, Any], rider_id: str) -> bool:
    return audience.get("kind") == "all_riders" or rider_id in (audience.get("rider_ids") or [])


def _require_staff(user) -> None:
    from core.permissions import require_permission
    require_permission(user, "training:write")
    if _role(user) not in MANAGEMENT_ROLES | {"trainer"}:
        raise HTTPException(403, "Only barn management or the opening's trainer keep lesson openings.")


def _require_keeper(user, opening: Dict[str, Any]) -> None:
    _require_staff(user)
    if _role(user) not in MANAGEMENT_ROLES and opening.get("trainer_user_id") != user.get("id"):
        raise HTTPException(403, "Only barn management or the opening's trainer keep lesson openings.")


async def _trainer(db, user, trainer_user_id: Any) -> Dict[str, Any]:
    if _role(user) == "trainer":
        if trainer_user_id not in (None, user.get("id")):
            raise HTTPException(403, "A trainer publishes their own openings.")
        trainer_user_id = user.get("id")
    row = await db.users.find_one(barn_filter(user, {"id": trainer_user_id, "role": "trainer"}),
                                  {"_id": 0, "id": 1, "full_name": 1, "account_status": 1})
    if not row or (row.get("account_status") or "active") != "active":
        raise HTTPException(422, "trainer_user_id must be a current trainer in this barn.")
    return row


def _view(row: Dict[str, Any], commitments: List[Dict[str, Any]]) -> Dict[str, Any]:
    keys = ("id", "version", "trainer_user_id", "trainer_name", "weekday", "start", "duration_min", "valid_from", "valid_to",
            "audience", "notice_hours", "horizon_days", "status", "updated_at")
    return {**{k: row.get(k) for k in keys},
            "commitments": [{k: c.get(k) for k in ("id", "version", "rider_id", "starts_on", "ends_on", "status")} for c in commitments]}


async def _indexes(db) -> None:
    await db[OPENINGS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="lesson_openings_create_once")
    await db[COMMITMENTS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="lesson_commitments_create_once")
    await db[COMMITMENTS].create_index([("opening_id", 1)], unique=True, name="lesson_commitments_one_standing",
                                       partialFilterExpression={"status": "active"})


async def _opening(db, user, opening_id: str) -> Dict[str, Any]:
    row = await db[OPENINGS].find_one(barn_filter(user, {"id": _te()._id(opening_id, "opening_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Opening not found")
    return row


async def _active_commitments(db, opening: Dict[str, Any]) -> List[Dict[str, Any]]:
    return await db[COMMITMENTS].find({"barn_id": opening["barn_id"], "opening_id": opening["id"], "status": "active"},
                                      {"_id": 0}).sort("id", 1).to_list(10)


async def _create_once(db, collection, barn_id, request_id, body_hash, row, viewer):
    te = _te()
    prior = await db[collection].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for something else.")
        return await viewer(prior)
    from pymongo.errors import DuplicateKeyError
    try:
        await db[collection].insert_one(dict(row))
    except DuplicateKeyError:
        winner = await db[collection].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if winner and winner.get("create_body_hash") == body_hash:
            return await viewer(winner)
        if winner:
            raise te._changed("request_id_reused", "This request id was already used for something else.") from None
        raise te._changed("opening_taken", "This opening already has a standing commitment.") from None
    return await viewer(row)


# ---------------------------------------------------------------- staff

async def create_opening(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    _require_staff(user)
    await _indexes(db)
    request_id = te.request_id_of(body.get("request_id"))
    trainer = await _trainer(db, user, body.get("trainer_user_id"))
    barn_id = user.get("barn_id")
    valid_from = _date(body.get("valid_from"), "valid_from")
    valid_to = _date(body.get("valid_to"), "valid_to", required=False)
    if valid_to and valid_to < valid_from:
        raise HTTPException(422, "valid_to cannot be before valid_from.")
    now = te._now()
    row = {"id": te._new("lop"), "barn_id": barn_id, "version": 1, "status": "active",
           "trainer_user_id": trainer["id"], "trainer_name": trainer.get("full_name"),
           "weekday": _int(body.get("weekday"), "weekday", 0, 6), "start": _start(body.get("start")),
           "duration_min": _int(body.get("duration_min"), "duration_min", 15, 480),
           "valid_from": valid_from, "valid_to": valid_to,
           "audience": await _audience(db, barn_id, body.get("audience")),
           "notice_hours": _int(body.get("notice_hours", 24), "notice_hours", 0, 24 * 30),
           "horizon_days": _int(body.get("horizon_days", 28), "horizon_days", 1, 365),
           "created_by_user_id": user.get("id"), "created_at": now, "updated_at": now,
           "create_request_id": request_id, "create_body_hash": te._digest(["create_opening", body]), "request_log": []}

    async def viewer(saved):
        return _view(saved, await _active_commitments(db, saved))
    return await _create_once(db, OPENINGS, barn_id, request_id, row["create_body_hash"], row, viewer)


async def change_opening(db, user, opening_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    row = await _opening(db, user, opening_id)
    _require_keeper(user, row)
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    body_hash = te._digest(["change_opening", body])
    if te._logged(row, request_id, body_hash):
        return _view(row, await _active_commitments(db, row))
    if version != row["version"]:
        raise te._changed("opening_changed", "This opening changed. Review it again.", _view(row, await _active_commitments(db, row)))
    sets: Dict[str, Any] = {}
    if "weekday" in body:
        sets["weekday"] = _int(body["weekday"], "weekday", 0, 6)
    if "start" in body:
        sets["start"] = _start(body["start"])
    if "duration_min" in body:
        sets["duration_min"] = _int(body["duration_min"], "duration_min", 15, 480)
    if "valid_from" in body:
        sets["valid_from"] = _date(body["valid_from"], "valid_from")
    if "valid_to" in body:
        sets["valid_to"] = _date(body["valid_to"], "valid_to", required=False)
    if "notice_hours" in body:
        sets["notice_hours"] = _int(body["notice_hours"], "notice_hours", 0, 24 * 30)
    if "horizon_days" in body:
        sets["horizon_days"] = _int(body["horizon_days"], "horizon_days", 1, 365)
    if "audience" in body:
        sets["audience"] = await _audience(db, row["barn_id"], body["audience"])
    if "status" in body:
        if body["status"] not in ("active", "archived"):
            raise HTTPException(422, "status must be active or archived.")
        sets["status"] = body["status"]
    sets = {k: v for k, v in sets.items() if row.get(k) != v}
    if not sets:
        raise te._changed("no_change", "Nothing to change.")
    merged = {**row, **sets}
    if merged.get("valid_to") and merged["valid_to"] < merged["valid_from"]:
        raise HTTPException(422, "valid_to cannot be before valid_from.")
    standing = await _active_commitments(db, row)
    if standing:
        # A standing commitment relies on the day, time, length and audience; notice and horizon never touch it.
        if any(k in sets for k in FIXED) or sets.get("status") == "archived" \
                or any(not _includes(merged["audience"], c["rider_id"]) for c in standing) \
                or any(merged.get("valid_to") and merged["valid_to"] < c["starts_on"] for c in standing):
            raise te._changed("opening_has_commitments", "A rider holds this opening every week. End their standing commitment first.",
                              _view(row, standing))
    update = {"$set": {**sets, "updated_at": te._now(), "updated_by_user_id": user.get("id")}, "$inc": {"version": 1},
              "$push": te._push_log(te._log_entry(request_id, "change_opening", user, body_hash))}
    result = await db[OPENINGS].update_one({"id": row["id"], "barn_id": row["barn_id"], "version": row["version"]}, update)
    if result.modified_count != 1:
        raise te._changed("opening_changed", "This opening changed. Review it again.")
    saved = await _opening(db, user, opening_id)
    return _view(saved, await _active_commitments(db, saved))


async def commit(db, user, opening_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Hold a rider in this opening every week from ``starts_on``."""
    te = _te()
    await _indexes(db)
    opening = await _opening(db, user, opening_id)
    _require_keeper(user, opening)
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["commit", opening["id"], body])
    rider_id = body.get("rider_id")
    if not isinstance(rider_id, str) or not await _barn_riders(db, opening["barn_id"], [rider_id]):
        raise HTTPException(422, "rider_id must be a rider in this barn.")
    starts_on = _date(body.get("starts_on"), "starts_on")
    prior = await db[COMMITMENTS].find_one({"barn_id": opening["barn_id"], "create_request_id": request_id}, {"_id": 0})
    if not prior:
        if opening["status"] != "active":
            raise te._changed("opening_archived", "This opening is archived.")
        if not _includes(opening["audience"], rider_id):
            raise HTTPException(422, "This rider is not in the opening's audience.")
        if starts_on < opening["valid_from"] or (opening.get("valid_to") and starts_on > opening["valid_to"]):
            raise HTTPException(422, "starts_on must fall within the opening's dates.")
    now = te._now()
    row = {"id": te._new("lsc"), "barn_id": opening["barn_id"], "opening_id": opening["id"], "rider_id": rider_id, "version": 1,
           "status": "active", "starts_on": starts_on, "ends_on": None, "created_by_user_id": user.get("id"),
           "created_at": now, "updated_at": now, "create_request_id": request_id, "create_body_hash": body_hash, "request_log": []}

    async def viewer(_saved):
        return _view(opening, await _active_commitments(db, opening))
    return await _create_once(db, COMMITMENTS, opening["barn_id"], request_id, body_hash, row, viewer)


async def end_commitment(db, user, commitment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """End a standing commitment after ``ends_on``; its history stays."""
    te = _te()
    row = await db[COMMITMENTS].find_one(barn_filter(user, {"id": te._id(commitment_id, "commitment_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Commitment not found")
    opening = await _opening(db, user, row["opening_id"])
    _require_keeper(user, opening)
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["end_commitment", body])
    if te._logged(row, request_id, body_hash):
        return _view(opening, await _active_commitments(db, opening))
    if te._version(body) != row["version"]:
        raise te._changed("commitment_changed", "This commitment changed. Review it again.")
    if row["status"] != "active":
        raise te._changed("commitment_ended", "This commitment has already ended.")
    ends_on = _date(body.get("ends_on"), "ends_on")
    if ends_on < row["starts_on"]:
        raise HTTPException(422, "ends_on cannot be before the commitment starts.")
    result = await db[COMMITMENTS].update_one(
        {"id": row["id"], "barn_id": row["barn_id"], "version": row["version"]},
        {"$set": {"status": "ended", "ends_on": ends_on, "ended_by_user_id": user.get("id"), "updated_at": te._now()},
         "$inc": {"version": 1}, "$push": te._push_log(te._log_entry(request_id, "end_commitment", user, body_hash))})
    if result.modified_count != 1:
        raise te._changed("commitment_changed", "This commitment changed. Review it again.")
    return _view(opening, await _active_commitments(db, opening))


async def staff_list(db, user) -> Dict[str, Any]:
    _require_staff(user)
    query = barn_filter(user, {"status": "active"})
    if _role(user) not in MANAGEMENT_ROLES:
        query["trainer_user_id"] = user.get("id")
    rows = await db[OPENINGS].find(query, {"_id": 0}).sort([("weekday", 1), ("start", 1), ("id", 1)]).to_list(500)
    standing = await db[COMMITMENTS].find(barn_filter(user, {"status": "active", "opening_id": {"$in": [r["id"] for r in rows]}}),
                                          {"_id": 0}).to_list(1000)
    by_opening: Dict[str, List[Dict[str, Any]]] = {}
    for c in standing:
        by_opening.setdefault(c["opening_id"], []).append(c)
    return {"openings": [_view(r, by_opening.get(r["id"], [])) for r in rows]}


# ---------------------------------------------------------------- families: Find a lesson time

def _instant(value: Any, zone) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=zone)


def _held(commitment: Dict[str, Any], day: str) -> bool:
    """A commitment holds ``day`` from its start until the day it ended (inclusive)."""
    if commitment["starts_on"] > day:
        return False
    return commitment["status"] == "active" or (commitment.get("ends_on") and day <= commitment["ends_on"])


async def find(db, user, days: Any = 14) -> Dict[str, Any]:
    from core import barn_clock
    from core.own_lessons import visible_riders
    from core.tenancy import resolve_barn_id
    if isinstance(days, str) and days.isdigit():
        days = int(days)
    days = _int(days, "days", 1, DAYS_MAX)
    riders = await visible_riders(db, user)
    barn_id = resolve_barn_id(user)
    zone = await barn_clock.barn_zone(db, barn_id)
    now = _now()
    mine = {r["id"]: r for r in riders}
    openings = await db[OPENINGS].find({"barn_id": barn_id, "status": "active"}, {"_id": 0}).sort([("weekday", 1), ("start", 1), ("id", 1)]).to_list(500)
    openings = [o for o in openings if any(_includes(o.get("audience") or {}, rid) for rid in mine)]
    commitments = await db[COMMITMENTS].find({"barn_id": barn_id, "opening_id": {"$in": [o["id"] for o in openings]}},
                                             {"_id": 0}).to_list(2000)
    held: Dict[str, List[Dict[str, Any]]] = {}
    for c in commitments:
        held.setdefault(c["opening_id"], []).append(c)
    trainers = sorted({o["trainer_user_id"] for o in openings})
    first_day = (now.astimezone(zone) - timedelta(days=1)).date().isoformat()
    lessons = await db.lessons.find({"barn_id": barn_id, "deleted_at": {"$exists": False}, "start_time": {"$gte": first_day},
                                     "$or": [{"trainer_id": {"$in": trainers}}, {"substitute_trainer_id": {"$in": trainers}}]},
                                    {"_id": 0, "start_time": 1, "duration_min": 1, "trainer_id": 1, "substitute_trainer_id": 1,
                                     "cancelled": 1, "status": 1}).to_list(5000)
    busy: Dict[str, List[tuple]] = {}
    for lesson in lessons:
        if lesson.get("cancelled") or lesson.get("status") == "cancelled":
            continue
        start = _instant(lesson.get("start_time"), zone)
        if not start:
            continue
        length = lesson.get("duration_min") if type(lesson.get("duration_min")) is int and lesson["duration_min"] > 0 else 60
        busy.setdefault(lesson.get("substitute_trainer_id") or lesson.get("trainer_id"), []).append((start, start + timedelta(minutes=length)))
    times = []
    for opening in openings:
        window_end = now + timedelta(days=days)
        earliest = now + timedelta(hours=opening.get("notice_hours") or 0)
        latest = min(now + timedelta(days=opening.get("horizon_days") or 1), window_end)
        audience = [rid for rid in sorted(mine) if _includes(opening["audience"], rid)]
        hh, mm = (int(x) for x in opening["start"].split(":"))
        day = now.astimezone(zone).date()
        while day <= window_end.astimezone(zone).date():
            iso = day.isoformat()
            if day.weekday() == opening["weekday"] and opening["valid_from"] <= iso and (not opening.get("valid_to") or iso <= opening["valid_to"]):
                start = datetime.combine(day, time(hh, mm), tzinfo=zone)
                end = start + timedelta(minutes=opening["duration_min"])
                holders = [c for c in held.get(opening["id"], []) if _held(c, iso)]
                own = [c["rider_id"] for c in holders if c["rider_id"] in mine]
                if own and now <= start <= window_end:  # their own standing time: held, so notice and horizon never hide it
                    times.append({"opening_id": opening["id"], "trainer_name": opening.get("trainer_name"), "date": iso,
                                  "start_time": start.isoformat(), "duration_min": opening["duration_min"],
                                  "standing_for_rider_id": own[0], "for_rider_ids": own})
                elif not own and earliest <= start <= latest and not holders and not any(
                        s < end and start < e for s, e in busy.get(opening["trainer_user_id"], [])):
                    times.append({"opening_id": opening["id"], "trainer_name": opening.get("trainer_name"), "date": iso,
                                  "start_time": start.isoformat(), "duration_min": opening["duration_min"],
                                  "standing_for_rider_id": None, "for_rider_ids": audience})
            day += timedelta(days=1)
    times.sort(key=lambda t: (t["start_time"], t["opening_id"]))
    return {"label": LABEL, "times": times, "days": days, "barn_timezone": getattr(zone, "key", None), "booking": "not_available",
            "note": NOT_BOOKING}
