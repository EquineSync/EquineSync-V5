"""FF-28-R001 Unread (#1701 item 13): the Messages a reader was sent and hasn't opened.

Inside COMMS_FEATURES=messages_navigation, and only with opened_state (FF-28-R009 PR 1) on too, because it is read from
that record: core/message_opens keeps one row per barn, message, person and wording, written on an explicit open.

A message is unread for a reader when it names them (core/message_notices.addressees: to_user_id, participant_user_ids,
guardian_user_ids, never its sender) and they have no open of its current wording (a correction is a new wording). A
message to a role or to the whole barn names no one, so it is never Unread; it stays in All.

Mark all as read (#1701 comment 7667143793, section 2): POST /messages/unread/mark-all-read keeps one time per reader and
barn (``message_read_marks``), the server's time of the click, moved only forward. A message whose current wording was
sent at or before it is not unread: its created_at, or its corrected_at once corrected, so a correction made after the
mark is unread again. A message whose time can't be read is taken out by any mark. Marking records no open and changes
no message.
"""
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import barn_scope, comms_features
from core.message_notices import addressees
from core.message_opens import COLLECTION as OPENS, _key

logger = logging.getLogger(__name__)

VIEW = "unread"
FIELDS = {"_id": 0, "id": 1, "barn_id": 1, "from_user_id": 1, "to_user_id": 1, "participant_user_ids": 1,
          "guardian_user_ids": 1, "correction_version": 1, "created_at": 1, "corrected_at": 1}
MARKS = "message_read_marks"
PRIVATE = {"Cache-Control": "no-store, private"}
UNCHECKED = "Unread messages couldn't be checked. Try again."
UNMARKED = "Messages couldn't be marked as read. Try again."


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


def mark_key(barn_id: Any, user_id: Any) -> str:
    return hashlib.sha256(json.dumps([barn_id, user_id], separators=(",", ":"), default=str).encode()).hexdigest()


def _instant(value: Any) -> Optional[datetime]:
    """A stored time as an aware UTC datetime, or None when it can't be read."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _wording_sent(row: Dict[str, Any]) -> Optional[datetime]:
    """When the wording a reader sees now was sent: corrected_at once corrected, else created_at."""
    from core.provider_messaging import current_wording   # call time, as message_opens imports it
    return _instant(row.get("corrected_at") if current_wording(row) > 1 else row.get("created_at"))


async def _read_mark(db, barn_id: Any, user_id: str) -> Optional[Dict[str, Any]]:
    return await db[MARKS].find_one({"_id": mark_key(barn_id, user_id)}, {"_id": 0, "through": 1})


async def read_mark(db, barn_id: Any, user_id: str) -> Optional[datetime]:
    """This reader's Mark all as read time in this barn, or None. A failed read is said (503), never shown as nothing
    unread, as a failed read of the opened record is."""
    try:
        kept = await _read_mark(db, barn_id, user_id)
    except PyMongoError:
        raise HTTPException(503, UNCHECKED) from None
    return _instant((kept or {}).get("through"))


async def _keep_mark(db, barn_id: Any, user_id: str, through: str) -> Dict[str, Any]:
    change = {"$max": {"through": through}, "$setOnInsert": {"barn_id": barn_id, "user_id": user_id}}
    for attempt in range(2):
        try:
            return await db[MARKS].find_one_and_update({"_id": mark_key(barn_id, user_id)}, change, upsert=True,
                                                       return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:   # two first marks at once: the second finds the row the first made
            if attempt:
                raise


async def mark_all_read(db, barn_id: Any, user_id: str) -> str:
    """Keeps now as this reader's mark in this barn, unless a later one is kept already. Returns the time kept. ISO with
    microseconds always, so $max on the stored strings orders them as times."""
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    try:
        kept = await _keep_mark(db, barn_id, user_id, now)
    except PyMongoError:
        raise HTTPException(503, UNMARKED, headers=PRIVATE) from None
    return kept["through"]


async def unread_ids(db, barn_id: Any, user_id: str, rows: Iterable[Dict[str, Any]],
                     mark: Optional[datetime] = None) -> Set[str]:
    """The ids, among `rows`, of messages that name `user_id`, whose current wording was sent after `mark` (the reader's
    Mark all as read time, if any), and that they haven't opened at that wording. A failed read of the opened record is
    said (503), never shown as nothing unread. Each key is made as record_open makes it: the message's own barn, and
    provider_messaging.current_wording."""
    from core.provider_messaging import current_wording   # call time, as message_opens imports it
    keys = {}
    for row in rows:
        if user_id not in _named(row):
            continue
        if mark is not None:
            sent = _wording_sent(row)
            if sent is None or sent <= mark:
                continue
        keys[_key(row.get("barn_id") or barn_id, row.get("id"), user_id, current_wording(row))] = row.get("id")
    if not keys:
        return set()
    try:
        opened = await _opened(db, list(keys))
    except PyMongoError:
        raise HTTPException(503, UNCHECKED) from None
    return {message_id for key, message_id in keys.items() if key not in opened}


# The staff list returns at most this many rows (core/helpers.LIST_LIMIT), and Unread reads at most SCAN named rows to
# find them: past that, the oldest named rows are not read.
LIMIT, SCAN = 500, 10000

# The staff read finds the rows that name the reader (addressed_clause) through these, one per way a message names
# someone, each in the list's order. Built on the first Unread read while the switches are on, once per database.
INDEXES = [[("barn_id", 1), (field, 1), ("created_at", -1)]
           for field in ("to_user_id", "participant_user_ids", "guardian_user_ids")]
_indexed: set = set()


async def _ensure_index_on_keys(collection, keys) -> None:
    from core.lifespan import _ensure_index_on_keys as ensure   # call time: lifespan imports the whole app
    await ensure(collection, keys)


async def ensure_indexes(db) -> None:
    """Each index is made only where none on the same keys exists under any name (core/lifespan). One that can't be
    built costs only speed: it is logged, and tried again on the next Unread read."""
    if db.name in _indexed:
        return
    try:
        for keys in INDEXES:
            await _ensure_index_on_keys(db.messages, keys)
    except PyMongoError:
        logger.exception("Unread: the index on who a message names couldn't be built")
        return
    _indexed.add(db.name)


async def staff_unread_rows(db, query: Dict[str, Any], barn_id: Any, user_id: str) -> List[Dict[str, Any]]:
    """The staff list read as Unread, newest first: `query` already holds only rows that name the reader. Their few
    deciding fields are read (at most SCAN rows), the opened record is checked a thousand at a time until LIMIT unread
    are found, and only those rows are then read in full. So rows already opened never fill the list's cap in place of
    older unread ones. Rows the reader's mark covers are dropped before the opened record is read."""
    await ensure_indexes(db)
    mark = await read_mark(db, barn_id, user_id)
    try:
        named = await db.messages.find(query, FIELDS).sort([("created_at", -1)]).limit(SCAN).to_list(SCAN)
    except PyMongoError:
        raise HTTPException(503, UNCHECKED) from None
    chosen: List[str] = []
    for start in range(0, len(named), 1000):
        chunk = named[start:start + 1000]
        kept = await unread_ids(db, barn_id, user_id, chunk, mark)
        chosen += [row.get("id") for row in chunk if row.get("id") in kept]
        if len(chosen) >= LIMIT:
            break
    chosen = chosen[:LIMIT]
    if not chosen:
        return []
    try:
        full = await db.messages.find({"$and": [query, {"id": {"$in": chosen}}]}, {"_id": 0}).to_list(len(chosen) + 1)
    except PyMongoError:
        raise HTTPException(503, UNCHECKED) from None
    order = {message_id: n for n, message_id in enumerate(chosen)}
    return sorted((row for row in full if row.get("id") in order), key=lambda row: order[row.get("id")])


