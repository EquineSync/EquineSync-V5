"""core/lease_exercise.py — the lease's exercise minimum, as the owner sees it (FF-07-R002).

Founder checklist, 3 Nov 2026: "Exercise minimum. The horse must be ridden or worked at least N times a week. It uses
the same planned-ride schedule, and the owner can see it." A lease's terms carry it as
``requirements.exercise_minimum_per_week`` (core/lease_terms.py).

Lead ruling, 3 Nov: the minimum is about the horse being exercised, so every session counts where the horse was
actually ridden or worked while the lease was in effect, by kind:

* planned rides on the horse recorded ridden;
* lessons and training sessions on the horse that took place: completed, or past their start and not cancelled (the
  availability rule, ``schedule_participant_availability``; Training's collections are read, never written).

The window is the last rolling 7 days, from no earlier than the lessee's first lease on the horse began. Upcoming is
the planned rides on the horse in the next 7 days, and the lessons booked on the horse for the lessee. Only counts are
returned, never who rode or taught. A read only: no notice, no job. Dormant with planned rides
(``HLC_FEATURES=planned_rides``).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional

from core import leasee_grants as grants

WEEK = timedelta(days=7)
ROW_LIMIT = 1000


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _when(value: Any, zone) -> Optional[datetime]:
    """A session's time as an instant: an aware time as it is, a naive one or a bare day read on the barn's clock (a
    bare day as its midday, so it falls inside the day whatever the offset)."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)   # a BSON date reads back as naive UTC
    if not isinstance(value, str) or not value:
        return None
    try:
        if len(value) <= 10:   # a bare day ("2026-11-03"); a time may follow a "T" or a space
            return datetime.combine(date.fromisoformat(value), time(12), tzinfo=zone)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)


def _cancelled(row: Dict[str, Any]) -> bool:
    return row.get("status") == "cancelled" or row.get("cancelled") is True


def _completed(row: Dict[str, Any]) -> bool:
    return row.get("status") == "completed" or row.get("completed") is True


def _took_place(row: Dict[str, Any], at: Optional[datetime], current: datetime) -> bool:
    if _cancelled(row):
        return False
    return _completed(row) or (at is not None and at <= current)


def _lease_began(lease: Dict[str, Any], zone) -> Optional[datetime]:
    """When a lease that took effect began: its recorded start day (``lease_terms.starts_on``, the start of that day
    on the barn's clock), else when it was activated. A lease that never took effect (still pending, or revoked or
    expired without being activated) began nothing."""
    took_effect = lease.get("status") == grants.STATUS_ACTIVE or bool(lease.get("activated_at"))
    if lease.get("status") == grants.STATUS_PENDING or not took_effect:
        return None
    starts_on = (lease.get("lease_terms") or {}).get("starts_on")
    if isinstance(starts_on, str) and len(starts_on) >= 10:
        try:
            return datetime.combine(date.fromisoformat(starts_on[:10]), time(0), tzinfo=zone)
        except ValueError:
            pass
    return grants.parse_iso(lease.get("activated_at")) or (
        grants.parse_iso(lease.get("created_at")) if lease.get("status") == grants.STATUS_ACTIVE else None)


async def _zone(db, barn_id: Optional[str]):
    from core.barn_clock import barn_zone
    try:
        return await barn_zone(db, barn_id)
    except (TypeError, ValueError):
        return timezone.utc


def _near(field: str, current: datetime) -> Dict[str, Any]:
    """Rows whose time could fall within a week either side of now: an ISO string by its day (one day of margin for
    any offset), or a stored date. Keeps a busy horse's older history out of the read, so the limit never cuts the
    rows counted."""
    low = (current - WEEK - timedelta(days=1)).date().isoformat()
    high = (current + WEEK + timedelta(days=2)).date().isoformat()
    return {"$or": [{field: {"$gte": low, "$lt": high}},
                    {field: {"$gte": current - WEEK - timedelta(days=1), "$lt": current + WEEK + timedelta(days=2)}}]}


async def _sessions(db, horse: Dict[str, Any], collection: str, field: str, zone,
                    current: datetime) -> List[Dict[str, Any]]:
    """Lessons or training sessions using this horse (a substitute horse counts as the horse used), with their time."""
    from core.schedule_participant_availability import PROJECTION, effective_participants
    rows = await db[collection].find(
        {"barn_id": horse.get("barn_id"),
         "$and": [{"$or": [{"horse_id": horse["id"]}, {"substitute_horse_id": horse["id"]}]}, _near(field, current)]},
        PROJECTION).to_list(ROW_LIMIT)
    return [{**r, "_at": _when(r.get(field), zone)} for r in rows if effective_participants(r).get("horse") == horse["id"]]


