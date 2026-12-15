"""Horse-detail edits that never overwrite what someone else changed, and land once (FF-06-R010).

PATCH /horses/{id} wrote the body with a plain update_one: two people editing the same horse at once, the later
save silently replaced the earlier one, and a retry after a lost response could not tell whether its edit had
landed. With a ``request_id`` (a stable id for the one edit the person intends) and ``base`` (the value of each
changed field as they read it):

- a receipt for the request is claimed first, keyed by the request id (``_id``, unique by construction);
- the decision runs in one snapshot transaction: the receipt is read (an applied or refused request answers as
  it did); the horse is read; if a changed field no longer equals its ``base`` value, the refusal is recorded,
  naming those fields (no last write wins); otherwise the edit is written and the receipt marked applied in the
  same commit. Concurrent writers to the horse or the receipt make the transaction retry, so each request is
  decided once, and a pending receipt only ever means the edit has not landed;
- ``base`` is compared as a value (an embedded document's key order and 12 vs 12.0 do not matter) and may carry
  no query operator;
- a retry answers with the recorded outcome; the same id for a different change is refused. Receipts expire
  after ``RECEIPT_TTL_DAYS``.

A caller that sends neither keeps the earlier behaviour (and still bumps ``profile_version``).

Who may edit a horse's profile is decided here too (``require_profile_edit``, FU-HLC-01), so that another write to
the profile can ask the rule PATCH /horses/{id} asks. PATCH is its only caller today.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.barn_scope import BARN_MANAGEMENT_ROLES

RECEIPTS = "horse_profile_write_receipts"
VERSION_FIELD = "profile_version"
LAST_REQUEST_FIELD = "profile_last_request_id"
RECEIPT_TTL_DAYS = 30
RETRY_SECONDS = 10  # a contended save answers "try again" within this, not the driver's two minutes
PENDING, APPLIED, CONFLICT = "pending", "applied", "conflict"
CONFLICT_CODE = "horse_profile_changed"
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
_indexed = False
logger = logging.getLogger(__name__)

EDIT_REFUSED = "Only barn management, a trainer or the horse's owner can edit this horse"


def edits_as_manager(user: Dict[str, Any]) -> bool:
    """Barn management: on an edit, they alone set a horse's assignment fields. The stored role is matched as it is
    written; ``barn_scope.is_barn_management`` trims and lower-cases it first, which PATCH never has."""
    return user.get("role") in BARN_MANAGEMENT_ROLES


def refuse_merged_profile(horse: Dict[str, Any]) -> None:
    """FF-06-R005: a profile merged into another keeps its record as it was; nothing edits it afterwards. The refusal
    routes/horses.py gives on an edit, a correction or other identity change, and a passport write.
    ``horse_scope.refuse_merged`` is another one, async and in other words, for the records kept about a horse."""
    if horse.get("lifecycle_state") == "merged":
        raise HTTPException(409, {"code": "horse_merged",
                                  "message": "This profile was merged into another horse. Edit that horse instead."})


async def require_profile_edit(db, user: Dict[str, Any], horse: Dict[str, Any]) -> None:
    """Refuses an edit of this horse's profile as PATCH /horses/{id} does (FU-HLC-01), or returns.

    Barn management and a trainer edit by role, matched as written. Anyone else must pass
    ``leasee_grants.require_owner_write``: an owner or co-owner (founder C91) it does not count as a minor (C103), or
    a minor owner's verified guardian (C104); 403 otherwise. Then a merged profile is refused, 409: after the
    person's own standing, so someone who may not edit is told that.

    That is all it decides, and for a role it decides without looking at the barn. The caller has read ``horse``
    through ``horse_read_filter`` for this person, so another barn's horse, or one they were removed from, is its 404
    first; and the caller applies the facility gate and the limited trial window, as PATCH does.
    """
    if not (edits_as_manager(user) or user.get("role") == "trainer"):
        # Imported when used: leasee_grants reads the database settings as it loads, and this module loads without them.
        from core.leasee_grants import require_owner_write
        await require_owner_write(db, user, horse, EDIT_REFUSED)
    refuse_merged_profile(horse)



# The request the facility gate judges may_edit_profile by: the profile's own edit, PATCH /horses/{id}, a write. Its
# route is not one the gate lets past while a barn is read-only or unpaid.
_PROFILE_EDIT = SimpleNamespace(method="PATCH", scope={"route": SimpleNamespace(path_format="/api/horses/{horse_id}")},
                                path_params={})
# What PATCH /horses/{id} refuses with before it reads a field: the facility gate or the paywall (402, 403), the limited
# trial window (402), a horse the person cannot read (404), the rule (403) and a merged profile (409).
_REFUSALS = frozenset({402, 403, 404, 409})


async def editable_horse(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    """The horse, read as PATCH /horses/{id} reads it for this person, once they may edit its profile; or PATCH's
    refusal, in its order: the limited trial window (402), a horse they cannot read (404: another barn's, or one they
    were removed from), then ``require_profile_edit`` (403, or 409 for a merged profile). The facility gate is the
    caller's, as it is PATCH's dependency. Another write to the profile calls this, not its own copy (FU-HLC-01)."""
    from core import limited_trial
    from core.horse_scope import HORSE_NOT_FOUND, horse_read_filter
    await limited_trial.require_write_allowed(db, user)
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
    if not horse:
        raise HTTPException(404, HORSE_NOT_FOUND)
    await require_profile_edit(db, user, horse)
    return horse


async def may_edit_profile(db, user: Dict[str, Any], horse_id: str) -> bool:
    """Whether this person may edit this horse's profile now: PATCH /horses/{id}'s answer as yes or no, with its
    facility gate judged as for that write. One of PATCH's own refusals is no; any other failure is raised, never read
    as no. For a screen that offers the edit (the photo's ``can_edit``); a write still asks ``editable_horse``."""
    from core.tenancy import make_require_active_facility
    try:
        await make_require_active_facility(db, lambda: None)(user=user, request=_PROFILE_EDIT)
        await editable_horse(db, user, horse_id)
    except HTTPException as refusal:
        if refusal.status_code in _REFUSALS:
            return False
        raise
    return True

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
    raw = json.dumps({"horse": horse_id, "user": user_id, "set": _canonical(updates),
                      "base": _canonical({k: base.get(k) for k in sorted(updates)})}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _canonical(value[k]) for k in sorted(value)}
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, datetime):  # as the API hands it out
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    return value


