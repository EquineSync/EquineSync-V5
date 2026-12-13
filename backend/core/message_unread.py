"""FF-28-R001 Unread (#1701 item 13): the Messages a reader was sent and hasn't opened.

Inside COMMS_FEATURES=messages_navigation, and only with opened_state (FF-28-R009 PR 1) on too, because it is read from
that record: core/message_opens keeps one row per barn, message, person and wording, written on an explicit open.

A message is unread for a reader when it names them (core/message_notices.addressees: to_user_id, participant_user_ids,
guardian_user_ids, never its sender) and they have no open of its current wording (a correction is a new wording). A
message to a role or to the whole barn names no one, so it is never Unread; it stays in All.
"""
from typing import Any, Dict, Iterable, List, Set

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core import comms_features
from core.message_notices import addressees
from core.message_opens import COLLECTION as OPENS, _key

VIEW = "unread"
FIELDS = {"_id": 0, "id": 1, "barn_id": 1, "from_user_id": 1, "to_user_id": 1, "participant_user_ids": 1,
          "guardian_user_ids": 1, "correction_version": 1}


def enabled() -> bool:
    return comms_features.enabled(comms_features.MESSAGES_NAVIGATION) and comms_features.enabled(comms_features.OPENED_STATE)


def wanted(view) -> bool:
    """Whether a list read asked for Unread. "unread" needs both switches on (404 if not). With them on, any other view
    is refused (422); with them off, it is ignored, as the lists ignored it before."""
    if view is None:
        return False
    if not enabled():
        if view == VIEW:
            raise HTTPException(404, "Not found")
        return False
    if view != VIEW:
        raise HTTPException(422, 'The only view is "unread".')
    return True


def addressed_clause(user_id: str) -> Dict[str, Any]:
    """The messages that name `user_id` and that they didn't send: Unread's rows, before the opened record is read. The
    staff list adds it to its query, so its 500-row cap counts only these."""
    return {"$and": [{"$or": [{"to_user_id": user_id}, {"participant_user_ids": user_id}, {"guardian_user_ids": user_id}]},
                     {"from_user_id": {"$ne": user_id}}]}


async def _opened(db, keys: List[str]) -> Set[str]:
    return {entry["_id"] for entry in await db[OPENS].find({"_id": {"$in": keys}}, {"_id": 1}).to_list(None)}


def _named(row: Dict[str, Any]) -> List[str]:
    """addressees, except that a list field stored as something else (old data) names no one, rather than failing the
    whole read: the inbox skips such a row anyway, and the staff list still counts what is well formed."""
    lists = {field: row.get(field) if isinstance(row.get(field), list) else []
             for field in ("participant_user_ids", "guardian_user_ids")}
    return addressees({**row, **lists})


async def unread_ids(db, barn_id: Any, user_id: str, rows: Iterable[Dict[str, Any]]) -> Set[str]:
    """The ids, among `rows`, of messages that name `user_id` and that they haven't opened at the current wording. A
    failed read of the opened record is said (503), never shown as nothing unread. Each key is made as record_open makes
    it: the message's own barn, and provider_messaging.current_wording."""
    from core.provider_messaging import current_wording   # call time, as message_opens imports it
    keys = {}
    for row in rows:
        if user_id in _named(row):
            keys[_key(row.get("barn_id") or barn_id, row.get("id"), user_id, current_wording(row))] = row.get("id")
    if not keys:
        return set()
    try:
        opened = await _opened(db, list(keys))
    except PyMongoError:
        raise HTTPException(503, "Unread messages couldn't be checked. Try again.") from None
    return {message_id for key, message_id in keys.items() if key not in opened}


# The staff list returns at most this many rows (core/helpers.LIST_LIMIT), and Unread reads at most SCAN named rows to
# find them: past that, the oldest named rows are not read.
LIMIT, SCAN = 500, 10000


async def staff_unread_rows(db, query: Dict[str, Any], barn_id: Any, user_id: str) -> List[Dict[str, Any]]:
    """The staff list read as Unread, newest first: `query` already holds only rows that name the reader. Their few
    deciding fields are read (at most SCAN rows), the opened record is checked a thousand at a time until LIMIT unread
    are found, and only those rows are then read in full. So rows already opened never fill the list's cap in place of
    older unread ones."""
    try:
        named = await db.messages.find(query, {**FIELDS, "created_at": 1}).sort([("created_at", -1)]).limit(SCAN) \
            .to_list(SCAN)
    except PyMongoError:
        raise HTTPException(503, "Unread messages couldn't be checked. Try again.") from None
    chosen: List[str] = []
    for start in range(0, len(named), 1000):
        chunk = named[start:start + 1000]
        kept = await unread_ids(db, barn_id, user_id, chunk)
        chosen += [row.get("id") for row in chunk if row.get("id") in kept]
        if len(chosen) >= LIMIT:
            break
    chosen = chosen[:LIMIT]
    if not chosen:
        return []
    try:
        full = await db.messages.find({"$and": [query, {"id": {"$in": chosen}}]}, {"_id": 0}).to_list(len(chosen) + 1)
    except PyMongoError:
        raise HTTPException(503, "Unread messages couldn't be checked. Try again.") from None
    order = {message_id: n for n, message_id in enumerate(chosen)}
    return sorted((row for row in full if row.get("id") in order), key=lambda row: order[row.get("id")])


async def thread_unread(db, barn_id: Any, user_id: str, root: Dict[str, Any]) -> bool:
    """Whether a participant inbox conversation is unread: its root or any reply. The replies read are the ones the
    conversation shows (participant_replies.children: marked, under this root); a conversation with none unread is
    skipped before it is projected."""
    from core.participant_replies import MARKER   # call time: harnesses stub other core modules
    try:
        replies = await db.messages.find({"barn_id": barn_id, MARKER: True, "inbox_root_id": root.get("id")},
                                         FIELDS).to_list(None)
    except PyMongoError:
        raise HTTPException(503, "Unread messages couldn't be checked. Try again.") from None
    return bool(await unread_ids(db, barn_id, user_id, [root, *replies]))
