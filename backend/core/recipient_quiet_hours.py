"""Recipient-local quiet hours for notification email (FF-29-R002). Dormant:
nothing changes unless ``COMMS_FEATURES`` names ``recipient_quiet_hours``
(it also needs ``dispatch_ledger``, which keeps each recipient's state).

Each recipient's email follows the quiet hours that apply to that person:
their own window in their own time zone when they set one, otherwise the
barn's (today's behaviour). A recipient inside their window gets a
``deferred`` delivery record (why, whose window, until when, and the event's
classification) and the email goes when their window ends. Everyone else is
sent at once. Only an event classified critical bypasses quiet hours, as
before; the delivery record says which classification applied.

Daylight-saving rule (shown with every preview): window times are read in
the recipient's time zone. A time that does not exist on a spring-forward
day (inside the skipped hour) moves forward by the length of the skip, so a
02:30 start on that night begins at 03:30. A time that occurs twice on a
fall-back day uses the first occurrence. Each delivery is keyed by event,
recipient and channel, so a window that repeats or shifts never sends the
same email twice.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from core import comms_features
from core.barn_clock import valid_hhmm, valid_timezone, zone_for

FEATURE = "recipient_quiet_hours"
SOURCE_BARN = "barn"
SOURCE_OWN = "own"
DST_RULE = ("Times are read in your time zone. On the night clocks spring forward, a time inside the skipped hour "
            "moves forward by the skip (02:30 becomes 03:30). On the night clocks fall back, a time that happens "
            "twice uses the first one. If the skip pushes a start past its end, that night has no quiet hours. "
            "Each email is sent once, however the window shifts.")
PREVIEW_DAYS = 14
# The barn clock's own defaults when a barn turned quiet hours on without times.
BARN_DEFAULT_START, BARN_DEFAULT_END = "21:00", "06:30"


def enabled() -> bool:
    return comms_features.enabled(FEATURE) and comms_features.enabled("dispatch_ledger")


def own_settings(prefs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The recipient's own window, or None when they follow the barn."""
    q = (prefs or {}).get("quiet_hours") or {}
    if q.get("source") != SOURCE_OWN:
        return None
    return {"quiet_hours_enabled": bool(q.get("enabled")), "quiet_hours_start": q.get("start"),
            "quiet_hours_end": q.get("end"), "timezone": q.get("timezone")}


def effective(prefs: Dict[str, Any], barn: Dict[str, Any]) -> Dict[str, Any]:
    own = own_settings(prefs)
    if own is not None:
        return {**own, "source": SOURCE_OWN}
    return {"quiet_hours_enabled": bool((barn or {}).get("quiet_hours_enabled")),
            "quiet_hours_start": (barn or {}).get("quiet_hours_start") or BARN_DEFAULT_START,
            "quiet_hours_end": (barn or {}).get("quiet_hours_end") or BARN_DEFAULT_END,
            "timezone": (barn or {}).get("timezone"), "source": SOURCE_BARN}


def _windows(settings: Dict[str, Any], first_day, days: int) -> List[Dict[str, Any]]:
    """The windows starting on ``days`` local days from ``first_day``, each as
    real UTC instants under DST_RULE. Dispatch and the preview both use this,
    so what the preview shows is what holds an email."""
    start_s, end_s = settings.get("quiet_hours_start"), settings.get("quiet_hours_end")
    if not settings.get("quiet_hours_enabled") or not (valid_hhmm(start_s) and valid_hhmm(end_s)) or start_s == end_s:
        return []
    tz = zone_for(settings.get("timezone"))
    overnight = start_s > end_s
    out = []
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        start, end = _instant(day, start_s, tz), _instant(day + timedelta(days=1) if overnight else day, end_s, tz)
        # A spring-forward skip can push the start past an end that exists
        # (02:30 to 03:15 on that night): there is no window that night.
        out.append({"start": start, "end": end, "skipped": end["utc"] <= start["utc"]})
    return out


