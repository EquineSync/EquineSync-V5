"""Per-barn pay rules and the regular and overtime estimate they give (FF-22-R003).

Behind ``FACILITY_FEATURES=payroll_rules``.

Founder decisions, 27 Oct (FOUNDER_ROW_DECISIONS_2026-10-27):
* Part C, final: "Keep #634's per-barn breaks, rounding and overtime threshold,
  but label the regular/overtime split 'estimate for your payroll provider'.
  Exports always carry the raw exact minutes as well, so the provider can
  recompute."
* B15: "Split a shift at the boundary, so each part counts toward the week it
  was worked in. A past week is always computed under the rules that were in
  force that week; a rule change applies from its effective date forward."

* Barn management sets the rules with an effective date: the start of a
  workweek (under the new rules), today or later. The rules form a timeline;
  every day is computed under the rules in force that day, so changing the
  rules never changes a week already worked. A week cut short by a change of
  workweek start day ends at the new rules' effective date.
* Rounding moves each clock-in and clock-out to the nearest 5 or 15 minutes
  (half rounds up), on UTC instants, which equals rounding the barn's clock
  for every time zone in use. An unpaid break is subtracted, a paid one is
  not; a shift split at a week boundary shares its break by time.
* Overtime is the hours past the weekly threshold in force for that week, per
  person. The split is an estimate for the payroll provider, alongside the
  recorded (unrounded) minutes it can recompute from.
* Open entries and entries that cannot be read are counted, never added as
  zero. Nothing here runs payroll, pays anyone or changes a time entry
  (BPF; BPF-FD-025: AI never runs payroll).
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
BEGINNING = "0001-01-01"
ESTIMATE_LABEL = "Estimate for your payroll provider"
RULE_FIELDS = ("breaks", "rounding_minutes", "overtime_weekly_hours", "workweek_starts")
UNAVAILABLE = {
    "pay_periods": "Pay periods are not set here yet; choose the dates to total.",
    "daily_overtime": "Daily overtime thresholds are not available; overtime is weekly.",
    "approval": "Hours are an estimate under this barn's settings, not approved or paid here.",
}


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


DEFAULT_RULES = {"breaks": "unpaid", "rounding_minutes": 0, "overtime_weekly_hours": None, "workweek_starts": "monday"}


def default_doc(barn_id: str) -> Dict[str, Any]:
    return {"barn_id": barn_id, "timeline": [{"effective_from": BEGINNING, **DEFAULT_RULES}], "version": 0, "history": []}


def timeline(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = doc.get("timeline")
    if not rows:  # a document from before rules had effective dates: in force from the beginning
        rows = [{"effective_from": BEGINNING, **{k: doc.get(k, DEFAULT_RULES[k]) for k in RULE_FIELDS}}]
    return sorted(rows, key=lambda r: r["effective_from"])


def in_force(rows: List[Dict[str, Any]], day: date) -> Dict[str, Any]:
    key = day.isoformat()
    current = rows[0]
    for row in rows:
        if row["effective_from"] <= key:
            current = row
    return current


async def rules_for(db, barn_id: str) -> Dict[str, Any]:
    return await db[COLLECTION].find_one({"barn_id": barn_id}, {"_id": 0}) or default_doc(barn_id)


async def barn_today(db, barn_id: str) -> date:
    from core.barn_clock import barn_zone
    return datetime.now(timezone.utc).astimezone(await barn_zone(db, barn_id)).date()


def view(doc: Dict[str, Any], today: date) -> Dict[str, Any]:
    rows = timeline(doc)
    current = in_force(rows, today)
    return {**{k: current.get(k) for k in RULE_FIELDS}, "effective_from": current["effective_from"],
            "scheduled": [r for r in rows if r["effective_from"] > today.isoformat()],
            "version": doc.get("version", 0), "updated_at": doc.get("updated_at"), "updated_by": doc.get("updated_by")}


def week_start(day: date, starts: str) -> date:
    return day - timedelta(days=(day.weekday() - WEEKDAYS.index(starts)) % 7)


def week_bounds(rows: List[Dict[str, Any]], day: date) -> Tuple[date, date, Dict[str, Any]]:
    """The workweek containing ``day`` under the rules in force then: [start, end) and those rules.
    A week never reaches back before its rules took effect, nor past the next change."""
    rules = in_force(rows, day)
    start = week_start(day, rules["workweek_starts"])
    if rules["effective_from"] != BEGINNING:
        start = max(start, date.fromisoformat(rules["effective_from"]))
    end = start + timedelta(days=7)
    later = [date.fromisoformat(r["effective_from"]) for r in rows if r["effective_from"] > day.isoformat()]
    if later:
        end = min(end, min(later))
    return start, end, rules


async def set_rules(db, user: Dict[str, Any], barn_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if _role(user) not in MANAGERS:
        raise HTTPException(403, "Only barn management sets pay rules.")
    doc = await rules_for(db, barn_id)
    version = body.get("version")
    today = await barn_today(db, barn_id)
    if type(version) is not int or version != doc.get("version", 0):
        raise HTTPException(409, {"code": "rules_changed", "message": "These pay rules changed. Review them first.",
                                  "current": view(doc, today)})
    rows = timeline(doc)
    starts = body.get("workweek_starts", in_force(rows, today)["workweek_starts"])
    if starts not in WEEKDAYS:
        raise HTTPException(422, "workweek_starts is a day of the week.")
    raw = body.get("effective_from")
    scheduled = [r["effective_from"] for r in rows if r["effective_from"] > today.isoformat()]
    if raw is None and scheduled:
        # With a change already scheduled, a change without a date could land on it and undo it.
        raise HTTPException(422, f"A change is scheduled from {scheduled[0]}: say which date this change applies from.")
    if raw is None:  # the next start of a workweek under the new rules (today if today is one)
        effective = today + timedelta(days=(WEEKDAYS.index(starts) - today.weekday()) % 7)
    else:
        try:
            effective = date.fromisoformat(raw) if isinstance(raw, str) and len(raw) == 10 else None
        except ValueError:
            effective = None
        if effective is None:
            raise HTTPException(422, "effective_from is a date, YYYY-MM-DD.")
    # A field left out keeps what is in force on the chosen date, so a later change never
    # quietly undoes one already scheduled.
    base = in_force(rows, effective)
    rules = {k: body.get(k, base[k]) for k in RULE_FIELDS}
    if rules["breaks"] not in BREAKS:
        raise HTTPException(422, "breaks must be paid or unpaid.")
    if type(rules["rounding_minutes"]) is not int or rules["rounding_minutes"] not in ROUNDING:
        raise HTTPException(422, "rounding_minutes must be 0 (none), 5 or 15.")
    threshold = rules["overtime_weekly_hours"]
    if threshold is not None and (isinstance(threshold, bool) or not isinstance(threshold, (int, float))
                                  or not 1 <= threshold <= 168):
        raise HTTPException(422, "overtime_weekly_hours is a number of hours from 1 to 168, or null for none.")
    if effective < today:
        raise HTTPException(422, "A rule change applies from today or later; a past week keeps the rules it had.")
    if WEEKDAYS[effective.weekday()] != rules["workweek_starts"]:
        raise HTTPException(422, "Rules take effect at the start of a workweek: choose a "
                                 f"{rules['workweek_starts'].title()}.")
    key = effective.isoformat()
    # Replace a change already scheduled for that date; keep everything in force before it.
    rows = [r for r in rows if r["effective_from"] != key] + [{"effective_from": key, **rules}]
    now = _now()
    entry = {"at": now, "by": user.get("id"), "effective_from": key, **rules}
    new = {"barn_id": barn_id, "timeline": sorted(rows, key=lambda r: r["effective_from"]),
           "version": doc.get("version", 0) + 1, "updated_at": now, "updated_by": user.get("id"),
           "history": [*(doc.get("history") or []), entry][-MAX_HISTORY:]}
    from pymongo.errors import DuplicateKeyError
    await db[COLLECTION].create_index("barn_id", unique=True, name="payroll_rules_barn")
    try:
        if doc.get("version"):
            result = await db[COLLECTION].update_one({"barn_id": barn_id, "version": doc["version"]}, {"$set": new})
            saved = result.matched_count == 1
        else:
            await db[COLLECTION].insert_one(dict(new))
            saved = True
    except DuplicateKeyError:
        saved = False
    if not saved:
        raise HTTPException(409, {"code": "rules_changed", "message": "These pay rules changed. Review them first."})
    return {**view(new, today), "saved": {"effective_from": key, **rules}}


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
    """Nearest multiple of ``minutes`` (half rounds up), on UTC instants. Every time zone offset in
    use is a whole number of 15 minutes, so this is the same as rounding the barn's clock, and it
    never trips over a daylight-saving change (local wall-clock arithmetic does)."""
    at = at.astimezone(timezone.utc)
    if not minutes:
        return at
    floor = at.replace(minute=at.minute - at.minute % minutes, second=0, microsecond=0)
    offset = (at - floor).total_seconds()
    return floor + timedelta(minutes=minutes) if offset >= minutes * 30 else floor


def _break(data: Dict[str, Any]) -> Optional[float]:
    raw = data.get("break_minutes")
    try:
        value = float(raw) if raw not in (None, "") else 0.0
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def recorded_minutes(data: Dict[str, Any]) -> Optional[float]:
    """The raw exact minutes: clock-out minus clock-in minus the recorded break, no rule applied.
    None when the entry is open or cannot be read."""
    start, end, brk = _instant(data.get("clock_in")), _instant(data.get("clock_out")), _break(data)
    if not data.get("clock_out") or not start or not end or end <= start or brk is None:
        return None
    worked = (end - start).total_seconds() / 60 - brk
    return round(worked, 2) if worked >= 0 else None


def entry_minutes(data: Dict[str, Any], rules: Dict[str, Any]) -> Tuple[str, Optional[float]]:
    """("complete", minutes) under one set of rules, or ("open" | "invalid", None)."""
    parts = entry_segments(data, [{"effective_from": BEGINNING, **{**DEFAULT_RULES, **rules}}], timezone.utc)
    if isinstance(parts, str):
        return parts, None
    return "complete", round(sum(minutes for _, minutes, _ in parts), 6)


def entry_segments(data: Dict[str, Any], rows: List[Dict[str, Any]], zone) -> Any:
    """The entry split at workweek boundaries: [(week_start, minutes, rules)], or "open" / "invalid".
    The rules for rounding and breaks are those in force on the clock-in day; each part counts
    toward the week it was worked in, and an unpaid break is shared between parts by time."""
    start = _instant(data.get("clock_in"))
    if not data.get("clock_out"):
        return "open" if start else "invalid"
    end = _instant(data.get("clock_out"))
    brk = _break(data)
    if not start or not end or end <= start or brk is None:
        return "invalid"
    if recorded_minutes(data) is None:
        return "invalid"  # the recorded break is longer than the time recorded: the export says so too
    rules = in_force(rows, start.astimezone(zone).date())
    rounding = rules.get("rounding_minutes") or 0
    begin, finish = round_instant(start, rounding), round_instant(end, rounding)
    elapsed = (finish - begin).total_seconds() / 60
    unpaid = brk if rules.get("breaks", "unpaid") == "unpaid" else 0.0
    if elapsed - unpaid < 0:
        return "invalid"
    if elapsed == 0:
        week, _, week_rules = week_bounds(rows, begin.astimezone(zone).date())
        return [(week, 0.0, week_rules)]
    parts = []
    cursor = begin
    while cursor < finish:
        week, week_end, week_rules = week_bounds(rows, cursor.astimezone(zone).date())
        boundary = datetime.combine(week_end, time.min, tzinfo=zone).astimezone(timezone.utc)
        upto = min(finish, boundary)
        minutes = (upto - cursor).total_seconds() / 60
        parts.append((week, minutes - unpaid * minutes / elapsed, week_rules))
        cursor = upto
    return parts


def recorded_segments(data: Dict[str, Any], rows: List[Dict[str, Any]], zone) -> Dict[date, float]:
    """The raw exact minutes split at the real week boundaries (no rounding), the recorded break
    shared by time: what the payroll provider recomputes from, week by week."""
    start, end, brk = _instant(data.get("clock_in")), _instant(data.get("clock_out")), _break(data)
    out: Dict[date, float] = {}
    if not start or not end or end <= start or brk is None:
        return out
    elapsed = (end - start).total_seconds() / 60
    cursor = start
    while cursor < end:
        week, week_end, _ = week_bounds(rows, cursor.astimezone(zone).date())
        upto = min(end, datetime.combine(week_end, time.min, tzinfo=zone).astimezone(timezone.utc))
        minutes = (upto - cursor).total_seconds() / 60
        out[week] = out.get(week, 0.0) + minutes - brk * minutes / elapsed
        cursor = upto
    return out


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
    doc = await rules_for(db, barn_id)
    rows = timeline(doc)
    zone = await barn_zone(db, barn_id)
    first, _, _ = week_bounds(rows, start_day)
    last_start, last_end, _ = week_bounds(rows, end_day)
    query: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
    if staff_filter:
        query["$or"] = [{"data.staff_user_id": staff_filter}, {"staff_user_id": staff_filter}]
    entries = await db.time_clock_entries.find(query, {"_id": 0}).to_list(None)
    weeks: Dict[Tuple[str, str], Dict[str, Any]] = {}
    unattributed = unreadable = 0
    lo = datetime.combine(first, time.min, tzinfo=zone)
    hi = datetime.combine(last_end, time.min, tzinfo=zone)

    def week_row(person: str, name: str, week: date) -> Dict[str, Any]:
        key = (person, week.isoformat())
        return weeks.setdefault(key, {"staff_user_id": person, "staff_name": name, "week_start": key[1], "minutes": 0.0,
                                      "recorded_minutes": 0.0, "entries": 0, "entries_open": 0,
                                      "entries_needing_review": 0, "rules": None})

    for row in entries:
        data = row.get("data") or {}
        clock_in = _instant(data.get("clock_in"))
        if not clock_in:
            unreadable += 1  # its week cannot be known: counted for review, never dropped or added as zero
            continue
        clock_out = _instant(data.get("clock_out"))
        if clock_in >= hi or (clock_out or clock_in) < lo:
            continue
        person = data.get("staff_user_id") or row.get("staff_user_id")
        if not person:
            unattributed += 1
            continue
        name = data.get("staff_name") or ""
        parts = entry_segments(data, rows, zone)
        if isinstance(parts, str):
            week, _, _ = week_bounds(rows, clock_in.astimezone(zone).date())
            if first <= week <= last_start:
                target = week_row(person, name, week)
                target["entries_open" if parts == "open" else "entries_needing_review"] += 1
            continue
        recorded = recorded_segments(data, rows, zone)
        for week, minutes, week_rules in parts:
            if not first <= week <= last_start:
                continue  # a part worked in a week outside the requested ones
            target = week_row(person, name, week)
            target["minutes"] += minutes
            target["entries"] += 1
            target["rules"] = {k: week_rules.get(k) for k in ("effective_from", *RULE_FIELDS)}
        for week, minutes in recorded.items():
            if first <= week <= last_start:
                week_row(person, name, week)["recorded_minutes"] += minutes
    out: List[Dict[str, Any]] = []
    for week in sorted(weeks.values(), key=lambda w: (w["week_start"], w["staff_name"].lower(), w["staff_user_id"])):
        rules = week["rules"] or {k: v for k, v in week_bounds(rows, date.fromisoformat(week["week_start"]))[2].items()}
        threshold = rules.get("overtime_weekly_hours")
        total = week.pop("minutes") / 60
        overtime = max(0.0, total - threshold) if threshold is not None else 0.0
        out.append({**week, "rules": {k: rules.get(k) for k in ("effective_from", *RULE_FIELDS)},
                    "recorded_minutes": round(week["recorded_minutes"], 2),
                    "total_hours": round(total, 2), "regular_hours": round(total - overtime, 2),
                    "overtime_hours": round(overtime, 2)})
    return {"rules": view(doc, await barn_today(db, barn_id)), "timezone": zone.key,
            "period": {"start_date": start_day.isoformat(), "end_date": end_day.isoformat()},
            "weeks_cover": {"start_date": first.isoformat(), "end_date": (last_end - timedelta(days=1)).isoformat()},
            "weeks": out, "entries_unattributed": unattributed, "entries_unreadable_clock_in": unreadable,
            "estimate_label": ESTIMATE_LABEL,
            "basis": "estimate_for_payroll_provider",
            "basis_note": "Regular and overtime hours are an estimate for your payroll provider, computed under the "
                          "rules in force each week. Recorded minutes are the exact clock-in to clock-out time less "
                          "the recorded break, with no rounding, so the provider can recompute.",
            "unavailable": dict(UNAVAILABLE)}
