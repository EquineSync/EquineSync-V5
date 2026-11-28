"""FF-15-R001: trainer-published lesson openings and standing commitments.

Behind ``TRAINING_FEATURES=lessons``.

* An **opening** is a weekly time a trainer publishes: a weekday, a barn-local start
  time and a length, from a date and optionally until one. Its audience is every rider
  in the barn or named riders. ``notice_hours`` (how far ahead at least) and
  ``horizon_days`` (how far ahead at most) bound when a family sees it. Management or
  the opening's own trainer keep it.
* A **standing commitment** holds one rider in an opening every week from ``starts_on``
  until ``ends_on`` (open-ended without one), so nobody rebooks weekly. A commitment
  holds its weeks by its dates, whatever its status: ending one records the last week
  it holds. Only one commitment holds any week of an opening. Changing the notice or
  horizon never touches a commitment. While one still holds a week from today on,
  changing the day, time or length, archiving, narrowing the audience past its rider,
  or moving the dates into its weeks is refused.
* Every commitment write also moves the opening's version inside one transaction, so a
  commitment and an opening edit can never pass each other unseen.
* A **blackout date** on any of a trainer's active openings blocks that trainer's day for
  all their openings and for requests (FF-15-R002): no request overrides it.
* **Find a lesson time** lists, for the riders a family member may act for, the coming
  occurrences of openings meant for them, within notice and horizon, from trainers still
  current in the barn. An occurrence held by someone else's commitment, or overlapping
  a lesson already on the trainer's schedule (or on a day whose lesson time cannot be
  read), is left out without saying whose. The family's own held times show as theirs.
  Nothing here books: booking is FF-15-R002.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

from core.tenancy import barn_filter, resolve_barn_id

OPENINGS = "lesson_openings"
COMMITMENTS = "lesson_standing_commitments"
MANAGEMENT_ROLES = frozenset({"admin", "barn_manager"})
FIXED = ("weekday", "start", "duration_min")  # what a held week relies on
EDITABLE = frozenset({"weekday", "start", "duration_min", "valid_from", "valid_to", "notice_hours", "horizon_days", "audience", "status",
                      "blackout_dates", "group", "capacity", "eligible", "show_names"})
GROUP_FIELDS = frozenset({"capacity", "eligible", "show_names"})
# Defensive implementation bounds, not founder-set limits. No joining is implemented in this slice.
GROUP_CAPACITY_MAX = 30
GROUP_ELIGIBLE_MAX = 200
BLACKOUTS_MAX = 100
DAYS_MAX = 60
LIMIT = 2000
LABEL = "Find a lesson time"
NOT_BOOKING = ("These are the trainer's published openings. Booking one directly is not available yet: "
               "send a lesson request, and the trainer confirms by booking it.")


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


async def trainer_blackouts(db, barn_id: str, trainer_ids: List[str]) -> Dict[str, Set[str]]:
    """A blackout on any of a trainer's active openings is that trainer's date, for every opening and request."""
    out: Dict[str, Set[str]] = {}
    query = {"barn_id": barn_id, "status": "active", "trainer_user_id": {"$in": trainer_ids},
             "blackout_dates.0": {"$exists": True}}
    if not _group_on():
        query["group"] = {"$ne": True}  # a disabled group never closes a private lesson day
    async for row in db[OPENINGS].find(query, {"_id": 0, "trainer_user_id": 1, "blackout_dates": 1}):
        out.setdefault(row["trainer_user_id"], set()).update(row.get("blackout_dates") or [])
    return out


def _blackouts(value: Any) -> List[str]:
    """Days the opening does not run: a hard stop that no request overrides (FF-15-R002)."""
    if not isinstance(value, list) or len(value) > BLACKOUTS_MAX:
        raise HTTPException(422, f"blackout_dates must be a list of at most {BLACKOUTS_MAX} dates.")
    return sorted({_date(v, "blackout_dates") for v in value})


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


def _group_on() -> bool:
    from core import training_features
    return (training_features.enabled(training_features.LESSONS)
            and training_features.enabled(training_features.GROUP_LESSONS))


def _group_input(body: Dict[str, Any], current: Optional[Dict[str, Any]] = None) -> bool:
    """An opening's kind is fixed at creation; group-only input never falls through as private input."""
    existing = current.get("group") is True if current is not None else False
    group = body.get("group", existing)
    if type(group) is not bool:
        raise HTTPException(422, "group must be true or false.")
    if current is not None and group != existing:
        raise HTTPException(422, "An opening cannot change between private and group.")
    if group:
        if not _group_on():
            raise HTTPException(422, "Group lesson openings are not available.")
        if "audience" in body:
            raise HTTPException(422, "A group's eligible list determines its audience.")
    elif GROUP_FIELDS.intersection(body):
        raise HTTPException(422, "capacity, eligible and show_names belong to a group opening only.")
    return group


