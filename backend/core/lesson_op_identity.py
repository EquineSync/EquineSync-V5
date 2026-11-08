"""Operation identity for the direct lesson cancel, complete and reopen routes (FF-15-R010 slice 2).

A client may send a request_id with the action. It is written onto the lesson in the same update as the effect, with
a hash of the request and the person who sent it. A retry with the same request_id then answers the lesson as it
stands, changing nothing on the lesson or its package and recording no second event or audit row, instead of "already
cancelled" or "already marked complete". (A completion or undo retry still passes through the trainer's coverage
admission transaction, which counts every attempt.) The same request_id with a different request is refused
(request_id_reused); one whose outcome has since been undone (a completion reopened, a reopen completed again) is
refused (request_superseded) rather than replayed as if it held. The editor-command path copies its own request id
onto these bodies; it is ignored here, because the editor's receipts answer its retries.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Optional

from fastapi import HTTPException

FIELDS = {"cancel": "cancel_request", "complete": "complete_request", "reopen": "reopen_request"}
# A cancel writes only if none of these moved since it read the lesson, whoever is cancelling.
CANCEL_FENCE = ("status", "cancelled", "completed", "updated_at", "start_time", "duration_min", "rider_id", "horse_id", "trainer_id",
                "substitution_state")
_SHAPE = re.compile(r"[A-Za-z0-9_.:-]{8,128}")


def request_of(action: str, lesson_id: str, body: Any) -> Optional[Dict[str, str]]:
    """The request's identity, or None when the client sent no request_id or the call is an editor command."""
    from core.finance_editor_commands import CURRENT_COMMAND
    if CURRENT_COMMAND.get():  # the editor copies its own request id onto the body; its receipts answer its retries
        return None
    request_id = getattr(body, "request_id", None)
    if request_id is None:
        return None
    if not isinstance(request_id, str) or not _SHAPE.fullmatch(request_id):
        raise HTTPException(422, "request_id is 8 to 128 letters, digits or . _ : -")
    payload = body.model_dump(exclude={"request_id"})
    digest = hashlib.sha256(json.dumps([action, lesson_id, payload], sort_keys=True, default=str).encode()).hexdigest()
    return {"id": request_id, "hash": digest}


def stamp(op: Optional[Dict[str, str]], user: Dict[str, Any]) -> Dict[str, Any]:
    """What the effect's update records, so a retry can recognise it."""
    return {"id": op["id"], "hash": op["hash"], "by": user.get("id")} if op else {}


def replayed(existing: Dict[str, Any], action: str, op: Optional[Dict[str, str]], user: Dict[str, Any],
             *, outcome_holds: bool) -> bool:
    """True when this is a retry of the request that produced the lesson's current state."""
    if not op:
        return False
    stored = existing.get(FIELDS[action]) or {}
    if stored.get("id") != op["id"] or stored.get("by") != user.get("id"):
        return False
    if stored.get("hash") != op["hash"]:
        raise HTTPException(409, {"code": "request_id_reused", "message": "This request id was already used for a different "
                                  "request on this lesson. Refresh the lesson before another action."})
    if not outcome_holds:
        raise HTTPException(409, {"code": "request_superseded", "message": "This request was applied and has since been "
                                  "undone. Refresh the lesson before another action."})
    return True
