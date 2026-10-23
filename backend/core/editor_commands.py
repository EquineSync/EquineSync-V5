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


def _held():
    return HTTPException(409, {"code": "editor_receipt_pending",
                              "message": "The acknowledgement is unconfirmed. Check its receipt; do not repeat this action."})


def _bounded_json(value, limit):
    """Copy strict JSON; no default=str coercion or mutable caller references."""
    nodes = 0
    def inspect(node, depth=0):
        nonlocal nodes
        nodes += 1
        if depth > 32 or nodes > 4096:
            raise ValueError("Internal command value exceeds its structural bound.")
        if isinstance(node, dict):
            if any(not isinstance(key, str) for key in node):
                raise ValueError("JSON object keys must be strings.")
            for item in node.values():
                inspect(item, depth + 1)
        elif isinstance(node, list):
            for item in node:
                inspect(item, depth + 1)
        elif node is not None and not isinstance(node, (str, int, float, bool)):
            raise ValueError("Internal command values must already be JSON values.")
    inspect(value)
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode()) > limit:
        raise ValueError("Internal command value exceeds its bound.")
    return json.loads(encoded), hashlib.sha256(encoded.encode()).hexdigest()


def _operation_scope(receipt_key, fingerprint, context, base_version):
    fields = {"actor_id", "barn_id", "adapter", "action", "request_id"}
    if (not isinstance(receipt_key, dict) or set(receipt_key) != fields | {"_id"}
            or any(not isinstance(v, str) or not v or len(v) > 256 for v in receipt_key.values())
            or receipt_key["_id"] != version({k: receipt_key[k] for k in fields})
            or not isinstance(fingerprint, str) or len(fingerprint) != 64
            or any(c not in "0123456789abcdef" for c in fingerprint)
            or not isinstance(base_version, str) or not 1 <= len(base_version) <= 256
            or not isinstance(context, dict) or context.get("adapter") != receipt_key["adapter"]):
        raise _held()
    try:
        parsed = Context.model_validate({k: v for k, v in context.items() if k != "adapter"})
        canonical = {"adapter": receipt_key["adapter"], **parsed.model_dump()}
        if context != canonical:
            raise ValueError("Incomplete command context.")
    except (ValueError, TypeError) as error:
        raise _held() from error
    return {**receipt_key, "fingerprint": fingerprint, "context": canonical, "base_version": base_version}


def _plan_snapshot(value, receipt_key):
    if not isinstance(value, dict):
        raise _held()
    try:
        plan, digest = _bounded_json(value, 65536)
    except (ValueError, TypeError, OverflowError) as error:
        raise _held() from error
    if (type(plan.get("schema_version")) is not int or plan["schema_version"] != 1
            or plan.get("receipt_id") != receipt_key["_id"]
            or not isinstance(plan.get("proof_id"), str) or not 1 <= len(plan["proof_id"]) <= 256):
        raise _held()
    return {"plan": plan, "digest": digest}


def _stored_plan(row, receipt_key):
    if not row or "operation_plan" not in row:
        raise _held()
    frozen = _plan_snapshot(row["operation_plan"], receipt_key)
    if row.get("operation_plan_digest") != frozen["digest"]:
        raise _held()
    return frozen


async def read_operation_plan(db, *, receipt_key, fingerprint, context, base_version):
    """Internal exact-claim read; a frozen plan confers no execution authority."""
    scope = _operation_scope(receipt_key, fingerprint, context, base_version)
    try:
        row = await db[COLLECTION].find_one(scope, session=None)
        if not row or row.get("state") not in {"pending", "completed"}:
            raise _held()
        return _stored_plan(row, receipt_key)
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


async def freeze_operation_plan(db, *, receipt_key, fingerprint, context, base_version, candidate_plan):
    """Acknowledge a single server plan BEFORE starting the domain transaction.

    Explicit session=None keeps this write outside the caller's later abortable
    attempt. The caller validates its domain schema/eligibility separately. No
    historical pending claim may execute merely because this plan exists.
    """
    scope = _operation_scope(receipt_key, fingerprint, context, base_version)
    candidate = _plan_snapshot(candidate_plan, receipt_key)
    pending = {**scope, "state": "pending"}
    try:
        row = await db[COLLECTION].find_one(pending, session=None)
        if not row:
            raise _held()
        if "operation_plan" not in row:
            if "operation_plan_digest" in row:
                raise _held()
            acknowledgement = await db[COLLECTION].update_one(
                {**pending, "operation_plan": {"$exists": False},
                 "operation_plan_digest": {"$exists": False}},
                {"$set": {"operation_plan": candidate["plan"], "operation_plan_digest": candidate["digest"]}},
                session=None)
            if not acknowledgement.acknowledged or acknowledgement.matched_count not in (0, 1):
                raise _held()
            row = await db[COLLECTION].find_one(pending, session=None)
        winner = _stored_plan(row, receipt_key)
        if winner != candidate:
            raise _held()
        return winner
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


