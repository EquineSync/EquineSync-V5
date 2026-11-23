"""FF-01-R003 (R003-3): the operating center's scoped communication.

The lead (23 Nov 2026), SQ3: this person's messages in the active barn not yet acknowledged, the latest 3 subjects and
an as-of. The only read state the app has is acknowledgment (core.provider_messaging), so this counts messages to the
person not yet acknowledged by them, never "unread".

One fence. The visibility GET /messages applies to this viewer (barn_scope.message_visibility_clause, after
minor_communication.with_minor_reader marks a minor reader), AND the message names this person (to_user_id, a
participant, or the guardian of a named minor), AND it was not sent by them, AND they have not acknowledged its
current wording (provider_messaging.acknowledged_current). So it never counts or shows a subject GET /messages would
not show this viewer, and management (who read the barn's whole inbox there) get their own count, never the barn's.
Subjects only; never a body.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

LATEST = 3


def _names(row: Dict[str, Any], uid: str) -> bool:
    """The message is to this person: addressed to them, a thread they are in, or to a minor they are guardian of."""
    return (row.get("to_user_id") == uid or uid in (row.get("participant_user_ids") or [])
            or uid in (row.get("guardian_user_ids") or []))


async def summary(db, user: Dict[str, Any], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    from core import barn_scope
    from core.helpers import LIST_LIMIT   # GET /messages lists through core.helpers.list_collection, to this bound
    from core.minor_communication import with_minor_reader
    from core.provider_messaging import acknowledged_current
    from core.tenancy import barn_filter

    now = now or datetime.now(timezone.utc)
    user = await with_minor_reader(db, user)
    uid = user.get("id")
    if not uid:
        return {"count": 0, "latest": [], "as_of": now.isoformat()}
    # GET /messages' own read, exactly: its visibility for this viewer, newest first, its 500 (core.helpers.
    # list_collection). Only then the rest, so nothing counted or shown is outside what Messages lists.
    rows = await db.messages.find(
        barn_filter(user, barn_scope.message_visibility_clause(user)),
        {"_id": 0, "id": 1, "subject": 1, "created_at": 1, "read_by": 1, "correction_version": 1, "from_user_id": 1,
         "to_user_id": 1, "participant_user_ids": 1, "guardian_user_ids": 1},
    ).sort("created_at", -1).to_list(LIST_LIMIT)
    waiting = [row for row in rows if _names(row, uid) and row.get("from_user_id") != uid
               and not acknowledged_current(row, uid)]
    return {
        "count": len(waiting),
        "latest": [{"id": row.get("id"), "subject": row.get("subject") or "Message", "created_at": row.get("created_at")}
                   for row in waiting[:LATEST]],
        "as_of": now.isoformat(),
    }
