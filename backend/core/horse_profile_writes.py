"""Horse-detail edits that never overwrite what someone else changed (FF-06-R010).

PATCH /horses/{id} wrote the body with a plain update_one: two people editing the same horse at once, the later
save silently replaced the earlier one, and a retry after a lost response could not tell whether its edit had
landed. With a ``request_id`` (a stable id for the one edit the person intends) and ``base`` (the value of each
changed field as they read it):

- the receipt for the request is claimed first, keyed by the request id;
- the write is one guarded update that matches only while every field it changes still holds its ``base``
  value, so edits to different fields both land and an edit to a field someone else changed is refused,
  naming those fields (no last write wins);
- the same write stamps the horse with the request id and bumps ``profile_version``, so an interrupted request
  is reconciled on retry: already applied, or not yet, never twice;
- a retry with the same id returns the recorded outcome; the same id for a different change is refused.

A caller that sends neither keeps the earlier behaviour (and still bumps ``profile_version``).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

RECEIPTS = "horse_profile_write_receipts"
VERSION_FIELD = "profile_version"
LAST_REQUEST_FIELD = "profile_last_request_id"
PENDING, APPLIED, CONFLICT = "pending", "applied", "conflict"
CONFLICT_CODE = "horse_profile_changed"
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")


def split_body(body: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str], Optional[Dict[str, Any]]]:
    """The fields to change, and the write controls that travel with them."""
    fields = {k: v for k, v in body.items() if k not in ("request_id", "base")}
    request_id, base = body.get("request_id"), body.get("base")
    if request_id is None and base is None:
        return fields, None, None
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id must be 8 to 128 letters, digits or . _ : -")
    if not isinstance(base, dict):
        raise HTTPException(422, "base must give the value you read for each field you change")
    return fields, request_id, base


def _fingerprint(horse_id: str, user_id: Optional[str], updates: Dict[str, Any], base: Dict[str, Any]) -> str:
    raw = json.dumps({"horse": horse_id, "user": user_id, "set": updates,
                      "base": {k: base.get(k) for k in sorted(updates)}}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _conflict(changed: List[str], current: Dict[str, Any]) -> Dict[str, Any]:
    return {"code": CONFLICT_CODE, "changed_fields": changed,
            "current": {k: current.get(k) for k in changed},
            "message": "Someone changed this horse since you opened it. Review their change, then save again."}


async def legacy_write(db, scope: Dict[str, Any], updates: Dict[str, Any]) -> None:
    """A caller without request_id or base: the earlier behaviour, with the version still bumped."""
    if updates:
        await db.horses.update_one(scope, {"$set": updates, "$inc": {VERSION_FIELD: 1}})


async def guarded_write(db, *, scope: Dict[str, Any], horse_id: str, user: Dict[str, Any],
                        updates: Dict[str, Any], request_id: str, base: Dict[str, Any]) -> None:
    """Apply the edit once, only over what the editor read; raises 409 naming changed fields otherwise."""
    missing = sorted(k for k in updates if k not in base)
    if missing:
        raise HTTPException(422, f"base must give the value you read for: {', '.join(missing)}")
    fingerprint = _fingerprint(horse_id, user.get("id"), updates, base)
    receipt = await db[RECEIPTS].find_one({"_id": request_id})
    if receipt is not None:
        if receipt.get("fingerprint") != fingerprint:
            raise HTTPException(409, "This request id was already used for a different change.")
        if receipt.get("status") == APPLIED:
            return
        if receipt.get("status") == CONFLICT:
            raise HTTPException(409, receipt.get("conflict"))
        # Pending: an earlier attempt stopped part-way. The horse says whether its write landed.
        horse = await db.horses.find_one(scope, {"_id": 0, LAST_REQUEST_FIELD: 1})
        if horse and horse.get(LAST_REQUEST_FIELD) == request_id:
            await db[RECEIPTS].update_one({"_id": request_id}, {"$set": {"status": APPLIED, "applied_at": _now()}})
            return
    else:
        try:
            await db[RECEIPTS].insert_one({"_id": request_id, "horse_id": horse_id, "user_id": user.get("id"),
                                           "fingerprint": fingerprint, "status": PENDING, "created_at": _now()})
        except Exception as exc:  # another attempt with the same id claimed it first: answer as it does
            if "duplicate" not in str(exc).lower() and "E11000" not in str(exc):
                raise
            return await guarded_write(db, scope=scope, horse_id=horse_id, user=user, updates=updates,
                                       request_id=request_id, base=base)
    if not updates:
        await db[RECEIPTS].update_one({"_id": request_id}, {"$set": {"status": APPLIED, "applied_at": _now()}})
        return
    guard = {**scope, **{k: base.get(k) for k in updates}}
    result = await db.horses.update_one(guard, {
        "$set": {**updates, LAST_REQUEST_FIELD: request_id, "profile_updated_at": _now(),
                 "profile_updated_by": user.get("id")},
        "$inc": {VERSION_FIELD: 1}})
    if getattr(result, "matched_count", 1):
        await db[RECEIPTS].update_one({"_id": request_id}, {"$set": {"status": APPLIED, "applied_at": _now()}})
        return
    current = await db.horses.find_one(scope, {"_id": 0}) or {}
    if not current:
        raise HTTPException(404, "Horse not found")
    changed = sorted(k for k in updates if current.get(k) != base.get(k))
    detail = _conflict(changed, current)
    await db[RECEIPTS].update_one({"_id": request_id}, {"$set": {"status": CONFLICT, "conflict": detail,
                                                                  "decided_at": _now()}})
    raise HTTPException(409, detail)
