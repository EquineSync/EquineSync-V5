"""A horse's week side by side, without a workload verdict (FF-13-R002).

Behind ``TRAINING_FEATURES=programs``. Read only.

For one horse and one week (Monday to Sunday, the barn's own days), list
what is recorded beside each other: program work (core/training_program_work.py),
lessons that use the horse (planned, as substitute, or as the actual horse),
and training logs. A day holding more than one session that is still going ahead
is flagged for a person to review. Management sees every session; a trainer
sees their own and covered sessions in full, and another trainer's only as
"another trainer's session" on that day, so the overlap shows without the detail. Nothing here computes a workload, a rest requirement or
a clearance; that judgement stays with people. Days off are not recorded in
EquineSync yet, so the view says so rather than guessing.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List

from fastapi import HTTPException

LIMITS = [
    "Only recorded sessions appear; anything not entered in EquineSync is missing.",
    "Owner rides are not recorded in EquineSync, so they are not shown.",
    "Days off and turnout are not recorded here yet.",
    "A flagged day is for a person to review. EquineSync makes no workload or clearance judgement.",
]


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


async def week(db, user, horse_id: str, week_of: str) -> Dict[str, Any]:
    from core import barn_clock
    from core import training_program_work as work
    from core import training_programs as tp
    from core.horse_scope import horse_read_filter
    from core.tenancy import barn_filter
    from core import barn_grants
    tp._require_program_actor(user)
    # Own and covered sessions in full; for a trainer, other trainers' sessions show only as present.
    mine = None if tp._manages(user) else {user.get("id")} | set(await barn_grants.cover_grantor_ids(db, user))
    try:
        monday = date.fromisoformat(week_of) if isinstance(week_of, str) else None
    except ValueError:
        monday = None
    if monday is None or monday.weekday() != 0:
        raise HTTPException(422, "week_of must be a Monday (YYYY-MM-DD).")
    if not isinstance(horse_id, str) or not horse_id or len(horse_id) > 100:
        raise HTTPException(422, "horse_id is required.")
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0, "id": 1, "name": 1, "barn_id": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    zone = await barn_clock.barn_zone(db, horse["barn_id"])
    days = [(monday + timedelta(days=i)).isoformat() for i in range(7)]
    first, after = days[0], (monday + timedelta(days=7)).isoformat()
    wide_from, wide_to = (monday - timedelta(days=1)).isoformat(), (monday + timedelta(days=8)).isoformat()
    by_day: Dict[str, List[Dict[str, Any]]] = {d: [] for d in days}
    truncated = False

    def add(day: str, row: Dict[str, Any], entry: Dict[str, Any], counts: bool) -> None:
        trainer = row.get("trainer_user_id") or row.get("substitute_trainer_id") or row.get("trainer_id")
        if mine is not None and trainer not in mine:
            entry = {"kind": "other_trainer_session"}
        by_day[day].append({**entry, "counts_toward_review": counts})

    rows = await db[work.WORK].find(barn_filter(user, {"horse_id": horse_id, "date": {"$gte": first, "$lt": after}}), {"_id": 0}
                                    ).sort([("date", 1), ("slot", 1), ("id", 1)]).to_list(201)
    truncated = truncated or len(rows) > 200
    for row in rows[:200]:
        add(row["date"], row, {"kind": "program_work", "id": row["id"], "slot": row.get("slot"), "planned": row.get("planned_category"),
                               "state": row.get("state")}, counts=row.get("state") != work.EXCEPTION)
    uses = {"$or": [{"horse_id": horse_id}, {"substitute_horse_id": horse_id}, {"actual_horse_id": horse_id}]}
    rows = await db.lessons.find(barn_filter(user, {"$and": [uses, {"start_time": {"$gte": wide_from, "$lt": wide_to}}]}), {"_id": 0}
                                 ).sort([("start_time", 1), ("id", 1)]).to_list(501)
    truncated = truncated or len(rows) > 500
    for row in rows[:500]:
        # The horse the lesson actually used, when recorded; otherwise the planned one (or its substitute).
        effective = row.get("actual_horse_id") or row.get("substitute_horse_id") or row.get("horse_id")
        day = _local_day(row.get("start_time"), zone)
        if effective != horse_id or day not in by_day or not _live(row):
            continue
        attendance = row.get("attendance")
        add(day, row, {"kind": "lesson", "id": row.get("id"), "start_time": row.get("start_time"),
                       "duration_min": row.get("duration_min"), "trainer_name": row.get("substitute_trainer_name") or row.get("trainer_name"),
                       "actual_recorded": bool(row.get("actual_horse_id")), "attendance": attendance},
            counts=attendance not in ("no_show", "late_cancel"))
    log_uses = {"$or": [{"horse_id": horse_id}, {"substitute_horse_id": horse_id}]}
    rows = await db.training.find(barn_filter(user, {"$and": [log_uses, {"date": {"$gte": wide_from, "$lt": wide_to}}]}), {"_id": 0}
                                  ).sort([("date", 1), ("id", 1)]).to_list(201)
    truncated = truncated or len(rows) > 200
    for row in rows[:200]:
        day = _local_day(row.get("date"), zone)
        if (row.get("substitute_horse_id") or row.get("horse_id")) != horse_id or day not in by_day or not _live(row):
            continue
        add(day, row, {"kind": "training_log", "id": row.get("id"), "discipline": row.get("discipline"),
                       "trainer_name": row.get("substitute_trainer_name") or row.get("trainer_name")}, counts=True)
    return {"horse": {"id": horse["id"], "name": horse.get("name")}, "week_of": first, "barn_timezone": str(zone),
            "days": [{"date": d, "sessions": by_day[d],
                      "review": "More than one session is recorded for this day; a person should check it."
                      if sum(1 for e in by_day[d] if e["counts_toward_review"]) > 1 else None}
                     for d in days],
            "truncated": truncated, "limits": LIMITS}
