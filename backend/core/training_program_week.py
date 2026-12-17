"""Recorded program work, lessons and training logs for one horse's barn-local week.

Direct owners see owner-readable summaries. Currently assigned program trainers see
their own and covered sessions in detail and other sessions only as present, within
their assignment dates. A busy day is flagged for a person to review.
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


def _sources(db, horse, days, owner_only):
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


def _session(kind, row, horse_id, zone, visible_days, assigned_days, owner, detail_trainers):
    """Project one eligible session, masking other trainers after applying independent ownership."""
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
    trainer_detail = assigned and isinstance(trainer, str) and trainer in detail_trainers
    if trainer_detail:
        if kind == "lesson":
            entry["attendance"] = row.get("attendance")
    elif owner and owner_shared:
        # These are scalar summary fields. Never serialize nested source data through a legacy value.
        entry = {key: value if isinstance(value, (str, int, float)) else None for key, value in entry.items()}
    elif assigned:
        entry = {"kind": "other_trainer_session"}
    else:
        return None
    entry["counts_toward_review"] = counts
    return day, entry


async def week(db, user, horse_id: str, week_of: str | None = None) -> Dict[str, Any]:
    from core import barn_clock, barn_grants, barn_members, horse_ledger_grants
    from core import training_programs as tp
    from core.tenancy import barn_filter, find_barn_doc

    try:
        monday = date.fromisoformat(week_of) if isinstance(week_of, str) else None
    except ValueError:
        monday = None
    if week_of is not None and (monday is None or monday.weekday() != 0):
        raise HTTPException(422, "week_of must be a Monday (YYYY-MM-DD).")
    if not isinstance(horse_id, str) or not horse_id or len(horse_id) > 100:
        raise HTTPException(422, "horse_id is required.")

    horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}),
                                     {"_id": 0, "id": 1, "name": 1, "barn_id": 1, **horse_ledger_grants.FENCE_FIELDS})
    if not horse or await horse_ledger_grants.removed_from_horse(db, user, horse):
        raise HTTPException(404, "Horse not found")
    uid = user["id"]
    members = await barn_members.members(db, horse["barn_id"], barn_members.ANY_ROLE, only=[uid])
    if uid not in members:
        raise HTTPException(404, "Horse not found")
    owner = await horse_ledger_grants.owns_in_own_right(db, user, horse)
    if not owner and members[uid] not in tp.TRAINER_ROLES:
        raise HTTPException(404, "Horse not found")
    # Use one zone for both enrollment currency and every record's date. Like tp._today,
    # allow the configured default for a missing setting, but fail closed on a failed read.
    try:
        barn = await find_barn_doc(db, horse["barn_id"], {"timezone": 1}) or {}
    except Exception:
        raise HTTPException(503, {"code": "barn_date_unavailable",
                                  "message": "The barn's date can't be read right now. Try again in a moment."}) from None
    zone = barn_clock.zone_for(barn.get("timezone"))
    today = tp._utc_now().astimezone(zone).date()
    if monday is None:
        monday = today - timedelta(days=today.weekday())
    days = [(monday + timedelta(days=i)).isoformat() for i in range(7)]
    assigned_days = set()
    if members[uid] in tp.TRAINER_ROLES:
        assigned_days = await _assigned_days(db, horse, uid, today.isoformat(), days)
    visible_days = [day for day in days if owner or day in assigned_days]
    if not visible_days:
        raise HTTPException(404, "Horse not found")

    detail_trainers = {uid}
    if assigned_days:
        detail_trainers.update(await barn_grants.cover_grantor_ids(db, {**user, "role": members[uid]}))
    by_day = {day: [] for day in visible_days}
    truncated = False
    for kind, limit, rows in _sources(db, horse, visible_days, owner_only=owner and not assigned_days):
        count = 0
        try:
            async for row in rows:
                session = _session(kind, row, horse_id, zone, visible_days, assigned_days, owner, detail_trainers)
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

    return {"horse": {"id": horse["id"], "name": horse.get("name")}, "week_of": days[0], "barn_timezone": str(zone),
            "days": [{"date": day, "sessions": sessions,
                      "review": "More than one session is recorded for this day; a person should check it."
                      if sum(1 for entry in sessions if entry["counts_toward_review"]) > 1 else None}
                     for day, sessions in by_day.items()],
            "truncated": truncated, "limits": LIMITS}
