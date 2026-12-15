"""FF-10-R010 (B11): a Health Care Logs status change or archive sent again after its answer was lost is saved at most
once.

With CARE_RECORD_VERSIONS_ENABLED, the Health Care Logs screen sends each versioned write (``PATCH`` or ``DELETE`` on
``/feature-modules/{module_key}/records/{record_id}`` for farrier-history, medication-logs and injury-tracking) with an
``X-Editor-Request-ID``. The first request with an id claims it. When its write returns, the claim keeps a safe
acknowledgement (the entry's id and the version the write left, or the archive's answer), never what the entry says.

The same request sent again (same person, barn, id, entry, version read and body) is answered from that claim and not
run again: an update with the entry as it is now, after the checks a refused stale write makes before it shows the
entry; an archive with the archive's answer. The same id with another change is refused.

A refusal before the write began releases the claim (the route marks ``request.state.editor_write_started`` just
before it writes), and so does a conditional write that matched nothing: nothing was saved, so the id is free again.
A request that took a claim over (below) keeps it instead, as its own original may still be running.
Anything else after the claim leaves it pending, as the write may have happened. The same request is then answered
409 ``record_request_pending`` while the first could still be running (``STALE_AFTER``). After that, the entry
decides: if it is still the version the write was made from, nothing was written, so the request takes the claim
over and runs, held to that version with the switch on or off; otherwise, or if the entry moves on before that write,
it is answered 409 ``record_request_unconfirmed`` with the entry as it is now, since the change may have been saved.
A refusal before that write, with the entry still unchanged, is answered as that refusal, and the claim stays.

An answer already given stays: with the switch off, a request whose id has a completed receipt for the same request
is still answered from it, and one still pending is settled as above (it may have been saved, so it is not simply run
again). With the switch off, nothing new is claimed.
"""
from datetime import datetime, timedelta, timezone
import json
import re
import uuid

from fastapi import HTTPException, Request
from pymongo.errors import DuplicateKeyError

from core.editor_commands import identity
from core.onboarding_commands import FieldConflict, version as record_version

COLLECTION = "care_record_write_receipts"
ADAPTER = "care_record_write"
HEADER = "X-Editor-Request-ID"
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{6,128}")
# Longer than any request lives: a pending claim younger than this may still be running. (One that does run longer is
# still saved once: the request that took its claim over writes only at the version it checked.)
STALE_AFTER = timedelta(minutes=10)

PENDING = {"code": "record_request_pending", "message": "This change is not confirmed yet. Check again in a moment."}
MISMATCH = {"code": "record_request_mismatch",
            "message": "This request was already used for a different change. Nothing was saved by this one."}
INVALID = {"code": "invalid_request_id", "message": "This change could not be sent. Reload the page and try again."}
UNCONFIRMED = {"code": "record_request_unconfirmed",
               "message": "This change may have been saved. Check the entry as it is now before changing it again."}


def requested(request: Request) -> bool:
    return bool(request.headers.get(HEADER))


def _if_match(request: Request) -> str:
    # As routes/backlog._expected_record_version reads it: the bare version, or a quoted / weak ETag form of it.
    raw = (request.headers.get("if-match") or "").strip()
    if raw.startswith("W/"):
        raw = raw[2:]
    return raw.strip('"')


async def _sent_body(request: Request):
    raw = await request.body()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw.decode("utf-8", "replace")}


def fingerprint(module_key: str, record_id: str, if_match: str, body) -> str:
    # record_version serialises whatever JSON parsing accepts (NaN included), so the route still gives its own answer.
    return record_version({"module_key": module_key, "record_id": record_id, "if_match": if_match, "body": body})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stale(claim) -> bool:
    try:
        claimed = datetime.fromisoformat(str(claim.get("claimed_at")))
    except ValueError:
        return True
    if claimed.tzinfo is None:
        claimed = claimed.replace(tzinfo=timezone.utc)
    return _now() - claimed > STALE_AFTER


async def _key_and_fingerprint(user, module_key, record_id, action, request):
    request_id = request.headers.get(HEADER) or ""
    if not _REQUEST_ID.fullmatch(request_id):
        return request_id, None, None
    return (request_id, identity(user, ADAPTER, action, request_id),
            fingerprint(module_key, record_id, _if_match(request), await _sent_body(request)))


