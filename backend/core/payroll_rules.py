"""Per-barn pay rules and the regular and overtime hours they give (FF-22-R003).

Behind ``FACILITY_FEATURES=payroll_rules``.

Founder decision, 27 Oct (FOUNDER_ROW_DECISIONS_2026-10-27 row 5): "Each barn
sets paid or unpaid breaks, rounding (none, or to 5 or 15 minutes) and an
overtime threshold (for example 40 hours a week). EquineSync computes regular
and overtime hours."

* Barn management sets the rules; each change keeps the previous rules in
  history. The workweek start day is part of the rules, because a weekly
  threshold needs a week; weeks follow the barn's time zone.
* Rounding moves each clock-in and clock-out to the nearest 5 or 15 minutes
  (half rounds up). An unpaid break is subtracted; a paid one is not.
* Overtime is the hours past the weekly threshold, per person per workweek.
  A shift belongs to the week of its clock-in (a shift running past the week's
  end is not split). A requested period widens to whole workweeks so no
  week's overtime is undercounted. Hours are elapsed time, so a shift across
  a daylight-saving change counts what was worked.
* Every summary applies the barn's current rules; the rules version is in
  the response.
* Open entries and entries that cannot be read are counted and left out,
  never added as zero. Nothing here runs payroll, pays anyone or changes a
  time entry: payroll stays with an approved provider (BPF), and AI never
  runs payroll (BPF-FD-025).

Not decided (the founder did not choose that option): pay periods and the
export columns. The payroll export is unchanged.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

FEATURE = "payroll_rules"
COLLECTION = "payroll_rules"
MANAGERS = {"admin", "barn_owner", "barn_manager"}
BREAKS = ("unpaid", "paid")
ROUNDING = (0, 5, 15)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_PERIOD_DAYS = 93
MAX_HISTORY = 100
UNAVAILABLE = {
    "pay_periods": "Pay periods are not set here yet; choose the dates to total.",
    "export_columns": "The payroll export is unchanged: regular and overtime hours are shown here, not added to it yet.",
    "daily_overtime": "Daily overtime thresholds are not available; overtime is weekly.",
    "approval": "Hours are computed under this barn's settings, not approved or paid here.",
}


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def default_rules(barn_id: str) -> Dict[str, Any]:
    return {"barn_id": barn_id, "breaks": "unpaid", "rounding_minutes": 0, "overtime_weekly_hours": None,
            "workweek_starts": "monday", "version": 0, "history": []}


async def rules_for(db, barn_id: str) -> Dict[str, Any]:
    return await db[COLLECTION].find_one({"barn_id": barn_id}, {"_id": 0}) or default_rules(barn_id)


def view(rules: Dict[str, Any]) -> Dict[str, Any]:
    return {k: rules.get(k) for k in ("breaks", "rounding_minutes", "overtime_weekly_hours", "workweek_starts",
                                      "version", "updated_at", "updated_by")}


async def set_rules(db, user: Dict[str, Any], barn_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if _role(user) not in MANAGERS:
        raise HTTPException(403, "Only barn management sets pay rules.")
    current = await rules_for(db, barn_id)
    version = body.get("version")
    if type(version) is not int or version != current.get("version", 0):
        raise HTTPException(409, {"code": "rules_changed", "message": "These pay rules changed. Review them first.",
                                  "current": view(current)})
    breaks = body.get("breaks", current["breaks"])
    if breaks not in BREAKS:
        raise HTTPException(422, "breaks must be paid or unpaid.")
    rounding = body.get("rounding_minutes", current["rounding_minutes"])
    if type(rounding) is not int or rounding not in ROUNDING:
        raise HTTPException(422, "rounding_minutes must be 0 (none), 5 or 15.")
    threshold = body.get("overtime_weekly_hours", current["overtime_weekly_hours"])
    if threshold is not None and (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                                  or not 1 <= threshold <= 168):
        raise HTTPException(422, "overtime_weekly_hours is a number of hours from 1 to 168, or null for none.")
    starts = body.get("workweek_starts", current["workweek_starts"])
    if starts not in WEEKDAYS:
        raise HTTPException(422, "workweek_starts is a day of the week.")
    now = _now()
    entry = {"at": now, "by": user.get("id"), "breaks": breaks, "rounding_minutes": rounding,
             "overtime_weekly_hours": threshold, "workweek_starts": starts}
    doc = {"barn_id": barn_id, "breaks": breaks, "rounding_minutes": rounding, "overtime_weekly_hours": threshold,
           "workweek_starts": starts, "version": current.get("version", 0) + 1, "updated_at": now,
           "updated_by": user.get("id"), "history": [*(current.get("history") or []), entry][-MAX_HISTORY:]}
    from pymongo.errors import DuplicateKeyError
    await db[COLLECTION].create_index("barn_id", unique=True, name="payroll_rules_barn")
    try:
        if current.get("version"):
            result = await db[COLLECTION].update_one({"barn_id": barn_id, "version": current["version"]}, {"$set": doc})
            saved = result.matched_count == 1
        else:
            await db[COLLECTION].insert_one(dict(doc))
            saved = True
    except DuplicateKeyError:
        saved = False
    if not saved:
        raise HTTPException(409, {"code": "rules_changed", "message": "These pay rules changed. Review them first."})
    return view(doc)


# ---------------- computing hours ----------------

def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def round_instant(at: datetime, minutes: int) -> datetime:
    """Nearest multiple of ``minutes`` (half rounds up), on UTC instants. Every
    time zone offset in use is a whole number of 15 minutes, so this is the same
    as rounding the barn's own clock, and it never trips over a daylight-saving
    change (local wall-clock arithmetic does)."""
    at = at.astimezone(timezone.utc)
    if not minutes:
        return at
    floor = at.replace(minute=at.minute - at.minute % minutes, second=0, microsecond=0)
    offset = (at - floor).total_seconds()
    return floor + timedelta(minutes=minutes) if offset >= minutes * 30 else floor


def entry_minutes(data: Dict[str, Any], rules: Dict[str, Any]) -> Tuple[str, Optional[float]]:
    """("complete", minutes) under the rules, or ("open" | "invalid", None)."""
    start = _instant(data.get("clock_in"))
    if not data.get("clock_out"):
        return ("open" if start else "invalid", None)
    end = _instant(data.get("clock_out"))
    if not start or not end or end <= start:
        return "invalid", None
    raw = data.get("break_minutes")
    try:
        break_minutes = float(raw) if raw not in (None, "") else 0.0
    except (TypeError, ValueError):
        return "invalid", None
    if break_minutes < 0:
        return "invalid", None
    rounding = rules.get("rounding_minutes") or 0
    # Elapsed time between UTC instants: a shift across a daylight-saving change counts the hours worked.
    worked = (round_instant(end, rounding) - round_instant(start, rounding)).total_seconds() / 60
    if rules.get("breaks", "unpaid") == "unpaid":
        worked -= break_minutes
    if worked < 0:
        return "invalid", None
    return "complete", worked


def week_start(day: date, starts: str) -> date:
    return day - timedelta(days=(day.weekday() - WEEKDAYS.index(starts)) % 7)


def _date(value: Any, field: str) -> date:
    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise HTTPException(422, f"{field} is a date, YYYY-MM-DD.")


async def summary(db, user: Dict[str, Any], barn_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from core.barn_clock import barn_zone
    start_day = _date(body.get("start_date"), "start_date")
    end_day = _date(body.get("end_date"), "end_date")
    if end_day < start_day or (end_day - start_day).days > MAX_PERIOD_DAYS:
        raise HTTPException(422, f"Choose an end date on or after the start, at most {MAX_PERIOD_DAYS} days later.")
    staff_filter = body.get("staff_user_id")
    if staff_filter is not None and (not isinstance(staff_filter, str) or len(staff_filter) > 100):
        raise HTTPException(422, "staff_user_id must be an id.")
    rules = await rules_for(db, barn_id)
    zone = await barn_zone(db, barn_id)
    first = week_start(start_day, rules["workweek_starts"])
    last = week_start(end_day, rules["workweek_starts"]) + timedelta(days=6)
    lo = datetime.combine(first, time.min, tzinfo=zone)
    hi = datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone)
    query: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
    if staff_filter:
        query["$or"] = [{"data.staff_user_id": staff_filter}, {"staff_user_id": staff_filter}]
    rows = await db.time_clock_entries.find(query, {"_id": 0}).to_list(None)
    threshold = rules.get("overtime_weekly_hours")
    weeks: Dict[Tuple[str, str], Dict[str, Any]] = {}
    unattributed = 0
    unreadable = 0
    for row in rows:
        data = row.get("data") or {}
        clock_in = _instant(data.get("clock_in"))
        if not clock_in:
            # Its week cannot be known: counted for review, never silently dropped or added as zero.
            unreadable += 1
            continue
        if not lo <= clock_in < hi:
            continue
        person = data.get("staff_user_id") or row.get("staff_user_id")
        if not person:
            unattributed += 1
            continue
        local_day = clock_in.astimezone(zone).date()
        key = (person, week_start(local_day, rules["workweek_starts"]).isoformat())
        week = weeks.setdefault(key, {"staff_user_id": person, "staff_name": data.get("staff_name") or "",
                                      "week_start": key[1], "minutes": 0.0, "entries": 0,
                                      "entries_open": 0, "entries_needing_review": 0})
        state, minutes = entry_minutes(data, rules)
        if state == "complete":
            week["minutes"] += minutes
            week["entries"] += 1
        elif state == "open":
            week["entries_open"] += 1
        else:
            week["entries_needing_review"] += 1
    out: List[Dict[str, Any]] = []
    for week in sorted(weeks.values(), key=lambda w: (w["week_start"], w["staff_name"].lower(), w["staff_user_id"])):
        total = week.pop("minutes") / 60
        overtime = max(0.0, total - threshold) if threshold is not None else 0.0
        out.append({**week, "total_hours": round(total, 2), "regular_hours": round(total - overtime, 2),
                    "overtime_hours": round(overtime, 2)})
    return {"rules": view(rules), "timezone": zone.key, "period": {"start_date": start_day.isoformat(),
                                                                   "end_date": end_day.isoformat()},
            "weeks_cover": {"start_date": first.isoformat(), "end_date": last.isoformat()},
            "weeks": out, "entries_unattributed": unattributed, "entries_unreadable_clock_in": unreadable,
            "basis": "computed_under_barn_rules",
            "basis_note": "Computed under this barn's pay settings from recorded clock-in, clock-out and break. "
                          "Not approved or paid here; payroll runs through the barn's payroll provider.",
            "unavailable": dict(UNAVAILABLE)}
