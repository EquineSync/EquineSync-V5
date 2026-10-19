"""Registered editor commands: scoped claims, safe receipts, no effect replay.

Routes register their actual domain validation, authorization and mutations.
This is deliberately not a client-selected URL/method proxy. Source CAS must
be enforced by the owning domain write, not merely a preflight read.
"""
import hashlib
import json
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.errors import DuplicateKeyError
from core.tenancy import resolve_barn_id

COLLECTION = "registered_editor_command_receipts"
NO_EFFECT_CODE = "invoice_claim_not_acquired"


class LessonCompletionNotApplied(HTTPException):
    """Server-only witness after confirmed transaction abort, never raw detail."""
    def __init__(self, proof, detail):
        super().__init__(409, detail)
        self.proof = proof


class ManualPaymentNotApplied(Exception):
    """Server-only witness for the allowlisted manual-payment claim denial."""
    def __init__(self, proof):
        self.proof = proof


def version(value):
    if value is None:
        return "new"
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False).encode()).hexdigest()


class Context(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_id: str | None = Field(default=None, max_length=256)
    record_id: str | None = Field(default=None, max_length=256)
    source_version: str = Field(min_length=1, max_length=128)


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    base_version: str = Field(min_length=1, max_length=256)
    context: Context
    data: dict


def identity(user, adapter, action, request_id):
    values = {"actor_id": user["id"], "barn_id": resolve_barn_id(user), "adapter": adapter, "action": action, "request_id": request_id}
    return {"_id": version(values), **values}


def receipt_view(row):
    out = {key: row[key] for key in ("state", "request_id", "adapter", "action")}
    if row["state"] == "completed":
        out["result"] = row["result"]
    elif row["state"] == "rejected" and row.get("rejection_code") == NO_EFFECT_CODE:
        out.update(rejection_code=NO_EFFECT_CODE, requires_source_review=True,
                   message="This payment was not recorded by this action. Review the current saved information before trying again.")
    elif row["state"] == "rejected" and row.get("rejection_code") == "lesson_completion_not_applied" and row.get("adapter") == "lesson_completion":
        out.update(rejection_code="lesson_completion_not_applied", requires_source_review=True,
                   message=row.get("rejection_message") or "Completion not recorded. Review the current lesson before another action.")
    else:
        out["message"] = "This action is not yet confirmed. Check its receipt; do not repeat it."
    return out


# P01-E (D-08, R-420-03): a proven domain effect and a persisted outcome audit are
# separate facts, so the three audit fields travel with the acknowledgement.
AUDIT_RECEIPT_FIELDS = ("audit_action_id", "audit_outcome", "audit_outcome_recorded")


def default_projection(result):
    return {key: result[key] for key in ("id", "ids", "ok", "status", "state", "count", "created", "skipped", "held", "errors", "source_version", "version", "mail_status", "receipt_id", "effect_id", *AUDIT_RECEIPT_FIELDS) if key in result}


def validate_projection(value):
    if not isinstance(value, dict) or not value:
        raise ValueError("A registered action must provide a nonempty acknowledgement.")
    forbidden = {"form", "data", "payload", "body", "token", "access_token", "refresh_token", "secret", "key_b64", "signed_url", "upload_url", "email", "phone", "notes", "message"}
    def inspect(node):
        if isinstance(node, dict):
            if set(node) & forbidden:
                raise ValueError("Command acknowledgements cannot contain private input or credentials.")
            for item in node.values():
                inspect(item)
        elif isinstance(node, list):
            for item in node:
                inspect(item)
    inspect(value)
    if len(json.dumps(value, allow_nan=False).encode()) > 16384:
        raise ValueError("Command acknowledgement is too large.")
    return value


def register_editor_command(router, *, db, get_current_user, adapter, action, model,
                            authorize, execute, preflight=None,
                            project_result=default_projection, reconcile=None,
                            data_fields=None, dependencies=None):
    """A reconciliation callback may read durable proof, never rerun effects.

    authorize(db,user,context); preflight(parsed,user,context,base_version);
    execute(parsed,request,user,context,base_version,request_id). The explicit
    projection is stored, not the command input or a full domain response.
    """
    async def financial_attempt(user, context, request_id, outcome):
        if adapter not in {'financial_reconciliation', 'financial_disclosure'} or not context.get('record_id'):
            return
        from core import financial_evidence as evidence
        await evidence.record_audit(db, {'id':context['record_id'], 'barn_id':resolve_barn_id(user)},
            action='invoice.editor_' + outcome, user=user, outcome=outcome,
            metadata={'request_id':request_id, 'adapter':adapter, 'action':action})

    async def recover(row, user):
        if row["state"] == "pending" and reconcile:
            proof = await reconcile(user, row["context"], row)
            if proof and proof.get("state") == "completed":
                result = validate_projection(proof.get("result"))
                await db[COLLECTION].update_one({"_id": row["_id"], "state": "pending"}, {"$set": {"state": "completed", "result": result, "completed_at": datetime.now(timezone.utc).isoformat(), "reconciled_from_domain_proof": True}})
                row = await db[COLLECTION].find_one({"_id": row["_id"]})
        # P01-E (R-420-D06, D11): a completed receipt whose audit verification is unknown
        # (the store could not be read, or the outcome row was not yet visible) is
        # re-read by its exact id, never coerced; only a found row settles it, an absent
        # row leaves it unknown and re-readable. The domain effect is unchanged.
        saved = (row or {}).get("result") or {}
        if row and row.get("state") == "completed" and "audit_outcome_recorded" in saved and saved.get("audit_outcome_recorded") is None and saved.get("audit_action_id"):
            from core import audit as _audit
            fresh = await _audit.outcome_status(saved["audit_action_id"])
            if fresh.get("audit_outcome_recorded") is True:
                result = {**saved, **fresh}
                await db[COLLECTION].update_one({"_id": row["_id"], "state": "completed"}, {"$set": {"result": result}})
                row = await db[COLLECTION].find_one({"_id": row["_id"]})
        return receipt_view(row)

    async def receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store"
        row = await db[COLLECTION].find_one(identity(user, adapter, action, request_id))
        if not row:
            raise HTTPException(404, {"code": "editor_receipt_unknown", "message": "The original action has no available receipt. Keep this input held."})
        await authorize(db, user, row["context"])
        return await recover(row, user)

    async def command(body: Command, request: Request, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store"
        context = {"adapter": adapter, **body.context.model_dump()}
        try:
            await authorize(db, user, context)
        except HTTPException:
            await financial_attempt(user, context, body.request_id, 'denied')
            raise
        key = identity(user, adapter, action, body.request_id)
        fingerprint = version({"context": context, "data": body.data, "base_version": body.base_version})
        prior = await db[COLLECTION].find_one(key)
        if prior:
            if prior["fingerprint"] != fingerprint:
                raise HTTPException(409, {"code": "editor_command_mismatch", "message": "This request reference belongs to different input."})
            await financial_attempt(user, context, body.request_id, 'receipt_checked')
            return await recover(prior, user)
        try:
            allowed = set(data_fields) if data_fields is not None else (set(model.model_fields) if model is not dict else None)
            if allowed is not None and set(body.data) - allowed:
                raise HTTPException(422, "This editor cannot change those fields.")
            parsed = dict(body.data) if model is dict else model.model_validate(body.data)
            if preflight:
                await preflight(parsed, user, context, body.base_version)
        except (HTTPException, ValidationError, ValueError) as error:
            await financial_attempt(user, context, body.request_id, 'rejected_before_effect')
            status = error.status_code if isinstance(error, HTTPException) else 422
            detail = error.detail if isinstance(error, HTTPException) else "Review the required fields."
            message = detail if isinstance(detail, str) else (detail.get("message") if isinstance(detail, dict) else None)
            raise HTTPException(status, {"code": "editor_command_rejected", "message": message or "Review the current requirements before trying again."}) from error
        row = {**key, **({"execution_actor": {"id": user["id"], "role": user.get("role")}} if adapter in {"financial_reconciliation", "financial_disclosure"} else {}), "context": context, "fingerprint": fingerprint, "base_version": body.base_version, "state": "pending", "started_at": datetime.now(timezone.utc).isoformat()}
        try:
            await db[COLLECTION].insert_one(dict(row))
        except DuplicateKeyError:
            prior = await db[COLLECTION].find_one(key)
            if not prior or prior["fingerprint"] != fingerprint:
                raise HTTPException(409, {"code": "editor_command_mismatch", "message": "This request reference belongs to different input."})
            return await recover(prior, user)
        # Only this new invocation's exact acknowledged zero-match invoice CAS
        # can supply a no-effect witness. Historical pending claims are never
        # rerun; all other post-claim failures (including HTTP409) stay unknown.
        try:
            result = await execute(parsed, request, user, context, body.base_version, body.request_id)
        except LessonCompletionNotApplied as error:
            expected = {"actor_id": user["id"], "barn_id": key["barn_id"], "request_id": body.request_id,
                        "lesson_id": context.get("record_id"), "action": action, "effect": "not_recorded"}
            if adapter != "lesson_completion" or action not in {"complete", "reopen"} or any(error.proof.get(k) != v for k,v in expected.items()):
                raise HTTPException(409, "The lesson outcome still requires receipt review.") from error
            safe_proof = validate_projection(expected)
            await db[COLLECTION].update_one({"_id": row["_id"], "state": "pending", "fingerprint": fingerprint},
                {"$set": {"state": "rejected", "rejection_code": "lesson_completion_not_applied", "no_effect_proof": safe_proof,
                          "rejection_message": error.detail.get("message"), "rejected_at": datetime.now(timezone.utc).isoformat()}})
            saved = await db[COLLECTION].find_one(key)
            if not saved or saved.get("state") != "rejected" or saved.get("no_effect_proof") != safe_proof:
                raise HTTPException(409, "The rejection acknowledgement is unconfirmed. Check the saved action.")
            return receipt_view(saved)
        except ManualPaymentNotApplied as error:
            proof = error.proof
            expected = {"actor_id": user["id"], "barn_id": key["barn_id"], "request_id": body.request_id,
                        "invoice_id": context.get("record_id"), "kind": "allocation", "matched_count": 0}
            if ((adapter, action) != ("financial_reconciliation", "adjust")
                    or body.data.get("payload", {}).get("kind") != "external_payment"
                    or any(proof.get(k) != v for k, v in expected.items()) or not proof.get("claim_id")):
                raise HTTPException(409, "The action outcome still requires receipt review.") from error
            safe_proof = validate_projection({**expected, "claim_id": proof["claim_id"]})
            await db[COLLECTION].update_one({"_id": row["_id"], "state": "pending", "fingerprint": fingerprint},
                {"$set": {"state": "rejected", "rejection_code": NO_EFFECT_CODE, "no_effect_proof": safe_proof,
                          "rejected_at": datetime.now(timezone.utc).isoformat()}})
            saved = await db[COLLECTION].find_one(key)
            if not saved or saved.get("state") != "rejected" or saved.get("no_effect_proof") != safe_proof:
                raise HTTPException(409, "The rejection acknowledgement is unconfirmed. Check the saved action.")
            await financial_attempt(user, context, body.request_id, 'rejected_no_effect')
            return receipt_view(saved)
        except Exception:
            await financial_attempt(user, context, body.request_id, 'outcome_unknown')
            raise
        safe = validate_projection(project_result(result))
        await db[COLLECTION].update_one({"_id": row["_id"], "state": "pending"}, {"$set": {"state": "completed", "result": safe, "completed_at": datetime.now(timezone.utc).isoformat()}})
        saved = await db[COLLECTION].find_one(key)
        if not saved or saved.get("state") != "completed":
            raise HTTPException(409, {"code": "editor_receipt_pending", "message": "The acknowledgement is still pending. Do not repeat this action."})
        # R-420-D11: a concurrent receipt read may have completed this receipt from the
        # domain proof while this command's audit outcome was still being written; that
        # receipt knows the audit identity but not its verification. This command does.
        # It is carried over once, onto exactly that identity and only while unknown;
        # the domain action is not touched.
        stored = saved.get("result") or {}
        if ("audit_outcome_recorded" in stored and stored.get("audit_outcome_recorded") is None
                and safe.get("audit_action_id") and stored.get("audit_action_id") == safe.get("audit_action_id")
                and safe.get("audit_outcome_recorded") is not None):
            await db[COLLECTION].update_one(
                {"_id": saved["_id"], "state": "completed", "result.audit_action_id": safe["audit_action_id"], "result.audit_outcome_recorded": None},
                {"$set": {"result.audit_outcome": safe.get("audit_outcome"), "result.audit_outcome_recorded": safe["audit_outcome_recorded"]}})
            saved = await db[COLLECTION].find_one(key) or saved
        return receipt_view(saved)

    prefix = "/editor-commands/" + adapter + "/" + action
    router.add_api_route(prefix, command, methods=["POST"], name="editor_command_" + adapter + "_" + action, dependencies=dependencies)
    router.add_api_route(prefix + "/{request_id}", receipt, methods=["GET"], name="editor_receipt_" + adapter + "_" + action)
