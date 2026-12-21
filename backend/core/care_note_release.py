"""Owner transparency T4: the owner side taps "Show notes" (founder, 31 Oct 2026 18:21Z, Q1-Q4).

Care notes are the owner's to read (founder, 31 Oct 2026 15:21Z). Text written once staff were told so is shown
as written; text written before is legacy: the barn reviews it (T5), and it is released 14 days after the release
instant unless the barn moved it to a staff note. Until then the owner side sees that a note is under review.

CARE_NOTES_RELEASE_FROM is that instant (ISO 8601). Unset or unreadable: dormant, and every read is as before. In
each environment it is never earlier than the deploy that put T3b's "The horse's owner can read this" labels live
there (staff could not know before): on staging the deploy carrying #849, on production the founder's promotion.
Record which deploy set it.

CARE_NOTES_REVIEW_ENABLED is T5's switch (the barn's review list). Until it is on, legacy text stays under review:
neither a review marker nor the 14-day release counts (lead, 1 Nov 2026), so nothing is released by time alone
before the barn can review it.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

AUTO_RELEASE_DAYS = 14
REVIEW_FIELD = "notes_review"  # T5 writes {"state": "released" | "moved", ...} on a reviewed row
UNDER_REVIEW = "under_review"
# A note typed once for a task on several horses, to a reader who may not read every one of them (core.task_event_scope):
# where the note would have been shown, the owner side is told that there is one, never what it says.
SHARED_TASK = "shared_task"
# What the owner side sees where the barn moved a legacy note to a staff note: nothing, as if the record had no note.
# Founder, 1 Nov 2026 05:14Z: "If staff decides to keep a private note then do not notify owner." No marker, no
# placeholder, no notification. The staff-side audit entry of the move stays.
MOVED_PLACEHOLDER: Optional[str] = None

# The typed text each kind of record can hold, and every time that text may date from (T4/T5 share these).
CHECK_TEXT_PATHS = (("general", "observation", "Observation"), ("hay_access", "exception", "Exception"),
                    ("feed", "missed_reason", "Missed reason"))
EVENT_NOTE_KEYS = ("notes", "reason")
EVENT_TYPED_AT = ("completed_at", "reassigned_at", "corrected_at")


def _parse(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def release_from() -> Optional[datetime]:
    return _parse(os.environ.get("CARE_NOTES_RELEASE_FROM"))


def enabled() -> bool:
    return release_from() is not None


REVIEW_ENV = "CARE_NOTES_REVIEW_ENABLED"


def review_enabled() -> bool:
    return os.environ.get(REVIEW_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _text(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value.strip() else None


def check_texts(row: Dict[str, Any]) -> Dict[str, str]:
    """A daily check's typed text: its notes and DailyCheckDrawer's free-text payload inputs (flags are not notes)."""
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    out = {"Notes": _text(row.get("notes"))}
    for group, key, label in CHECK_TEXT_PATHS:
        section = payload.get(group)
        out[label] = _text(section.get(key)) if isinstance(section, dict) else None
    return {k: v for k, v in out.items() if v}


def check_written_at(row: Dict[str, Any]) -> tuple:
    """A queued check is typed on the device before the server receives it; a check confirmed from an AI draft
    quotes a source typed earlier, at a time the row does not carry, so it counts as legacy."""
    return (row.get("created_at"), row.get("checked_at"), *((row["queued_at"],) if row.get("queued_at") else ()),
            *((None,) if row.get("ai_care_review") else ()))


def alert_texts(row: Dict[str, Any]) -> Dict[str, str]:
    """An alert's typed text is its resolution note; trigger codes are not notes."""
    note = _text(row.get("resolution_note"))
    return {"Resolution": note} if note else {}


def alert_written_at(row: Dict[str, Any]) -> tuple:
    """Triggers date from the first check; a resolution note from the close: both must be current."""
    return (row.get("first_seen_at"), row.get("closed_at") or row.get("first_seen_at"))


def event_texts(event: Dict[str, Any]) -> Dict[str, str]:
    """A task event's typed text: its note and reason, written when it happened (a title or payload predates it)."""
    raw = event.get("payload_snapshot") or {}
    return {k: raw[k] for k in EVENT_NOTE_KEYS if _text(raw.get(k))}


def event_written_at(event: Dict[str, Any]) -> tuple:
    """The earliest of the server time and the time its text was typed (a device's completed_at, a recovered
    reassignment or a replayed correction)."""
    raw = event.get("payload_snapshot") or {}
    return (event.get("occurred_at"),) + tuple(raw[k] for k in EVENT_TYPED_AT if raw.get(k))


def is_legacy(written_at: Iterable[Any]) -> bool:
    """Text written before the release instant (or at a time that cannot be read): the barn reviews it (T5)."""
    start = release_from()
    if start is None:
        return False
    times = [_parse(t) for t in written_at]
    return not (times and all(times) and min(times) >= start)


def held_state(row: Dict[str, Any]) -> Optional[str]:
    """What the owner side sees for text it may not read yet: under review, or for a note moved to a staff note,
    MOVED_PLACEHOLDER (nothing: founder, 1 Nov 2026 05:14Z)."""
    if (row.get(REVIEW_FIELD) or {}).get("state") == "moved":
        return MOVED_PLACEHOLDER
    return UNDER_REVIEW


def releasable(row: Dict[str, Any], written_at: Iterable[Any], *, now: Optional[datetime] = None) -> bool:
    """Whether the owner side may read this row's text. written_at: every time its text may date from; the
    earliest counts, so a row is current only when all of its text was written after the release instant. A
    missing or unreadable time is legacy."""
    start = release_from()
    if start is None:
        return False
    review = (row.get(REVIEW_FIELD) or {}).get("state")
    if review == "moved":
        return False  # its text went to a staff note
    times = [_parse(t) for t in written_at]
    if times and all(times) and min(times) >= start:
        return True
    if not review_enabled():
        return False  # legacy waits for the barn's review list (T5)
    if review == "released":
        return True
    return (now or datetime.now(timezone.utc)) >= start + timedelta(days=AUTO_RELEASE_DAYS)
