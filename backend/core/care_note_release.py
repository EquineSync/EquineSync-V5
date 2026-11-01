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


def review_enabled() -> bool:
    return os.environ.get("CARE_NOTES_REVIEW_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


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