async def _group_values(db, barn_id: str, body: Dict[str, Any], *, creating: bool = False) -> Dict[str, Any]:
    """Validate group terms, retaining only the named rider and optional start date in each entry."""
    values: Dict[str, Any] = {}
    if creating or "capacity" in body:
        values["capacity"] = _int(body.get("capacity"), "capacity", 2, GROUP_CAPACITY_MAX)
    if creating or "show_names" in body:
        names = body.get("show_names", True)
        if type(names) is not bool:
            raise HTTPException(422, "show_names must be true or false.")
        values["show_names"] = names
    if creating or "eligible" in body:
        entries = body.get("eligible", [])
        if not isinstance(entries, list) or len(entries) > GROUP_ELIGIBLE_MAX:
            raise HTTPException(422, f"eligible must list at most {GROUP_ELIGIBLE_MAX} different riders.")
        eligible, ids = [], set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) - {"rider_id", "starts_on"}:
                raise HTTPException(422, "Each eligible entry has only rider_id and an optional starts_on date.")
            rider_id = _te()._id(entry.get("rider_id"), "eligible.rider_id")
            if rider_id in ids:
                raise HTTPException(422, "eligible must not repeat a rider.")
            ids.add(rider_id)
            eligible.append({"rider_id": rider_id, "starts_on": _date(entry.get("starts_on"), "eligible.starts_on", required=False)})
        if ids and await _barn_riders(db, barn_id, sorted(ids)) != ids:
            raise HTTPException(422, "Every eligible rider must be a rider in this barn.")
        values["eligible"] = sorted(eligible, key=lambda entry: entry["rider_id"])
    return values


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


def _active_person(row) -> bool:
    # A found row counts as present even when it records none of these fields (absent means active):
    # ``bool(row)`` would wrongly fail an empty projection such as ``{}``.
    return row is not None and not row.get("disabled") and (row.get("account_status") or "active") == "active" \
        and (row.get("status") or "active") not in {"deleted", "suspended", "disabled", "inactive"}


TRAINER_FIELDS = {"_id": 0, "id": 1, "full_name": 1, "account_status": 1, "status": 1, "disabled": 1}


async def current_trainer(db, barn_id: str, trainer_user_id: Any) -> Optional[Dict[str, Any]]:
    """The trainer's row if they are a trainer at this barn now, at home or by a membership that hasn't ended."""
    from core.barn_members import member_rows  # call time: harnesses stub core modules
    rows = await member_rows(db, barn_id, {"trainer"}, [trainer_user_id], TRAINER_FIELDS)
    return rows[0] if rows else None


async def _trainer(db, user, trainer_user_id: Any) -> Dict[str, Any]:
    if _role(user) == "trainer":
        if trainer_user_id not in (None, user.get("id")):
            raise HTTPException(403, "A trainer publishes their own openings.")
        trainer_user_id = user.get("id")
    row = await current_trainer(db, resolve_barn_id(user), trainer_user_id)
    if not _active_person(row):
        raise HTTPException(422, "trainer_user_id must be a current trainer in this barn.")
    return row


def _holds(commitment: Dict[str, Any], day: str) -> bool:
    """A commitment holds ``day`` from its start until its end date (open-ended without one), whatever its status."""
    return commitment["starts_on"] <= day and (not commitment.get("ends_on") or day <= commitment["ends_on"])


def _view(row: Dict[str, Any], commitments: List[Dict[str, Any]]) -> Dict[str, Any]:
    keys = ("id", "version", "trainer_user_id", "trainer_name", "weekday", "start", "duration_min", "valid_from", "valid_to",
            "audience", "notice_hours", "horizon_days", "status", "updated_at")
    group = ({"group": True, **{key: row.get(key) for key in GROUP_FIELDS}}
             if row.get("group") is True and _group_on() else {})
    return {**{k: row.get(k) for k in keys}, **group, "blackout_dates": row.get("blackout_dates") or [],
            "commitments": [{k: c.get(k) for k in ("id", "version", "rider_id", "starts_on", "ends_on", "status")} for c in commitments]}


