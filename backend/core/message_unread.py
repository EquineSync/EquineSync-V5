"""FF-28-R001 Unread (#1701 item 13): the Messages a reader was sent and hasn't opened.

Inside COMMS_FEATURES=messages_navigation, and only with opened_state (FF-28-R009 PR 1) on too, because it is read from
that record: core/message_opens keeps one row per barn, message, person and wording, written on an explicit open.

A message is unread for a reader when it names them (core/message_notices.addressees: to_user_id, participant_user_ids,
guardian_user_ids, never its sender) and they have no open of its current wording (a correction is a new wording). A
message to a role or to the whole barn names no one, so it is never Unread; it stays in All.

Mark all as read (#1701 comment 7667143793, section 2): POST /messages/unread/mark-all-read keeps one time per reader and
barn (``message_read_marks``), moved only forward: when the Unread list the reader was looking at was read, as that list
said it (``unread_as_of`` in the participant inbox, the ``X-Unread-As-Of`` header on the staff list), and never later
than now. So a message that lands after that read stays unread. A message whose current wording was sent at or before
the mark is not unread: its created_at, or its corrected_at once corrected, so a correction made after the mark is
unread again. A message whose time can't be read is taken out by any mark. Marking records no open and changes no
message. While either switch is off the route answers 404 before sign-in and the facility gate (server.py).

When it was visible (the lead, #1978 comment 7689191370): a write stamps its time before it commits (a send awaits its
delivery-policy record and attachment lookups before inserting; a reply and a send with files commit a transaction
later; a correction stamps corrected_at before its update), so a list read in that window doesn't show it. While both
switches are on, each such write stores ``visible_at: null`` with the message (or the correction's new wording) and,
once it has committed, sets it to now (mark_visible). A mark covers a row only when its visible_at is set and at or
before the mark: a null one, written but not yet marked visible, stays unread. A row written before this, or while the
switches are off, carries no visible_at and keeps the rule above.
"""
import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictStr, ValidationError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import barn_scope, comms_features
from core.message_notices import addressees
from core.message_opens import COLLECTION as OPENS, _key

logger = logging.getLogger(__name__)

VIEW = "unread"
FIELDS = {"_id": 0, "id": 1, "barn_id": 1, "from_user_id": 1, "to_user_id": 1, "participant_user_ids": 1,
          "guardian_user_ids": 1, "correction_version": 1, "created_at": 1, "corrected_at": 1, "visible_at": 1}
VISIBLE = "visible_at"
MARKS = "message_read_marks"
PRIVATE = {"Cache-Control": "no-store, private"}
UNCHECKED = "Unread messages couldn't be checked. Try again."
UNMARKED = "Messages couldn't be marked as read. Try again."
AS_OF_HEADER = "X-Unread-As-Of"
AS_OF_MAX = 64
# No Unread list was read before this: a read time earlier is refused (review 3 of section 2).
AS_OF_FLOOR = datetime(2000, 1, 1, tzinfo=timezone.utc)


def read_time() -> str:
    """Now, as a list read as Unread says when it was read (ISO with microseconds, the form a mark is kept in)."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def enabled() -> bool:
    return comms_features.enabled(comms_features.MESSAGES_NAVIGATION) and comms_features.enabled(comms_features.OPENED_STATE)


def switched_on() -> None:
    """The mark route's first dependency: with either switch off it is not found, before sign-in and the facility gate,
    with the same answer as a path that isn't there (as core/message_opens)."""
    if not enabled():
        raise HTTPException(404, "Not Found")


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


NAMED_BY = ("to_user_id", "participant_user_ids", "guardian_user_ids")


def addressed(query: Dict[str, Any], user_id: str) -> Dict[str, Any]:
    """``query``'s rows that name ``user_id`` and that they didn't send: Unread's rows, before the opened record is read.
    One branch per way a message names someone, each holding the whole of ``query`` (its barn among it), so each is
    served by its own index (INDEXES) and no plan reads every row of the barn. The staff list reads it as its query, so
    its 500-row cap counts only these."""
    rest = {"$and": [query, {"from_user_id": {"$ne": user_id}}]}
    return {"$or": [{"$and": [rest, {field: user_id}]} for field in NAMED_BY]}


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
    try:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    except OverflowError:   # past either end of the calendar once moved to UTC
        return None


def _wording_sent(row: Dict[str, Any]) -> Optional[datetime]:
    """When the wording a reader sees now was sent: its visible_at once it has one, else corrected_at once corrected,
    else created_at."""
    if VISIBLE in row:
        return _instant(row[VISIBLE])
    from core.provider_messaging import current_wording   # call time, as message_opens imports it
    return _instant(row.get("corrected_at") if current_wording(row) > 1 else row.get("created_at"))


