"""FF-10-R010 (B11): a Health Care Logs status change or archive sent again after its answer was lost is saved at most
once.

With CARE_RECORD_VERSIONS_ENABLED, the Health Care Logs screen sends each versioned write (``PATCH`` or ``DELETE`` on
``/feature-modules/{module_key}/records/{record_id}`` for farrier-history, medication-logs and injury-tracking) with an
``X-Editor-Request-ID``. The first request with an id claims it. When its write returns, the claim keeps a safe
acknowledgement (the entry's id and the version the write left, or the archive's answer), never what the entry says.

The same request sent again (same person, barn, id, entry, version read and body) is answered from that claim and not
run again: an update with the entry as it is now, after the same reach check a refused stale write gets before it
shows the entry; an archive with the archive's answer. The same id with another change is refused, and so is the same
request while its claim is still pending (409 ``record_request_pending``: not confirmed).

A refusal before the write began releases the claim (the route marks ``request.state.editor_write_started`` just
before it writes), and so does a conditional write that matched nothing: nothing was saved, so the id is free again.
Anything else after the claim leaves it pending, as the write may have happened.
"""
from datetime import datetime, timezone
import json
import re

from fastapi import HTTPException, Request
from pymongo.errors import DuplicateKeyError

from core.editor_commands import identity, version
from core.onboarding_commands import FieldConflict, version as record_version

COLLECTION = "care_record_write_receipts"
ADAPTER = "care_record_write"
HEADER = "X-Editor-Request-ID"
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{6,128}")

PENDING = {"code": "record_request_pending", "message": "This change is not confirmed yet. Check again in a moment."}
MISMATCH = {"code": "record_request_mismatch",
            "message": "This request was already used for a different change. Nothing was saved by this one."}
INVALID = {"code": "invalid_request_id", "message": "This change could not be sent. Reload the page and try again."}


def requested(request: Request) -> bool:
    return bool(request.headers.get(HEADER))


async def _sent_body(request: Request):
    raw = await request.body()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw_sha256": version(raw.decode("utf-8", "replace"))}


async def run(db, user, *, module_key: str, record_id: str, action: str, request: Request, write, replay):
    """``write()`` runs the route's own handler and returns its answer. ``replay(result)`` answers a completed claim
    from its stored acknowledgement."""
    request_id = request.headers.get(HEADER) or ""
    if not _REQUEST_ID.fullmatch(request_id):
        raise HTTPException(422, INVALID)
    key = identity(user, ADAPTER, action, request_id)
    fingerprint = version({"module_key": module_key, "record_id": record_id,
                           "if_match": (request.headers.get("if-match") or "").strip(),
                           "body": await _sent_body(request)})
    prior = await db[COLLECTION].find_one({"_id": key["_id"]})
    if prior:
        if prior.get("fingerprint") != fingerprint:
            raise HTTPException(409, MISMATCH)
        if prior.get("state") != "completed":
            raise HTTPException(409, PENDING)
        return await replay(prior["result"])
    claim = {**key, "module_key": module_key, "record_id": record_id, "fingerprint": fingerprint, "state": "pending",
             "claimed_at": datetime.now(timezone.utc).isoformat()}
    try:
        await db[COLLECTION].insert_one(claim)
    except DuplicateKeyError as error:
        raise HTTPException(409, PENDING) from error
    try:
        answer = await write()
    except BaseException as error:
        if not getattr(request.state, "editor_write_started", False) or isinstance(error, FieldConflict):
            await db[COLLECTION].delete_one({"_id": key["_id"], "state": "pending"})
        raise
    if action == "archive":
        result = {"id": record_id, "ok": True, "archived": True}
    else:
        result = {"id": record_id, "version": record_version(answer)}
    await db[COLLECTION].update_one({"_id": key["_id"], "state": "pending"},
                                    {"$set": {"state": "completed", "result": result,
                                              "completed_at": datetime.now(timezone.utc).isoformat()}})
    return answer
