"""Calendar import, steps C1 and C2: read a calendar (.ics), preview what each event would become (writing nothing),
and plan the writes for the rows an importer confirms.

Founder, 15 Nov 2026 12:51Z: "calendar sync needs to be built before launch. firstly to import current lesson and
training schedules". Answers 13:40-13:42Z (relayed by the lead): "file or link"; "standing weekly lesson"; "past logged,
future planned"; "skip them" (other events); "same rider, trainer and start" (already here); "trainers and
management"; "offer to create" (minors never in bulk); "keep it sealed" (the link, Reliability's side). Design note:
shared notes calendar-import-design-2026-11-15.md. Behind ``TRAINING_FEATURES=calendar_import`` (off).

The calendar text is untrusted: a broken or unreadable event becomes a held or skipped row with words, never an
error, and the reader stops at fixed size and event caps. Reliability's link side hands its fetched text to the same
``preview``; ``commit_plan`` (step C2) re-reads everything, and each confirmed row goes through the normal lesson or
training path with its checks. An import is a one-time action that can be run again (founder, CAL-2 "one-time,
re-runnable"): a re-run never doubles what is already here, and nothing syncs in the background.

What an event becomes (the importer can pick the rider or horse before the commit; not the kind):
* a lesson: a future, one-off event that reads as a lesson, or names one of the barn's riders;
* a standing weekly lesson: a lesson that repeats every week (one row per weekday it names);
* past training: a past event that reads as training or names one of the barn's horses (a training-log entry);
* future training: a future such event (planned work on the horse's training program, so it needs one);
* skipped: anything else, all-day events, cancelled events, and events outside the import window.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

logger = logging.getLogger("equinesync.calendar_import")

IMPORTING_MANAGEMENT = frozenset({"admin", "barn_manager"})   # hold training:write (core/permissions), as trainers do
MAX_TEXT = 5_000_000          # characters of calendar text read
MAX_EVENTS = 2000             # events read; the rest are reported, not read
MAX_LINE = 20_000             # an unfolded line longer than this is unreadable
PAST_DAYS = 365               # past training older than this is skipped
FUTURE_DAYS = 365             # one-off events further ahead are skipped
TEXT_CAP = {"summary": 300, "description": 2000, "location": 300}
LESSON, STANDING, PAST_TRAINING, FUTURE_TRAINING, SKIPPED = (
    "lesson", "standing_lesson", "past_training", "future_training", "skipped")
READY, CHOOSE, HELD, ALREADY = "ready", "needs_choice", "held", "already_here"
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")

# Calendar programs that name zones their own way (Outlook's Windows names). Unknown names hold the event.
WINDOWS_ZONES = {
    "eastern standard time": "America/New_York", "central standard time": "America/Chicago",
    "mountain standard time": "America/Denver", "us mountain standard time": "America/Phoenix",
    "pacific standard time": "America/Los_Angeles", "alaskan standard time": "America/Anchorage",
    "hawaiian standard time": "Pacific/Honolulu", "atlantic standard time": "America/Halifax",
    "gmt standard time": "Europe/London", "utc": "UTC", "coordinated universal time": "UTC",
}
LESSON_WORDS = re.compile(r"\b(lessons?|private|semi-private|clinic)\b", re.I)
TRAINING_WORDS = re.compile(r"\b(training|train|schooling|school|ride|hack|lunge|longe|flatwork|flat work|jump(?:ing)?)\b",
                            re.I)


def enabled() -> bool:
    from core import training_features as tf
    return tf.enabled(tf.CALENDAR_IMPORT)


# ---------------------------------------------------------------- reading the calendar text

def _unfold(text: str) -> Iterator[str]:
    """Yields the file's lines with folds joined, one at a time (a file of blank lines never builds a list of them).
    Each line is built from its parts and joined once (appending to a string is quadratic on a file of folds), and
    stops growing past MAX_LINE: such a line is cut short, and read as unreadable below."""
    parts: Optional[List[str]] = None
    size = 0
    for match in re.finditer(r"[^\r\n]*(?:\r\n|\r|\n|$)", text):
        raw = match.group(0).rstrip("\r\n")
        if not match.group(0):
            break
        if raw[:1] in (" ", "\t") and parts is not None:
            if size <= MAX_LINE:
                parts.append(raw[1:])
                size += len(raw) - 1
            continue
        if parts is not None:
            yield "".join(parts)
        parts, size = [raw], len(raw)
    if parts is not None:
        yield "".join(parts)


def _split(line: str) -> Optional[Tuple[str, Dict[str, str], str]]:
    """NAME;PARAM=value;PARAM="quoted":VALUE -> (NAME, {PARAM: value}, VALUE); None when unreadable."""
    in_quotes, colon = False, -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon = i
            break
    if colon <= 0:
        return None
    head, value = line[:colon], line[colon + 1:]
    parts = head.split(";")
    params: Dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            key, val = part.split("=", 1)
            params[key.strip().upper()] = val.strip().strip('"')
    return parts[0].strip().upper(), params, value


def _unescape(value: str) -> str:
    out, i = [], 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append("\n" if nxt in "nN" else nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def read_events(text: Any) -> Dict[str, Any]:
    """{"events": [raw event dicts], "unread": n, "problems": [...]}. Never raises on the text itself."""
    if not isinstance(text, str) or "BEGIN:VCALENDAR" not in text.upper():
        raise HTTPException(422, {"code": "not_a_calendar",
                                  "message": "That isn't a calendar file. Choose an .ics file from your calendar."})
    truncated = len(text) > MAX_TEXT
    events: List[Dict[str, Any]] = []
    unread, problems = 0, []
    current: Optional[Dict[str, Any]] = None
    nested = 0   # inside a component of the event (an alarm), whose lines aren't the event's
    for line in _unfold(text[:MAX_TEXT]):
        if not line.strip():
            continue
        upper = line.upper()
        if upper.startswith("BEGIN:VEVENT"):
            if current is not None:   # the last event never closed: kept, and held with words, not dropped
                current["unfinished"] = True
                events.append(current)
                current = None
            if len(events) >= MAX_EVENTS:
                unread += 1
                continue
            current, nested = {"props": {}, "broken": False}, 0
            continue
        if current is None:
            continue
        if upper.startswith("END:VEVENT"):
            events.append(current)
            current = None
            continue
        if upper.startswith("BEGIN:"):
            nested += 1
            continue
        if upper.startswith("END:"):
            nested = max(0, nested - 1)
            continue
        if nested:
            continue
        if len(line) > MAX_LINE:
            current["broken"] = True
            continue
        split = _split(line)
        if split is None:
            current["broken"] = True
            continue
        name, params, value = split
        if name == "EXDATE":
            current["props"].setdefault("EXDATE", []).append((params, value))
        elif name not in current["props"]:
            current["props"][name] = (params, value)
    if current is not None:   # the file ends inside an event
        current["unfinished"] = True
        events.append(current)
    if truncated:
        problems.append("The calendar is larger than this import reads; only its start was read.")
    if unread:
        problems.append(f"{unread} more events weren't read: import at most {MAX_EVENTS} events at a time.")
    return {"events": events, "unread": unread, "problems": problems}


# ---------------------------------------------------------------- times

def _zone(name: Optional[str]) -> Optional[ZoneInfo]:
    if not name:
        return None
    cleaned = name.strip().strip('"')
    # An IANA name, or one behind a vendor prefix ("/mozilla.org/20070129_1/America/New_York").
    for candidate in (cleaned, "/".join(cleaned.strip("/").split("/")[-2:])):
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):   # OSError: "America" is a folder in tzdata
            continue
    mapped = WINDOWS_ZONES.get(cleaned.lower())
    return ZoneInfo(mapped) if mapped else None


def _when(prop: Optional[Tuple[Dict[str, str], str]], floating: ZoneInfo) -> Tuple[Any, Optional[str]]:
    """(an aware datetime, a date for an all-day value, or None; a problem or None)."""
    if not prop:
        return None, None
    params, value = prop
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
        try:
            return datetime.strptime(value[:8], "%Y%m%d").date(), None
        except ValueError:
            return None, "Its date can't be read."
    match = re.fullmatch(r"(\d{8}T\d{6})(Z?)", value)
    if not match:
        return None, "Its time can't be read."
    try:
        naive = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S")
    except ValueError:
        return None, "Its time can't be read."
    if match.group(2):
        return naive.replace(tzinfo=timezone.utc), None
    if params.get("TZID"):
        zone = _zone(params["TZID"])
        if zone is None:
            return None, "Its time zone isn't one this import knows."
        return naive.replace(tzinfo=zone), None
    return naive.replace(tzinfo=floating), None


def _duration_min(props: Dict[str, Any], start: datetime, floating: ZoneInfo) -> Tuple[Optional[int], Optional[str]]:
    """(minutes or None when the event gives no length, problem). An end it gives but can't be read is a problem,
    never a guessed hour."""
    if props.get("DTEND"):
        end, problem = _when(props.get("DTEND"), floating)
        if problem or not isinstance(end, datetime):
            return None, "Its end time can't be read."
        minutes = int((end - start).total_seconds() // 60)
        return (minutes, None) if minutes > 0 else (None, "It ends before it starts.")
    if "DURATION" not in props:
        return None, None
    raw = props["DURATION"][1].strip().upper()   # a DURATION line it gives is read; an empty one names no length
    # RFC 5545 durations: [+|-]P then weeks, or days and a time of hours, minutes and seconds.
    match = re.fullmatch(r"([+-]?)P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)", raw)
    if not match or raw.endswith("T") or not any(match.groups()[1:]):   # "P" or "PT" alone names no length
        return None, "Its length can't be read."
    sign, weeks, days, hours, mins, secs = match.groups()
    total = (int(weeks or 0) * 7 + int(days or 0)) * 1440 + int(hours or 0) * 60 + int(mins or 0) + int(secs or 0) // 60
    if sign == "-" or total <= 0:   # a lesson's length is never negative, and under a minute is no lesson
        return None, "Its length can't be read."
    return total, None


MAX_COUNT = 1000
RULE_PARTS = {"FREQ", "INTERVAL", "BYDAY", "UNTIL", "COUNT", "WKST"}   # what a weekly hold can honour


def _weekly(rule: str, start: datetime, local: datetime,
            floating: ZoneInfo) -> Tuple[Optional[List[int]], Optional[date], Optional[str]]:
    """A weekly repeat: (the barn's weekdays 0-6, the barn's last date or None for open-ended, problem). ``start`` is
    the event's start in its own zone, which is where its BYDAY days are named; ``local`` is the same moment at the
    barn. A rule a standing weekly lesson can't hold (not once a week, or only some months or weeks) is a problem."""
    parts = dict(p.split("=", 1) for p in rule.upper().split(";") if "=" in p)
    if parts.get("FREQ") != "WEEKLY" or parts.get("INTERVAL", "1") != "1":
        return None, None, "It repeats in a way a standing weekly lesson can't hold (not once a week)."
    if set(parts) - RULE_PARTS:
        return None, None, ("It repeats only in some months, weeks or days of the month: a standing weekly lesson "
                            "holds every week.")
    days = [d.strip() for d in parts.get("BYDAY", "").split(",") if d.strip()]
    if any(d not in WEEKDAYS for d in days):
        return None, None, "It repeats on days this import can't read."
    own = sorted({WEEKDAYS.index(d) for d in days} or {start.weekday()})
    shift = (local.date() - start.date()).days   # an evening exported in UTC is the day before at the barn
    weekdays = sorted({(d + shift) % 7 for d in own})
    until = None
    if parts.get("UNTIL"):
        value, _ = _when(({}, parts["UNTIL"]), floating)
        if value is None:
            return None, None, "Its last date can't be read."
        if isinstance(value, datetime):
            # RFC 5545: UNTIL bounds each lesson's start, inclusively. In the event's own zone the last day it allows
            # is UNTIL's day if the lesson's time is not after UNTIL's time, else the day before.
            # Compared as instants: on a clocks-back night the lesson's wall time can come round after UNTIL's
            # wall time and still start before UNTIL (RFC 5545 takes the first of a repeated hour).
            cutoff = value.astimezone(start.tzinfo)
            on_day = datetime.combine(cutoff.date(), start.time()).replace(tzinfo=start.tzinfo)
            last = cutoff.date() if on_day <= value else cutoff.date() - timedelta(days=1)
        else:
            last = value
        until = last + timedelta(days=shift)   # the barn's own day, shifted as its weekdays are
    elif parts.get("COUNT"):
        try:
            count = int(parts["COUNT"])
        except ValueError:
            count = 0
        if not 1 <= count <= MAX_COUNT:
            return None, None, "Its number of lessons can't be read."
        # RFC 5545: DTSTART is the first lesson, then each later day on one of the rule's weekdays. The pattern of those
        # days repeats weekly, so the (count-1)th one after DTSTART is worked out, not walked (at most 7 steps).
        first = start.date()
        if count == 1:
            last = first
        else:
            week = [first + timedelta(days=i) for i in range(1, 8) if (first + timedelta(days=i)).weekday() in own]
            weeks, index = divmod(count - 2, len(week))
            last = week[index] + timedelta(weeks=weeks)
        until = last + timedelta(days=shift)
    return weekdays, until, None


