"""core/lease_exercise.py — the lease's exercise minimum, as the owner sees it (FF-07-R002).

Founder checklist, 3 Nov 2026: "Exercise minimum. The horse must be ridden or worked at least N times a week. It uses
the same planned-ride schedule, and the owner can see it." A lease's terms carry it as
``requirements.exercise_minimum_per_week`` (core/lease_terms.py).

This is a read, nothing more: no notice and no job (the owner sees it). For each lease in effect on the horse whose
terms set a minimum, it counts the planned rides recorded ridden that started in the last rolling 7 days, and the
planned rides still to come in the next 7, on that lessee's leases of the horse (by the ride's lease, so a renewal of
the same arrangement and a minor the lease covers both count). Lessons and training sessions are not counted here.
Dormant with planned rides (``HLC_FEATURES=planned_rides``).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core import leasee_grants as grants

WEEK = timedelta(days=7)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _start(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


async def summary(db, *, horse: Dict[str, Any], viewer_id: Optional[str] = None,
                  everyone: bool = False) -> List[Dict[str, Any]]:
    """One row per lessee whose lease in effect sets an exercise minimum. ``everyone`` (the owner, barn management)
    sees every lessee's row; otherwise only the viewer's own."""
    from core import planned_rides
    rows = await db[grants.COLLECTION].find(
        {"horse_id": horse["id"], "grant_type": grants.GRANT_TYPE}, {"_id": 0}).to_list(200)
    current = now_utc()
    in_effect = [r for r in rows if r.get("status") == grants.STATUS_ACTIVE
                 and grants.effective_status(r, current) == grants.STATUS_ACTIVE]
    out: List[Dict[str, Any]] = []
    for lessee in sorted({r.get("grantee_user_id") for r in in_effect} - {None}):
        if not everyone and lessee != viewer_id:
            continue
        mine = [r for r in in_effect if r.get("grantee_user_id") == lessee]
        minimum = max([((r.get("lease_terms_v2") or {}).get("requirements") or {}).get("exercise_minimum_per_week") or 0
                       for r in mine] or [0])
        if not minimum:
            continue
        # Every lease this lessee has held on the horse: the same arrangement continuing counts across a renewal.
        lease_ids = [r["id"] for r in rows if r.get("grantee_user_id") == lessee]
        rides = await db[planned_rides.COLLECTION].find(
            {"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "lease_id": {"$in": lease_ids},
             "status": {"$in": [planned_rides.STATUS_RIDDEN, planned_rides.STATUS_PLANNED]}},
            {"_id": 0, "status": 1, "start_time": 1}).to_list(1000)
        ridden = planned = 0
        for ride in rides:
            start = _start(ride.get("start_time"))
            if start is None:
                continue
            if ride["status"] == planned_rides.STATUS_RIDDEN and current - WEEK <= start <= current:
                ridden += 1
            elif ride["status"] == planned_rides.STATUS_PLANNED and current < start <= current + WEEK:
                planned += 1
        out.append({"lessee_user_id": lessee, "lease_id": next((r["id"] for r in mine), None),
                    "minimum_per_week": minimum, "ridden_last_7_days": ridden, "planned_next_7_days": planned,
                    "met": ridden >= minimum, "as_of": current.isoformat(),
                    "counts": "planned rides recorded ridden (lessons and training sessions are not counted)"})
    return out
