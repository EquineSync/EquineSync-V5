"""Answers people reported from the in-app AI assistant (FD-2026-12-18-01, step 1d).

The server keeps no copy of any answer. A person who reports one sends the conversation as their screen holds it:
the turns before the answer, ending with the question it answered, and the answer itself, with an optional note in
their own words. That copy is stored as theirs (``whose_copy`` "reporter"): nothing on the server can check it
against what was answered. Its size is capped by the route's body (routes/assistant_chat, the REPORT_ constants).

Each report names the person by ``user_id`` (the field legal holds read a person by, core/retention._USER_FIELDS) and
the barn or private workspace the request was in by ``barn_id``, with its UTC ``day`` and ``created_at``. Nothing from
the provider is stored: no request or message id.

- At most REPORTS_PER_DAY a person a UTC day. Checked by a count before the write, so reports sent at the same moment
  can each pass it: a day can hold a few more than the cap, never an unbounded number.
- In the person's own account export (``export_view``, core/account_lifecycle), removed with their account.
- Removed by the retention job RETENTION_DAYS after ``created_at`` (core/retention, ASSISTANT_REPORT_RETENTION_DAYS),
  unless a legal hold covers it.
- Read by platform staff only (STAFF_ROLES), on a privileged session, each read audited before anything is shown
  (``staff_view``, routes/assistant_chat.build_staff_router).
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from core.assistant import counters

logger = logging.getLogger(__name__)

COLLECTION = "assistant_answer_reports"
WHOSE_COPY = "reporter"
RETENTION_DAYS = 30
REPORTS_PER_DAY = 20
STAFF_ROLES = ("super_admin", "platform_admin", "support_admin")
REPORT_LIMIT = f"You've sent today's {REPORTS_PER_DAY} reports. You can send more after the daily reset."

# What a person's export shows of each report they sent: never the document's id, the person's id or the barn's.
EXPORT_FIELDS = ("created_at", "conversation", "answer", "note")


# The two reads a report meets: a person's reports on a day (the cap) and every report by time, newest first (the staff
# read; the retention job's cutoff). Speed only, so a failure to make them never stops a report.
INDEXES = ((("user_id", 1), ("day", 1)), (("created_at", -1), ("id", -1)))
_INDEXED: set = set()   # the databases (by name) whose indexes this process has made sure of


async def ensure_indexes(db) -> None:
    if db.name in _INDEXED:
        return
    try:
        for keys in INDEXES:
            await db[COLLECTION].create_index(list(keys))
    except Exception as exc:  # the next report asks again
        logger.warning("assistant report indexes not made: %s", type(exc).__name__)
        return
    _INDEXED.add(db.name)


class TooMany(Exception):
    def __init__(self, resets_at: str):
        super().__init__("report limit")
        self.resets_at = resets_at


async def store(db, user: Dict[str, Any], *, conversation: List[Dict[str, str]], answer: str,
                note: Optional[str]) -> Dict[str, Any]:
    """Store one report for this person in the barn the request is in; TooMany when today's are used up. The clock is
    the counters' (core/assistant/counters.now_utc), so a report's day is the day its question was counted on."""
    await ensure_indexes(db)
    now = counters.now_utc()
    day = counters.day_of(now)
    if await db[COLLECTION].count_documents({"user_id": user["id"], "day": day}) >= REPORTS_PER_DAY:
        raise TooMany(counters.resets_at(now))
    row = {"id": str(uuid.uuid4()), "user_id": user["id"], "barn_id": user["barn_id"], "day": day,
           "created_at": now.isoformat(), "whose_copy": WHOSE_COPY,
           "conversation": [{"role": turn["role"], "text": turn["text"]} for turn in conversation],
           "answer": answer, **({"note": note} if note else {})}
    await db[COLLECTION].insert_one(dict(row))
    return row


def export_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {field: row[field] for field in EXPORT_FIELDS if field in row}


def staff_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """One report as the staff read route answers it. ``reporter_id`` is the stored ``user_id``."""
    return {"id": row["id"], "created_at": row["created_at"], "reporter_id": row.get("user_id"),
            "barn_id": row.get("barn_id"), "whose_copy": row.get("whose_copy", WHOSE_COPY),
            "conversation": row.get("conversation") or [], "answer": row.get("answer"), "note": row.get("note")}