def _same(a: Any, b: Any) -> bool:
    """Equal as values: a dict's key order and 12 vs 12.0 do not matter; a missing field reads as None."""
    return json.dumps(_canonical(a), sort_keys=True, default=str) == json.dumps(_canonical(b), sort_keys=True,
                                                                                 default=str)


async def _ensure_receipt_index(db) -> None:
    """Once per process; an index that cannot be made (say, an older one with other options) is logged, never
    a failed edit."""
    global _indexed
    if _indexed:
        return
    try:
        await db[RECEIPTS].create_index("created_at", expireAfterSeconds=RECEIPT_TTL_DAYS * 86400,
                                        name="horse_profile_receipts_ttl")
    except OperationFailure:  # one made with other options: settled for this process, receipts kept
        logger.warning("horse profile receipt TTL index not created; receipts are kept", exc_info=True)
    except PyMongoError:  # a passing failure: the edit goes ahead and a later one tries again
        logger.warning("horse profile receipt TTL index not attempted", exc_info=True)
        return
    _indexed = True


async def _decide_in_transaction(db, decide, request_id: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Run ``decide`` in a snapshot transaction, retrying a transient failure for at most
    ``RETRY_SECONDS`` (not the driver's two minutes), so a contended save answers "try again" quickly.
    Retrying the whole decision is safe even after an unknown commit result: it reads the receipt first."""
    deadline = time.monotonic() + RETRY_SECONDS
    attempt = 0
    while True:
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction(read_concern=ReadConcern("snapshot"),
                                                     write_concern=WriteConcern("majority"),
                                                     max_commit_time_ms=10000):
                    return await decide(session)
        except PyMongoError as exc:
            transient = exc.has_error_label("TransientTransactionError") or \
                exc.has_error_label("UnknownTransactionCommitResult")
            if transient and time.monotonic() < deadline:
                attempt += 1
                await asyncio.sleep(min(0.05 * attempt, 0.5))
                continue
            # Other writes kept colliding (or the store failed): nothing was decided, the receipt stays
            # pending, and a retry with the same request id picks it up.
            logger.warning("horse profile write %s not decided", request_id, exc_info=True)
            raise HTTPException(409, {"code": "horse_profile_retry",
                                      "message": "This horse could not be saved just now. Try again."}) from None


async def legacy_write(db, scope: Dict[str, Any], updates: Dict[str, Any]) -> bool:
    """A caller without request_id or base: the earlier behaviour, with the version still bumped. Whether the
    scope matched the horse (always True with nothing to write)."""
    if not updates:
        return True
    result = await db.horses.update_one(scope, {"$set": updates, "$inc": {VERSION_FIELD: 1}})
    return bool(getattr(result, "matched_count", 1))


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

    async def decide(session) -> Tuple[str, Optional[Dict[str, Any]]]:
        receipt = await db[RECEIPTS].find_one({"_id": request_id}, session=session) or {}
        if receipt.get("status") == APPLIED:
            return APPLIED, None
        if receipt.get("status") == CONFLICT:
            return CONFLICT, receipt.get("conflict")
        current = await db.horses.find_one(scope, {"_id": 0}, session=session)
        if not current:
            return "missing", None
        changed = sorted(k for k in updates if not _same(current.get(k), base.get(k)))
        now = _now()
        if changed:
            detail = {"code": CONFLICT_CODE, "changed_fields": changed,
                      "current": {k: _canonical(current.get(k)) for k in changed},
                      "message": "Someone changed this horse since you opened it. Review their change, then save again."}
            await db[RECEIPTS].update_one({"_id": request_id}, {"$set": {
                "status": CONFLICT, "conflict": detail, "decided_at": now}}, session=session)
            return CONFLICT, detail
        if updates:
            await db.horses.update_one(scope, {
                "$set": {**updates, LAST_REQUEST_FIELD: request_id, "profile_updated_at": now.isoformat(),
                         "profile_updated_by": user.get("id")},
                "$inc": {VERSION_FIELD: 1}}, session=session)
        await db[RECEIPTS].update_one({"_id": request_id}, {"$set": {"status": APPLIED, "decided_at": now}},
                                      session=session)
        return APPLIED, None

    status, detail = await _decide_in_transaction(db, decide, request_id)
    if status == "missing":
        raise HTTPException(404, "Horse not found")
    if status == CONFLICT:
        raise HTTPException(409, detail)
