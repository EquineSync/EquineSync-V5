"""Explicit setup commands with durable, content-free acknowledgement.

A claim is made before any effect. A lost acknowledgement stays held: reading
or resubmitting the same request only reads its receipt and never repeats a
create, partial CSV batch, publication, or invitation email. No transaction or
replica set is needed. Unknown legacy callbacks are deliberately not replayed.

A claim released for a refusal the command names (``refused_before_write``) is
deleted, so a second, identical request that arrived while the first was in
flight and was told "pending" then finds no receipt (404
``onboarding_receipt_unknown``). Nothing was written by either request, and the
editor's own flow reads the receipt before it sends again, so it does not
produce this; a client that does must send the request again.
"""
import hashlib
import json
from datetime import datetime, timezone
from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.errors import DuplicateKeyError
from core.tenancy import resolve_barn_id
from core import recovery_onboarding as recovery

COLLECTION = "onboarding_command_receipts"


def version(value):
    if value is None: return "new"
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    base_version: str = Field(min_length=1, max_length=64)
    data: dict


def scope(user, action, request_id):
    values = {"actor_id": user["id"], "barn_id": resolve_barn_id(user), "action": action, "request_id": request_id}
    return {"_id": version(values), **values}


async def require_action(db, user, action):
    await recovery.authorize(db, user, recovery.command_context(action, user))


def project_receipt(row):
    return {"state": row["state"], "request_id": row["request_id"],
            **({"result": row["result"]} if row.get("state") == "completed" else {}),
            **({"message": "The outcome is not confirmed. Keep this input held and check the receipt; the action will not be repeated."} if row["state"] == "pending" else {})}


def public_result(result):
    # Never persist input bodies, invite links/tokens, contact details or raw
    # provider responses in this acknowledgement collection.
    out = {key: result[key] for key in ("id", "created", "skipped", "held", "errors", "kind", "source_version", "batch_id", "pending", "not_started", "cancelled", "cancelled_at") if key in result}
    if "sends" in result:
        out["mail_status"] = (result.get("sends") or [{}])[-1].get("status")
    return out


def _rejected(error):
    """A refusal that holds no receipt, as the editor reads it: its status, message and headers (Retry-After)."""
    status = error.status_code if isinstance(error, HTTPException) else 422
    detail = error.detail if isinstance(error, HTTPException) else "Review the required setup fields."
    if not isinstance(detail, str):
        detail = detail.get("message") if isinstance(detail, dict) and isinstance(detail.get("message"), str) else "Review the current setup requirements before trying again."
    return HTTPException(status, {"code": "onboarding_command_rejected", "message": detail}, headers=getattr(error, "headers", None))