def _protected_projection(value, receipt_key):
    """Closed dormant Care acknowledgement shape; global projection is unchanged."""
    strings = {"receipt_id", "proof_id", "plan_digest", "binding_id", "version_id", "template_id",
               "state", "audit_action_id", "audit_outcome"}
    counts = {"created", "count"}
    allowed = strings | counts | {"audit_outcome_recorded"}
    if (not isinstance(value, dict) or not {"receipt_id", "proof_id", "plan_digest"} <= value.keys()
            or set(value) - allowed):
        raise _held()
    for key, item in value.items():
        if key in strings and (not isinstance(item, str) or not 1 <= len(item) <= 256):
            raise _held()
        if key in counts and (type(item) is not int or not 0 <= item <= 2**53 - 1):
            raise _held()
        if key == "audit_outcome_recorded" and item is not None and type(item) is not bool:
            raise _held()
    if (value["receipt_id"] != receipt_key["_id"] or len(value["plan_digest"]) != 64
            or any(c not in "0123456789abcdef" for c in value["plan_digest"])):
        raise _held()
    try:
        return _bounded_json(validate_projection(value), 16384)[0]
    except (ValueError, TypeError, OverflowError) as error:
        raise _held() from error


def _protected_envelope(value, receipt_key):
    if (not isinstance(value, dict) or set(value) - {"state", "request_id", "adapter", "action", "result"}
            or value.get("state") not in {"pending", "completed", "rejected"}
            or any(value.get(k) != receipt_key[k] for k in ("request_id", "adapter", "action"))):
        raise _held()
    view = {k: value[k] for k in ("state", "request_id", "adapter", "action")}
    if value["state"] == "completed":
        view["result"] = _protected_projection(value.get("result"), receipt_key)
    elif "result" in value:
        raise _held()
    return view


async def _fresh_protected_result(db, *, receipt_key, fingerprint, context, base_version, result):
    """Cache only a committed, locally held canonical result; never enrich it.

    The opted-in execute owner proves the domain commit. This cache protocol
    cannot prove that commit or authorize a new transaction. Cache uncertainty
    is held and subsequently resolved by the protected read handler.
    """
    safe = _protected_projection(result, receipt_key)
    scope = _operation_scope(receipt_key, fingerprint, context, base_version)
    try:
        row = await db[COLLECTION].find_one(scope, session=None)
        frozen = _stored_plan(row, receipt_key)
        if safe["plan_digest"] != frozen["digest"] or safe["proof_id"] != frozen["plan"]["proof_id"]:
            raise _held()
        if row.get("state") == "pending":
            acknowledgement = await db[COLLECTION].update_one(
                {**scope, "state": "pending", "operation_plan": frozen["plan"],
                 "operation_plan_digest": frozen["digest"]},
                {"$set": {"state": "completed", "result": safe,
                          "completed_at": datetime.now(timezone.utc).isoformat()}}, session=None)
            if not acknowledgement.acknowledged or acknowledgement.matched_count not in (0, 1):
                raise _held()
            row = await db[COLLECTION].find_one(scope, session=None)
        if (not row or row.get("state") != "completed" or _stored_plan(row, receipt_key) != frozen
                or _protected_projection(row.get("result"), receipt_key) != safe):
            raise _held()
        return {"state": "completed", **{k: receipt_key[k] for k in ("request_id", "adapter", "action")},
                "result": safe}
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


def register_editor_command(router, *, db, get_current_user, adapter, action, model,
                            authorize, execute, preflight=None,
                            project_result=default_projection, reconcile=None,
                            data_fields=None, dependencies=None, protected_receipt_handler=None):
    """A reconciliation callback may read durable proof, never rerun effects.

    authorize(db,user,context); preflight(parsed,user,context,base_version);
    execute(parsed,request,user,context,base_version,request_id). The explicit
    projection is stored, not the command input or a full domain response.

    Dormant opt-in: protected_receipt_handler(db,user,locator,
    expected_fingerprint=None) owns a complete current-authority transaction,
    proof lookup, cache reconciliation and final bounded envelope for ALL stored
    states. No generic recovery follows it. A fresh execute must supply canonical
    proof/plan linkage through an explicit projection. No production registration
    is enabled here. Semantic plan/authority/transaction validation stays with
    the separately admitted domain owner, never client-selected callbacks.
    """
    if protected_receipt_handler is not None and (
            not callable(protected_receipt_handler) or not callable(project_result)
            or project_result is default_projection or reconcile is not None):
        raise ValueError("Protected receipts require an explicit projection and a complete handler, not generic reconciliation.")

    async def protected_read(key, user, expected_fingerprint=None):
        try:
            value = await protected_receipt_handler(db, user, dict(key), expected_fingerprint=expected_fingerprint)
            return _protected_envelope(value, key)
        except HTTPException:
            raise
        except Exception as error:
            raise _held() from error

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
        if protected_receipt_handler is not None:
            return await protected_read(identity(user, adapter, action, request_id), user)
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
            if protected_receipt_handler is not None:
                return await protected_read(key, user, fingerprint)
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
            if protected_receipt_handler is not None:
                return await protected_read(key, user, fingerprint)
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
            if protected_receipt_handler is not None:
                raise _held() from error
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
            if protected_receipt_handler is not None:
                raise _held() from error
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
        if protected_receipt_handler is not None:
            try:
                projected = project_result(result)
            except Exception as error:
                raise _held() from error
            return await _fresh_protected_result(db, receipt_key=key, fingerprint=fingerprint,
                                                context=context, base_version=body.base_version, result=projected)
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