def hold_until(settings: Dict[str, Any], now: Optional[datetime] = None) -> Optional[datetime]:
    """When this recipient's quiet hours end, if they are inside them now.
    Compared as UTC instants, so a repeated or skipped local hour cannot make
    a hold that has already ended, or miss one that has begun."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    today = now.astimezone(zone_for(settings.get("timezone"))).date()
    # A skipped (inverted) window can never contain "now", so it never holds.
    ends = [w["end"]["utc"] for w in _windows(settings, today - timedelta(days=1), 3)
            if w["start"]["utc"] <= now < w["end"]["utc"]]
    return max(ends) if ends else None


def _instant(day, hhmm: str, tz: ZoneInfo) -> Dict[str, Any]:
    """A local wall time on ``day`` as a UTC instant, per DST_RULE."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    wall = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)  # fold=0: first occurrence
    utc = wall.astimezone(timezone.utc)
    back = utc.astimezone(tz)
    adjusted = None
    if (back.hour, back.minute) != (hour, minute):
        adjusted = "moved_forward_spring"  # the wall time does not exist that day
    elif wall.replace(fold=1).astimezone(timezone.utc) != utc:
        adjusted = "first_of_repeated_fall"  # the wall time happens twice
    return {"utc": utc, "local": back, "adjusted": adjusted}


def preview(settings: Dict[str, Any], now: Optional[datetime] = None, days: int = PREVIEW_DAYS) -> Dict[str, Any]:
    """The windows starting in the next ``days`` days, each marked where the
    DST rule moved or chose a time, with the rule's wording."""
    out: Dict[str, Any] = {"source": settings.get("source"), "enabled": bool(settings.get("quiet_hours_enabled")),
                           "timezone": str(zone_for(settings.get("timezone")).key), "rule": DST_RULE, "windows": [],
                           "skipped_nights": []}
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    today = now.astimezone(zone_for(settings.get("timezone"))).date()
    # From yesterday, so a window already under way is shown; ended ones are not.
    for window in _windows(settings, today - timedelta(days=1), days + 2):
        start, end = window["start"], window["end"]
        if window["skipped"]:
            if start["utc"] > now:  # only nights still to come
                out["skipped_nights"].append(start["local"].strftime("%a %d %b"))
            continue
        if end["utc"] <= now:
            continue
        out["windows"].append({
            "starts_at": start["utc"].isoformat(), "ends_at": end["utc"].isoformat(),
            "starts_local": start["local"].strftime("%a %d %b %H:%M"), "ends_local": end["local"].strftime("%a %d %b %H:%M"),
            "adjusted": [a for a in (start["adjusted"], end["adjusted"]) if a],
        })
    out["windows"] = out["windows"][:days]
    out["skipped_nights"] = out["skipped_nights"][:days]
    return out


def validate(body: Dict[str, Any]) -> Dict[str, Any]:
    """The stored shape for a recipient's choice; raises ValueError on bad input."""
    source = body.get("source")
    if source == SOURCE_BARN:
        return {"source": SOURCE_BARN}
    if source != SOURCE_OWN:
        raise ValueError("Choose the barn's quiet hours or your own.")
    if not valid_timezone(body.get("timezone")):
        raise ValueError("Choose a time zone.")
    on = bool(body.get("enabled"))
    start, end = body.get("start"), body.get("end")
    if on and not (valid_hhmm(start) and valid_hhmm(end)):
        raise ValueError("Enter quiet hours as HH:MM.")
    if on and start == end:
        raise ValueError("Quiet hours need a start and an end that differ.")
    return {"source": SOURCE_OWN, "enabled": on, "start": start if on else None, "end": end if on else None,
            "timezone": body.get("timezone")}


async def windows_for(db, user_id: str, barn_id: Optional[str], *, prefs: Optional[Dict[str, Any]] = None,
                      barn: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from core.barn_clock import barn_settings
    if prefs is None:
        prefs = await db.notification_preferences.find_one({"user_id": user_id}, {"_id": 0}) or {}
    if barn is None:
        barn = await barn_settings(db, barn_id)
    return effective(prefs, barn)


def window_record(settings: Dict[str, Any], until: datetime) -> Dict[str, Any]:
    """What a deferred delivery records about the window that held it."""
    return {"source": settings.get("source"), "start": settings.get("quiet_hours_start"),
            "end": settings.get("quiet_hours_end"), "timezone": str(zone_for(settings.get("timezone")).key),
            "until": until.astimezone(timezone.utc).isoformat()}