def _not_yet_visible(row: Dict[str, Any]) -> bool:
    """Written, but not yet marked visible: no mark covers it."""
    return VISIBLE in row and row[VISIBLE] is None


def pending_visibility(row: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What a write stores with a message (or a correction's new wording) so that no mark covers it before it has
    committed: visible_at null while both switches are on, or on a row that already carries one; nothing otherwise."""
    return {VISIBLE: None} if enabled() or (row is not None and VISIBLE in row) else {}


async def _set_visible(db, query: Dict[str, Any]):
    # Only a row written with visible_at null (never one that has none: that keeps its rule).
    return await db.messages.update_one({**query, VISIBLE: {"$type": "null"}}, {"$set": {VISIBLE: read_time()}})


async def mark_visible(db, query: Dict[str, Any], pending: Dict[str, Any]) -> None:
    """Once the write that stored ``pending`` has committed: its row is visible from now. A time that can't be kept is
    logged and the write stands; the row stays unread (no mark covers it) until it is opened."""
    if VISIBLE not in pending:
        return
    try:
        await _set_visible(db, query)
    except PyMongoError as failure:
        logger.warning("Unread: a message's visible time wasn't kept: %s", type(failure).__name__)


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


async def mark_all_read(db, barn_id: Any, user_id: str, as_of: datetime) -> str:
    """Keeps ``as_of`` (when the list was read), or now if that is later, as this reader's mark in this barn, unless a
    later one is kept already. Returns the time kept. ISO with microseconds always, so $max on the stored strings orders
    them as times."""
    through = min(as_of, datetime.now(timezone.utc)).isoformat(timespec="microseconds")
    try:
        kept = await _keep_mark(db, barn_id, user_id, through)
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
        if mark is not None and not _not_yet_visible(row):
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

# The staff read, and the participant inbox's candidates after a mark, find the rows that name the reader (addressed)
# through these, one per way a message names someone, each in the list's order. Started by the first such read while
# the switches are on, beside it (no read waits for a build), once per database in this process.
INDEXES = [[("barn_id", 1), (field, 1), ("created_at", -1)] for field in NAMED_BY]
_indexed: set = set()
_building: Dict[str, Any] = {}
# A build that failed (a database user without the right, say) is tried again only after this long, not on every read.
RETRY_AFTER = 600.0
_failed_at: Dict[str, float] = {}


async def _ensure_index_on_keys(collection, keys) -> None:
    from core.lifespan import _ensure_index_on_keys as ensure   # call time: lifespan imports the whole app
    await ensure(collection, keys)


async def _build(db) -> None:
    """Each index is made only where none on the same keys exists under any name (core/lifespan), each on its own. One
    that can't be built costs only speed: it is logged, the others are still built, and a read after RETRY_AFTER
    tries again."""
    built = True
    for keys in INDEXES:
        try:
            await _ensure_index_on_keys(db.messages, keys)
        except Exception:   # noqa: BLE001 - a build never takes a read down
            built = False
            logger.exception("Unread: the index on %s couldn't be built", keys[1][0])
    if built:
        _indexed.add(db.name)
        _failed_at.pop(db.name, None)
    else:
        _failed_at[db.name] = asyncio.get_running_loop().time()


def ensure_indexes(db) -> None:
    """Starts the build beside the read, once at a time per database; the read never waits for it."""
    if db.name in _indexed:
        return
    running = _building.get(db.name)
    if running is not None and not running.done():
        return
    loop = asyncio.get_running_loop()
    failed = _failed_at.get(db.name)
    if failed is not None and loop.time() - failed < RETRY_AFTER:
        return
    _building[db.name] = loop.create_task(_build(db))


async def staff_unread_rows(db, query: Dict[str, Any], barn_id: Any, user_id: str) -> List[Dict[str, Any]]:
    """The staff list read as Unread, newest first: `query` already holds only rows that name the reader. Their few
    deciding fields are read (at most SCAN rows), the opened record is checked a thousand at a time until LIMIT unread
    are found, and only those rows are then read in full. So rows already opened never fill the list's cap in place of
    older unread ones. Rows the reader's mark covers are dropped before the opened record is read."""
    ensure_indexes(db)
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


async def unread_conversations(db, barn_id: Any, user_id: str, roots: List[Dict[str, Any]],
                               mark: Optional[datetime] = None) -> Set[Any]:
    """The ids, among a page of participant inbox `roots`, of conversations that are unread: the root or any reply it
    shows (participant_replies.children: marked, under this root). Two reads for the whole page, never one per
    conversation: the replies, and the opened record. `mark` is the reader's Mark all as read time (read once by the
    route)."""
    if not roots:
        return set()
    root_ids = [root.get("id") for root in roots]
    try:
        replies = await _replies(db, barn_id, root_ids)
    except PyMongoError:
        raise HTTPException(503, UNCHECKED) from None
    unread = await unread_ids(db, barn_id, user_id, [*roots, *replies], mark)
    found = {root.get("id") for root in roots if root.get("id") in unread}
    found |= {reply.get("inbox_root_id") for reply in replies if reply.get("id") in unread}   # replies of this page only
    return found


# Past this many, the conversations a mark leaves open are not named to the inbox's query; it pages over every row, as
# without a mark (review 1 of section 2).
CANDIDATES_MAX = 5000


async def conversations_after(db, barn_id: Any, user_id: str, mark: datetime) -> Optional[List[Any]]:
    """After a mark, the conversations that may still be unread: those with a message naming the reader whose wording
    may have been sent after it (created or corrected from the day before the mark on: the bound only narrows, and the
    exact time is decided per row in unread_ids), or whose time isn't a string. The inbox reads only these, so a long
    history all marked reads as nothing unread rather than page after page of none. None past CANDIDATES_MAX.

    It reads the reader's own named rows in the barn (each branch served by INDEXES on barn and the naming field, which
    it starts building too), never the barn's; the time bound is checked on those rows, as no index orders
    corrected_at."""
    from datetime import timedelta
    from core.participant_replies import MARKER   # call time: harnesses stub other core modules
    # A mark kept at the very start of the calendar still reads (review 3): the day before it is then its own day.
    bound = (mark - timedelta(days=1) if mark >= datetime.min.replace(tzinfo=timezone.utc) + timedelta(days=1)
             else mark).date().isoformat()
    query = addressed({"$and": [{"barn_id": barn_id},
                                {"$or": [{"created_at": {"$gte": bound}}, {"corrected_at": {"$gte": bound}},
                                         {VISIBLE: {"$gte": bound}}, {VISIBLE: {"$type": "null"}},
                                         {"created_at": {"$not": {"$type": "string"}}}]}]}, user_id)
    ensure_indexes(db)
    try:
        rows = await db.messages.find(query, {"_id": 0, "id": 1, "inbox_root_id": 1, MARKER: 1}) \
            .limit(CANDIDATES_MAX + 1).to_list(CANDIDATES_MAX + 1)
    except PyMongoError:
        raise HTTPException(503, UNCHECKED) from None
    if len(rows) > CANDIDATES_MAX:
        return None
    return sorted({row.get("inbox_root_id") if row.get(MARKER) else row.get("id") for row in rows} - {None}, key=str)


class MarkIn(BaseModel):
    as_of: StrictStr


async def _as_of(request: Request) -> datetime:
    """The body is read here, after the switches, sign-in and the facility gate (as core/message_opens reads its own),
    so while off nothing about it is answered but 404."""
    refused = HTTPException(422, "Say when the Unread list was read (as_of, as the list gave it).", headers=PRIVATE)
    try:
        value = MarkIn.model_validate(json.loads(await request.body())).as_of
    except (ValueError, ValidationError, RecursionError):   # RecursionError: a body nested too deep to read
        raise refused from None
    when = _instant(value) if len(value) <= AS_OF_MAX else None
    if when is None or when < AS_OF_FLOOR:
        raise refused
    return when


def build_router(*, db, get_current_user) -> APIRouter:
    """Mark all as read. server.py mounts it with switched_on ahead of the facility gate; the router reads the switch
    too, so it is 404 wherever it is mounted."""
    from core.contact_block_routes import _AnyMethod   # every method, so none is answered 405 naming POST
    router = APIRouter(tags=["messages"], dependencies=[Depends(switched_on)], include_in_schema=enabled())

    # The body is read by hand (after the switches and sign-in), so OpenAPI is told what it takes.
    @router.post("/messages/unread/mark-all-read", openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": MarkIn.model_json_schema()}}}})
    async def mark_all_messages_read(request: Request, user=Depends(get_current_user)):
        """For the reader's own Unread in the barn it is read in: the participant inbox's facility, or the staff list's
        barn. Same readers as GET /messages/views. ``as_of``: when the list they were looking at was read."""
        from core.participant_inbox import PARTICIPANT_ROLES, current_context   # call time, as the inbox is
        from core.tenancy import resolve_barn_id
        as_of = await _as_of(request)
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
        through = await mark_all_read(db, barn_id, user["id"], as_of)
        return JSONResponse({"marked_through": through}, headers=PRIVATE)

    async def no_such_route():
        raise HTTPException(404, "Not Found")
    for path in ("/messages/unread/mark-all-read", "/messages/unread/mark-all-read/{rest:path}"):
        router.add_api_route(path, no_such_route, methods=["GET"], include_in_schema=False, route_class_override=_AnyMethod)
    return router