async def _replies(db, barn_id: Any, root_ids: List[Any]) -> List[Dict[str, Any]]:
    from core.participant_replies import MARKER   # call time: harnesses stub other core modules
    return await db.messages.find({"barn_id": barn_id, MARKER: True, "inbox_root_id": {"$in": root_ids}},
                                  {**FIELDS, "inbox_root_id": 1}).to_list(None)


async def unread_conversations(db, barn_id: Any, user_id: str, roots: List[Dict[str, Any]]) -> Set[Any]:
    """The ids, among a page of participant inbox `roots`, of conversations that are unread: the root or any reply it
    shows (participant_replies.children: marked, under this root). Three reads for the whole page, never one per
    conversation: the reader's mark, the replies, and the opened record."""
    if not roots:
        return set()
    mark = await read_mark(db, barn_id, user_id)
    root_ids = [root.get("id") for root in roots]
    try:
        replies = await _replies(db, barn_id, root_ids)
    except PyMongoError:
        raise HTTPException(503, UNCHECKED) from None
    unread = await unread_ids(db, barn_id, user_id, [*roots, *replies], mark)
    wanted = set(root_ids)
    found = {root.get("id") for root in roots if root.get("id") in unread}
    found |= {reply.get("inbox_root_id") for reply in replies
              if reply.get("id") in unread and reply.get("inbox_root_id") in wanted}
    return found


def register_routes(router, db, get_current_user) -> None:
    @router.post("/messages/unread/mark-all-read")
    async def mark_all_messages_read(user=Depends(get_current_user)):
        """Mark all as read, for the reader's own Unread in the barn it is read in: the participant inbox's facility,
        or the staff list's barn. Same switches as Unread, same readers as GET /messages/views."""
        if not enabled():
            raise HTTPException(404, "Not found")
        from core.participant_inbox import PARTICIPANT_ROLES, current_context   # call time, as the inbox is
        from core.tenancy import resolve_barn_id
        role = barn_scope.role_of(user)
        if role in PARTICIPANT_ROLES:
            context = await current_context(db, user)
            if context is None:
                raise HTTPException(409, "Choose a facility to mark its messages as read.", headers=PRIVATE)
            barn_id = context["barn_id"]
        elif role in barn_scope.BARN_STAFF_ROLES:
            barn_id = resolve_barn_id(user)
        else:
            raise HTTPException(403, "Messages are not part of this account.", headers=PRIVATE)
        through = await mark_all_read(db, barn_id, user["id"])
        return JSONResponse({"marked_through": through}, headers=PRIVATE)
