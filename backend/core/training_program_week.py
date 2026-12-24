"""Recorded program work, lessons and training logs for one horse's barn-local week.

Direct owners see owner-readable summaries. Currently assigned program trainers see
their own and covered sessions in detail and other sessions only as present, within
their assignment dates. A busy day is flagged for a person to review.

FF-13-R002 C2: a ride its rider added from their own device (FF-48-R005's ride entries)
shows on a day a program runs for the horse, to a week reader who may also read the
horse's training log, and only when the app asks for rides (``rides=shown``). It shows
as "a ride" with its length: never its rider, as on the training log. It is never a
training session and never counted toward an allowance; it counts only toward a
day's flag for a person to review.

FF-13-R002 C3 (ruled 24 Dec 2026), for an app that shows planned days off (``days_off=shown``):
a minor owner's verified guardian reads the week as the owner does, by turnout's owner-side
rule (core/turnout_approvals); barn management of the horse's own barn reads all seven days,
its own sessions as their trainer and every other session only as "another trainer's session",
to plan and remove days off there. An app that asks for no days off gets the week as before.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict

from fastapi import HTTPException

from core import training_program_work as work

LIMITS = [
    "Only recorded sessions appear; anything not entered in EquineSync is missing.",
    "Owner rides are not recorded in EquineSync, so they are not shown.",
    "Days off and turnout are not recorded here yet.",
    "A flagged day is for a person to review. EquineSync makes no workload or clearance judgement.",
]
# FF-13-R002 C2: the second line, as true for each reader while rider-added rides are on (AI_FEATURES=rider_health).
RIDES_SHOWN = "A ride shows here only if its rider added it from their own device, on a day the program runs."
RIDES_NOT_FOR_THIS_READER = "Rides that riders add show only to the horse's people, its own trainer and barn managers."
RIDES_NOT_IN_THIS_APP = "Rides that riders add are not shown in this version of the app."
# FF-13-R002 C3: the third line, true for each app. An app that shows planned days off asks for them (days_off=shown).
DAYS_OFF_SHOWN = "Days off show here with who planned them. Turnout is not recorded here."
DAYS_OFF_NOT_IN_THIS_APP = "Days off planned for this horse are not shown in this version of the app. Turnout is not recorded here."
DAY_OFF_CLASH = "A day off is planned and a session is recorded for this day; a person should check it."
RIDE_FIELDS = {"_id": 0, "id": 1, "horse_id": 1, "ride_date": 1, "duration_seconds": 1}

_LESSON_OWNER_VISIBILITY = ("owner_visible", "shared_with_owner")


def _local_day(value: Any, zone) -> str:
    if not isinstance(value, str) or len(value) < 10:
        return ""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[:10]
    return moment.astimezone(zone).date().isoformat() if moment.tzinfo else value[:10]


def _live(row: Dict[str, Any]) -> bool:
    return not (row.get("cancelled") or row.get("status") == "cancelled" or row.get("deleted_at"))


async def _assigned_days(db, horse, trainer_id, today, days):
    """Keep the intervals behind lead_trainers' current-enrollment rule for this horse."""
    from core import training_programs as tp

    query = {
        "barn_id": horse["barn_id"], "horse_id": horse["id"], "trainer_user_id": trainer_id,
        "effective_from": {"$lte": today},
        "$and": [
            {"$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
            {"$or": [{"effective_to": None}, {"effective_to": {"$gte": today}}]},
        ],
    }
    assigned = set()
    async for row in db[tp.ENROLLMENTS].find(query, {"_id": 0, "effective_from": 1, "effective_to": 1}):
        try:
            start = date.fromisoformat(row["effective_from"]).isoformat()
            end = date.fromisoformat(row["effective_to"]).isoformat() if row.get("effective_to") is not None else None
        except (KeyError, TypeError, ValueError):
            continue
        if start <= today and (end is None or today <= end):
            assigned.update(day for day in days if start <= day and (end is None or day <= end))
    return assigned


def _session_fields(*fields):
    return dict.fromkeys(("id", "trainer_user_id", "substitute_trainer_id", "trainer_id", *fields), 1) | {"_id": 0}


async def _program_days(db, horse, days):
    """The days of ``days`` inside an accepted program enrollment for this horse (any trainer), by the enrollment's own
    dates, with the same states ``_assigned_days`` reads."""
    from core import training_programs as tp

    query = {
        "barn_id": horse["barn_id"], "horse_id": horse["id"], "effective_from": {"$lte": days[-1]},
        "$and": [
            {"$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
            {"$or": [{"effective_to": None}, {"effective_to": {"$gte": days[0]}}]},
        ],
    }
    running = set()
    async for row in db[tp.ENROLLMENTS].find(query, {"_id": 0, "effective_from": 1, "effective_to": 1}).limit(200):
        try:
            start = date.fromisoformat(row["effective_from"]).isoformat()
            end = date.fromisoformat(row["effective_to"]).isoformat() if row.get("effective_to") is not None else None
        except (KeyError, TypeError, ValueError):
            continue
        running.update(day for day in days if start <= day and (end is None or day <= end))
    return running


async def _rides(db, horse, days):
    """The rider-added rides on these days, or None, for a reader the training log admits. Which entries stand is the
    training log's own rule (``on_log``: not removed by the rider, not a deleted account's)."""
    from core import rider_ride_entries as entries

    running = await _program_days(db, horse, days)
    ride_days = [day for day in days if day in running]
    if not ride_days:
        return None
    where = await entries.on_log(db, horse["barn_id"], horse["id"])
    where["ride_date"] = {"$in": ride_days}
    return db[entries.COLLECTION].find(where, RIDE_FIELDS).sort([("ride_date", 1), ("added_at", 1), ("id", 1)])


def _ride(row, horse_id, visible_days, presence_days=frozenset()):
    """A ride as any reader sees it: its day and length. Never its rider, a reading or the ride it came from. On a day
    read only as present (barn management, C3) it is a ride and nothing more: no length, no id."""
    day = row.get("ride_date")
    if row.get("horse_id") != horse_id or not isinstance(day, str) or day not in visible_days:
        return None
    if day in presence_days:
        return day, {"kind": "ride_entry", "duration_min": None, "counts_toward_review": True}
    seconds = row.get("duration_seconds")
    minutes = max(1, int((seconds + 30) // 60)) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) \
        and seconds > 0 else None
    return day, {"kind": "ride_entry", "id": row.get("id"), "duration_min": minutes, "counts_toward_review": True}


def _sources(db, horse, days, owner_only, rides=None):
    """Sorted candidate cursors. Each cap applies to this source's visible sessions."""
    barn_id, horse_id = horse["barn_id"], horse["id"]
    work_query = {"barn_id": barn_id, "horse_id": horse_id, "date": {"$in": days}}
    yield "program_work", 200, db[work.WORK].find(
        work_query, _session_fields("horse_id", "date", "slot", "planned_category", "state")
    ).sort([("date", 1), ("slot", 1), ("id", 1)])

    # A timestamp written with an explicit offset can be up to two calendar dates away
    # from its barn-local date. The exact day is checked after conversion.
    window = {"$gte": (date.fromisoformat(days[0]) - timedelta(days=2)).isoformat(),
              "$lt": (date.fromisoformat(days[-1]) + timedelta(days=3)).isoformat()}
    uses = [{"horse_id": horse_id}, {"substitute_horse_id": horse_id}]
    lesson_query = {"barn_id": barn_id, "start_time": window, "$or": [*uses, {"actual_horse_id": horse_id}]}
    log_query = {"barn_id": barn_id, "date": window, "$or": uses}
    if owner_only:
        lesson_query["$and"] = [{"$or": [{"owner_visible": True}, {"visibility": {"$in": _LESSON_OWNER_VISIBILITY}}]}]
        log_query["owner_visible"] = True

    common = ("horse_id", "substitute_horse_id", "trainer_name", "substitute_trainer_name",
              "owner_visible", "cancelled", "status", "deleted_at")
    yield "lesson", 500, db.lessons.find(
        lesson_query, _session_fields(*common, "actual_horse_id", "start_time", "duration_min", "attendance", "visibility")
    ).sort([("start_time", 1), ("id", 1)])
    yield "training_log", 200, db.training.find(
        log_query, _session_fields(*common, "date", "discipline")
    ).sort([("date", 1), ("id", 1)])
    if rides is not None:
        yield "ride_entry", 200, rides


def _session(kind, row, horse_id, zone, visible_days, assigned_days, owner, detail_trainers, presence_days=frozenset(),
             reader_id=None):
    """Project one eligible session, masking other trainers after applying independent ownership. On a day read only
    as present (barn management, C3) the reader's own session reads as theirs and any other as another trainer's."""
    effective_horse = row.get("horse_id")
    entry = {"kind": kind, "id": row.get("id")}
    if kind == "program_work":
        day = row.get("date")
        owner_shared = True
        counts = row.get("state") != work.EXCEPTION
        entry.update(slot=row.get("slot"), planned=row.get("planned_category"), state=row.get("state"))
    else:
        if not _live(row):
            return None
        effective_horse = row.get("substitute_horse_id") or effective_horse
        entry["trainer_name"] = row.get("substitute_trainer_name") or row.get("trainer_name")
        if kind == "lesson":
            effective_horse = row.get("actual_horse_id") or effective_horse
            day = _local_day(row.get("start_time"), zone)
            owner_shared = row.get("owner_visible") is True or row.get("visibility") in _LESSON_OWNER_VISIBILITY
            counts = row.get("attendance") not in ("no_show", "late_cancel")
            entry.update(start_time=row.get("start_time"), duration_min=row.get("duration_min"),
                         actual_recorded=bool(row.get("actual_horse_id")))
        else:
            day = _local_day(row.get("date"), zone)
            # Mongo equality also matches [true]. Publication requires the scalar Boolean.
            owner_shared = row.get("owner_visible") is True
            counts = True
            entry["discipline"] = row.get("discipline")

    if effective_horse != horse_id or not isinstance(day, str) or day not in visible_days:
        return None
    assigned = day in assigned_days
    trainer = row.get("trainer_user_id") or row.get("substitute_trainer_id") or row.get("trainer_id")
    present_only = day in presence_days
    trainer_detail = isinstance(trainer, str) and (
        (assigned and trainer in detail_trainers) or (present_only and trainer == reader_id))
    if trainer_detail:
        if kind == "lesson":
            entry["attendance"] = row.get("attendance")
        elif kind == "program_work" and not assigned:
            # C3: barn management's own program work on a day outside its enrollment (ending one early leaves its later
            # work) reads as its own, with no id, so it opens no work record: management has no session actions here.
            del entry["id"]
    elif owner and owner_shared:
        # These are scalar summary fields. Never serialize nested source data through a legacy value.
        entry = {key: value if isinstance(value, (str, int, float)) else None for key, value in entry.items()}
    elif assigned or present_only:
        entry = {"kind": "other_trainer_session"}
    else:
        return None
    entry["counts_toward_review"] = counts
    return day, entry


async def _horse_reader(db, user, horse_id: str, *, days_off_shown: bool = False) -> Dict[str, Any]:
    """The horse and who this person is on its week: the week's own checks, in its order, before any day is read.
    ``owner`` is whether they read it as the owner does (in their own right, or as a minor owner's guardian)."""
    from core import barn_clock, barn_members, barn_scope, horse_ledger_grants
    from core import training_programs as tp
    from core.tenancy import barn_filter, find_barn_doc

    if not isinstance(horse_id, str) or not horse_id or len(horse_id) > 100:
        raise HTTPException(422, "horse_id is required.")

    horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}),
                                     {"_id": 0, "id": 1, "name": 1, "barn_id": 1, "trainer_id": 1, "trainer_user_id": 1,
                                      **horse_ledger_grants.FENCE_FIELDS})
    if not horse or await horse_ledger_grants.removed_from_horse(db, user, horse):
        raise HTTPException(404, "Horse not found")
    uid = user["id"]
    members = await barn_members.members(db, horse["barn_id"], barn_members.ANY_ROLE, only=[uid])
    if uid not in members:
        raise HTTPException(404, "Horse not found")
    owner = await horse_ledger_grants.owns_in_own_right(db, user, horse)
    role = members[uid]
    # FF-13-R002 C3 (ruled 24 Dec 2026), only for an app that shows days off: the guardian by turnout's own owner-side
    # rule (never a copy of it), and management of this barn by its member role (a delegation makes nobody management).
    guardian = management = False
    if days_off_shown and not owner:
        from core import turnout_approvals
        guardian = await turnout_approvals.acting_owner_side(db, user, horse, horse["barn_id"])
        management = not guardian and role in barn_scope.BARN_MANAGEMENT_ROLES
    if not (owner or guardian or management) and role not in tp.TRAINER_ROLES:
        raise HTTPException(404, "Horse not found")
    # Use one zone for both enrollment currency and every record's date. Like tp._today,
    # allow the configured default for a missing setting, but fail closed on a failed read.
    try:
        barn = await find_barn_doc(db, horse["barn_id"], {"timezone": 1}) or {}
    except Exception:
        raise HTTPException(503, {"code": "barn_date_unavailable",
                                  "message": "The barn's date can't be read right now. Try again in a moment."}) from None
    zone = barn_clock.zone_for(barn.get("timezone"))
    return {"horse": horse, "role": role, "owner": owner or guardian, "guardian": guardian, "management": management,
            "zone": zone, "today": tp._utc_now().astimezone(zone).date()}


async def reader(db, user, horse_id: str, days) -> Dict[str, Any]:
    """FF-13-R002 C3: the week's reader rule for these days, as week() applies it. ``today`` is an ISO date here."""
    from core import training_programs as tp

    who = await _horse_reader(db, user, horse_id, days_off_shown=True)   # a day off is planned from a screen that shows them
    today = who["today"].isoformat()
    assigned_days = set()
    if who["role"] in tp.TRAINER_ROLES:
        assigned_days = await _assigned_days(db, who["horse"], user["id"], today, list(days))
    return {**who, "today": today, "assigned_days": assigned_days,
            "visible_days": [day for day in days if who["owner"] or who["management"] or day in assigned_days]}


async def week(db, user, horse_id: str, week_of: str | None = None, *, rides_shown: bool = False,
               days_off_shown: bool = False) -> Dict[str, Any]:
    from core import barn_grants, rider_health, rider_ride_entries
    from core import training_days_off as days_off
    from core import training_programs as tp

    try:
        monday = date.fromisoformat(week_of) if isinstance(week_of, str) else None
    except ValueError:
        monday = None
    if week_of is not None and (monday is None or monday.weekday() != 0):
        raise HTTPException(422, "week_of must be a Monday (YYYY-MM-DD).")
    who = await _horse_reader(db, user, horse_id, days_off_shown=days_off_shown)
    horse, owner, zone, today, uid = who["horse"], who["owner"], who["zone"], who["today"], user["id"]
    if monday is None:
        monday = today - timedelta(days=today.weekday())
    days = [(monday + timedelta(days=i)).isoformat() for i in range(7)]
    assigned_days = set()
    if who["role"] in tp.TRAINER_ROLES:
        assigned_days = await _assigned_days(db, horse, uid, today.isoformat(), days)
    visible_days = [day for day in days if owner or who["management"] or day in assigned_days]
    if not visible_days:
        raise HTTPException(404, "Horse not found")
    # C3: barn management reads its own program days as their trainer, and every other day only as present.
    presence_days = frozenset(day for day in visible_days if day not in assigned_days) if who["management"] else frozenset()

    detail_trainers = {uid}
    if assigned_days:
        detail_trainers.update(await barn_grants.cover_grantor_ids(db, {**user, "role": who["role"]}))
    limits = list(LIMITS)
    limits[2] = DAYS_OFF_SHOWN if days_off_shown else DAYS_OFF_NOT_IN_THIS_APP
    rides = None
    if rider_health.enabled():
        # Who reads a rider-added ride is the training log's rule, on top of the week's own.
        if not rides_shown:
            limits[1] = RIDES_NOT_IN_THIS_APP
        elif await rider_ride_entries.may_read_horse_log(db, user, horse):
            limits[1] = RIDES_SHOWN
            rides = await _rides(db, horse, visible_days)
        else:
            limits[1] = RIDES_NOT_FOR_THIS_READER
    by_day = {day: [] for day in visible_days}
    truncated = False
    for kind, limit, rows in _sources(db, horse, visible_days, owner_only=owner and not assigned_days, rides=rides):
        count = 0
        try:
            async for row in rows:
                session = _ride(row, horse_id, visible_days, presence_days) if kind == "ride_entry" else \
                    _session(kind, row, horse_id, zone, visible_days, assigned_days, owner, detail_trainers, presence_days, uid)
                if session is None:
                    continue
                if count == limit:
                    truncated = True
                    break
                day, entry = session
                by_day[day].append(entry)
                count += 1
        finally:
            await rows.close()

    out_days = [{"date": day, "sessions": sessions,
                 "review": "More than one session is recorded for this day; a person should check it."
                 if sum(1 for entry in sessions if entry["counts_toward_review"]) > 1 else None}
                for day, sessions in by_day.items()]
    if days_off_shown:
        # FF-13-R002 C3: each day's planned day off and whether this reader may plan one. A clash is flagged, never blocked.
        planned = await days_off.live_on(db, horse, visible_days)
        named = await days_off.names(db, planned.values())
        who = {**who, "today": today.isoformat(), "assigned_days": assigned_days}
        owner_side = await days_off.acting_owner(db, user, who)
        for entry in out_days:
            row = planned.get(entry["date"])
            planner = days_off.side(who, owner_side, entry["date"])
            entry["day_off"] = days_off.view(row, named, may_remove=days_off.may_remove(
                user, who, row, who["today"], planner)) if row else None
            entry["may_plan_day_off"] = row is None and planner is not None and entry["date"] >= who["today"]
            if days_off.clash(row, entry["sessions"]):
                entry["review"] = DAY_OFF_CLASH
    return {"horse": {"id": horse["id"], "name": horse.get("name")}, "week_of": days[0], "barn_timezone": str(zone),
            "days": out_days, "truncated": truncated, "limits": limits}
