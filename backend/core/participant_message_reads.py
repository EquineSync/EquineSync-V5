"""Messages outside the participant inbox, for a reader who isn't barn staff.

GET /messages, a care request's messages and the message file download pick rows with barn_scope's message rule. For barn
staff that is the whole rule. For anyone else, a message that names a minor must also pass what the participant inbox asks
of it because it does (participant_inbox.authorize_minors). The inbox's other checks aren't asked: it holds only messages
between people, and none for a minor's own login, while these three reads also give notices and a provider's messages.

A message that names no minor, a barn-wide or role notice included, is barn_scope's to decide, as before. So is one that
names a rider known to be an adult whose record has ended, and one to more people than the inbox holds, neither of which
the inbox shows. One whose people can't be told, because a list of them isn't a list of ids, is left out.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import barn_scope


async def _passes(db, user: Dict[str, Any], barn_id: str, row: Dict[str, Any], known: Optional[Dict[str, Any]]) -> None:
    """Refuses (as the inbox does, 404) a message whose people can't be told, or that names a minor and doesn't pass."""
    from core import participant_inbox as inbox   # call time: harnesses stub other core modules
    people = {row.get(field) for field in ("from_user_id", "to_user_id")}
    people |= {person for field in ("participant_user_ids", "guardian_user_ids") for person in inbox.identifiers(row.get(field), most=None)}
    people = {person for person in people if isinstance(person, str) and person}
    if people - {row.get("from_user_id")} or row.get("student_profile_id") or row.get("student_profile_ids"):
        await inbox.authorize_minors(db, user, {"barn_id": barn_id}, row, people, ended_adults=True, known=known)


async def readable(db, user: Dict[str, Any], row: Dict[str, Any], known: Optional[Dict[str, Any]] = None) -> bool:
    """Whether this reader may be given a message barn_scope already lets them see."""
    if barn_scope.is_barn_staff(user):
        return True
    from core.tenancy import resolve_barn_id
    try:
        await _passes(db, user, resolve_barn_id(user), row, known)
    except HTTPException as refused:
        if refused.status_code != 404:   # as the inbox's own list: only "unavailable" leaves a row out
            raise
        return False
    return True


async def readable_rows(db, user: Dict[str, Any], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows this reader may be given, in the order they came. Barn staff get them all, with nothing more read.
    Each person's age is read once for the list. Everything else a message asks is read for each message."""
    known: Dict[str, Any] = {}   # this list's own, so the next one reads the ages again
    return [row for row in rows if await readable(db, user, row, known)]