async def _indexes(db) -> None:
    await db[OPENINGS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="lesson_openings_create_once")
    await db[COMMITMENTS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="lesson_commitments_create_once")
    await db[COMMITMENTS].create_index([("barn_id", 1), ("opening_id", 1), ("ends_on", 1)], name="lesson_commitments_by_opening")


async def _opening(db, user, opening_id: str, session=None) -> Dict[str, Any]:
    row = await db[OPENINGS].find_one(barn_filter(user, {"id": _te()._id(opening_id, "opening_id")}), {"_id": 0}, session=session)
    if not row:
        raise HTTPException(404, "Opening not found")
    return row


async def _barn_today(db, barn_id: str) -> str:
    from core import barn_clock
    return _now().astimezone(await barn_clock.barn_zone(db, barn_id)).date().isoformat()


async def _holding(db, opening: Dict[str, Any], today: str, session=None) -> List[Dict[str, Any]]:
    """The commitments that still hold a week of this opening from ``today`` on."""
    return await db[COMMITMENTS].find({"barn_id": opening["barn_id"], "opening_id": opening["id"],
                                       "$or": [{"ends_on": None}, {"ends_on": {"$gte": today}}]},
                                      {"_id": 0}, session=session).sort([("starts_on", 1), ("id", 1)]).to_list(100)


async def _shown(db, opening):
    return _view(opening, await _holding(db, opening, await _barn_today(db, opening["barn_id"])))


async def _bump(db, opening: Dict[str, Any], user, session) -> None:
    """Move the opening's version with a commitment write, so an opening edit read before it is refused."""
    result = await db[OPENINGS].update_one({"id": opening["id"], "barn_id": opening["barn_id"], "version": opening["version"]},
                                           {"$inc": {"version": 1}, "$set": {"updated_at": _te()._now(), "updated_by_user_id": user.get("id")}},
                                           session=session)
    if result.modified_count != 1:
        raise _te()._changed("opening_changed", "This opening changed. Review it again.")


# ---------------------------------------------------------------- staff

