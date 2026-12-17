"""Recorded participant conflicts for a reviewed schedule proposal (FF-15-R009).

The proposal context already classifies arena conflicts. This adds the
trainer, horse and rider: does another recorded lesson or training session
use the same person or horse in the proposed window?

Only recorded schedule rows are evidence. EquineSync keeps no personal
availability calendar, so "no recorded conflict" never means "available",
and anything that cannot be read is "unknown", never clear. A trainer teaching at
another barn counts as a clash here (core/trainer_elsewhere.py), named as a lesson and nothing more:

* a lesson has ``start_time`` and ``duration_min`` (default 60, as LessonIn)
  and is checked for overlap;
* a training session has only ``date`` (no duration, no rider), so one on the
  proposed barn-local day is "unknown" for its trainer and horse;
* a row whose time cannot be read, a read past the row bound, an unreadable
  barn time zone, or any read failure makes the affected subjects unknown.

Rows that decide the result join the proposal's context version, so a
conflict that appears, moves or ends after review makes the confirmation
stale, while an unrelated edit to another lesson does not.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from core import barn_clock
from core.tenancy import barn_filter, find_barn_doc, resolve_barn_id

logger = logging.getLogger(__name__)
CLEAR, CONFLICT, UNKNOWN = "no_recorded_conflict", "recorded_conflict", "unknown"
NOT_APPLICABLE = "not_applicable"  # a lesson without a horse has no horse to check
SUBJECTS = ("trainer", "horse", "rider")
ROW_LIMIT = 500
_INACTIVE_STATUSES = ("cancelled", "completed", "not_ridden")
_ISO_DAY = r"^\d{4}-\d{2}-\d{2}"
# Collection -> the field holding its recorded time.
TIME_FIELD = {"lessons": "start_time", "training": "date", "planned_rides": "start_time"}
# Collection -> the kind of booking it is, named in an explained conflict ("with"; core/schedule_fences.py).
KIND = {"lessons": "lesson", "training": "training_session", "planned_rides": "planned_ride"}
# Bookings with a start and a length, read as an exact window (a lessee's planned ride, FF-07-R002 slice R, is one).
WINDOWED = ("lessons", "planned_rides")
_ROW_FIELDS = ("id", "start_time", "date", "duration_min", "status", "cancelled", "completed", "updated_at",
               "trainer_id", "trainer_user_id", "horse_id", "rider_id",
               "substitute_trainer_id", "substitute_horse_id", "substitute_rider_id")
PROJECTION = {"_id": 0, **{key: 1 for key in _ROW_FIELDS}}

Window = Tuple[datetime, datetime]


# Older lessons name their trainer only as trainer_user_id; the lesson routes (_session_scope)
# still treat that as the trainer, so the checks here do too.
LEGACY = {"trainer": "trainer_user_id"}


def _keys(subject: str) -> Tuple[str, ...]:
    return (f"substitute_{subject}_id", f"{subject}_id") + ((LEGACY[subject],) if subject in LEGACY else ())


def effective_participants(record: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The trainer, horse and rider a lesson or session currently uses."""
    out = {}
    for subject in SUBJECTS:
        value = next((record.get(key) for key in _keys(subject) if record.get(key)), None)
        out[subject] = value if isinstance(value, str) and value else None
    return out


def _inactive(row: Dict[str, Any]) -> bool:
    # A planned ride recorded not_ridden frees the horse for the rest of its window, like cancelled and completed
    # (lead, 3 Nov, from Training's #1022).
    status = row.get("status")
    return (isinstance(status, str) and status in _INACTIVE_STATUSES) or row.get("cancelled") is True or row.get("completed") is True


def group_lesson_rows_filter() -> Dict[str, Any]:
    """Exclude only the inactive lessons before a group read reaches its cap.

    Whole-field BSON types preserve _inactive's scalar semantics: an array
    containing an inactive value, or numeric1, must still be inspected.
    Other participant-check callers do not opt into this predicate.
    """
    inactive_status = {"$and": [{"$eq": [{"$type": "$status"}, "string"]},
                                {"$in": ["$status", list(_INACTIVE_STATUSES)]}]}
    inactive_flags = [{"$and": [{"$eq": [{"$type": "$" + field}, "bool"]},
                                {"$eq": ["$" + field, True]}]}
                      for field in ("cancelled", "completed")]
    return {"deleted_at": {"$exists": False},
            "$expr": {"$not": [{"$or": [inactive_status, *inactive_flags]}]}}


def _aware(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):  # a BSON date reads back as naive UTC
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _row_time(collection: str, row: Dict[str, Any], zone: ZoneInfo) -> Dict[str, Any]:
    """What is readable about a row's time: an exact window, a start, a day."""
    value = row.get(TIME_FIELD[collection])
    start = _aware(value)
    if start is not None:
        local_day = start.astimezone(zone).date()
        if collection not in WINDOWED:
            return {"day": local_day, "day_exact": True}
        minutes = row.get("duration_min", 60)
        if type(minutes) is not int or not 1 <= minutes <= 480:
            return {"start": start, "day": local_day, "day_exact": True}
        return {"window": (start, start + timedelta(minutes=minutes)), "day": local_day, "day_exact": True}
    if isinstance(value, str) and len(value) >= 10:
        try:  # a bare or naive date: the day is known only roughly, the instant not at all
            return {"day": date.fromisoformat(value[:10]), "day_exact": "T" not in value}
        except ValueError:
            pass
    return {}