def register_command(router, *, db, get_current_user, action, model, execute, preflight=None, data_fields=None, dependencies=None, reconcile=None, claim_metadata=None, refused_before_write=()):
    """Execute receives validated model, request, current actor and source hash.

    ``refused_before_write`` names exception types that ``execute`` raises only from a read that failed, before any
    write. Those release the claim; every other failure after the claim stays held."""
    async def authorize(user):
        await require_action(db, user, action)

    async def recover(row, user):
        if row["state"] == "pending" and reconcile:
            result = await reconcile(row, user)
            if result:
                await db[COLLECTION].update_one({"_id": row["_id"], "state": "pending"}, {"$set": {"state": "completed", "result": public_result(result), "reconciled_from_domain_proof": True}})
                row = await db[COLLECTION].find_one({"_id": row["_id"]})
        return project_receipt(row)

    async def receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        await authorize(user)
        response.headers["Cache-Control"] = "no-store"
        row = await db[COLLECTION].find_one(scope(user, action, request_id))
        if not row: raise HTTPException(404, {"code": "onboarding_receipt_unknown", "message": "The receipt is not available. Keep the original request held."})
        return await recover(row, user)

    async def command(body: Command, request: Request, response: Response, user=Depends(get_current_user)):
        await authorize(user)
        response.headers["Cache-Control"] = "no-store"
        key = scope(user, action, body.request_id)
        fingerprint = version({"data": body.data, "base_version": body.base_version})
        prior = await db[COLLECTION].find_one(key)
        if prior:
            if prior["fingerprint"] != fingerprint: raise HTTPException(409, {"code": "onboarding_command_mismatch", "message": "This request reference belongs to different input."})
            return await recover(prior, user)
        try:
            allowed = set(model.model_fields) if data_fields is None else set(data_fields)
            if set(body.data) - allowed: raise HTTPException(422, "This editor cannot change those fields.")
            parsed = model.model_validate(body.data)
            if preflight:
                await preflight(parsed, user, body.base_version)
            elif body.base_version != "new":
                raise HTTPException(409, "This create requires the current empty editor.")
        except (HTTPException, ValidationError) as error:
            raise _rejected(error) from error
        claim = {**key, "fingerprint": fingerprint, "source_version": body.base_version, "state": "pending", "started_at": datetime.now(timezone.utc).isoformat()}
        if claim_metadata:
            claim.update(claim_metadata(parsed, user))
        try:
            await db[COLLECTION].insert_one(dict(claim))
        except DuplicateKeyError:
            prior = await db[COLLECTION].find_one(key)
            if not prior or prior["fingerprint"] != fingerprint: raise HTTPException(409, {"code": "onboarding_command_mismatch", "message": "This request reference belongs to different input."})
            return await recover(prior, user)
        # All post-claim failures stay unknown. Even an HTTP error can occur
        # after a write or an external send, so it cannot license resubmission.
        # The one exception is a refusal the command names as raised by a read
        # before any write (refused_before_write): no receipt would ever
        # complete, so the claim is released and it reads as a preflight's does.
        try:
            result = await execute(parsed, request, user, body.base_version)
        except tuple(refused_before_write) as refusal:
            await db[COLLECTION].delete_one({"_id": key["_id"], "state": "pending"})
            raise _rejected(refusal) from refusal
        acknowledgement = public_result(result)
        if not acknowledgement.get("id") and not all(isinstance(acknowledgement.get(k), int) for k in ("created", "skipped", "held", "errors")):
            raise HTTPException(409, {"code": "onboarding_receipt_pending", "message": "The action has no complete acknowledgement. Keep the request held."})
        await db[COLLECTION].update_one({"_id": key["_id"], "state": "pending"}, {"$set": {"state": "completed", "result": acknowledgement, "completed_at": datetime.now(timezone.utc).isoformat()}})
        persisted = await db[COLLECTION].find_one(key)
        if (not persisted or persisted.get("state") != "completed"
                or persisted.get("result") != acknowledgement):
            raise HTTPException(409, {"code": "onboarding_receipt_pending", "message": "The action acknowledgement was not confirmed. Keep this request held."})
        # Exact domain reconciliation may have completed this same receipt
        # while the originating request was finishing. Return only its matching
        # durable result; a different or uncertain outcome stays held.
        return project_receipt(persisted)

    router.add_api_route("/onboarding/commands/" + action, command, methods=["POST"], name="onboarding_command_" + action, dependencies=dependencies)
    router.add_api_route("/onboarding/receipts/" + action + "/{request_id}", receipt, methods=["GET"], name="onboarding_receipt_" + action)


class FieldConflict(HTTPException):
    """The requested conditional field write definitely made no change."""

    def __init__(self):
        super().__init__(409, "The setup source changed while saving.")


async def ensure_identity_index(collection, identity_field="id"):
    """The unique index on ``identity_field`` that cas_fields relies on, made if it is missing. Run before a
    transaction that calls cas_fields with a session: no index can be made inside one (FF-43-R004 PR 3f)."""
    indexes = await collection.index_information()
    if not any(index.get("unique") and list(index.get("key", [])) == [(identity_field, 1)] for index in indexes.values()):
        await collection.create_index([(identity_field, 1)], unique=True)


async def cas_fields(collection, key, current, fields, *, identity_field="id", session=None):
    """Atomic field update preserves unrelated fields and holds stale writers. With ``session``, the write is part of
    the caller's transaction, and the caller has run ensure_identity_index first."""
    if session is None:
        await ensure_identity_index(collection, identity_field)
    within = {"session": session} if session is not None else {}   # without one, the calls are as before
    if current is None:
        try: await collection.insert_one({**key, **fields}, **within)
        except DuplicateKeyError as error: raise FieldConflict() from error
    else:
        expected = {**key, **current}
        # Absent source fields must also remain absent when a concurrent
        # legacy writer adds one. Existing fields use exact-value predicates.
        for field in fields:
            if field not in current: expected[field] = {"$exists": False}
        result = await collection.update_one(expected, {"$set": fields}, **within)
        matched = result.matched_count
        if matched == 0: raise FieldConflict()
        if matched != 1: raise HTTPException(409, "The setup source changed while saving.")


def legacy_execute(callback, *, with_request=False, extra=None):
    async def execute(parsed, request, user, source_version):
        kwargs = {"body": parsed, "user": user, **(extra or {})}
        if with_request: kwargs["request"] = request
        return await callback(**kwargs)
    return execute