async def create_opening(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    _require_staff(user)
    group = _group_input(body)
    await _indexes(db)
    request_id = te.request_id_of(body.get("request_id"))
    barn_id = resolve_barn_id(user)
    body_hash = te._digest(["create_opening", user.get("id"), body])
    prior = await db[OPENINGS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for something else.")
        return await _shown(db, prior)
    trainer = await _trainer(db, user, body.get("trainer_user_id"))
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
           "audience": {"kind": "group"} if group else await _audience(db, barn_id, body.get("audience")),
           "notice_hours": _int(body.get("notice_hours", 24), "notice_hours", 0, 24 * 30),
           "horizon_days": _int(body.get("horizon_days", 28), "horizon_days", 1, 365),
           "blackout_dates": _blackouts(body.get("blackout_dates", [])),
           "created_by_user_id": user.get("id"), "created_at": now, "updated_at": now,
           "create_request_id": request_id, "create_body_hash": body_hash, "request_log": []}
    if group:
        row.update({"group": True, **await _group_values(db, barn_id, body, creating=True)})
    from pymongo.errors import DuplicateKeyError
    try:
        if row["blackout_dates"]:
            # A newly published day off must meet the same trainer fence as a group join and a blackout edit.
            # Prepare only after every input has been checked; the visible opening and fence commit together.
            from core import schedule_fences
            trainer_fence = [("trainers", row["trainer_user_id"])]
            await schedule_fences.prepare_subject_fences(db, user, trainer_fence)

            async def publish_with_blackouts(session):
                saved = await db[OPENINGS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0}, session=session)
                if saved:
                    if saved.get("create_body_hash") != body_hash:
                        raise te._changed("request_id_reused", "This request id was already used for something else.")
                    return saved, False
                await schedule_fences.bump_subject_fences(db, user, trainer_fence, session)
                await db[OPENINGS].insert_one(dict(row), session=session)
                return row, True

            published, created = await te._transaction(db, publish_with_blackouts)
            if not created:
                return await _shown(db, published)  # a concurrent retry answers the winning row, never this attempt's id
        else:
            await db[OPENINGS].insert_one(dict(row))
    except DuplicateKeyError:
        winner = await db[OPENINGS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if not winner or winner.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for something else.") from None
        return await _shown(db, winner)
    return _view(row, [])


async def change_opening(db, user, opening_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    row = await _opening(db, user, opening_id)
    _require_keeper(user, row)
    group = _group_input(body, current=row)
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    unknown = sorted(set(body) - EDITABLE - {"request_id", "version"})
    if unknown:
        raise HTTPException(422, f"These fields cannot be changed here: {', '.join(unknown)}.")
    body_hash = te._digest(["change_opening", user.get("id"), body])
    if te._logged(row, request_id, body_hash):
        return await _shown(db, row)
    if version != row["version"]:
        raise te._changed("opening_changed", "This opening changed. Review it again.", await _shown(db, row))
    sets: Dict[str, Any] = await _group_values(db, row["barn_id"], body) if group else {}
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
    if "blackout_dates" in body:
        sets["blackout_dates"] = _blackouts(body["blackout_dates"])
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
    today = await _barn_today(db, row["barn_id"])
    # A later end, or none, lets the opening's running holds reach further, so it meets the trainer's shared fence as a new
    # hold does. It checks the opening's weeks, not each hold's, so a hold already ended can only make it refuse more often.
    lengthens = "valid_to" in sets and (not sets["valid_to"] or (row.get("valid_to") and sets["valid_to"] > row["valid_to"]))
    from core import schedule_fences
    trainer_fence = [("trainers", row["trainer_user_id"])]
    blackout_change = ("blackout_dates" in sets or (
        "status" in sets and bool(merged.get("blackout_dates"))
        and (row.get("status") == "active") != (merged.get("status") == "active")))
    if lengthens or blackout_change:
        await schedule_fences.prepare_subject_fences(db, user, trainer_fence)

    from core import lesson_group_vacancies as vacancies
    extra = 0
    if group and "capacity" in sets and vacancies.available():
        extra = sets["capacity"] - row["capacity"]
    if extra > 0:
        await vacancies.prepare_capacity_work(db)

    async def run(session):
        current = await _opening(db, user, opening_id, session=session)
        if current["version"] != row["version"]:
            raise te._changed("opening_changed", "This opening changed. Review it again.")
        # A join writes this opening too, so its booked-date checks and these edits cannot pass unseen.
        if current.get("group") is True:
            from core import lesson_group_bookings
            await lesson_group_bookings.check_opening_edit(db, user, current, merged, sets, today, session)
        if extra > 0:
            await vacancies.record_increase(db, merged, extra, today, request_id, session)
        if blackout_change:
            # A blackout on any opening blocks the trainer's day. Group joins bump this same trainer fence,
            # so one added or reactivated while a join is checking it forces a fresh blackout read.
            await schedule_fences.bump_subject_fences(db, user, trainer_fence, session)
        holding = await _holding(db, current, today, session=session)
        if holding and lengthens:
            await schedule_fences.bump_subject_fences(db, user, trainer_fence, session)
            if await _standing_elsewhere(db, merged, max(today, row.get("valid_to") or today), session=session):
                raise te._changed("opening_taken", "That time is no longer open.")
        if holding:
            # The offer window changes when unheld weeks appear. It cannot move a held week.
            offer_window_only = sets.keys() <= {"notice_hours", "horizon_days"}
            refused = (any(k in sets for k in FIXED) or sets.get("status") == "archived"
                       or any(not _includes(merged["audience"], c["rider_id"]) for c in holding)
                       or any(merged["valid_from"] > c["starts_on"] for c in holding)
                       or (not offer_window_only and merged.get("valid_to")
                           and any(not c.get("ends_on") or merged["valid_to"] < c["ends_on"] for c in holding)))
            if refused:
                raise te._changed("opening_has_commitments", "A rider holds weeks of this opening. End their standing commitment first.",
                                  _view(current, holding))
        update = {"$set": {**sets, "updated_at": te._now(), "updated_by_user_id": user.get("id")}, "$inc": {"version": 1},
                  "$push": te._push_log(te._log_entry(request_id, "change_opening", user, body_hash))}
        result = await db[OPENINGS].update_one({"id": row["id"], "barn_id": row["barn_id"], "version": row["version"]}, update, session=session)
        if result.modified_count != 1:
            raise te._changed("opening_changed", "This opening changed. Review it again.")
    await te._transaction(db, run)
    return await _shown(db, await _opening(db, user, opening_id))


STANDING_WEEKS = 53  # a year of this hold's weeks, so a hold elsewhere starting later, or a clock change in either zone, is seen


async def _standing_elsewhere(db, opening: Dict[str, Any], starts_on: str, session=None) -> bool:
    """Whether another barn holds this trainer at this time in any week of this hold's next year, up to the opening's own
    last date. A lesson there doesn't stop a standing hold, as one here doesn't: it clashes on one date, which the offer sees."""
    from core import barn_clock, trainer_elsewhere
    zone = await barn_clock.barn_zone(db, opening["barn_id"])
    hours, minutes = (int(part) for part in opening["start"].split(":"))
    on = date.fromisoformat(starts_on)
    on += timedelta(days=(opening["weekday"] - on.weekday()) % 7)
    weeks = [on + timedelta(weeks=week) for week in range(STANDING_WEEKS)]
    weeks = [day for day in weeks if not opening.get("valid_to") or day.isoformat() <= opening["valid_to"]]
    if not weeks:
        return False
    starts = [datetime.combine(day, time(hours, minutes), tzinfo=zone).astimezone(timezone.utc) for day in weeks]
    away = await trainer_elsewhere.read(db, [opening["trainer_user_id"]], opening["barn_id"],
                                        *trainer_elsewhere.days_around(starts[0], starts[-1]), session=session, lessons=False)
    return any(trainer_elsewhere.busy(away, opening["trainer_user_id"], start, start + timedelta(minutes=opening["duration_min"]), ())
               for start in starts)


async def commit(db, user, opening_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Hold a rider in this opening every week from ``starts_on``."""
    te = _te()
    await _indexes(db)
    opening = await _opening(db, user, opening_id)
    _require_keeper(user, opening)
    if opening.get("group") is True:
        raise HTTPException(422, "A group is joined one date at a time, not with a standing commitment.")
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["commit", opening["id"], user.get("id"), body])
    prior = await db[COMMITMENTS].find_one({"barn_id": opening["barn_id"], "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for something else.")
        return await _shown(db, opening)
    rider_id = body.get("rider_id")
    if not isinstance(rider_id, str) or not await _barn_riders(db, opening["barn_id"], [rider_id]):
        raise HTTPException(422, "rider_id must be a rider in this barn.")
    starts_on = _date(body.get("starts_on"), "starts_on")
    today = await _barn_today(db, opening["barn_id"])
    if starts_on < today:
        raise HTTPException(422, "starts_on cannot be in the past.")
    from core import schedule_fences
    trainer_fence = [("trainers", opening["trainer_user_id"])]  # shared by every barn, so a hold or booking elsewhere meets this one
    await schedule_fences.prepare_subject_fences(db, user, trainer_fence)
    now = te._now()
    row = {"id": te._new("lsc"), "barn_id": opening["barn_id"], "opening_id": opening["id"], "rider_id": rider_id, "version": 1,
           "status": "active", "starts_on": starts_on, "ends_on": None, "created_by_user_id": user.get("id"),
           "created_at": now, "updated_at": now, "create_request_id": request_id, "create_body_hash": body_hash, "request_log": []}

    async def run(session):
        # A racing identical retry may have won between our first look and this attempt: replay it.
        won = await db[COMMITMENTS].find_one({"barn_id": opening["barn_id"], "create_request_id": request_id}, {"_id": 0}, session=session)
        if won:
            if won.get("create_body_hash") != body_hash:
                raise te._changed("request_id_reused", "This request id was already used for something else.")
            return
        current = await _opening(db, user, opening_id, session=session)
        if current["status"] != "active":
            raise te._changed("opening_archived", "This opening is archived.")
        if not _includes(current["audience"], rider_id):
            raise HTTPException(422, "This rider is not in the opening's audience.")
        if starts_on < current["valid_from"] or (current.get("valid_to") and starts_on > current["valid_to"]):
            raise HTTPException(422, "starts_on must fall within the opening's dates.")
        # Any commitment still holding a week from this start on keeps the opening taken.
        if any(not c.get("ends_on") or c["ends_on"] >= starts_on for c in await _holding(db, current, today, session=session)):
            raise te._changed("opening_taken", "Another rider holds weeks of this opening from that date.")
        await schedule_fences.bump_subject_fences(db, user, trainer_fence, session)
        if await _standing_elsewhere(db, current, starts_on, session=session):
            raise te._changed("opening_taken", "That time is no longer open.")
        await _bump(db, current, user, session)
        await db[COMMITMENTS].insert_one(dict(row), session=session)
    from pymongo.errors import DuplicateKeyError
    try:
        await te._transaction(db, run)
    except DuplicateKeyError:  # a racing identical retry won
        winner = await db[COMMITMENTS].find_one({"barn_id": opening["barn_id"], "create_request_id": request_id}, {"_id": 0})
        if not winner or winner.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for something else.") from None
    return await _shown(db, await _opening(db, user, opening_id))


async def end_commitment(db, user, commitment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Record the last week a standing commitment holds; its history stays."""
    te = _te()
    row = await db[COMMITMENTS].find_one(barn_filter(user, {"id": te._id(commitment_id, "commitment_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Commitment not found")
    opening = await _opening(db, user, row["opening_id"])
    _require_keeper(user, opening)
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["end_commitment", body])
    if te._logged(row, request_id, body_hash):
        return await _shown(db, opening)
    if te._version(body) != row["version"]:
        raise te._changed("commitment_changed", "This commitment changed. Review it again.")
    if row["status"] != "active":
        raise te._changed("commitment_ended", "This commitment has already ended.")
    ends_on = _date(body.get("ends_on"), "ends_on")
    if ends_on < row["starts_on"]:
        raise HTTPException(422, "ends_on cannot be before the commitment starts.")

    async def run(session):
        await _bump(db, await _opening(db, user, row["opening_id"], session=session), user, session)
        result = await db[COMMITMENTS].update_one(
            {"id": row["id"], "barn_id": row["barn_id"], "version": row["version"]},
            {"$set": {"status": "ended", "ends_on": ends_on, "ended_by_user_id": user.get("id"), "updated_at": te._now()},
             "$inc": {"version": 1}, "$push": te._push_log(te._log_entry(request_id, "end_commitment", user, body_hash))},
            session=session)
        if result.modified_count != 1:
            raise te._changed("commitment_changed", "This commitment changed. Review it again.")
    await te._transaction(db, run)
    return await _shown(db, await _opening(db, user, row["opening_id"]))


async def staff_list(db, user) -> Dict[str, Any]:
    _require_staff(user)
    query = barn_filter(user, {"status": "active"})
    group_enabled = _group_on()
    if not group_enabled:
        query["group"] = {"$ne": True}
    if _role(user) not in MANAGEMENT_ROLES:
        query["trainer_user_id"] = user.get("id")
    rows = await db[OPENINGS].find(query, {"_id": 0}).sort([("weekday", 1), ("start", 1), ("id", 1)]).to_list(500)
    today = await _barn_today(db, resolve_barn_id(user))
    holding = await db[COMMITMENTS].find(barn_filter(user, {"opening_id": {"$in": [r["id"] for r in rows]},
                                                            "$or": [{"ends_on": None}, {"ends_on": {"$gte": today}}]}),
                                         {"_id": 0}).sort([("starts_on", 1), ("id", 1)]).to_list(LIMIT)
    by_opening: Dict[str, List[Dict[str, Any]]] = {}
    for c in holding:
        by_opening.setdefault(c["opening_id"], []).append(c)
    result = {"openings": [_view(r, by_opening.get(r["id"], [])) for r in rows]}
    if group_enabled:
        result["group_lessons_enabled"] = True
    return result


# ---------------------------------------------------------------- families: Find a lesson time

def _instant(value: Any, zone) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=zone)).astimezone(timezone.utc)


async def find(db, user, days: Any = 14) -> Dict[str, Any]:
    from core import barn_clock
    from core.own_lessons import visible_riders
    days = _int(days, "days", 1, DAYS_MAX)
    riders = await visible_riders(db, user)
    barn_id = resolve_barn_id(user)
    zone = await barn_clock.barn_zone(db, barn_id)
    now = _now()
    window_end = now + timedelta(days=days)
    today = now.astimezone(zone).date().isoformat()
    mine = {r["id"] for r in riders}
    from core.lesson_booking_requests import riders_they_may_ask_for
    may_ask = await riders_they_may_ask_for(db, user, sorted(mine))
    # Groups have their own family discovery: exclude them before the cap, so they cannot displace a private time.
    openings = await db[OPENINGS].find({"barn_id": barn_id, "status": "active", "group": {"$ne": True}}, {"_id": 0}).sort(
        [("weekday", 1), ("start", 1), ("id", 1)]).to_list(500)
    openings = [o for o in openings if any(_includes(o.get("audience") or {}, rid) for rid in mine)]
    trainer_ids = sorted({o["trainer_user_id"] for o in openings})
    from core.barn_members import member_rows  # call time: harnesses stub core modules
    current_trainers = {u["id"] for u in await member_rows(db, barn_id, {"trainer"}, trainer_ids, TRAINER_FIELDS) if _active_person(u)}
    openings = [o for o in openings if o["trainer_user_id"] in current_trainers]
    blocked_days = await trainer_blackouts(db, barn_id, sorted(current_trainers))
    held: Dict[str, List[Dict[str, Any]]] = {}
    for c in await db[COMMITMENTS].find({"barn_id": barn_id, "opening_id": {"$in": [o["id"] for o in openings]},
                                         "$or": [{"ends_on": None}, {"ends_on": {"$gte": today}}]}, {"_id": 0}).to_list(LIMIT):
        held.setdefault(c["opening_id"], []).append(c)
    # The trainers' lessons in the window, by barn-local day. A lesson whose time cannot be read blocks its day.
    first_day = (now.astimezone(zone) - timedelta(days=1)).date().isoformat()
    last_day = (window_end.astimezone(zone) + timedelta(days=2)).date().isoformat()
    busy: Dict[tuple, List[tuple]] = {}
    blocked: Set[tuple] = set()
    async for lesson in db.lessons.find({"barn_id": barn_id, "deleted_at": {"$exists": False},
                                         "start_time": {"$gte": first_day, "$lt": last_day},
                                         "$or": [{"trainer_id": {"$in": trainer_ids}}, {"substitute_trainer_id": {"$in": trainer_ids}}]},
                                        {"_id": 0, "start_time": 1, "duration_min": 1, "trainer_id": 1, "substitute_trainer_id": 1,
                                         "cancelled": 1, "status": 1}).sort([("start_time", 1)]):
        if lesson.get("cancelled") or lesson.get("status") == "cancelled":
            continue
        teacher = lesson.get("substitute_trainer_id") or lesson.get("trainer_id")
        start = _instant(lesson.get("start_time"), zone)
        if not start:
            blocked.add((teacher, str(lesson.get("start_time"))[:10]))
            continue
        length = lesson.get("duration_min") if type(lesson.get("duration_min")) is int and lesson["duration_min"] > 0 else 60
        span = (start, start + timedelta(minutes=length))
        # Filed under every barn-local day it touches, so an overlap across midnight is still seen.
        for local_day in {start.astimezone(zone).date(), (span[1] - timedelta(microseconds=1)).astimezone(zone).date()}:
            busy.setdefault((teacher, local_day.isoformat()), []).append(span)
    from core import trainer_elsewhere  # a trainer teaching at another barn is busy here too; it names nothing of that barn
    away = await trainer_elsewhere.read(db, trainer_ids, barn_id, *trainer_elsewhere.days_around(now, window_end))
    times = []
    for opening in openings:
        earliest = now + timedelta(hours=opening.get("notice_hours") or 0)
        latest = min(now + timedelta(days=opening.get("horizon_days") or 1), window_end)
        audience = [rid for rid in may_ask if _includes(opening["audience"], rid)]
        hh, mm = (int(x) for x in opening["start"].split(":"))
        day = now.astimezone(zone).date()
        day += timedelta(days=(opening["weekday"] - day.weekday()) % 7)  # the first matching weekday, then weekly
        while day <= window_end.astimezone(zone).date():
            iso = day.isoformat()
            if opening["valid_from"] <= iso and (not opening.get("valid_to") or iso <= opening["valid_to"]) \
                    and iso not in blocked_days.get(opening["trainer_user_id"], set()):
                # Barn wall time to UTC, so a DST change moves the instant, not the arithmetic.
                start = datetime.combine(day, time(hh, mm), tzinfo=zone).astimezone(timezone.utc)
                end = start + timedelta(minutes=opening["duration_min"])
                last_iso = (end - timedelta(microseconds=1)).astimezone(zone).date().isoformat()
                holders = [c for c in held.get(opening["id"], []) if _holds(c, iso)]
                own = [c["rider_id"] for c in holders if c["rider_id"] in mine]
                entry = {"opening_id": opening["id"], "trainer_name": opening.get("trainer_name"), "date": iso,
                         "start_time": start.astimezone(zone).isoformat(), "duration_min": opening["duration_min"]}
                if own:
                    if now <= start <= window_end:  # their own held time: notice and horizon never hide it
                        times.append({**entry, "standing_for_rider_id": own[0], "for_rider_ids": own})
                elif (audience and earliest <= start <= latest and not holders and (opening["trainer_user_id"], iso) not in blocked
                      and not any(s < end and start < e for key in {iso, last_iso}
                                  for s, e in busy.get((opening["trainer_user_id"], key), []))
                      and not trainer_elsewhere.busy(away, opening["trainer_user_id"], start, end, {iso, last_iso})):
                    times.append({**entry, "standing_for_rider_id": None, "for_rider_ids": audience})
            day += timedelta(days=7)
    times.sort(key=lambda t: (t["start_time"], t["opening_id"]))
    return {"label": LABEL, "times": times, "days": days, "barn_timezone": getattr(zone, "key", None), "booking": "not_available",
            "note": NOT_BOOKING}


async def occurrence(db, opening: Dict[str, Any], day: str) -> Dict[str, Any]:
    """One date of an opening: its instants, whether it runs, who holds it and whether the trainer is busy."""
    from core import barn_clock
    zone = await barn_clock.barn_zone(db, opening["barn_id"])
    try:
        on = date.fromisoformat(day)
    except (TypeError, ValueError):
        raise HTTPException(422, "date must be a date (YYYY-MM-DD).") from None
    if not date(1, 1, 3) <= on <= date(9999, 12, 28):
        raise HTTPException(422, "date is out of range.")
    runs = (on.weekday() == opening["weekday"] and opening["valid_from"] <= day
            and (not opening.get("valid_to") or day <= opening["valid_to"]))
    hh, mm = (int(x) for x in opening["start"].split(":"))
    start = datetime.combine(on, time(hh, mm), tzinfo=zone).astimezone(timezone.utc)
    end = start + timedelta(minutes=opening["duration_min"])
    holders = [c for c in await db[COMMITMENTS].find({"barn_id": opening["barn_id"], "opening_id": opening["id"],
                                                      "$or": [{"ends_on": None}, {"ends_on": {"$gte": day}}]}, {"_id": 0}).to_list(100)
               if _holds(c, day)]
    first, last = (on - timedelta(days=1)).isoformat(), (on + timedelta(days=2)).isoformat()
    busy = False
    async for lesson in db.lessons.find({"barn_id": opening["barn_id"], "deleted_at": {"$exists": False},
                                         "start_time": {"$gte": first, "$lt": last},
                                         "$or": [{"trainer_id": opening["trainer_user_id"]}, {"substitute_trainer_id": opening["trainer_user_id"]}]},
                                        {"_id": 0, "start_time": 1, "duration_min": 1, "trainer_id": 1, "substitute_trainer_id": 1,
                                         "cancelled": 1, "status": 1}):
        if lesson.get("cancelled") or lesson.get("status") == "cancelled":
            continue
        if (lesson.get("substitute_trainer_id") or lesson.get("trainer_id")) != opening["trainer_user_id"]:
            continue
        at = _instant(lesson.get("start_time"), zone)
        if not at:
            busy = busy or str(lesson.get("start_time"))[:10] == day
            continue
        length = lesson.get("duration_min") if type(lesson.get("duration_min")) is int and lesson["duration_min"] > 0 else 60
        busy = busy or (at < end and start < at + timedelta(minutes=length))
    from core import trainer_elsewhere  # a trainer teaching at another barn is busy here too; it names nothing of that barn
    away = await trainer_elsewhere.read(db, [opening["trainer_user_id"]], opening["barn_id"], *trainer_elsewhere.days_around(start, end))
    days = {day, (end - timedelta(microseconds=1)).astimezone(zone).date().isoformat()}
    busy = busy or trainer_elsewhere.busy(away, opening["trainer_user_id"], start, end, days)
    blackout = day in (await trainer_blackouts(db, opening["barn_id"], [opening["trainer_user_id"]])).get(opening["trainer_user_id"], set())
    return {"runs": runs, "blackout": blackout, "start": start, "end": end,
            "holders": holders, "trainer_busy": busy, "zone": zone}