def _verdict(collection: str, row: Dict[str, Any], proposed: Window, day: date,
             participants: Dict[str, Optional[str]], zone: ZoneInfo,
             last_day: Optional[date] = None) -> Tuple[List[str], Optional[str]]:
    """(subjects this row touches, CONFLICT / UNKNOWN / None for no effect)."""
    if _inactive(row):
        return [], None
    used = effective_participants(row)
    hits = [s for s in SUBJECTS if participants.get(s) and used.get(s) == participants[s]]
    if not hits:
        return [], None
    try:
        known = _row_time(collection, row, zone)
    except (OverflowError, ValueError):
        known = {}
    window = known.get("window")
    if window is not None:
        return hits, CONFLICT if window[0] < proposed[1] and proposed[0] < window[1] else None
    if "start" in known:  # a lesson start with an unreadable length: it could run up to 480 minutes
        start = known["start"]
        return hits, UNKNOWN if start < proposed[1] and proposed[0] < start + timedelta(minutes=480) else None
    if "day" not in known:
        return hits, UNKNOWN
    # A naive time's barn-local day is uncertain by one either way; a
    # training session's day is exact but it has no time window.
    reach = 0 if known["day_exact"] else 1
    # A booking across barn midnight touches both of its days.
    return hits, UNKNOWN if day - timedelta(days=reach) <= known["day"] <= (last_day or day) + timedelta(days=reach) else None


def _view(result: Dict[str, Any]) -> Dict[str, Any]:
    blockers: List[str] = []
    if any(entry["state"] == CONFLICT for entry in result.values()):
        blockers.append("participant_conflict_review_required")
    if any(entry["state"] == UNKNOWN for entry in result.values()):
        blockers.append("participant_availability_unknown")
    return {"subjects": result, "personal_availability": "not_recorded", "blockers": blockers}


def malformed_participants(record: Dict[str, Any]) -> set:
    """Subjects whose stored id is present but not a usable string."""
    out = set()
    for subject in SUBJECTS:
        for key in _keys(subject):
            value = record.get(key)
            if value is not None and value != "" and not isinstance(value, str):
                out.add(subject)
    return out


def classify(proposed: Window, day: date, participants: Dict[str, Optional[str]],
             rows: List[Tuple[str, Dict[str, Any]]], zone: ZoneInfo, *, truncated: bool = False,
             malformed: frozenset = frozenset(), explain: bool = False,
             last_day: Optional[date] = None, elsewhere: Optional[str] = None) -> Tuple[Dict[str, Any], list]:
    """Pure classification of (collection, row) pairs; returns (view, deciding rows). ``explain`` adds ``"with"``
    to a conflicting subject: the kinds of booking it overlaps (KIND), never which one or whose."""
    def initial(subject):
        if subject in malformed:
            return UNKNOWN
        if participants.get(subject):
            return CLEAR
        return NOT_APPLICABLE if subject == "horse" else UNKNOWN
    result = {subject: {"state": initial(subject), "conflict_count": 0} for subject in SUBJECTS}
    deciding = []
    for collection, row in rows:
        hits, verdict = _verdict(collection, row, proposed, day, participants, zone, last_day)
        if verdict is None:
            continue
        deciding.append([collection, row])
        for subject in hits:
            entry = result[subject]
            if verdict == CONFLICT:
                entry["state"], entry["conflict_count"] = CONFLICT, entry["conflict_count"] + 1
                if explain:
                    entry["with"] = sorted({*entry.get("with", []), KIND.get(collection, collection)})
            elif entry["state"] == CLEAR:
                entry["state"] = UNKNOWN
    if truncated:
        for entry in result.values():
            if entry["state"] == CLEAR:
                entry["state"] = UNKNOWN
    if elsewhere == CONFLICT:
        entry = result["trainer"]
        entry["state"], entry["conflict_count"] = CONFLICT, entry["conflict_count"] + 1
        if explain:
            entry["with"] = sorted({*entry.get("with", []), KIND["lessons"]})
    elif elsewhere == UNKNOWN and result["trainer"]["state"] == CLEAR:
        result["trainer"]["state"] = UNKNOWN
    return _view(result), deciding


async def _elsewhere(db, actor: Dict[str, Any], trainer: Optional[str], proposed: Window, day: date, last_day: date, session) -> Optional[str]:
    """What another barn says of this trainer in this window: a clash, unknown, or nothing."""
    from core import trainer_elsewhere
    if not trainer:
        return None
    start, end = proposed
    try:
        away = await trainer_elsewhere.read(db, [trainer], resolve_barn_id(actor), *trainer_elsewhere.days_around(start, end), session=session)
    except Exception as error:  # noqa: BLE001 - the trainer alone is unknown; the rider and horse were read here
        from pymongo.errors import PyMongoError
        if session is not None and isinstance(error, PyMongoError):
            raise  # inside a booking's transaction: it retries or is not confirmed, as assess does
        logger.exception("the trainer's lessons at other barns could not be read; the trainer is unknown")
        return UNKNOWN
    if away.clashes(trainer, start, end):
        return CONFLICT
    return UNKNOWN if trainer_elsewhere.busy(away, trainer, start, end, {day.isoformat(), last_day.isoformat()}) else None


