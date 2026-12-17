"""G1 WS-E tasks (ES-FEAT-TASKS-011 quiet hours, -014 time zones).

The barn's time zone (barn settings, default America/New_York) decides
where a day starts for Today and for recurring-task materialization, and
its quiet hours decide when email and SMS notices are held until morning.
The inbox is never held; a critical task is never held.
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "America/New_York"
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def zone_for(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):  # a name like "America" is a folder of zones
        return ZoneInfo("UTC")


def valid_timezone(name: Optional[str]) -> bool:
    try:
        ZoneInfo(name or "")
        return True
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        return False


def valid_hhmm(value: Optional[str]) -> bool:
    return bool(value) and bool(_HHMM.match(str(value)))


async def barn_settings(db, barn_id: Optional[str]) -> Dict[str, Any]:
    if not barn_id:
        return {}
    try:
        from core.tenancy import find_barn_doc
        return await find_barn_doc(db, barn_id) or {}
    except Exception:  # a store that cannot answer means the default zone and no quiet hours
        return {}


async def barn_zone(db, barn_id: Optional[str]) -> ZoneInfo:
    return zone_for((await barn_settings(db, barn_id)).get("timezone"))


def local_day_bounds(anchor: datetime, tz: ZoneInfo) -> Tuple[datetime, datetime]:
    """The UTC instants where the barn's calendar day containing `anchor` starts and ends. In a zone whose autumn
    change repeats local midnight (Havana, the Azores), the day starts at the second midnight for that one repeated
    hour: an accepted limit, the same on GET /tasks/today."""
    local = anchor.astimezone(tz)
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _parse_hhmm(value: str) -> time:
    h, m = str(value).split(":")
    return time(int(h), int(m))


def quiet_hours_state(settings: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Whether the barn is inside its quiet hours right now, and when they end (UTC)."""
    if not settings.get("quiet_hours_enabled"):
        return {"active": False, "until": None, "enabled": False}
    start_s, end_s = settings.get("quiet_hours_start") or "21:00", settings.get("quiet_hours_end") or "06:30"
    if not (valid_hhmm(start_s) and valid_hhmm(end_s)) or start_s == end_s:
        return {"active": False, "until": None, "enabled": True}
    tz = zone_for(settings.get("timezone"))
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    start_t, end_t = _parse_hhmm(start_s), _parse_hhmm(end_s)
    today = now.date()
    if start_t < end_t:  # same-day window, e.g. 13:00 to 14:00
        start_dt = datetime.combine(today, start_t, tz)
        end_dt = datetime.combine(today, end_t, tz)
        active = start_dt <= now < end_dt
        until = end_dt if active else None
    else:  # overnight window, e.g. 21:00 to 06:30
        end_today = datetime.combine(today, end_t, tz)
        start_today = datetime.combine(today, start_t, tz)
        if now < end_today:
            active, until = True, end_today
        elif now >= start_today:
            active, until = True, end_today + timedelta(days=1)
        else:
            active, until = False, None
    return {"active": active, "until": until.astimezone(timezone.utc) if until else None, "enabled": True,
            "start": start_s, "end": end_s, "timezone": str(tz.key)}
