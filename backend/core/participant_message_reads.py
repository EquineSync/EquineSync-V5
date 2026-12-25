"""Messages outside the participant inbox, for a reader who isn't barn staff.

GET /messages, a care request's messages and the message file download pick rows with barn_scope's message rule. For barn
staff that is the whole rule. For anyone else, a message that names a minor must also pass what the participant inbox asks
of it (participant_inbox.authorize_minors), so none of the three gives out one the inbox doesn't. A reply is read in its
conversation, so the message that conversation started with must pass too, as message_notices asks.

A message that names no minor, a barn-wide or role notice included, is barn_scope's to decide, as before.
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException

from core import barn_scope


async def _passes(db, user: Dict[str, Any], barn_id: str, row: Dict[str, Any]) -> None:
    """Refuses (as the inbox does, 404) a message whose people can't be told, or that names a minor and doesn't pass."""
    from core import participant_inbox as inbox   # call time: harnesses stub other core modules
    people = {row.get(field) for field in ("from_user_id", "to_user_id")}
    people |= {*inbox.identifiers(row.get("participant_user_ids")), *inbox.identifiers(row.get("guardian_user_ids"))}
    people = {person for person in people if isinstance(person, str) and person}
    if people - {row.get("from_user_id")} or row.get("student_profile_id") or row.get("student_profile_ids"):
        await inbox.authorize_minors(db, user, {"barn_id": barn_id}, row, people)


async def readable(db, user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """Whether this reader may be given a message barn_scope already lets them see."""
    if barn_scope.is_barn_staff(user):
        return True
    from core.participant_replies import MARKER
    from core.tenancy import resolve_barn_id
    barn_id = resolve_barn_id(user)
    try:
        await _passes(db, user, barn_id, row)
        if row.get(MARKER):
            root = await db.messages.find_one({"id": row.get("inbox_root_id"), "barn_id": barn_id}, {"_id": 0})
            if root is None:
                return False
            await _passes(db, user, barn_id, root)
    except HTTPException as refused:
        if refused.status_code != 404:   # as the inbox's own list: only "unavailable" leaves a row out
            raise
        return False
    return True


async def readable_rows(db, user: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows this reader may be given, in the order they came. Barn staff get them all, with nothing more read."""
    return [row for row in rows if await readable(db, user, row)]
