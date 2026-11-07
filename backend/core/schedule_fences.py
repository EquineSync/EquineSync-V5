"""Fences and overlap reads shared by every booking on a horse, rider or trainer (FF-15-R010).

A booking (a lesson today; a lessee's planned ride later, FF-07-R002 slice R) runs in one snapshot transaction:
bump the subjects' fences, re-check active safety stops, read overlaps, refuse what the caller refuses, insert.

* **Fences.** One small document per subject in ``lesson_subject_fences``, ``_id`` ``"<barn>:<collection>:<id>"``
  with collection ``riders`` or ``horses``, or ``"person:trainers:<id>"`` for a trainer at any barn. A booking and a safety stop on a subject both bump it
  inside their transactions, so two of them conflict and the later one retries and sees the other: snapshot reads
  alone never conflict, and two bookings insert different documents. Seed with :func:`prepare_subject_fences`
  outside the transaction (nothing can be created inside one), bump with :func:`bump_subject_fences` inside it.
  The fence is not the rider or horse row, so a booking leaves the source version editors and hay assignments read
  from that row as it was.
* **Overlaps.** :func:`lesson_overlaps` reads the participant check reschedule uses
  (core/schedule_participant_availability.assess) inside the caller's transaction, for the booking's real span,
  across barn-local midnight too. The fences are per subject, not per day, so they hold across midnight as well.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core.tenancy import resolve_barn_id

COLLECTION = "lesson_subject_fences"
logger = logging.getLogger("equinesync.schedule_fences")

Subjects = List[Tuple[str, str]]


def lesson_subjects(doc: Dict[str, Any]) -> Subjects:
    """(fence collection, id) for the rider, horse and trainer a lesson uses (a substitute in place of the original,
    as the overlap read takes them). The trainer's fence serialises two bookings for one trainer, so an approval's
    overlap check cannot be raced."""
    subjects = [("riders", doc.get("substitute_rider_id") or doc.get("rider_id")),
                ("horses", doc.get("substitute_horse_id") or doc.get("horse_id")),
                ("trainers", doc.get("substitute_trainer_id") or doc.get("trainer_id") or doc.get("trainer_user_id"))]
    return [(collection, subject_id) for collection, subject_id in subjects if subject_id]


def _key(user: Dict[str, Any], collection: str, subject_id: str) -> str:
    if collection == "trainers":  # a person teaches at more than one barn, so two barns' bookings for them must meet here
        return f"person:{collection}:{subject_id}"
    return f"{resolve_barn_id(user)}:{collection}:{subject_id}"


async def prepare_subject_fences(db, user: Dict[str, Any], subjects: Subjects) -> None:
    """Seed each subject's fence, outside a transaction."""
    from pymongo.errors import DuplicateKeyError
    for collection, subject_id in subjects:
        try:
            await db[COLLECTION].update_one({"_id": _key(user, collection, subject_id)}, {"$setOnInsert": {"revision": 0}},
                                            upsert=True)
        except DuplicateKeyError:
            pass


async def bump_subject_fences(db, user: Dict[str, Any], subjects: Subjects, session) -> None:
    """Bump each subject's fence inside the caller's transaction. A fence that was not seeded refuses (503): a
    booking is never left unfenced."""
    for collection, subject_id in subjects:
        bumped = await db[COLLECTION].update_one({"_id": _key(user, collection, subject_id)}, {"$inc": {"revision": 1}},
                                                 session=session)
        if bumped.matched_count != 1:
            logger.warning("lesson subject fence %s:%s missing in its transaction", collection, subject_id)
            raise HTTPException(503, "Not confirmed. Refresh and try again.")


def window(start_time: Any, duration_min: Any, zone) -> Optional[Dict[str, str]]:
    """The window the participant check reads: the barn-local {"date", "start_time", "end_time"} (HH:MM), with the real
    span beside them, {"start_at" (UTC), "minutes", "end_date" (the barn day it ends on)}, so a booking crossing
    barn-local midnight is checked across both days like any other; None only when the start cannot be read. A start
    with no time zone is wall-clock time at the barn; a length that is not a positive whole number is 60 minutes. The
    end is real elapsed time, so a clock change during the booking counts; ending exactly at midnight stays on its day."""
    try:
        start = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    minutes = duration_min if type(duration_min) is int and duration_min > 0 else 60
    try:
        start = start.replace(tzinfo=zone) if start.tzinfo is None else start.astimezone(zone)
        start_at = start.astimezone(timezone.utc)
        end_at = start_at + timedelta(minutes=minutes)
        last_moment = (end_at - timedelta(microseconds=1)).astimezone(zone)
    except (OverflowError, ValueError):   # a date at the very edge of the calendar: unreadable, never a 500
        return None
    return {"date": start.date().isoformat(), "start_time": start.strftime("%H:%M"),
            "end_time": end_at.astimezone(zone).strftime("%H:%M"), "start_at": start_at.isoformat(), "minutes": minutes,
            "end_date": last_moment.date().isoformat()}


async def lesson_overlaps(db, user: Dict[str, Any], doc: Dict[str, Any], session) -> List[Dict[str, Any]]:
    """The booking's recorded trainer, rider and horse overlaps, read inside the caller's transaction:
    ``[{"subject", "state"}]`` for each of the booking's own subjects that is not clear, with ``"with"`` (the kinds
    of booking it overlaps: "lesson", "training_session", "planned_ride") on a recorded conflict. "unknown" (a time or a day that
    cannot be read) is never clear. Names no other rider, trainer or note."""
    from core import schedule_participant_availability as participant_availability
    from core.barn_clock import barn_zone
    present = [subject for subject, value in participant_availability.effective_participants(doc).items() if value]
    unknown = [{"subject": subject, "state": participant_availability.UNKNOWN} for subject in present]
    try:
        zone = await barn_zone(db, resolve_barn_id(user))
    except (TypeError, ValueError):
        return unknown
    span = window(doc.get("start_time"), doc.get("duration_min"), zone)
    if span is None:
        return unknown
    result = await participant_availability.assess(db, user, doc, span, session=session, explain=True)
    elsewhere = await _trainer_elsewhere(db, user, doc, span, session)
    out = []
    for subject, entry in result["view"]["subjects"].items():
        if subject not in present:  # a booking with no horse (or no trainer) has none to warn about
            continue
        state = entry["state"]
        if subject == "trainer" and state != participant_availability.CONFLICT:
            state = elsewhere or state
        if state == participant_availability.CONFLICT:
            out.append({"subject": subject, "state": state, "with": entry.get("with") or ["lesson"]})
        elif state == participant_availability.UNKNOWN:
            out.append({"subject": subject, "state": state})
    return out


async def _trainer_elsewhere(db, user: Dict[str, Any], doc: Dict[str, Any], span: Dict[str, Any], session) -> Optional[str]:
    """The state another barn gives the booking's trainer in its span: a clash, unknown (never clear, never a refusal, as
    here) or None. Reported as any trainer clash: a lesson, and nothing more."""
    from core import schedule_participant_availability as participant_availability
    from core import trainer_elsewhere
    trainer = participant_availability.effective_participants(doc).get("trainer")
    if not trainer:
        return None
    start = datetime.fromisoformat(span["start_at"])
    end = start + timedelta(minutes=span["minutes"])
    away = await trainer_elsewhere.read(db, [trainer], resolve_barn_id(user), *trainer_elsewhere.days_around(start, end), session=session)
    if away.clashes(trainer, start, end):
        return participant_availability.CONFLICT
    return participant_availability.UNKNOWN if trainer_elsewhere.busy(away, trainer, start, end, {span["date"], span["end_date"]}) else None
