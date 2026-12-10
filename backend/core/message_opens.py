"""FF-28-R009 PR 1 (``message_opened_state``): who opened a message, and which wording.

Behind ``COMMS_FEATURES=opened_state``. With the switch off ``POST /messages/{id}/opened`` answers 404, nothing is
kept, and no view carries ``opened_by`` or ``record_open``.

* Only an explicit open counts. The staff conversation view and the participant inbox's conversation view post it for
  the messages they show. Every GET stays read-only, so a list load, a prefetch or a reload records nothing.
* A person's first open of each wording (``version``) is kept, once; a later open of the same wording changes nothing.
  The sender's own open isn't kept. The reader answers to the same rule as acknowledging
  (``provider_messaging.readable_message``), and a screen showing an older wording can't open a newer one.
* Opening is never acknowledging (``read_by``), and acknowledging keeps no open.
* Opens are kept in their own collection, never on the message. The participant inbox binds a reply to a hash of the
  whole message row and reads any change to it as "this conversation changed", so an open written there would move
  every other reader's saved reply.
* ``opened_by`` is for barn staff only: the staff conversation view (staff only) and ``GET /messages`` when a staff
  member reads it, never a participant who calls that route directly. The
  participant inbox's conversation view (only it: not its list, and nothing else that projects a conversation) carries
  ``capabilities.record_open``, so it knows to post, and on each message ``opened``, whether this reader has opened
  the wording shown, read in one query, so a second visit posts nothing. It never carries anyone else's opens.
* Opens that can't be read never take a view down: the staff views then carry no ``opened_by`` (no line, no posts,
  as with the switch off) and the participant view says ``opened: false``.
* With the switch off the route answers 404 before sign-in and before the body, as contact blocks do: server.py mounts
  it with ``switched_on`` ahead of the facility gate.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt, ValidationError
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import comms_features

COLLECTION = "message_opens"
INDEX_NAME = "message_opens_by_message"
PRIVATE = {"Cache-Control": "no-store, private"}
STALE = "This message was just corrected. Open the current wording."
SHOWN = ("user_id", "name", "role", "at", "version")
_indexed: set = set()


def enabled() -> bool:
    return comms_features.enabled(comms_features.OPENED_STATE)


def switched_on() -> None:
    """The route's first dependency: with the switch off it is not found, before sign-in and before the body, with the
    same answer as a path that isn't there."""
    if not enabled():
        raise HTTPException(404, "Not Found")


def _key(barn_id: Any, message_id: Any, user_id: Any, version: int) -> str:
    """One record per barn, message, person and wording: a second insert of the same open is a duplicate key."""
    return hashlib.sha256(json.dumps([barn_id, message_id, user_id, version], separators=(",", ":"),
                                     default=str).encode()).hexdigest()


async def ensure_indexes(db) -> None:
    """The views read opens by barn and message. Built on first use while the switch is on, once per database."""
    if db.name in _indexed:
        return
    await db[COLLECTION].create_index([("barn_id", 1), ("message_id", 1)], name=INDEX_NAME)
    _indexed.add(db.name)


async def record_open(db, user: Dict[str, Any], message_id: str, expected_version: Optional[int] = None) -> Dict[str, Any]:
    from core import provider_messaging as pm  # call time: harnesses stub other core modules
    row = await pm.readable_message(db, user, message_id)
    version = pm.current_wording(row)
    out = {"message_id": row["id"], "version": version, "recorded": False}
    if row.get("from_user_id") == user.get("id"):
        return out
    if expected_version is not None and expected_version != version:
        raise HTTPException(409, STALE, headers=PRIVATE)
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one({
            "_id": _key(row["barn_id"], row["id"], user.get("id"), version), "barn_id": row["barn_id"],
            "message_id": row["id"], "user_id": user.get("id"), "name": user.get("full_name") or user.get("email"),
            "role": user.get("role"), "at": pm._now_iso(), "version": version})
    except DuplicateKeyError:
        return out
    return {**out, "recorded": True}


