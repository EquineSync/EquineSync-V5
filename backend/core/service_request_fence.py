"""FD-27 for the service-request list (lead, #1700, 29 Nov 00:37Z): one rule for every read of it, so the reads cannot
drift: ``GET /service-requests`` (routes/operations.py) and the editor sources the same screens load
(core/service_editor_commands.request_source).

A request names a horse. A reader whom its owner removed sees no request on it but one they sent themselves, and that
one only as they sent it: no horse name, and no decision, note or time the barn added since. This is the founder's
"Removal is not retroactive: the removed user retains the information they already hold" (FD-2026-09-09-27), and the
rule core/account_lifecycle.py applies to incident reports. For a reader the fence doesn't reach, nothing changes."""
from typing import Any, Dict, List, Set, Tuple

from core.horse_scope import fence_clause

# What the author of a request sent (ServiceRequestIn, and the stamps of their own sending), the fields a reader the
# horse's owner removed keeps. Not the horse's name, nor any decision, time or note the barn added since.
SENT_FIELDS = ("id", "barn_id", "horse_id", "type", "details", "requested_date", "requested_time", "rental_duration",
               "arena_name", "event_id", "student_profile_id", "requested_by", "requester_name", "created_at")


def as_sent(row: Dict[str, Any]) -> Dict[str, Any]:
    """A request as its author sent it: its status is "sent" (the screen reads "Sent on <date>"), never a decision the
    barn made since."""
    return {**{key: row[key] for key in SENT_FIELDS if key in row}, "status": "sent"}


async def reader_scope(db, user: Dict[str, Any], extra: Dict[str, Any]) -> Tuple[Dict[str, Any], Set[str]]:
    """The reader's own filter (``extra``, before the barn's) with the fence applied, and the horses it fences.

    A barn lead's own filter is empty: it becomes every request on a horse not fenced, or one they sent. Anyone else's
    already names their own requests and is kept. For a reader the fence doesn't reach, ``extra`` comes back as it was,
    with an empty set."""
    fence = await fence_clause(db, user, "horse_id")
    if not fence:
        return extra, set()
    return (extra or {"$or": [fence, {"requested_by": user.get("id")}]}), set(fence["horse_id"]["$nin"])


def as_the_reader_may_see(rows: List[Dict[str, Any]], fenced: Set[str]) -> List[Dict[str, Any]]:
    """Every row on a fenced horse as its author sent it; every other row untouched."""
    if not fenced:
        return rows
    return [as_sent(row) if row.get("horse_id") in fenced else row for row in rows]
