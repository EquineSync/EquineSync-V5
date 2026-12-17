"""FD-27 for the service-request list (lead, #1700, 29 Nov 00:37Z): one rule for every read of it, so the reads cannot
drift: ``GET /service-requests`` (routes/operations.py) and the editor sources the same screens load
(core/service_editor_commands.request_source).

A request names a horse. A reader whom its owner removed sees no request on it but one they sent themselves, and that
one only as they sent it: no horse name, and no decision, note or time the barn added since. This is the founder's
"Removal is not retroactive: the removed user retains the information they already hold" (FD-2026-09-09-27), and the
rule core/account_lifecycle.py applies to incident reports. For a reader the fence doesn't reach, nothing changes."""
from typing import Any, Dict, List, Optional, Set, Tuple

from core.horse_scope import fence_clause, fenced_horse_ids

# What the author of a request sent (ServiceRequestIn, and the stamps of their own sending), the fields a reader the
# horse's owner removed keeps. Not the horse's name, nor any decision, time or note the barn added since.
SENT_FIELDS = ("id", "barn_id", "horse_id", "type", "details", "requested_date", "requested_time", "rental_duration",
               "arena_name", "event_id", "student_profile_id", "requested_by", "requester_name", "created_at")


# Who a request was raised as (routes/operations.create_sr). Deleting an account reads it
# (core/service_request_deletion); no screen does.
REQUESTED_AS, OWNER, STAFF = "requested_as", "owner", "staff"


def shown(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A request as a screen receives it."""
    return row and {key: value for key, value in row.items() if key != REQUESTED_AS}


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
    """Every row on a fenced horse as its author sent it; every other row as it is stored, less ``REQUESTED_AS``."""
    return [as_sent(row) if row.get("horse_id") in fenced else shown(row) for row in rows]


async def decision_clause(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """What a decision may reach (lead, #1700, 29 Nov 01:38Z): no request on a horse whose owner removed the decider,
    their own included, since a decision is the barn's act on that horse and not what they sent. Each decision route
    adds it to its lookup by id, before any status check, so such a request is answered exactly as an id that does
    not exist, and no answer names its status. ``{}`` for a decider the fence doesn't reach."""
    return await fence_clause(db, user, "horse_id")


async def author_is_fenced(db, author: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """Whether the request's horse is one whose owner removed its author: the barn's decision is then not theirs to be
    told (lead, #1700, 29 Nov 01:38Z)."""
    horse_id = row.get("horse_id")
    return bool(horse_id) and horse_id in await fenced_horse_ids(db, author)