async def _kept(db, query: Dict[str, Any], projection: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    return await db[COLLECTION].find(query, projection or {"_id": 0}) \
        .sort([("at", 1), ("user_id", 1), ("version", 1)]).to_list(None)


async def mark_reader_view(db, user: Dict[str, Any], barn_id: Any, result: Dict[str, Any]) -> None:
    """The participant inbox's conversation view, while the switch is on: ``capabilities.record_open``, and on each
    message ``opened``, whether this reader has opened the wording shown (its ``correction.version``, else the first).
    One query for them all. If it can't be read, each says False and the view posts; the route keeps no second open."""
    if not enabled():
        return
    keys = {}
    for message in result.get("messages") or []:
        wording = (message.get("correction") or {}).get("version") or 1
        keys[_key(barn_id, message.get("id"), user.get("id"), wording)] = message
    try:
        kept = {entry.get("_id") for entry in await _kept(db, {"_id": {"$in": list(keys)}}, {"_id": 1})}
    except PyMongoError:
        kept = set()
    result["capabilities"]["record_open"] = True
    for key, message in keys.items():
        message["opened"] = key in kept


async def annotate(db, rows: List[Dict[str, Any]], projected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """While the switch is on, each projected staff-view row gains ``opened_by``, oldest first. ``rows`` are the
    stored messages the projection came from, in the same order; an open counts only in the message's own barn. If
    the opens can't be read, no row gains it."""
    if not enabled():
        return projected
    ids: Dict[Any, List[Any]] = {}
    for row in rows:
        ids.setdefault(row.get("barn_id"), []).append(row.get("id"))
    found: Dict[Any, List[Dict[str, Any]]] = {}
    try:
        for barn_id, message_ids in ids.items():
            for entry in await _kept(db, {"barn_id": barn_id, "message_id": {"$in": message_ids}}):
                found.setdefault((barn_id, entry.get("message_id")), []).append({key: entry.get(key) for key in SHOWN})
    except PyMongoError:
        return projected
    for row, out in zip(rows, projected):
        out["opened_by"] = found.get((row.get("barn_id"), row.get("id")), [])
    return projected


class OpenIn(BaseModel):
    expected_version: Optional[StrictInt] = Field(default=None, ge=1)


async def _expected_version(request: Request) -> Optional[int]:
    """The body is read here, after the switch and sign-in: an empty body names no wording."""
    raw = await request.body()
    if not raw.strip():
        return None
    try:
        return OpenIn.model_validate(json.loads(raw)).expected_version
    except (ValueError, ValidationError):
        raise HTTPException(422, "Send {} or {\"expected_version\": <the wording on screen>}.", headers=PRIVATE) from None


def build_router(*, db, get_current_user) -> APIRouter:
    from core.contact_block_routes import _AnyMethod   # every method, so none is answered 405 naming POST
    router = APIRouter(tags=["messages"], dependencies=[Depends(switched_on)], include_in_schema=enabled())

    # The body is read by hand (after the switch and sign-in), so OpenAPI is told what it takes.
    @router.post("/messages/{message_id}/opened", openapi_extra={"requestBody": {"required": False, "content": {
        "application/json": {"schema": OpenIn.model_json_schema()}}}})
    async def message_opened(message_id: str, request: Request, user=Depends(get_current_user)):
        expected = await _expected_version(request)
        return JSONResponse(await record_open(db, user, message_id, expected), headers=PRIVATE)

    # Last: any other method, and anything under the path, is not found, switched on or off, as for contact blocks: no
    # 405 naming POST, no redirect for a trailing slash.
    async def no_such_route():
        raise HTTPException(404, "Not Found")
    for path in ("/messages/{message_id}/opened", "/messages/{message_id}/opened/{rest:path}"):
        router.add_api_route(path, no_such_route, methods=["GET"], include_in_schema=False, route_class_override=_AnyMethod)
    return router