async def _lessee_rider_ids(db, horse: Dict[str, Any], lessee_id: str) -> set:
    """The lessee's rider records in the horse's barn (a lesson names a rider record), and their login (older records
    share it)."""
    from core.lesson_leases import RIDER_USER_FIELDS
    rows = await db.riders.find({"barn_id": horse.get("barn_id"), "$or": [{f: lessee_id} for f in RIDER_USER_FIELDS]},
                                {"_id": 0, "id": 1}).to_list(50)
    return {r["id"] for r in rows if r.get("id")} | {lessee_id}


async def summary(db, *, horse: Dict[str, Any], viewer_id: Optional[str] = None,
                  everyone: bool = False) -> List[Dict[str, Any]]:
    """One row per lessee whose lease in effect sets an exercise minimum. ``everyone`` (the owner, barn management)
    sees every lessee's row; otherwise only the viewer's own. Counts only."""
    from core import planned_rides
    grant_rows = await db[grants.COLLECTION].find(
        # The horse's barn now (a lease left behind by a facility move is not this barn's to show).
        {"horse_id": horse["id"], "grant_type": grants.GRANT_TYPE, "barn_id": horse.get("barn_id")}, {"_id": 0}).to_list(200)
    current = now_utc()
    in_effect = [r for r in grant_rows if r.get("status") == grants.STATUS_ACTIVE
                 and grants.effective_status(r, current) == grants.STATUS_ACTIVE]
    wanted = []
    for lessee in sorted({r.get("grantee_user_id") for r in in_effect} - {None}):
        if not everyone and lessee != viewer_id:
            continue
        mine = [r for r in in_effect if r.get("grantee_user_id") == lessee]

        def minimum_of(lease: Dict[str, Any]) -> int:
            return ((lease.get("lease_terms_v2") or {}).get("requirements") or {}).get("exercise_minimum_per_week") or 0
        deciding = max(mine, key=minimum_of)   # the lease whose minimum applies
        if minimum_of(deciding):
            wanted.append((lessee, deciding, minimum_of(deciding)))
    if not wanted:
        return []
    zone = await _zone(db, horse.get("barn_id"))
    rides = await db[planned_rides.COLLECTION].find(
        {"horse_id": horse["id"], "barn_id": horse.get("barn_id"),
         "status": {"$in": [planned_rides.STATUS_RIDDEN, planned_rides.STATUS_PLANNED]},
         **_near("start_time", current)},
        {"_id": 0, "status": 1, "start_time": 1}).to_list(ROW_LIMIT)
    rides = [{**r, "_at": _when(r.get("start_time"), zone)} for r in rides]
    lessons = await _sessions(db, horse, "lessons", "start_time", zone, current)
    training = await _sessions(db, horse, "training", "date", zone, current)
    out: List[Dict[str, Any]] = []
    for lessee, deciding, minimum in wanted:
        # The lessee's arrangement on the horse began with their first lease on it (a renewal continues it).
        began = [b for b in (_lease_began(r, zone) for r in grant_rows if r.get("grantee_user_id") == lessee) if b]
        since = max([current - WEEK, *([min(began)] if began else [])])

        def inside(at: Optional[datetime]) -> bool:
            return at is not None and since <= at <= current

        worked = {
            "planned_rides": sum(1 for r in rides if r["status"] == planned_rides.STATUS_RIDDEN and inside(r["_at"])),
            "lessons": sum(1 for r in lessons if inside(r["_at"]) and _took_place(r, r["_at"], current)),
            "training": sum(1 for r in training if inside(r["_at"]) and _took_place(r, r["_at"], current)),
        }
        worked["total"] = sum(worked.values())
        riders = await _lessee_rider_ids(db, horse, lessee)
        from core.schedule_participant_availability import effective_participants
        upcoming = {
            "planned_rides": sum(1 for r in rides if r["status"] == planned_rides.STATUS_PLANNED and r["_at"]
                                 and current < r["_at"] <= current + WEEK),
            "lessons": sum(1 for r in lessons if r["_at"] and current < r["_at"] <= current + WEEK
                           and not _cancelled(r) and not _completed(r)
                           and effective_participants(r).get("rider") in riders),
        }
        out.append({"lessee_user_id": lessee, "lease_id": deciding["id"],
                    "minimum_per_week": minimum, "worked_last_7_days": worked, "upcoming_next_7_days": upcoming,
                    "met": worked["total"] >= minimum, "since": since.isoformat(), "as_of": current.isoformat()})
    return out