async def answered_before(db, user, *, module_key: str, record_id: str, action: str, request: Request, write, replay,
                          current):
    """With the switch off: a request whose receipt matches is answered from it if it completed, and settled as with
    the switch on if it is still pending; anything else runs as it always did, and nothing is claimed."""
    _request_id, key, fingerprinted = await _key_and_fingerprint(user, module_key, record_id, action, request)
    if key:
        prior = await db[COLLECTION].find_one({"_id": key["_id"]})
        if prior and prior.get("fingerprint") == fingerprinted:
            if prior.get("state") == "completed":
                return await replay(prior["result"])
            return await _settle_pending(db, key, prior, action, record_id, request, write, current)
    return await write()


async def run(db, user, *, module_key: str, record_id: str, action: str, request: Request, write, replay, current):
    """``write()`` runs the route's own handler and returns its answer. ``replay(result)`` answers a completed claim
    from its stored acknowledgement. ``current()`` reads the entry as it is now, behind the checks a refused stale
    write makes before it shows the entry, and raises if it may not be shown."""
    _request_id, key, fingerprinted = await _key_and_fingerprint(user, module_key, record_id, action, request)
    if not key:
        raise HTTPException(422, INVALID)
    prior = await db[COLLECTION].find_one({"_id": key["_id"]})
    if prior:
        if prior.get("fingerprint") != fingerprinted:
            raise HTTPException(409, MISMATCH)
        if prior.get("state") == "completed":
            return await replay(prior["result"])
        return await _settle_pending(db, key, prior, action, record_id, request, write, current)
    token = uuid.uuid4().hex
    claim = {**key, "module_key": module_key, "record_id": record_id, "fingerprint": fingerprinted,
             "if_match": _if_match(request), "claim_token": token, "state": "pending", "claimed_at": _now().isoformat()}
    try:
        await db[COLLECTION].insert_one(claim)
    except DuplicateKeyError as error:
        raise HTTPException(409, PENDING) from error
    return await _write_under(db, key, token, action, record_id, request, write)


async def _settle_pending(db, key, prior, action, record_id, request, write, current):
    if not _stale(prior):
        raise HTTPException(409, PENDING)
    entry = await current()
    if record_version(entry) != prior.get("if_match"):
        raise HTTPException(409, {**UNCONFIRMED, "current": {**entry, "record_version": record_version(entry)}})
    # Still the version the write was made from: nothing was written under this claim. Take it over.
    token = uuid.uuid4().hex
    taken = await db[COLLECTION].update_one(
        {"_id": key["_id"], "state": "pending", "claim_token": prior.get("claim_token")},
        {"$set": {"claim_token": token, "claimed_at": _now().isoformat()}})
    if taken.modified_count != 1:
        raise HTTPException(409, PENDING)
    # The write keeps to the version just checked, with the switch off too (routes/backlog._expected_record_version
    # reads it). If the entry moves on first, the original may be what moved it: "may be saved", and the claim stays.
    request.state.editor_record_version = prior.get("if_match")
    try:
        return await _write_under(db, key, token, action, record_id, request, write, keep=True)
    except (HTTPException, FieldConflict) as error:
        refused_first = (isinstance(error, HTTPException) and error.status_code == 409
                         and not getattr(request.state, "editor_write_started", False))
        if not (refused_first or isinstance(error, FieldConflict)):
            raise
        entry = await current()
        if refused_first and record_version(entry) == prior.get("if_match"):
            raise error  # refused with its entry unchanged: nothing was written, and the refusal says why
        shown = {**entry, "record_version": record_version(entry)}
        raise HTTPException(409, {**UNCONFIRMED, "current": shown}) from error


async def _write_under(db, key, token, action, record_id, request, write, keep=False):
    held = {"_id": key["_id"], "state": "pending", "claim_token": token}
    try:
        answer = await write()
    except BaseException as error:
        if not keep and (not getattr(request.state, "editor_write_started", False) or isinstance(error, FieldConflict)):
            await db[COLLECTION].delete_one(held)
        raise
    if action == "archive":
        result = {"id": record_id, "ok": True, "archived": True}
    else:
        result = {"id": record_id, "version": record_version(answer)}
    await db[COLLECTION].update_one(held, {"$set": {"state": "completed", "result": result,
                                                    "completed_at": _now().isoformat()}})
    return answer
