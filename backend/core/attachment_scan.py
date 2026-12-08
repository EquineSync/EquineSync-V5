"""FF-31-R002 PR B: a message attachment opens only once a scan has found it clean. Dormant.

Behind ``COMMS_FEATURES=attachment_scan_gate``. Every file a message can carry starts ``pending`` when it is confirmed,
or prepared from a private draft. Only ``record_result`` moves it on:
- ``clean``, which is final;
- ``infected``, which is final;
- ``unavailable``: the scanner couldn't answer, so it may be tried again.

With the switch on, a send refuses any file that isn't clean, and a download or a list of a message's files shows
only clean ones. No scanner is chosen yet (Q18), so with the switch on every file stays pending and nothing opens.
A file confirmed while the switch was off has no state, and counts as not clean once it is on; a scanner may still
record a result for it. With the switch off no state is written when a file arrives and nothing is gated. The one
exception is ``record_result``, the scanner's writer, which works either way, so files can be scanned before the
switch goes on.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core import comms_features

GATE = "attachment_scan_gate"

PENDING = "pending"
CLEAN = "clean"
INFECTED = "infected"
UNAVAILABLE = "unavailable"
RESULTS = (CLEAN, INFECTED, UNAVAILABLE)

# Exactly the value "clean". A bare {"scan_state": CLEAN} would also match a stored list holding it, which is_clean
# (Python ==) doesn't count; every database check uses this, so all of them agree.
CLEAN_MATCH: Dict[str, Any] = {"$eq": CLEAN, "$not": {"$type": "array"}}

# What a sender is told when a file they chose hasn't been found clean. It reads true in every state, an infected
# file included, and only the uploader ever sees it.
NOT_CLEAN = "A file hasn't passed its safety check, so it can't be sent."


def enabled() -> bool:
    return comms_features.enabled(GATE)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_file_fields(at: str) -> Dict[str, Any]:
    """The state a newly confirmed file starts in: pending, from ``at``. Nothing while the switch is off."""
    return {"scan_state": PENDING, "scan_state_at": at} if enabled() else {}


def clean_clause() -> Dict[str, Any]:
    """A filter on message attachments that keeps only clean files. Matches everything while the switch is off."""
    return {"scan_state": dict(CLEAN_MATCH)} if enabled() else {}


def readable_clause() -> Dict[str, Any]:
    """A new file read must satisfy both retention and the configured scan policy."""
    return {"retention_removal": {"$exists": False}, **clean_clause()}


def is_clean(row: Optional[Dict[str, Any]]) -> bool:
    """Whether a file may be sent, listed or opened. Always true while the switch is off."""
    return not enabled() or (row or {}).get("scan_state") == CLEAN


async def clean_attachments_only(db, rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Filter embedded metadata on sent-message reads, including when scanning is off."""
    rows = list(rows)
    ids = sorted({a["id"] for row in rows for a in _files(row) if _string_id(a)})
    scanning = enabled()
    if not ids and not scanning:
        return rows
    query = {"id": {"$in": ids}}
    # With scanning off preserve legacy embedded metadata; only an explicit
    # removal hides a file. With scanning on a recorded clean file is required.
    query.update(readable_clause() if scanning else {"retention_removal": {"$exists": True}})
    matches = {record["id"] for record in await db.message_attachments.find(
        query, {"_id": 0, "id": 1}).to_list(None) if isinstance(record.get("id"), str)} if ids else set()
    for row in rows:
        if row.get("attachments"):
            if scanning:
                row["attachments"] = [a for a in _files(row) if _string_id(a) and a["id"] in matches]
            elif matches:
                row["attachments"] = [a for a in _files(row) if not _string_id(a) or a["id"] not in matches]
    return rows


def _files(row: Dict[str, Any]) -> List[Any]:
    files = row.get("attachments")
    return files if isinstance(files, list) else []


def _string_id(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("id"), str)


async def clean_attachments_of(db, row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """``clean_attachments_only`` for one message, which may be missing."""
    if row:
        await clean_attachments_only(db, [row])
    return row


async def record_result(db, attachment_id: str, *, state: str, scanner: str, at: Optional[str] = None) -> bool:
    """Record a scanner's answer for one confirmed file. This is the only writer of a result.

    Moves a file from pending, unavailable or no state (a file confirmed before the switch) to ``state``, and from
    nothing else. Returns False, and changes nothing, when there's no such confirmed file, when it is already clean or
    infected (final), when its stored state is anything else (unknown or malformed: it stays as it is, and held), or
    when the same answer at the same moment is already recorded. Two final answers (clean or infected) for the same
    file can't both land: the second finds the first's final state. An unavailable answer can be followed by another:
    that is the retry."""
    if state not in RESULTS:
        raise ValueError(f"a scan result is one of {RESULTS}")
    if not isinstance(attachment_id, str) or not attachment_id:
        return False   # an id, never a filter
    at = at or _now_iso()
    changed = await db.message_attachments.update_one(
        {"id": attachment_id, "status": "uploaded", "$or": [
            # exactly pending or unavailable: $in alone would also take an array holding one of them
            {"scan_state": {"$in": [PENDING, UNAVAILABLE], "$not": {"$type": "array"}}},
            {"scan_state": {"$exists": False}}]},   # a file confirmed before the switch
        {"$set": {"scan_state": state, "scan_state_at": at,
                  "scan_result": {"state": state, "scanner": scanner, "at": at}}})
    return changed.modified_count == 1
