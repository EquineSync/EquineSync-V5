"""Horse-detail edits that never overwrite what someone else changed, and land once (FF-06-R010).

PATCH /horses/{id} wrote the body with a plain update_one: two people editing the same horse at once, the later
save silently replaced the earlier one, and a retry after a lost response could not tell whether its edit had
landed. With a ``request_id`` (a stable id for the one edit the person intends) and ``base`` (the value of each
changed field as they read it):

- the receipt for the request is claimed first, keyed by the request id (``_id``, unique by construction);
- the write is one guarded update that matches only while every changed field still equals its ``base`` value
  exactly (compared as literals, so ``base`` can carry no query operator) and while this request is not already
  among the horse's recent requests. Edits to different fields both land; an edit to a field someone else
  changed is refused, naming those fields: no last write wins;
- the same write records the request id among the horse's recent requests (the last ``RECENT``) and bumps
  ``profile_version``, so a request is recognised as applied however many edits came after it: an interrupted
  or concurrent retry never applies it twice, and never refuses it for its own change;
- a retry answers with the recorded outcome; the same id for a different change is refused. Receipts expire
  after ``RECEIPT_TTL_DAYS``.

A caller that sends neither keeps the earlier behaviour (and still bumps ``profile_version``).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

RECEIPTS = "horse_profile_write_receipts"
VERSION_FIELD = "profile_version"
RECENT_FIELD = "profile_recent_request_ids"
RECENT = 50
RECEIPT_TTL_DAYS = 30
PENDING, APPLIED, CONFLICT = "pending", "applied", "conflict"
CONFLICT_CODE = "horse_profile_changed"
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
_indexed = False


def _has_operator(value: Any) -> bool:
    if isinstance(value, dict):
        return any(str(k).startswith("$") or _has_operator(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_operator(v) for v in value)
    return False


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
    if _has_operator(base) or _has_operator(fields):
        raise HTTPException(422, "Values may not contain keys starting with $.")
    return fields, request_id, base


def _fingerprint(horse_id: str, user_id: Optional[str], updates: Dict[str, Any], base: Dict[str, Any]) -> str:
    raw = json.dumps({"horse": horse_id, "user": user_id, "set": updates,
                      "base": {k: base.get(k) for k in sorted(updates)}}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _same(a: Any, b: Any) -> bool:
    """Equal as values (a dict's key order does not matter; a missing field reads as None)."""
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def _guard(scope: Dict[str, Any], updates: Dict[str, Any], base: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    """Each changed field equals its base exactly (as a literal: no operator, no array-contains), and this
    request has not been applied yet."""
    exact = [{"$eq": [{"$ifNull": [f"${k}", None]}, {"$literal": base.get(k)}]} for k in sorted(updates)]
    return {**scope, RECENT_FIELD: {"$ne": request_id}, "$expr": {"$and": exact}}


async def _ensure_receipt_index(db) -> None:
    global _indexed
    if not _indexed:
        await db[RECEIPTS].create_index("created_at", expireAfterSeconds=RECEIPT_TTL_DAYS * 86400,
                                        name="horse_profile_receipts_ttl")
        _indexed = True


async def _mark(db, request_id: str, status: str, **extra) -> None:
    """Settle a pending receipt; an applied receipt is never changed."""
    await db[RECEIPTS].update_one({"_id": request_id, "status": PENDING},
                                  {"$set": {"status": status, "decided_at": _now(), **extra}})


async def legacy_write(db, scope: Dict[str, Any], updates: Dict[str, Any]) -> None:
    """A caller without request_id or base: the earlier behaviour, with the version still bumped."""
    if updates:
        await db.horses.update_one(scope, {"$set": updates, "$inc": {VERSION_FIELD: 1}})


async def _applied(db, scope: Dict[str, Any], request_id: str) -> Optional[Dict[str, Any]]:
    """The horse if this request is among its recent requests (it landed), else None."""
    horse = await db.horses.find_one(scope, {"_id": 0})
    return horse if horse and request_id in (horse.get(RECENT_FIELD) or []) else None


async def guarded_write(db, *, scope: Dict[str, Any], horse_id: str, user: Dict[str, Any],
                        updates: Dict[str, Any], request_id: str, base: Dict[str, Any]) -> None:
    """Apply the edit once, only over what the editor read; raises 409 naming changed fields otherwise."""
    missing = sorted(k for k in updates if k not in base)
    if missing:
        raise HTTPException(422, f"base must give the value you read for: {', '.join(missing)}")
    await _ensure_receipt_index(db)
    fingerprint = _fingerprint(horse_id, user.get("id"), updates, base)
    try:
        await db[RECEIPTS].insert_one({"_id": request_id, "horse_id": horse_id, "user_id": user.get("id"),
                                       "fingerprint": fingerprint, "status": PENDING, "created_at": _now()})
    except DuplicateKeyError:
        receipt = await db[RECEIPTS].find_one({"_id": request_id}) or {}
        if receipt.get("fingerprint") != fingerprint:
            raise HTTPException(409, "This request id was already used for a different change.") from None
        if receipt.get("status") == APPLIED:
            return
        if receipt.get("status") == CONFLICT:
            raise HTTPException(409, receipt.get("conflict")) from None
        # Pending: an earlier or concurrent attempt. The guard below never applies it twice.
    if not updates:
        await _mark(db, request_id, APPLIED)
        return
    for _attempt in range(2):
        result = await db.horses.update_one(_guard(scope, updates, base, request_id), {
            "$set": {**updates, "profile_updated_at": _now().isoformat(), "profile_updated_by": user.get("id")},
            "$push": {RECENT_FIELD: {"$each": [request_id], "$slice": -RECENT}},
            "$inc": {VERSION_FIELD: 1}})
        if result.matched_count:
            await _mark(db, request_id, APPLIED)
            return
        if await _applied(db, scope, request_id):  # it landed (this attempt raced another, or an earlier one)
            await _mark(db, request_id, APPLIED)
            return
        current = await db.horses.find_one(scope, {"_id": 0})
        if not current:
            raise HTTPException(404, "Horse not found")
        changed = sorted(k for k in updates if not _same(current.get(k), base.get(k)))
        if changed:
            detail = {"code": CONFLICT_CODE, "changed_fields": changed, "current": {k: current.get(k) for k in changed},
                      "message": "Someone changed this horse since you opened it. Review their change, then save again."}
            await _mark(db, request_id, CONFLICT, conflict=detail)
            raise HTTPException(409, detail)
        # Nothing the editor read has changed by value (an embedded document's keys in another order, say):
        # guard once more on the stored form of those same values, recording nothing.
        base = {**base, **{k: current.get(k) for k in updates}}
    raise HTTPException(409, {"code": "horse_profile_retry", "message": "This horse could not be saved just now. "
                                                                        "Try again."})