# ---------------------------------------------------------------- what each event becomes

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def _words(text: str) -> str:
    """Letters and digits only, lower case, single-spaced and padded, so " name " finds whole words."""
    return f" {_norm(re.sub(r'[^0-9A-Za-z]+', ' ', text or ''))} "


def _names_in(hay: str, people: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The people whose whole name (normalised once, in _context) appears in the text as whole words."""
    return [p for p in people if p["match"] and p["match"] in hay]


def _first_names_in(hay: str, riders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [r for r in riders if r["first"] and r["first"] in hay]


def _guess(summary: str, riders: List[Dict[str, Any]], horses: List[Dict[str, Any]]) -> str:
    if LESSON_WORDS.search(summary):
        return "lesson"
    if TRAINING_WORDS.search(summary):
        return "training"
    if riders:
        return "lesson"
    if horses:
        return "training"
    return "other"


def _key(uid: str, recurrence: Optional[str], weekday: Optional[int] = None) -> str:
    raw = f"{uid}|{recurrence or ''}|{'' if weekday is None else weekday}"
    return "cal_" + hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:24]


def _pick(people: List[Dict[str, Any]], key: str) -> List[Dict[str, Any]]:
    return [{"id": p["id"], "name": p.get(key)} for p in people]


async def _context(db, barn_id: str, trainer_id: str, viewer_id: Optional[str]) -> Dict[str, Any]:
    from core import horse_ledger_grants as hlg
    from core import training_programs as tp
    riders = await db.riders.find({"barn_id": barn_id, "deleted": {"$ne": True}},
                                  {"_id": 0, "id": 1, "full_name": 1}).to_list(None)
    # Horses still in work here: not archived, deleted, inactive or merged into another profile (as care_views reads),
    # and never one whose owner removed this trainer, or the person importing, from it (FD-27): its name isn't theirs
    # to see or match.
    fenced = {trainer_id, viewer_id} - {None, ""}
    horses = await db.horses.find({"barn_id": barn_id, "archived_at": {"$exists": False}, "deleted_at": {"$in": [None, ""]},
                                   "status": {"$nin": ["deleted", "inactive", "archived"]},
                                   "lifecycle_state": {"$ne": "merged"}},
                                  {"_id": 0, "id": 1, "name": 1, **hlg.FENCE_FIELDS}).to_list(None)
    horses = [{"id": h.get("id"), "name": h.get("name")} for h in horses
              if not any(hlg.is_removed_custodian({"id": person}, h) for person in fenced)]
    barn = await tp._barn_doc(db, barn_id) or {}
    riders = [{**r, "match": _words(r["full_name"]).strip() and _words(r["full_name"]),
               "first": _words((r["full_name"] or "").split(" ")[0])} for r in riders if r.get("id") and r.get("full_name")]
    horses = [{**h, "match": _words(h["name"]).strip() and _words(h["name"])} for h in horses if h.get("id") and h.get("name")]
    for person in riders:
        if not person["first"].strip():
            person["first"] = ""
    return {"riders": riders, "horses": horses, "barn": barn}


async def _importer(db, user: Dict[str, Any], trainer_user_id: Any) -> Tuple[str, str]:
    """(barn id, the trainer whose calendar this is). A trainer imports their own; barn management names a current
    trainer here (founder: "trainers and management")."""
    from core import barn_scope
    from core import training_programs as tp
    from core.barn_members import members  # call time: harnesses stub core modules
    from core.tenancy import resolve_barn_id
    barn_id = resolve_barn_id(user)
    role = barn_scope.role_of(user)
    if role == "trainer":
        if trainer_user_id not in (None, "", user.get("id")):
            raise HTTPException(403, "A trainer imports only their own calendar.")
        return barn_id, user["id"]
    # Management who book lessons and log training (admin, barn manager): a barn owner, who has neither, can't import
    # what they couldn't then create.
    if barn_scope.role_of(user) not in IMPORTING_MANAGEMENT:
        raise HTTPException(403, "Only trainers and barn managers can import a calendar.")
    if not isinstance(trainer_user_id, str) or not trainer_user_id:
        raise HTTPException(422, "Choose whose calendar this is: a trainer at this barn.")
    if trainer_user_id not in await members(db, barn_id, tp.TRAINER_ROLES, only=[trainer_user_id]):
        raise HTTPException(422, "Choose a current trainer at this barn.")
    return barn_id, trainer_user_id


def trainers_records(trainer_id: str) -> List[Dict[str, str]]:
    """The $or for "this trainer's" lessons or training, a substitute's included: what the preview reads as already
    here, and what a commit re-checks inside the write's transaction (the two must agree)."""
    return [{name: trainer_id} for name in ("trainer_id", "trainer_user_id", "substitute_trainer_id")]


def _now_has(row: Dict[str, Any], who: str) -> Optional[str]:
    """The trainer or horse a lesson or session has now: a substitute takes it over (POST /training/{id}/substitute,
    the lesson substitution), as the readers read it."""
    return row.get(f"substitute_{who}_id") or row.get(f"{who}_id") or (row.get("trainer_user_id") if who == "trainer" else None)


def _trained(row: Dict[str, Any], trainer_id: str) -> Optional[Tuple[Any, str]]:
    """(horse, day) of a training row this trainer has now, not cancelled; else None."""
    if row.get("cancelled") or row.get("status") == "cancelled" or _now_has(row, "trainer") != trainer_id:
        return None
    return _now_has(row, "horse"), str(row.get("date") or "")[:10]


TRAINING_FIELDS = {"_id": 0, "horse_id": 1, "substitute_horse_id": 1, "trainer_id": 1, "trainer_user_id": 1,
                   "substitute_trainer_id": 1, "date": 1, "cancelled": 1, "status": 1, "calendar_event_key": 1}


async def training_already_logged(db, barn_id: str, trainer_id: str, horse_id: str, day: str, session=None) -> bool:
    """CAL-6, inside a commit's transaction: this horse has training with this trainer that day (two files with
    different event IDs for one session, committed at once, can't both log it)."""
    rows = await db.training.find({"barn_id": barn_id, "date": {"$gte": day, "$lt": day + "~"},
                                   "$or": trainers_records(trainer_id)}, TRAINING_FIELDS,
                                  session=session).to_list(None)
    return any(_trained(row, trainer_id) == (horse_id, day) for row in rows)


async def _existing(db, barn_id: str, trainer_id: str, lo: datetime, hi: datetime, zone: ZoneInfo,
                    today: date) -> Dict[str, Any]:
    """What's already here for this trainer: lessons (rider, start), training (horse, day), standing holds and
    imported calendar IDs. A lesson stored without an offset is the barn's wall-clock time (core/lesson_leases)."""
    lessons = await db.lessons.find({"barn_id": barn_id, "$or": trainers_records(trainer_id)}, {
        "_id": 0, "rider_id": 1, "substitute_rider_id": 1, "trainer_id": 1, "trainer_user_id": 1,
        "substitute_trainer_id": 1, "start_time": 1, "cancelled": 1, "status": 1, "calendar_event_key": 1}).to_list(None)
    starts = set()
    keys = set()
    for row in lessons:
        if row.get("calendar_event_key"):
            keys.add(row["calendar_event_key"])
        if row.get("cancelled") or row.get("status") == "cancelled":
            continue
        # The lesson's trainer now: a substitute takes it over, so it is theirs, and no longer the one they cover for.
        if _now_has(row, "trainer") != trainer_id:
            continue
        try:
            when = datetime.fromisoformat(str(row.get("start_time")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=zone)
        if lo <= when <= hi:
            # The lesson's rider now: a substitute takes the lesson over, as the lesson readers read it.
            starts.add((row.get("substitute_rider_id") or row.get("rider_id"), when.astimezone(timezone.utc)))
    trained = set()
    # The event can move back into the import window after its original training session has aged out.
    training_query = {"barn_id": barn_id, "$and": [
        {"$or": trainers_records(trainer_id)},
        {"$or": [{"date": {"$gte": lo.astimezone(zone).date().isoformat()}}, {"calendar_event_key": {"$type": "string"}}]},
    ]}
    for row in await db.training.find(training_query, TRAINING_FIELDS).to_list(None):
        if row.get("calendar_event_key"):
            keys.add(row["calendar_event_key"])
        if _trained(row, trainer_id):   # the horse and trainer it has now, as for lessons
            trained.add(_trained(row, trainer_id))
    # Standing weekly lessons this trainer already holds: {(rider, weekday, HH:MM): [(starts_on, ends_on or None)]}.
    from core import lesson_openings
    openings = {o["id"]: o for o in await db[lesson_openings.OPENINGS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "status": "active"},
        {"_id": 0, "id": 1, "weekday": 1, "start": 1}).to_list(None)}
    held: Dict[Tuple[Any, Any, Any], List[Tuple[str, Optional[str]]]] = {}
    for row in await db[lesson_openings.COMMITMENTS].find(
            {"barn_id": barn_id, "status": "active", "opening_id": {"$in": sorted(openings)}},
            {"_id": 0, "opening_id": 1, "rider_id": 1, "starts_on": 1, "ends_on": 1, "calendar_event_key": 1}).to_list(None):
        if row.get("calendar_event_key"):
            keys.add(row["calendar_event_key"])
        if row.get("ends_on") and str(row["ends_on"]) < today.isoformat():   # a hold that has run out holds nothing
            continue
        opening = openings.get(row.get("opening_id")) or {}
        held.setdefault((row.get("rider_id"), opening.get("weekday"), opening.get("start")), []).append(
            (str(row.get("starts_on") or ""), str(row["ends_on"]) if row.get("ends_on") else None))
    return {"starts": starts, "trained": trained, "keys": keys, "held": held}


def _coverage(spans: List[Tuple[str, Optional[str]]], starts_on: str, ends_on: Optional[str]) -> str:
    """How the holds already here meet the series' [starts_on, ends_on or open]: "all" when one hold spans the whole
    series, "part" when some share a day with it but none spans it, "none" otherwise."""
    if any((not start or start <= starts_on) and (not end or (ends_on is not None and ends_on <= end)) for start, end in spans):
        return "all"
    if any((not end or starts_on <= end) and (not ends_on or start <= ends_on) for start, end in spans):
        return "part"
    return "none"


def _row(key: str, uid: str, kind: str, status: str, reasons: List[str], **fields: Any) -> Dict[str, Any]:
    return {"key": key, "uid": uid, "kind": kind, "status": status, "reasons": reasons, **fields}


async def _plan(db, user: Dict[str, Any], text: Any, trainer_user_id: Any, connection_id: Optional[str],
                now: Optional[datetime]) -> Dict[str, Any]:
    """The preview's working: who imports, the barn's riders and horses, what's already here, and every row."""
    from core import barn_clock
    barn_id, trainer_id = await _importer(db, user, trainer_user_id)
    read = read_events(text)
    ctx = await _context(db, barn_id, trainer_id, user.get("id"))
    zone = barn_clock.zone_for(ctx["barn"].get("timezone"))
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(zone).date()
    existing = await _existing(db, barn_id, trainer_id, now - timedelta(days=PAST_DAYS + 1),
                               now + timedelta(days=FUTURE_DAYS + 1), zone, today)
    rows: List[Dict[str, Any]] = []
    for event in read["events"]:
        try:
            rows.extend(_rows_for(event, ctx, existing, zone, now, today))
        except Exception:  # noqa: BLE001 - untrusted text (a date at the calendar's edge, say) holds its event only
            uid = str((event["props"].get("UID") or ({}, ""))[1]).strip()[:500] or "unreadable"
            rows.append(_row(_key(uid, None), uid, SKIPPED, HELD, ["Part of this event can't be read."]))
    # Two events sharing an ID (an export that reuses a UID) can't be told apart by key, so neither is imported.
    shared = {key for key, n in Counter(row["key"] for row in rows).items() if n > 1}
    for row in rows:
        row["connection_id"] = connection_id
        if row["key"] in shared:   # every copy, so the commit (which keeps one row per key) answers as the preview
            row["status"], row["reasons"] = HELD, [SAME_ID]
        elif row["status"] == ALREADY and row["kind"] in (LESSON, PAST_TRAINING) and row["key"] not in existing["keys"]:
            row["can_choose_another_participant"] = True
    return {"barn_id": barn_id, "trainer_id": trainer_id, "ctx": ctx, "existing": existing, "zone": zone, "now": now,
            "today": today, "rows": rows, "problems": read["problems"]}


async def preview(db, user: Dict[str, Any], text: Any, *, trainer_user_id: Any = None,
                  connection_id: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Every event in the calendar as a row: what it would become, who it matches, and whether it's ready."""
    plan = await _plan(db, user, text, trainer_user_id, connection_id, now)
    counts: Dict[str, int] = {}
    for row in plan["rows"]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {"trainer_user_id": plan["trainer_id"], "barn_timezone": str(plan["zone"].key),
            "participant_options": {"riders": _pick(plan["ctx"]["riders"], "full_name"),
                                    "horses": _pick(plan["ctx"]["horses"], "name")},
            "today": plan["today"].isoformat(), "rows": plan["rows"], "counts": counts, "problems": plan["problems"]}


# ---------------------------------------------------------------- step C2: what a commit creates

MAX_COMMIT = 300   # rows confirmed in one commit; each is its own checked write
ALREADY_IMPORTED = "Already imported from this calendar."
ALREADY_TRAINED = "This horse already has training logged with this trainer that day."
DUPLICATE = "duplicate"   # a commit-only status: a second copy of a row in the same file
DUPLICATE_LESSON = ("Another event in this file is the same lesson (same rider, trainer and start), so this copy is "
                    "left out.")
DUPLICATE_TRAINING = ("Another event in this file is this horse's training with this trainer that day, so this copy is "
                      "left out.")
SAME_ID = ("Another event in this calendar file has the same event ID (or, with no ID, the same title and start), so "
           "neither can be told apart; fix it in the calendar, or add it by hand.")
LATER = "Standing weekly lessons and planned training aren't imported yet; only one-off lessons and past training are."
REQUEST_TAIL = " Choose another time or decline."   # the lesson-request wording _book_lesson's clash refusal ends with


def refusal_for_import(detail: Any) -> Any:
    """A row's refusal in an importer's words: the lesson path's clash refusal is worded for a lesson request ("Choose
    another time or decline."), which an importer can do neither of."""
    message = detail.get("message") if isinstance(detail, dict) else None
    if isinstance(message, str) and message.endswith(REQUEST_TAIL):
        return {**detail, "message": message[: -len(REQUEST_TAIL)] + " It wasn't imported."}
    return detail


def _result(key: str, status: str, reasons: List[str], **fields: Any) -> Dict[str, Any]:
    return {"key": key, "status": status, "reasons": reasons, **fields}


def reviewed_match(row):
    """Baseline displayed before a person's optional rider/horse override, as used by both input modes."""
    if row["kind"] == LESSON:
        horses = row.get("horses") or []
        horse_id = horses[0]["id"] if len(horses) == 1 else None
    else:
        horse_id = row.get("horse_id")
    return {"start": row.get("start"), "rider_id": row.get("rider_id"), "horse_id": horse_id}


def review_context(zone, rows):
    # Bind the displayed candidates too: two different ambiguous matches can both resolve to null.
    # A new booking affects occupancy, not inference. Event and directory order are insignificant.
    records = []
    for row in rows:
        candidates = [sorted((p["id"], p["name"]) for p in row.get(field, [])) for field in ("riders", "horses")]
        records.append(json.dumps([row["key"], row["kind"], reviewed_match(row), candidates],
                                  sort_keys=True, separators=(",", ":")))
    return hashlib.sha256(json.dumps([str(zone), sorted(records)], separators=(",", ":")).encode()).hexdigest()


async def commit_plan(db, user: Dict[str, Any], text: Any, *, trainer_user_id: Any = None, choices: Any = None,
                      connection_id: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The writes a commit makes, re-read from the calendar text and today's records (a preview is never trusted):
    {"trainer_id", "actions": [{key, kind, fields, stamp}], "results": [rows not written, with words]}.

    ``choices``: the rows the importer confirms, [{"key", "rider_id"?, "horse_id"?}]; a rider or horse they pick must
    be one the preview could match (this barn's, never a removed or merged horse). Each action then goes through the
    normal lesson or training path, with all of its checks, one at a time."""
    if not isinstance(choices, list) or not choices or len(choices) > MAX_COMMIT:
        raise HTTPException(422, f"Choose between 1 and {MAX_COMMIT} rows to import.")
    plan = await _plan(db, user, text, trainer_user_id, connection_id, now)
    rows = {row["key"]: row for row in plan["rows"]}
    riders = {r["id"] for r in plan["ctx"]["riders"]}
    horses = {h["id"] for h in plan["ctx"]["horses"]}
    existing, trainer_id, stamped_at = plan["existing"], plan["trainer_id"], plan["now"].isoformat()
    actions: List[Dict[str, Any]] = []
    results: List[Dict[str, Any]] = []
    seen = set()
    queued_starts, queued_trained = set(), set()   # what earlier rows of this commit will write (not records yet)
    for choice in choices:
        key = choice.get("key") if isinstance(choice, dict) else None
        if not isinstance(key, str) or key in seen:
            continue
        seen.add(key)
        row = rows.get(key)
        if "reviewed_match" in choice and (row is None or choice["reviewed_match"] != reviewed_match(row)):
            raise HTTPException(409, {"code": "calendar_preview_required",
                                      "message": "The time or participant match changed. Preview the calendar again."})
        if row is None:
            results.append(_result(key, "not_found", ["This event isn't in the calendar file any more."]))
            continue
        # "Already here" for the rider or horse the preview matched says nothing of another the importer picks (the
        # pick is checked as itself below); an event already imported stays already here whatever is picked.
        participant = "rider_id" if row["kind"] == LESSON else "horse_id"
        picked = choice.get(participant)
        repicked = row.get("can_choose_another_participant") and isinstance(picked, str) and picked != row.get(participant)
        if row["status"] in (SKIPPED, HELD, ALREADY) and not repicked:   # first: a held standing lesson isn't "later"
            results.append(_result(key, row["status"], row["reasons"], kind=row["kind"]))
            continue
        if row["kind"] in (STANDING, FUTURE_TRAINING):
            results.append(_result(key, "later", [LATER], kind=row["kind"]))
            continue
        stamp = {"calendar_event_key": key, "calendar_uid": row["uid"], "calendar_connection_id": connection_id,
                 "calendar_trainer_id": trainer_id, "imported_from": "calendar", "imported_by_user_id": user.get("id"), "imported_at": stamped_at}
        picked_horse = choice.get("horse_id")
        if picked_horse is not None and not (isinstance(picked_horse, str) and picked_horse in horses):
            results.append(_result(key, "needs_choice", ["Pick a horse at this barn."], kind=row["kind"]))
            continue
        if row["kind"] == LESSON:
            rider_id = choice.get("rider_id") or row.get("rider_id")
            if not (isinstance(rider_id, str) and rider_id in riders):
                results.append(_result(key, "needs_choice", ["Pick the rider: one at this barn."], kind=LESSON))
                continue
            slot = (rider_id, datetime.fromisoformat(row["start"]).astimezone(timezone.utc))
            if slot in existing["starts"]:
                results.append(_result(key, ALREADY, ["This rider already has a lesson with this trainer at this time."],
                                       kind=LESSON))
                continue
            if slot in queued_starts:
                results.append(_result(key, DUPLICATE, [DUPLICATE_LESSON], kind=LESSON))
                continue
            # A horse picked; none, when the importer clears the match ("horse_id": null); else the one horse matched.
            matched = row["horses"][0]["id"] if len(row.get("horses") or []) == 1 else None
            horse_id = picked_horse or (None if "horse_id" in choice else matched)
            queued_starts.add(slot)
            actions.append({"key": key, "kind": LESSON, "stamp": stamp, "fields": {
                "rider_id": rider_id, "horse_id": horse_id, "trainer_id": trainer_id, "start_time": row["start"],
                # No calendar title: focus is shown to the rider's family (rider history), and a trainer's private
                # titles can name others or say anything; the trainer still has it in their own calendar.
                "duration_min": row["duration_min"], "focus": None,
                "notes": "Imported from the trainer's calendar."}})
        else:   # past training: a training-log entry for that day
            horse_id = picked_horse or row.get("horse_id")
            if horse_id not in horses:
                results.append(_result(key, "needs_choice", ["Pick the horse: one at this barn."], kind=PAST_TRAINING))
                continue
            day = row["start"][:10]
            if (horse_id, day) in existing["trained"]:
                results.append(_result(key, ALREADY, [ALREADY_TRAINED],
                                       kind=PAST_TRAINING))
                continue
            if (horse_id, day) in queued_trained:
                results.append(_result(key, DUPLICATE, [DUPLICATE_TRAINING], kind=PAST_TRAINING))
                continue
            queued_trained.add((horse_id, day))
            actions.append({"key": key, "kind": PAST_TRAINING, "stamp": stamp, "fields": {
                "horse_id": horse_id, "date": day, "trainer_id": trainer_id,
                "notes": row.get("title") or "Imported from the trainer's calendar."}})
    result = {"trainer_id": trainer_id, "actions": actions, "results": results}
    if connection_id is not None:
        result["review_context"] = review_context(plan["zone"], plan["rows"])
    return result


def _rows_for(event: Dict[str, Any], ctx: Dict[str, Any], existing: Dict[str, Any], zone: ZoneInfo,
              now: datetime, today: date) -> List[Dict[str, Any]]:
    props = event["props"]
    text = lambda name: _unescape((props.get(name) or ({}, ""))[1])[: TEXT_CAP.get(name.lower(), 300)]  # noqa: E731
    summary, description = text("SUMMARY"), text("DESCRIPTION")
    uid = (props.get("UID") or ({}, ""))[1].strip()[:500]
    recurrence = (props.get("RECURRENCE-ID") or ({}, ""))[1].strip() or None
    if not uid:
        uid = "nouid-" + hashlib.sha256(f"{summary}|{(props.get('DTSTART') or ({}, ''))[1]}".encode()).hexdigest()[:16]
    shown = {"title": summary, "description": description}
    if event.get("unfinished"):
        return [_row(_key(uid, recurrence), uid, SKIPPED, HELD,
                     ["This event isn't closed in the calendar file (it has no END:VEVENT)."], **shown)]
    if event["broken"]:
        return [_row(_key(uid, recurrence), uid, SKIPPED, HELD, ["Part of this event can't be read."], **shown)]
    if (props.get("STATUS") or ({}, ""))[1].strip().upper() == "CANCELLED":
        return [_row(_key(uid, recurrence), uid, SKIPPED, SKIPPED, ["Cancelled in the calendar."], **shown)]
    start, problem = _when(props.get("DTSTART"), zone)
    if problem or start is None:
        return [_row(_key(uid, recurrence), uid, SKIPPED, HELD, [problem or "It has no start time."], **shown)]
    if not isinstance(start, datetime):
        return [_row(_key(uid, recurrence), uid, SKIPPED, SKIPPED, ["An all-day event, with no time to book."], **shown)]
    local = start.astimezone(zone)
    hay = _words(f"{summary}\n{description}")
    riders = _names_in(hay, ctx["riders"])
    horses = _names_in(hay, ctx["horses"])
    first_only = [] if riders else _first_names_in(hay, ctx["riders"])
    kind_guess = _guess(summary, riders or first_only, horses)
    found = {"start": local.isoformat(), **shown,
             "riders": _pick(riders or first_only, "full_name"), "horses": _pick(horses, "name")}
    if kind_guess == "other":   # skipped before its length is read: an event that isn't ours is never held for it
        return [_row(_key(uid, recurrence), uid, SKIPPED, SKIPPED,
                     ["Not a lesson or training: it names no rider or horse here and doesn't read as either."], **found)]
    duration, problem = _duration_min(props, start, zone)
    if problem:
        return [_row(_key(uid, recurrence), uid, SKIPPED, HELD, [problem], **found)]
    # An event with no end or length takes the lesson form's own default hour.
    when = {**found, "duration_min": min(duration or 60, 480)}
    rule = (props.get("RRULE") or ({}, ""))[1].strip()
    if recurrence:
        return [_row(_key(uid, recurrence), uid, SKIPPED, SKIPPED,
                     ["A change to one week of a repeating event: a standing weekly lesson follows the whole series."],
                     **when)]
    if props.get("RDATE"):   # extra dates added to the event, which neither a one-off nor a weekly lesson can hold
        return [_row(_key(uid, None), uid, SKIPPED, HELD,
                     ["The calendar adds extra dates to this event (RDATE): import each of those lessons on its own."],
                     **when)]
    if rule:
        if kind_guess != "lesson":
            return [_row(_key(uid, None), uid, SKIPPED, HELD,
                         ["Repeating training can't be imported: training is logged or planned day by day."], **when)]
        weekdays, until, problem = _weekly(rule, start, local, zone)
        if problem:
            return [_row(_key(uid, None), uid, STANDING, HELD, [problem], **when)]
        if until is not None and until < today:
            return [_row(_key(uid, None), uid, STANDING, SKIPPED, ["This repeating lesson has already ended."], **when)]
        if not _keeps_barn_time(start, local, zone, until, weekdays, today):
            return [_row(_key(uid, None), uid, STANDING, HELD,
                         ["Its time at the barn moves when the clocks change (the calendar sets it in another time zone). "
                          "Set it in the barn's time zone and import it again."], **when)]
        rows = [_standing_row(uid, day, local, until, today, riders, first_only, existing, when) for day in weekdays]
        skipped, unreadable = _skipped_weeks(props.get("EXDATE") or [], zone, today)
        notes = []
        if skipped:   # a standing hold holds every week: the weeks the calendar skips are named, not silently held
            notes.append(f"The calendar skips {len(skipped)} week{'s' if len(skipped) != 1 else ''} of this series "
                         f"({', '.join(skipped)}). A standing weekly lesson holds every week, so cancel those weeks "
                         f"after importing.")
        if unreadable:
            notes.append("The calendar skips weeks of this series that can't be read: check the series by hand.")
        for row in rows:
            if row["status"] in (READY, CHOOSE):
                row["reasons"] = row["reasons"] + notes
                row["skipped_weeks"] = skipped
        return rows
    if kind_guess == "lesson":
        return [_lesson_row(uid, start, local, now, riders, first_only, existing, when)]
    return [_training_row(uid, start, local, now, today, horses, existing, when)]


def _keeps_barn_time(start: datetime, local: datetime, zone: ZoneInfo, until: Optional[date],
                     weekdays: List[int], today: date) -> bool:
    """A weekly series keeps the weekday and time it had at the barn on DTSTART for every lesson of the year the hold
    starts with (each lesson at its own zone's wall clock, as RFC 5545 repeats it). A series set in UTC, in a zone whose
    clocks change on other dates, or begun years ago under rules that have since changed, doesn't. Every day of the
    series is checked, from the later of DTSTART and today to its last lesson: clocks change on any weekday."""
    wall = start.replace(tzinfo=None)
    shift = (local.date() - start.date()).days
    own = {(w - shift) % 7 for w in weekdays}   # the series' days in its own zone
    first = max(0, (today - timedelta(days=shift) - wall.date()).days)   # the lessons the hold will hold, not 2005's
    for offset in range(first, first + 371):
        day = wall + timedelta(days=offset)
        if day.weekday() not in own:
            continue
        # Stop at the series' end: its last lesson is ``until`` at the barn, which is ``until - shift`` in the
        # event's own days. A clock change after the last lesson moves nothing.
        if until is not None and day.date() + timedelta(days=shift) > until:
            break
        occurrence = day.replace(tzinfo=start.tzinfo).astimezone(zone)
        if (occurrence.date() - day.date()).days != shift or occurrence.time() != local.time():
            return False
    return True


def _skipped_weeks(exdates: List[Tuple[Dict[str, str], str]], zone: ZoneInfo, today: date) -> Tuple[List[str], bool]:
    """(the barn's dates, from today on, that the calendar's EXDATE lines take out of the series; whether any of them
    couldn't be read)."""
    out, unreadable = set(), False
    for params, value in exdates:
        for part in value.split(","):
            when, problem = _when((params, part.strip()), zone)
            if problem or when is None:
                unreadable = True
                continue
            day = when.astimezone(zone).date() if isinstance(when, datetime) else when
            if day >= today:
                out.add(day.isoformat())
    return sorted(out), unreadable


def _rider_state(riders: List[Dict[str, Any]], first_only: List[Dict[str, Any]]) -> Tuple[Optional[str], List[str], str]:
    if len(riders) == 1:
        return riders[0]["id"], [], READY
    if len(riders) > 1:
        return None, ["It names more than one rider here: pick the rider."], CHOOSE
    if first_only:
        return None, ["Only a first name matches: confirm the rider."], CHOOSE
    return None, ["No rider here matches this event: pick one, or add them."], CHOOSE


def _lesson_row(uid, start, local, now, riders, first_only, existing, when) -> Dict[str, Any]:
    key = _key(uid, None)
    if start <= now:
        return _row(key, uid, SKIPPED, SKIPPED, ["A past lesson: only lessons still to come are imported."], **when)
    if start > now + timedelta(days=FUTURE_DAYS):
        return _row(key, uid, SKIPPED, SKIPPED, ["More than a year ahead."], **when)
    rider_id, reasons, status = _rider_state(riders, first_only)
    if key in existing["keys"]:
        return _row(key, uid, LESSON, ALREADY, [ALREADY_IMPORTED], rider_id=rider_id, **when)
    if rider_id and (rider_id, start.astimezone(timezone.utc)) in existing["starts"]:
        return _row(key, uid, LESSON, ALREADY, ["This rider already has a lesson with this trainer at this time."],
                    rider_id=rider_id, **when)
    return _row(key, uid, LESSON, status, reasons, rider_id=rider_id, **when)


def _standing_row(uid, weekday, local, until, today, riders, first_only, existing, when) -> Dict[str, Any]:
    key = _key(uid, None, weekday)
    days_ahead = (weekday - today.weekday()) % 7
    first = today + timedelta(days=days_ahead)
    if local.date() > first:   # a series that starts later starts on its own first week
        first = local.date() + timedelta(days=(weekday - local.date().weekday()) % 7)
    weekly = {"weekday": weekday, "start_time": local.strftime("%H:%M"), "starts_on": first.isoformat(),
              "ends_on": until.isoformat() if until else None}
    if until is not None and first > until:   # the series ends before this weekday comes round again
        return _row(key, uid, STANDING, SKIPPED, ["No weeks of this repeating lesson are left on this day."],
                    weekly=weekly, **when)
    rider_id, reasons, status = _rider_state(riders, first_only)
    if key in existing["keys"]:
        return _row(key, uid, STANDING, ALREADY, [ALREADY_IMPORTED], rider_id=rider_id, weekly=weekly, **when)
    covered = _coverage(existing["held"].get((rider_id, weekday, weekly["start_time"]), []), weekly["starts_on"],
                        weekly["ends_on"]) if rider_id else "none"
    if covered == "all":
        return _row(key, uid, STANDING, ALREADY, ["This rider already holds this weekly time with this trainer."],
                    rider_id=rider_id, weekly=weekly, **when)
    if covered == "part":   # some weeks held, others not: never all "already here", and never a second hold on top
        return _row(key, uid, STANDING, HELD,
                    ["This rider holds this weekly time with this trainer for only part of the series: end or extend "
                     "that hold first."], rider_id=rider_id, weekly=weekly, **when)
    return _row(key, uid, STANDING, status, reasons, rider_id=rider_id, weekly=weekly, **when)


def _training_row(uid, start, local, now, today, horses, existing, when) -> Dict[str, Any]:
    key = _key(uid, None)
    day = local.date()
    past = start <= now
    kind = PAST_TRAINING if past else FUTURE_TRAINING
    if past and day < today - timedelta(days=PAST_DAYS):
        return _row(key, uid, SKIPPED, SKIPPED, ["Training more than a year ago."], **when)
    if not past and day > today + timedelta(days=FUTURE_DAYS):
        return _row(key, uid, SKIPPED, SKIPPED, ["More than a year ahead."], **when)
    horse_id = horses[0]["id"] if len(horses) == 1 else None
    if key in existing["keys"]:
        return _row(key, uid, kind, ALREADY, [ALREADY_IMPORTED], horse_id=horse_id, **when)
    if horse_id is None:
        reason = "It names more than one horse here: pick the horse." if horses else \
            "No horse here matches this event: pick one, or add it."
        return _row(key, uid, kind, CHOOSE, [reason], horse_id=None, **when)
    if (horse_id, day.isoformat()) in existing["trained"]:
        return _row(key, uid, kind, ALREADY, [ALREADY_TRAINED],
                    horse_id=horse_id, **when)
    reasons = [] if past else ["Planned on the horse's training program when imported; held if no program covers the day."]
    return _row(key, uid, kind, READY, reasons, horse_id=horse_id, **when)


# ---------------------------------------------------------------- one summary notice per import run (C2-1)

SUMMARY_TITLE = "Lessons booked"


def _lessons(count: int) -> str:
    return f"{count} lesson{'' if count == 1 else 's'} {'was' if count == 1 else 'were'}"


def _summary_text(parts: Dict[str, Any]) -> str:
    """One person's summary: the trainer's, a rider's own, and a guardian's by each rider they are told about. A
    guardian's names only riders they are told about; a rider's and the trainer's name no rider."""
    lines = []
    if parts.get("trainer"):
        lines.append(f"{_lessons(parts['trainer'])} booked from your calendar.")
    if parts.get("rider"):
        lines.append(f"{_lessons(parts['rider'])} booked for you from your trainer's calendar.")
    for name, count in sorted((parts.get("guardian") or {}).items()):
        lines.append(f"{_lessons(count)} booked for {name} from the trainer's calendar.")
    return " ".join(lines)


async def send_summary(db, user: Dict[str, Any], barn_id: str, lesson_ids: List[str]) -> Dict[str, int]:
    """Founder FQ-C2 C2-1 (18 Nov 2026): the lessons one import booked tell each person once, in one summary, instead
    of a "Lesson booked" notice per lesson (the commit drops each one's own, in its transaction). Who is told is the
    lesson-notice rule for each lesson (lesson_notices.booked_audience): the trainer about all of them, a rider or
    guardian about their rider's, never the importer, never a withheld guardian. A skipped guardian is recorded as a
    lesson notice records one (a case row, counts only, or an audit row), once per run.

    A lesson whose audience is uncertain (who is withheld could not be read) is left out of the summary and its own
    "booked" notice is owed again, for the notice retry (lesson_notices.sweep) to deliver as for any lesson; when the
    audience can't be read at all, every lesson's is. Nothing is recorded as skipped for those.

    Only while ``lesson_notices`` is on. Sent once, after the run: the summary itself has no outbox, so a failed write
    is counted and not sent again (a named limit). Never raises. Returns counts: sent, skipped, failed (people) and
    requeued (lessons whose own notice is owed again)."""
    from core import audit, in_app_notices, lesson_notices
    from core.safeguarding import record_case_row
    counts = {"sent": 0, "skipped": 0, "failed": 0, "requeued": 0}
    if not lesson_ids:
        return counts
    run = hashlib.sha256(("|".join(sorted(lesson_ids))).encode()).hexdigest()[:24]   # the same booked lessons, one id
    told: Dict[str, Dict[str, Any]] = {}
    skipped = set()
    held: Counter = Counter()   # (guardian, reason, case id or None): lessons they were not told about
    requeue: List[str] = []     # lessons told per lesson after all, by the notice retry
    try:
        lessons = await db.lessons.find({"barn_id": barn_id, "id": {"$in": list(lesson_ids)}}, {"_id": 0}).to_list(None)
        for lesson in lessons:
            audience, cases, uncertain, name = await lesson_notices.booked_audience(db, lesson, user.get("id"))
            if uncertain:
                requeue.append(lesson["id"])
                continue
            for person, (role, reason) in audience.items():
                if reason is not None:
                    skipped.add(person)
                    if role == "guardian":
                        held[(person, reason, cases.get(person))] += 1
                    continue
                parts = told.setdefault(person, {})
                if role == "guardian":
                    parts.setdefault("guardian", Counter())[name] += 1
                else:
                    parts[role] = parts.get(role, 0) + 1
    except Exception:
        logger.exception("calendar import: the summary's audience was not read; each lesson's notice is owed again")
        told, skipped, held, requeue = {}, set(), Counter(), list(lesson_ids)
    for lesson_id in requeue:
        try:
            await db.lessons.update_one({"id": lesson_id, "barn_id": barn_id},
                                        lesson_notices.with_owed({}, "booked", lesson_id, user.get("id")))
            counts["requeued"] += 1
        except Exception:
            logger.exception("calendar import: a lesson's notice could not be owed again")
            counts["failed"] += 1
    now = datetime.now(timezone.utc).isoformat()
    for person, parts in told.items():
        notice = {"id": f"calendar-import-{run}-{person}", "user_id": person, "barn_id": barn_id, "event_id": run,
                  "event_type": "lesson.calendar_import", "category": "training", "title": SUMMARY_TITLE,
                  "summary": _summary_text(parts), "link": "/lessons" if parts.get("trainer") else "/my-lessons",
                  "link_label": "View", "task_id": None, "subject_horse_ids": [], "occurred_at": now,
                  "read_at": None, "created_at": now}
        try:
            await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True)
            counts["sent"] += 1
        except Exception:
            logger.exception("calendar import: a summary notice was not written")
            counts["failed"] += 1
    counts["skipped"] = len(skipped - set(told))   # people told nothing (one told of another rider is told)
    for (person, reason, case), lessons in held.items():
        try:
            if case:   # C48: a case guardian's row is a case row, counts only
                await record_case_row(db, "safeguarding.guardian_notice_held", case, barn_id, {"held": lessons})
            else:
                await audit.record(action="lesson.guardian_notice_skipped", user=None, request=None, barn_id=barn_id,
                                   resource_type="calendar_import", resource_id=run, outcome="success",
                                   metadata={"guardian_user_id": person, "reason": reason, "op": "booked",
                                             "lessons": lessons}, _db=db)
        except Exception:
            logger.exception("calendar import: a skipped guardian's row was not written")
    return counts