def _unknown() -> Dict[str, Any]:
    return {"view": _view({s: {"state": UNKNOWN, "conflict_count": 0} for s in SUBJECTS}),
            "version_material": {"read": "unavailable"}}


async def _zone(db, barn_id: str) -> ZoneInfo:
    # Read directly: barn_clock.barn_settings hides a failed read behind the
    # default zone, which would shift the window and could read as clear.
    barn = await find_barn_doc(db, barn_id) or {}
    name = barn.get("timezone")
    if not name:
        return barn_clock.zone_for(None)
    return ZoneInfo(name)  # an invalid stored zone raises and reads as unknown


def _sort_key(pair) -> Tuple[str, str, str]:
    collection, row = pair
    body = json.dumps(row, sort_keys=True, default=str)
    return collection, str(row.get("id")), hashlib.sha256(body.encode()).hexdigest()


async def assess(db, actor: Dict[str, Any], lesson: Dict[str, Any], arena_data: Dict[str, Any], *,
                 session=None, explain: bool = False, lesson_filter: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Read recorded lessons and sessions for the lesson's participants.

    Returns ``{"view": ..., "version_material": ...}``. Any failure makes
    every subject unknown; it never reports a clear schedule. ``session``: read
    inside the caller's transaction (a lesson booking, FF-15-R010). ``explain``:
    a conflicting subject also names the kinds of booking it overlaps (classify).
    ``lesson_filter`` is an optional server-only predicate, applied to lessons before
    the read cap. Other collections and callers retain their existing reads.
    """
    participants = effective_participants(lesson)
    try:
        zone = await _zone(db, resolve_barn_id(actor))
        day = date.fromisoformat(arena_data["date"])
        last_day = day
        if arena_data.get("start_at"):   # the booking's real span (schedule_fences.window), across barn midnight too
            start = datetime.fromisoformat(arena_data["start_at"]).astimezone(timezone.utc)
            minutes = arena_data["minutes"]
            last_day = date.fromisoformat(arena_data["end_date"])
        else:   # an arena form's one-day window
            start_local, end_local = time.fromisoformat(arena_data["start_time"]), time.fromisoformat(arena_data["end_time"])
            minutes = (end_local.hour * 60 + end_local.minute) - (start_local.hour * 60 + start_local.minute)
            start = datetime.combine(day, start_local, zone).astimezone(timezone.utc)
        proposed = (start, start + timedelta(minutes=minutes))
        # Stored times are ISO strings, so a lexical range covers the local day
        # in any zone; rows whose time is not ISO-shaped are read separately.
        low, high = (day - timedelta(days=1)).isoformat(), (last_day + timedelta(days=2)).isoformat()
        ors = [{key: value} for subject, value in participants.items() if value for key in _keys(subject)]
        rows: List[Tuple[str, Dict[str, Any]]] = []
        truncated = False
        for collection, field in TIME_FIELD.items():
            if not ors:
                continue
            for bound in ({field: {"$gte": low, "$lt": high}}, {field: {"$not": {"$regex": _ISO_DAY}}}):
                query = {"$or": ors, **bound}
                if collection == "lessons" and lesson_filter:
                    query = {"$and": [query, lesson_filter]}
                found = await db[collection].find(barn_filter(actor, query), PROJECTION, session=session
                                                  ).sort("id", 1).limit(ROW_LIMIT + 2).to_list(ROW_LIMIT + 2)
                if collection == "lessons":
                    found = [row for row in found if row.get("id") != lesson.get("id")]
                truncated = truncated or len(found) > ROW_LIMIT
                rows.extend((collection, row) for row in found[:ROW_LIMIT])
        elsewhere = await _elsewhere(db, actor, participants.get("trainer"), proposed, day, last_day, session)
        view, deciding = classify(proposed, day, participants, rows, zone, truncated=truncated,
                                  malformed=frozenset(malformed_participants(lesson)), explain=explain, last_day=last_day,
                                  elsewhere=elsewhere)
    except Exception as error:  # noqa: BLE001 - any failure (PyMongoError, BSON decode, bad zone) is "unknown", never clear
        from pymongo.errors import PyMongoError
        if session is not None and isinstance(error, PyMongoError):
            raise  # inside a booking's transaction: it retries or is not confirmed, never booked on "unknown"
        return _unknown()
    material = {"participants": participants, "truncated": truncated, "rows": sorted(deciding, key=_sort_key),
                **({"elsewhere": elsewhere} if elsewhere else {})}  # a reviewed proposal goes stale when it changes, naming nothing
    return {"view": view, "version_material": material}
