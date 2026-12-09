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
* ``opened_by`` shows where acknowledgments do: the staff message list and the staff conversation view. The
  participant inbox carries only ``capabilities.record_open``, so its view knows to post.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core import comms_features

COLLECTION = "message_opens"
INDEX_NAME = "message_opens_by_message"
PRIVATE = {"Cache-Control": "no-store, private"}
STALE = "This message was just corrected. Open the current wording."
SHOWN = ("user_id", "name", "role", "at", "version")
_indexed: set = set()


def enabled() -> bool:
    return comms_features.enabled(comms_features.OPENED_STATE)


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


async def annotate(db, rows: List[Dict[str, Any]], projected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """While the switch is on, each projected staff-view row gains ``opened_by``, oldest first. ``rows`` are the
    stored messages the projection came from, in the same order; an open counts only in the message's own barn."""
    if not enabled():
        return projected
    ids: Dict[Any, List[Any]] = {}
    for row in rows:
        ids.setdefault(row.get("barn_id"), []).append(row.get("id"))
    found: Dict[Any, List[Dict[str, Any]]] = {}
    for barn_id, message_ids in ids.items():
        kept = await db[COLLECTION].find({"barn_id": barn_id, "message_id": {"$in": message_ids}}, {"_id": 0}) \
            .sort([("at", 1), ("user_id", 1), ("version", 1)]).to_list(None)
        for entry in kept:
            found.setdefault((barn_id, entry.get("message_id")), []).append({key: entry.get(key) for key in SHOWN})
    for row, out in zip(rows, projected):
        out["opened_by"] = found.get((row.get("barn_id"), row.get("id")), [])
    return projected


class OpenIn(BaseModel):
    expected_version: Optional[int] = Field(default=None, ge=1)


def register_routes(router, db, get_current_user) -> None:
    @router.post("/messages/{message_id}/opened")
    async def message_opened(message_id: str, body: Optional[OpenIn] = None, user=Depends(get_current_user)):
        if not enabled():
            raise HTTPException(404, "Not found", headers=PRIVATE)
        return JSONResponse(await record_open(db, user, message_id, body.expected_version if body else None),
                            headers=PRIVATE)
