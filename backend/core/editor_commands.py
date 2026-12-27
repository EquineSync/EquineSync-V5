"""Registered editor commands: scoped claims, safe receipts, no effect replay.

Routes register their actual domain validation, authorization and mutations.
This is deliberately not a client-selected URL/method proxy. Source CAS must
be enforced by the owning domain write, not merely a preflight read.
"""
import hashlib
import json
from datetime import datetime, timezone
from weakref import WeakKeyDictionary

from bson.int64 import Int64
from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.errors import DuplicateKeyError
from core.tenancy import resolve_barn_id

COLLECTION = "registered_editor_command_receipts"
# A refusal raised before the claim answers the editor's general code, with the refusal's words. These two keep
# their own code, as the route beside the editor answers them (routes/barn_joining.py; core/paywall_gate.py
# HORSE_OWNER_BARN_DETAIL and TRAINER_BARN_DETAIL): a screen tells "this kind of account cannot create a barn" from
# "check the form" by the code, not by reading the words (lead, 16 Nov 2026).
KEPT_REFUSAL_CODES = frozenset({"horse_owner_cannot_create_barn", "trainer_cannot_create_barn"})
NO_EFFECT_CODE = "invoice_claim_not_acquired"
# An action its own sender closed before it reached the server (register_editor_command's withdraw). The closed receipt
# holds the action's claim, so a copy that arrives late is refused. It proves nothing was sent, and nothing may delete it.
WITHDRAWN_STATE = "withdrawn"
WITHDRAWN_CODE = "withdrawn_before_claim"
WITHDRAWN_MESSAGE = "This action was not sent. Your input is still here."


class LessonCompletionNotApplied(HTTPException):
    """Server-only witness after confirmed transaction abort, never raw detail."""
    def __init__(self, proof, detail):
        super().__init__(409, detail)
        self.proof = proof


class ModuleActionNotApplied(HTTPException):
    """Server-only witness for a workspace action refused before its write began (or, for a module, from inside its
    aborted transaction, by a conditional write that matched nothing, or by an archive put back whole). The caller
    proves the order: routes/backlog.register_module_action and, for an invitation's
    resend or withdrawal, or a create or resend refused by the invitation mail limit (R1, core/outbound_invites: it
    refuses before anything is written), routes/invites.register_invite_action, and for a provider's client request
    refused by that limit, by its preflight's re-run, or by a duplicate key on its insert,
    core/provider_editor_commands.register_create, and for a dashboard document attach refused by a 4xx from its
    check's re-run or by a write that found its file discarded after that check, register_documents; and for barn
    creation known not to have committed, core/transition_editor_commands (core.barn_joining.BarnNotCreated). The
    receipt then says nothing was saved, so one refusal no longer holds every later action on the page."""
    def __init__(self, proof, detail):
        super().__init__(409, detail)
        self.proof = proof


class ManualPaymentNotApplied(Exception):
    """Server-only witness for the allowlisted manual-payment claim denial."""
    def __init__(self, proof):
        self.proof = proof



class CommandEvidenceUnavailable(Exception):
    """Server-only unknown evidence. Never absence or permission to retry."""


class CommandNotApplied(Exception):
    """Server-only, detached confirmed-seal assertion; always re-read by owner. ``cause``: why, where the refusal
    showed it (NOT_APPLIED_CAUSES); any other value is dropped."""
    def __init__(self, witness, *, cause=None):
        super().__init__("command not applied")
        self._witness_json = json.dumps(_not_applied_witness(witness), sort_keys=True, allow_nan=False)
        self.cause = cause if cause in NOT_APPLIED_CAUSES else None

    @property
    def witness(self):
        return json.loads(self._witness_json)


_NOT_APPLIED_CODE = "command_not_applied"
MODULE_NOT_APPLIED_CODE = "module_action_not_applied"
# workspace_invite (R1, lead 13 Nov 2026): a create refused by the invitation mail limit before anything is written.
# provider_client_editor (R1): a provider's client request refused before anything is written, by the same limit, by
# its preflight's re-run, or by a duplicate key on its insert (core/provider_editor_commands.register_create).
# care_editor_barn_create (core.barn_joining.BarnNotCreated, lead 14 Nov 2026): a barn creation known not to have
# committed holds nothing.
# paperwork_renewal: a save refused before writing, or an acknowledged conditional write with no match.
# provider_document_editor (FF-26, 13 Dec 2026): a dashboard document attach refused before the document or the
# attach's audit row is written: by a 4xx from its check's re-run (the file discarded since the preflight, the plan
# no longer granting document uploads, the grant gone, the source changed), or, for a file discarded after that check,
# by the write that records the document on the file matching nothing
# (core/provider_editor_commands.register_documents). A refused capability writes its own audit row; that row is the
# check's, not the attach's.
RELEASED_WORKSPACE_ADAPTERS = frozenset({"workspace_module", "workspace_invite", "workspace_invite_action",
                                         "provider_client_editor", "provider_document_editor",
                                         "care_editor_barn_create", "paperwork_renewal"})
MODULE_NOT_APPLIED_MESSAGE = "Nothing was saved by this action. Review the current records before another."
_NOT_APPLIED_SCHEMA = "admin_action_not_applied/v1"
_NOT_APPLIED_MESSAGE = "Nothing was saved by this action. Submit it again."
# The reasons core.admin_action_claims seals with, and what each tells the person. The screen knows both
# messages by their exact text (useRegisteredEditor.js) and holds the action on any other.
_NOT_APPLIED_REASONS = {"intent_refused": _NOT_APPLIED_MESSAGE, "refused_before_write": MODULE_NOT_APPLIED_MESSAGE,
                        "never_recorded": MODULE_NOT_APPLIED_MESSAGE, "superseded": MODULE_NOT_APPLIED_MESSAGE}
# G5: why an action was not applied, where the refusal itself showed it, recorded on the receipt in the same write
# that rejects it (never in its no-effect proof). One value: the record was changed after it was opened, by
# anyone, the same person in another tab included. A receipt closed later, by a check or reconciliation, has none.
RECORD_CHANGED_CAUSE = "record_changed"
NOT_APPLIED_CAUSES = frozenset({RECORD_CHANGED_CAUSE})
# The facility edit's own words for that cause, and for a superseded seal (a later action on the facility was saved
# first). The screen accepts them only for this adapter (useRegisteredEditor.js). Every other cause and reason, and
# every other adapter, keeps _NOT_APPLIED_REASONS.
FACILITY_EDIT_CHANGED_MESSAGE = ("This facility was changed after you opened it, so your edit was not saved. "
                                 "Reload the facility and make your edit again.")
_CHANGED_MESSAGES = {"admin_facility_editor": FACILITY_EDIT_CHANGED_MESSAGE}


def _not_applied_message(row, reason):
    own = _CHANGED_MESSAGES.get(row["adapter"])
    changed = reason == "superseded" or (reason in ("refused_before_write", "never_recorded")
                                         and row.get("not_applied_cause") == RECORD_CHANGED_CAUSE)
    return own if own and changed else _NOT_APPLIED_REASONS[reason]
_NOT_APPLIED_PROOF_FIELDS = ("schema", "claim_id", "action_id", "reason", "sealed_at")


def _evidence_unavailable():
    raise CommandEvidenceUnavailable("Command evidence could not be confirmed")


def _evidence_copy(value, limit=8192):
    try:
        _bounded_json(value, limit)
        # Keep stored embedded-document field order for exact Mongo CAS.
        return json.loads(json.dumps(value, allow_nan=False))
    except Exception as error:
        raise CommandEvidenceUnavailable("Command evidence could not be confirmed") from error


def _evidence_string(value, maximum, *, minimum=1, nonblank=False):
    if (type(value) is not str or not minimum <= len(value) <= maximum
            or (nonblank and not value.strip())):
        _evidence_unavailable()


def _evidence_hash(value):
    _evidence_string(value,64,minimum=64)
    if any(c not in "0123456789abcdef" for c in value):
        _evidence_unavailable()


def _evidence_instant(value):
    _evidence_string(value,64)
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.tzinfo is None or instant.utcoffset() is None:
            _evidence_unavailable()
    except (ValueError, OverflowError) as error:
        raise CommandEvidenceUnavailable("Command timestamp unavailable") from error


def _not_applied_editor_binding(row):
    try:
        binding = {"receipt_id": row["_id"], "editor_fingerprint": row["fingerprint"],
                   **{k: row[k] for k in ("request_id", "adapter", "action", "actor_id", "barn_id", "context", "base_version")}}
        binding = _evidence_copy(binding)
        _evidence_hash(binding["receipt_id"]); _evidence_hash(binding["editor_fingerprint"])
        _evidence_string(binding["request_id"],128,minimum=6)
        if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for c in binding["request_id"]):
            _evidence_unavailable()
        for k in ("adapter", "action"):
            _evidence_string(binding[k],128,nonblank=True)
        for k in ("actor_id", "barn_id"):
            _evidence_string(binding[k],256,nonblank=True)
        _evidence_string(binding["base_version"],256)
        context = binding["context"]
        if type(context) is not dict or set(context) != {"adapter", "subject_id", "record_id", "source_version"}:
            _evidence_unavailable()
        if context["adapter"] != binding["adapter"]:
            _evidence_unavailable()
        for k in ("subject_id", "record_id"):
            if context[k] is not None: _evidence_string(context[k],256,minimum=0)
        _evidence_string(context["source_version"],128)
        key = {k:row[k] for k in ("_id", "actor_id", "barn_id", "adapter", "action", "request_id")}
        _operation_scope(key,binding["editor_fingerprint"],context,binding["base_version"])
        return binding
    except Exception as error:
        raise CommandEvidenceUnavailable("Stored command association unavailable") from error


def _not_applied_witness(value, row=None):
    value = _evidence_copy(value)
    editor = {"receipt_id", "request_id", "adapter", "action", "actor_id", "barn_id", "editor_fingerprint", "context", "base_version"}
    canonical = {"schema", "claim_id", "action_id", "canonical_action", "resource_type", "resource_id", "canonical_fingerprint", "proof_key", "reason", "sealed_at"}
    if type(value) is not dict or set(value) != editor | canonical:
        _evidence_unavailable()
    synthetic = {"_id":value["receipt_id"],"fingerprint":value["editor_fingerprint"],
                 **{k:value[k] for k in editor-{"receipt_id","editor_fingerprint"}}}
    own = _not_applied_editor_binding(synthetic)
    if row is not None and own != _not_applied_editor_binding(row):
        _evidence_unavailable()
    if value["schema"] != _NOT_APPLIED_SCHEMA or value["reason"] not in _NOT_APPLIED_REASONS:
        _evidence_unavailable()
    _evidence_hash(value["canonical_fingerprint"]); _evidence_hash(value["proof_key"])
    if value["proof_key"] != value["receipt_id"]: _evidence_unavailable()
    for k in ("claim_id", "action_id"):_evidence_string(value[k],256,nonblank=True)
    for k in ("canonical_action", "resource_type"):_evidence_string(value[k],128,nonblank=True)
    if value["resource_id"] is not None:_evidence_string(value["resource_id"],256,nonblank=True)
    _evidence_instant(value["sealed_at"])
    return value


def _not_applied_proof(witness):
    return _evidence_copy({k:witness[k] for k in _NOT_APPLIED_PROOF_FIELDS},2048)


def _not_applied_rejection(row):
    _not_applied_editor_binding(row)
    proof = _evidence_copy(row.get("no_effect_proof"),2048)
    if (row.get("state") != "rejected" or row.get("rejection_code") != _NOT_APPLIED_CODE
            or row.get("retry_with_new_request") is not True
            or type(proof) is not dict or set(proof) != set(_NOT_APPLIED_PROOF_FIELDS)
            or proof["schema"] != _NOT_APPLIED_SCHEMA or proof["reason"] not in _NOT_APPLIED_REASONS):
        _evidence_unavailable()
    for k in ("claim_id","action_id"):_evidence_string(proof[k],256,nonblank=True)
    _evidence_instant(proof["sealed_at"]); _evidence_instant(row.get("rejected_at"))
    return proof


def _command_integrity_hold():
    return HTTPException(409, {"code":"editor_receipt_pending", "reason":"integrity_review",
        "message":"The action's evidence needs review. Keep this input held; do not repeat the action."})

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


class Withdraw(BaseModel):
    """``barn_id`` is the barn the page sent the action from, null for an account with none. It is required: the claim's
    key holds the barn, so a withdraw made from another barn would close a different key."""
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    barn_id: str | None = Field(max_length=256)
    context: Context


def identity(user, adapter, action, request_id):
    values = {"actor_id": user["id"], "barn_id": resolve_barn_id(user), "adapter": adapter, "action": action, "request_id": request_id}
    return {"_id": version(values), **values}


# Fields a completed receipt no longer serves for an adapter, though older stored results may hold them (receipts
# are kept, not rewritten). P2 (lead, 12 Nov 2026): a provider's client-request receipt carried the delivery result,
# "not_sent" for a held minor, which told the provider the address was a minor's account.
RECEIPT_RESULT_WITHHELD = {"provider_client_editor": frozenset({"mail_status"})}


def receipt_view(row, *, not_applied_validated=False):
    out = {key: row[key] for key in ("state", "request_id", "adapter", "action")}
    if row["state"] == "completed":
        withheld = RECEIPT_RESULT_WITHHELD.get(row.get("adapter"))
        result = row["result"]
        out["result"] = ({k: v for k, v in result.items() if k not in withheld}
                         if withheld and isinstance(result, dict) else result)
    elif not_applied_validated and row["state"] == "rejected" and row.get("rejection_code") == _NOT_APPLIED_CODE:
        proof = _not_applied_rejection(row)
        out.update(rejection_code=_NOT_APPLIED_CODE, retry_with_new_request=True,
                   message=_not_applied_message(row, proof["reason"]))
    elif row["state"] == "rejected" and row.get("rejection_code") == NO_EFFECT_CODE:
        out.update(rejection_code=NO_EFFECT_CODE, requires_source_review=True,
                   message="This payment was not recorded by this action. Review the current saved information before trying again.")
    elif row["state"] == "rejected" and row.get("rejection_code") == "lesson_completion_not_applied" and row.get("adapter") == "lesson_completion":
        out.update(rejection_code="lesson_completion_not_applied", requires_source_review=True,
                   message=row.get("rejection_message") or "Completion not recorded. Review the current lesson before another action.")
    elif (row["state"] == "rejected" and row.get("rejection_code") == MODULE_NOT_APPLIED_CODE
          and row.get("adapter") in RELEASED_WORKSPACE_ADAPTERS):
        out.update(rejection_code=MODULE_NOT_APPLIED_CODE, requires_source_review=True,
                   message=row.get("rejection_message") or MODULE_NOT_APPLIED_MESSAGE)
    elif row["state"] == WITHDRAWN_STATE:
        out.update(rejection_code=WITHDRAWN_CODE, message=WITHDRAWN_MESSAGE)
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


def _refused_before_claim(error):
    """A refusal made before the action's claim was taken, in the form the editors release their input on: nothing was
    sent, and the person reads the refusal's own words."""
    status = error.status_code if isinstance(error, HTTPException) else 422
    detail = error.detail if isinstance(error, HTTPException) else "Review the required fields."
    message = detail if isinstance(detail, str) else (detail.get("message") if isinstance(detail, dict) else None)
    # A rate refusal keeps its wait (Retry-After, and the seconds in the body for the screen), as the onboarding
    # commands' refusals do (core/onboarding_commands._rejected); nothing else from the detail is passed on.
    wait = detail.get("retry_after_seconds") if isinstance(detail, dict) else None
    extra = {"retry_after_seconds": wait} if status == 429 and isinstance(wait, int) and wait > 0 else {}
    code = detail.get("code") if isinstance(detail, dict) and detail.get("code") in KEPT_REFUSAL_CODES else "editor_command_rejected"
    # The refusal keeps its own headers. Some carry what the screen acts on and nothing in the body does: a workspace
    # read-only after its free period (core/paywall_gate.REFUSAL_CODE_HEADER), and a platform admin's session that
    # needs the authenticator code or has ended (core/privileged_session.HEADER).
    headers = {**(getattr(error, "headers", None) or {}), **({"Retry-After": str(wait)} if extra else {})}
    return HTTPException(status, {"code": code, "message": message or "Review the current requirements before trying again.", **extra},
                         headers=headers or None)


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


async def read_operation_plan(db, *, receipt_key, fingerprint, context, base_version, session=None):
    """Read the exact frozen winner in the caller's optional protected attempt.

    The legacy default stays outside a transaction. Supplying a session only
    propagates it; it grants no execution/read authority or transaction proof.
    """
    scope = _operation_scope(receipt_key, fingerprint, context, base_version)
    try:
        row = await db[COLLECTION].find_one(scope, session=session)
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


class OriginalOperationScope(BaseModel):
    """Persisted selectors, never evidence of current actor/read authority."""
    model_config = ConfigDict(extra="forbid")
    actor_id: str = Field(min_length=1, max_length=256, strict=True)
    barn_id: str = Field(min_length=1, max_length=256, strict=True)


class DomainCommand(Command):
    original_scope: OriginalOperationScope


def domain_receipt_locator(*, original_scope, adapter, action, request_id):
    """Resolve one exact original key without looking across actors or barns.

    Consumers persist these selectors with the FIRST reviewed attempt. They
    must bind their reviewed intent/base to this key; changing selectors is
    not a retry. Possession of the selectors or the key grants no read access.
    """
    scope = OriginalOperationScope.model_validate(original_scope)
    values = {**scope.model_dump(), "adapter": adapter, "action": action,
              "request_id": request_id}
    if any(not isinstance(v, str) or not v or len(v) > 256 for v in values.values()):
        raise ValueError("Invalid original operation locator.")
    return {"_id": version(values), **values}


def _domain_operation_scope(value, locator, expected_fingerprint=None):
    if not isinstance(value, dict) or set(value) != {
            "receipt_key", "fingerprint", "context", "base_version"}:
        raise _held()
    if value["receipt_key"] != locator:
        raise _held()
    _operation_scope(**value)
    if expected_fingerprint is not None and value["fingerprint"] != expected_fingerprint:
        raise _held()
    return _bounded_json(value, 65536)[0]


async def read_domain_operation(db, *, locator, session, expected_fingerprint=None):
    """Read/validate the existing original claim in the owner's chosen session.

    This is a mechanical lookup, not ProofAccess or effect evidence. The
    handler must check current permission, exact immutable plan/domain proof
    and compatible fences in its complete authorized attempt before release.
    Explicit session=None is possible, but provides no transaction guarantee.
    No missing row is interpreted as proof of no effect.
    """
    try:
        if not isinstance(locator, dict) or set(locator) != {
                "_id", "actor_id", "barn_id", "adapter", "action", "request_id"}:
            raise _held()
        expected = domain_receipt_locator(
            original_scope={k: locator[k] for k in ("actor_id", "barn_id")},
            adapter=locator["adapter"], action=locator["action"], request_id=locator["request_id"])
        if locator != expected:
            raise _held()
        row = await db[COLLECTION].find_one(dict(locator), session=session)
        if not row or row.get("state") not in {"pending", "completed", "rejected"}:
            raise _held()
        value = {"receipt_key": {k: row.get(k) for k in locator},
                 **{k: row.get(k) for k in ("fingerprint", "context", "base_version")}}
        scope = _domain_operation_scope(value, locator, expected_fingerprint)
        return {"scope": scope, "state": row["state"]}
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


# Source-owned qualification only. No route, environment variable or caller
# can opt itself in. Empty until the exact native driver/attempt and all row
# participants (including retention and revision initialization) are reviewed.
_DOMAIN_GUARD_BINDINGS = ()
_DOMAIN_GUARD_REVISION = "_domain_guard_revision"
_DOMAIN_GUARD_BSON_TYPES = {
    "_id": "string", "actor_id": "string", "barn_id": "string",
    "adapter": "string", "action": "string", "request_id": "string",
    "fingerprint": "string", "base_version": "string", "state": "string",
    "operation_plan_digest": "string", "context": "object",
    "operation_plan": "object", _DOMAIN_GUARD_REVISION: "long",
}
_DOMAIN_GUARD_CONTRACTS = (
    "driver", "index", "participants", "retention", "revision_initialization",
)


class _DomainGuardBinding:
    """Private source registration; references are not self-certifying proof.

    attempt_id(db, session, view) must validate the native transaction and the
    consumer's active view, returning stable bytes unique to that attempt. It
    must change across callback retries on the same session, and reject ended
    views. No writes, clocks, policy decisions or external effects are allowed.
    A synthetic registration does not qualify a production binding.
    """
    def __init__(self, *, db, session_type, attempt_id, contracts):
        if (not isinstance(session_type, type) or not callable(attempt_id)
                or not isinstance(contracts, dict) or set(contracts) != set(_DOMAIN_GUARD_CONTRACTS)
                or any(type(v) is not str or len(v) != 64 or
                       any(c not in "0123456789abcdef" for c in v) for v in contracts.values())):
            raise ValueError("Incomplete shared-claim qualification contract.")
        self.db, self.client = db, db.client
        self.session_type, self.attempt_id = session_type, attempt_id
        self.contracts = tuple(contracts[k] for k in _DOMAIN_GUARD_CONTRACTS)


class _DomainOperationGuard:
    __slots__ = ("__weakref__",)


_DOMAIN_GUARD_WITNESSES = WeakKeyDictionary()


def _domain_guard_attempt(db, session, view):
    matches = [b for b in _DOMAIN_GUARD_BINDINGS
               if type(b) is _DomainGuardBinding and b.db is db]
    if len(matches) != 1:
        raise _held()
    binding = matches[0]
    if (binding.client is None or db.client is not binding.client
            or type(session) is not binding.session_type
            or session.client is not binding.client
            or session.in_transaction is not True or session.has_ended is not False
            or view is None or isinstance(view, (bool, str, int, float, bytes, dict, list, tuple))):
        raise _held()
    attempt = binding.attempt_id(db, session, view)
    if type(attempt) is not bytes or not 1 <= len(attempt) <= 256:
        raise _held()
    return binding, binding.client, attempt, binding.contracts, binding.attempt_id


def _domain_guard_expected(locator, expected_scope, expected_plan_digest):
    scope = _domain_operation_scope(expected_scope, locator)
    # This collection's existing identity is a canonical string hash. Never
    # stringify another physical type or invent a logical id for a shared row.
    if (any(type(v) is not str for v in scope["receipt_key"].values())
            or type(expected_plan_digest) is not str or len(expected_plan_digest) != 64
            or any(c not in "0123456789abcdef" for c in expected_plan_digest)):
        raise _held()
    return scope, _bounded_json(scope, 65536)[1]


def _same_domain_guard_attempt(left, right):
    return (left[0] is right[0] and left[1] is right[1]
            and left[2:4] == right[2:4] and left[4] is right[4])


async def guard_domain_operation(db, *, locator, expected_scope, expected_plan_digest, session, view):
    """Fence one existing physical claim; no permission or completion proof.

    The owning transaction must abort on any raised/uncertain result. A real
    acknowledged revision change conflicts with writes to this same row, but
    only a qualified driver/participant binding may rely on that property.
    Missing claims/revisions are held, never repaired, reinserted or replayed.
    """
    try:
        attempt = _domain_guard_attempt(db, session, view)
        scope, scope_digest = _domain_guard_expected(locator, expected_scope, expected_plan_digest)
        key = scope["receipt_key"]
        operation = await read_domain_operation(
            db, locator=key, session=session, expected_fingerprint=scope["fingerprint"])
        if operation["scope"] != scope:
            raise _held()
        frozen = await read_operation_plan(db, **scope, session=session)
        if frozen["digest"] != expected_plan_digest:
            raise _held()
        row = await db[COLLECTION].find_one(_operation_scope(**scope), session=session)
        if (not row or row.get("state") not in {"pending", "completed"}
                or _stored_plan(row, key) != frozen):
            raise _held()
        revision = row.get(_DOMAIN_GUARD_REVISION)
        # Int64 is deliberate: bool, int32, null, missing and overflow cannot
        # silently participate. Initialization needs its own source contract.
        if type(revision) is not Int64 or not 0 <= revision < 2**63 - 1:
            raise _held()
        query = {**_operation_scope(**scope), "operation_plan": frozen["plan"],
                 "operation_plan_digest": frozen["digest"],
                 "state": row["state"],
                 _DOMAIN_GUARD_REVISION: {"$eq": revision},
                 # Field-query predicates can match array elements. Check
                 # whole fields, including the native long counter, instead.
                 "$expr": {"$and": [{"$eq": [{"$type": "$" + field}, kind]}
                                    for field, kind in _DOMAIN_GUARD_BSON_TYPES.items()]}}
        ack = await db[COLLECTION].update_one(
            query, {"$set": {_DOMAIN_GUARD_REVISION: Int64(revision + 1)}}, session=session)
        if (ack.acknowledged is not True or type(ack.matched_count) is not int
                or ack.matched_count != 1 or type(ack.modified_count) is not int
                or ack.modified_count != 1
                or not _same_domain_guard_attempt(_domain_guard_attempt(db, session, view), attempt)):
            raise _held()
        witness = _DomainOperationGuard()
        _DOMAIN_GUARD_WITNESSES[witness] = (db, session, view, attempt, scope_digest, expected_plan_digest)
        return witness
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


def require_domain_operation_guard(witness, *, db, locator, expected_scope,
                                   expected_plan_digest, session, view):
    """Consume only the original opaque witness in its still-active attempt.

    The consumer separately verifies its current permission and domain proof.
    This performs no row lookup, write, projection or transaction management.
    """
    try:
        if type(witness) is not _DomainOperationGuard:
            raise _held()
        saved = _DOMAIN_GUARD_WITNESSES.get(witness)
        _, scope_digest = _domain_guard_expected(locator, expected_scope, expected_plan_digest)
        if (saved is None or saved[0] is not db or saved[1] is not session or saved[2] is not view
                or not _same_domain_guard_attempt(saved[3], _domain_guard_attempt(db, session, view))
                or saved[4:] != (scope_digest, expected_plan_digest)):
            raise _held()
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


_DOMAIN_OPERATION_ATTRIBUTE = "_registered_editor_domain_operation"


def command_operation(request):
    """Server-bound scope for the opted-in execute callback; copy, not a token.

    Pass this exact scope to the existing frozen-plan helpers. Do not rebuild
    it from a possibly changed current barn, parsed DTO or a current source.
    Available only during the newly claimed invocation's execute callback.
    """
    try:
        value = getattr(request.state, _DOMAIN_OPERATION_ATTRIBUTE)
        return _domain_operation_scope(value, value["receipt_key"])
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


def _domain_response(value, locator, expected_fingerprint, expected_scope=None):
    """Validate internal association, return ONLY the authorized public view.

    The registered owner validates its closed result/proof schema. This
    structural bound cannot establish permission or certify domain effects.
    No generic receipt reread, projection or audit enrichment follows it.
    """
    try:
        if not isinstance(value, dict) or set(value) != {"operation", "response"}:
            raise _held()
        returned_scope = _domain_operation_scope(value["operation"], locator, expected_fingerprint)
        if expected_scope is not None and returned_scope != expected_scope:
            raise _held()
        response = value["response"]
        if (not isinstance(response, dict) or set(response) - {"state", "result"}
                or response.get("state") not in {"pending", "unknown", "completed", "rejected", "conflict"}):
            raise _held()
        if response["state"] == "completed" and "result" not in response:
            raise _held()
        if "result" in response:
            validate_projection(response["result"])
        return _bounded_json(response, 16384)[0]
    except HTTPException:
        raise
    except Exception as error:
        raise _held() from error


def _domain_public_error(error):
    """A trusted callback's HTTP detail/headers are not a public receipt."""
    if error.status_code in {401, 403, 404}:
        return HTTPException(error.status_code, {
            "code": "editor_operation_unavailable",
            "message": "This operation is not currently available. Keep the original request for review."})
    return _held()


def _register_domain_command(router, *, db, get_current_user, adapter, action,
                             model, authorize, execute, preflight, data_fields,
                             dependencies, receipt_handler, initialize_guard_revision=False):
    """Opt-in only; the legacy and Care protected registrations stay separate."""
    async def deliver(locator, user, expected_fingerprint=None, expected_scope=None):
        try:
            result = await receipt_handler(
                db, user, dict(locator), expected_fingerprint=expected_fingerprint)
            return _domain_response(result, locator, expected_fingerprint, expected_scope)
        except HTTPException as error:
            raise _domain_public_error(error) from error
        except Exception as error:
            raise _held() from error

    async def receipt(request_id: str, response: Response, original_actor_id: str,
                      original_barn_id: str, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store"
        try:
            locator = domain_receipt_locator(
                original_scope={"actor_id": original_actor_id, "barn_id": original_barn_id},
                adapter=adapter, action=action, request_id=request_id)
        except (ValidationError, ValueError) as error:
            raise _held() from error
        # The handler resolves/verifies the actual original row and ProofAccess;
        # selectors from another actor/barn are never promoted to permission.
        return await deliver(locator, user)

    async def command(body: DomainCommand, request: Request, response: Response,
                      user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store"
        context = {"adapter": adapter, **body.context.model_dump()}
        fingerprint = version({"context": context, "data": body.data, "base_version": body.base_version})
        locator = domain_receipt_locator(original_scope=body.original_scope, adapter=adapter,
                                         action=action, request_id=body.request_id)
        scope = _domain_operation_scope(
            {"receipt_key": locator, "fingerprint": fingerprint, "context": context,
             "base_version": body.base_version}, locator, fingerprint)
        try:
            prior = await db[COLLECTION].find_one(dict(locator))
        except Exception:
            return await deliver(locator, user, fingerprint, scope)
        if prior:
            # The complete handler validates original scope/fingerprint in its
            # own current authorized attempt, including already completed rows.
            return await deliver(locator, user, fingerprint, scope)
        if locator != identity(user, adapter, action, body.request_id):
            # A missing old-context claim is uncertain, not a new current-barn
            # command. Never scan barns or generate a replacement identity.
            return await deliver(locator, user, fingerprint, scope)
        try:
            await authorize(db, user, _bounded_json(scope["context"], 65536)[0])
        except HTTPException as error:
            raise _domain_public_error(error) from error
        try:
            allowed = set(data_fields) if data_fields is not None else (
                set(model.model_fields) if model is not dict else None)
            if allowed is not None and set(body.data) - allowed:
                raise HTTPException(422, "This editor cannot change those fields.")
            parsed = dict(body.data) if model is dict else model.model_validate(body.data)
            if preflight:
                await preflight(parsed, user, _bounded_json(scope["context"], 65536)[0], body.base_version)
        except (HTTPException, ValidationError, ValueError) as error:
            status = error.status_code if isinstance(error, HTTPException) else 422
            raise HTTPException(status, {"code": "editor_command_rejected",
                                        "message": "Review the current requirements before trying again."}) from error
        # Domain callbacks receive copies; neither validation nor user-context
        # mutation may silently change the already reviewed claim association.
        if locator != identity(user, adapter, action, body.request_id):
            raise _held()
        # Store the canonical context in its model order, as the legacy path
        # does: _operation_scope queries match embedded documents field by
        # field in order, and the sorted copy in `scope` would never match.
        row = {**locator, "context": _operation_scope(**scope)["context"], "fingerprint": fingerprint,
               "base_version": body.base_version, "state": "pending",
               "started_at": datetime.now(timezone.utc).isoformat()}
        if initialize_guard_revision:
            row[_DOMAIN_GUARD_REVISION] = Int64(0)
        acquired = False
        try:
            acknowledgement = await db[COLLECTION].insert_one(dict(row))
            acquired = (acknowledgement.acknowledged is True
                        and acknowledgement.inserted_id == locator["_id"])
        except Exception:
            # Includes duplicate, landed-but-unacknowledged, and unreadable
            # acknowledgement. None supplies permission to execute again.
            pass
        if not acquired:
            return await deliver(locator, user, fingerprint, scope)
        previous = getattr(request.state, _DOMAIN_OPERATION_ATTRIBUTE, None)
        if previous is not None:
            raise _held()
        setattr(request.state, _DOMAIN_OPERATION_ATTRIBUTE, scope)
        try:
            try:
                await execute(parsed, request, user, _bounded_json(scope["context"], 65536)[0],
                              body.base_version, body.request_id)
            except Exception:
                # Ordinary post-claim/HTTP failures can follow a committed
                # effect. Only the authorized original proof decides its view.
                pass
        finally:
            delattr(request.state, _DOMAIN_OPERATION_ATTRIBUTE)
        # Cancellation/BaseException deliberately propagates; later receipt
        # recovery preserves the original pending identity without execution.
        return await deliver(locator, user, fingerprint, scope)

    prefix = "/editor-commands/" + adapter + "/" + action
    router.add_api_route(prefix, command, methods=["POST"],
                         name="editor_command_" + adapter + "_" + action, dependencies=dependencies)
    router.add_api_route(prefix + "/{request_id}", receipt, methods=["GET"],
                         name="editor_receipt_" + adapter + "_" + action)


def register_editor_command(router, *, db, get_current_user, adapter, action, model,
                            authorize, execute, preflight=None,
                            project_result=default_projection, reconcile=None,
                            data_fields=None, dependencies=None, protected_receipt_handler=None,
                            receipt_handler=None, not_applied=None, initialize_guard_revision=False,
                            claim_record=None, recovery_authorize=None, repair=None, close_not_applied=None,
                            withdrawable=True):
    """A reconciliation callback may read durable proof, never rerun effects.

    close_not_applied(db,user,row), only with not_applied: asked when a pending receipt shows neither its effect nor a
    proof that there is none. It may make that proof durable where nothing was applied and nothing can be; it never
    runs the command, its return value is not used, and both are read again after it.

    withdrawable: whether the person can close an action of theirs the server never received (POST .../withdraw). It
    takes that action's own claim with a closed receipt, so whichever arrives first wins and the other does nothing.
    Never offered with a protected or domain receipt handler, or with repair: those settle their claims another way.
    Pass False where something else reads the receipts and would take a withdrawn one for an action (withdraw below).

    claim_record(parsed,user,context) -> dict: what the operation is, stored on its claim as ``operation`` (never
    the command input itself). recovery_authorize(db,user,row,reading=...): run after authorize whenever a claimed
    command is recovered (its receipt read, ``reading=True``, which must write nothing, or the identical command sent
    again), with the stored claim; it raises to refuse.
    repair(user,row): only on the identical command sent again, after recovery_authorize and the input check, before
    recovery: it may finish, idempotently, a follow-up of what the claim durably did (never rerun the operation), and
    raises to answer that it could not. An adapter that registers it has a read-only receipt: the receipt read answers
    with what durable proof shows and writes nothing; the identical command records it. All three are off unless an
    adapter registers them (#1888: a saved care-plan change that tells the owner).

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

    Domain opt-in: receipt_handler(db,user,locator,expected_fingerprint=None)
    owns complete current-read/plan/proof/finalization for every result path.
    POST requires DomainCommand.original_scope; GET requires original_actor_id
    and original_barn_id selectors. The handler reads the original claim with
    read_domain_operation in its authorized attempt, and returns exactly
    {operation: scope, response: {state, result?}}. Only response is public.
    New execute callbacks obtain the exact scope with command_operation(request).
    Consumer schema, authority and transport admission remain separately owned.

    initialize_guard_revision is a server-registration-only Boolean for the
    domain protocol. It initializes only a newly inserted claim, atomically
    with its original scope. It grants no native readiness or permission and
    never repairs, resets or backfills an existing claim.
    """
    if type(initialize_guard_revision) is not bool or (initialize_guard_revision and receipt_handler is None):
        raise ValueError("Guard revision initialization requires a Boolean domain-protocol registration.")
    if repair is not None and (not callable(repair) or not callable(reconcile) or not_applied is not None
            or protected_receipt_handler is not None or receipt_handler is not None):
        raise ValueError("Repair requires generic read-only reconciliation and no other receipt protocol.")
    if not_applied is not None and (not callable(not_applied) or not callable(reconcile)
            or protected_receipt_handler is not None or receipt_handler is not None):
        raise ValueError("No-effect receipts require strict read-only observers and cannot mix receipt protocols.")
    if close_not_applied is not None and (not callable(close_not_applied) or not_applied is None):
        raise ValueError("Closing a receipt requires the strict no-effect observer.")
    if receipt_handler is not None:
        if dependencies or getattr(router, "dependencies", None):
            raise ValueError("Domain receipt mutation gates belong in authorize, not route dependencies.")
        if (not callable(receipt_handler) or protected_receipt_handler is not None
                or reconcile is not None or project_result is not default_projection):
            raise ValueError("Domain receipts require only a complete receipt_handler, not another receipt/projection path.")
        return _register_domain_command(
            router, db=db, get_current_user=get_current_user, adapter=adapter, action=action,
            model=model, authorize=authorize, execute=execute, preflight=preflight,
            data_fields=data_fields, dependencies=dependencies, receipt_handler=receipt_handler,
            initialize_guard_revision=initialize_guard_revision)
    if protected_receipt_handler is not None and (
            not callable(protected_receipt_handler) or not callable(project_result)
            or project_result is default_projection or reconcile is not None):
        raise ValueError("Protected receipts require an explicit projection and a complete handler, not generic reconciliation.")

    can_withdraw = withdrawable and protected_receipt_handler is None and repair is None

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

    def matching_effect_result(expected, actual):
        # Preserve the existing single audit-acknowledgement enrichment only;
        # an unrelated completed winner cannot replace this observed effect.
        same = lambda left,right: json.dumps(left,sort_keys=True,allow_nan=False) == json.dumps(right,sort_keys=True,allow_nan=False)
        if same(expected,actual): return True
        identity = expected.get("audit_action_id")
        if not identity or actual.get("audit_action_id") != identity: return False
        if ("audit_outcome_recorded" not in expected or "audit_outcome_recorded" not in actual
                or (expected["audit_outcome_recorded"] is not None and actual["audit_outcome_recorded"] is not None)):
            return False
        return same({k:v for k,v in expected.items() if k not in AUDIT_RECEIPT_FIELDS},
                    {k:v for k,v in actual.items() if k not in AUDIT_RECEIPT_FIELDS})

    async def observe_not_applied(row, user, fresh=None):
        try:
            _not_applied_editor_binding(row)
            proof = await reconcile(user, _evidence_copy(row["context"]), _evidence_copy(row,65536))
            positive = None
            if proof is not None:
                if type(proof) is not dict or proof.get("state") != "completed":
                    _evidence_unavailable()
                positive = validate_projection(_evidence_copy(proof.get("result"),16384))
            stored = validate_projection(_evidence_copy(row["result"],16384)) if row["state"] == "completed" else None
            candidate = fresh if fresh is not None else stored
            if candidate is not None:
                candidate = validate_projection(_evidence_copy(candidate,16384))
                if positive is not None and not matching_effect_result(positive,candidate): raise _held()
                if stored is not None and not matching_effect_result(candidate,stored): raise _held()
                positive = candidate
            witness = await not_applied(db, user, _evidence_copy(row,65536))
            if witness is not None: witness = _not_applied_witness(witness,row)
        except Exception as error:
            # Callback exceptions are untrusted evidence, not public envelopes.
            raise _held() from error
        if positive is not None and witness is not None: raise _command_integrity_hold()
        return positive, witness

    async def recover_not_applied(row, user, *, fresh=None, asserted=None, close=False, cause=None):
        try:
            row = _evidence_copy(row,65536)
            expected = _not_applied_editor_binding(row)
            if row["state"] not in {"pending","completed","rejected"}: raise _held()
            if row["state"] == "rejected" and row.get("rejection_code") != _NOT_APPLIED_CODE:
                return row
            positive, witness = await observe_not_applied(row,user,fresh)
            if close and close_not_applied is not None and row["state"] == "pending" and positive is None and witness is None:
                try:
                    await close_not_applied(db,user,_evidence_copy(row,65536))
                except Exception:
                    pass  # nothing is concluded from it: the receipt stays pending and the next check tries again
                positive, witness = await observe_not_applied(row,user,fresh)
            if asserted is not None and (witness is None or _not_applied_witness(asserted,row) != witness):
                raise _held()
            if row["state"] == "completed": return row
            if row["state"] == "rejected":
                stored = _not_applied_rejection(row)
                if positive is not None: raise _command_integrity_hold()
                if witness is None or stored != _not_applied_proof(witness): raise _held()
                return row
            if positive is None and witness is None: return row
            fields = ("_id","actor_id","barn_id","request_id","adapter","action","fingerprint","context","base_version")
            scope = {k:row[k] for k in fields}
            query = {**scope,"state":"pending","$expr":{"$and":[
                {"$eq":[{"$type":"$"+k},"object" if k=="context" else "string"]} for k in (*fields,"state")]}}
            if witness is not None:
                update = {"state":"rejected","rejection_code":_NOT_APPLIED_CODE,
                    "retry_with_new_request":True,"no_effect_proof":_not_applied_proof(witness),
                    "rejected_at":datetime.now(timezone.utc).isoformat(),
                    **({"not_applied_cause":cause} if asserted is not None and cause in NOT_APPLIED_CAUSES else {})}
            else:
                update = {"state":"completed","result":positive,
                    "completed_at":datetime.now(timezone.utc).isoformat(),"reconciled_from_domain_proof":fresh is None}
            try:
                await db[COLLECTION].update_one(query,{"$set":update})
            except Exception:
                # It may have landed. Only exact readback can expose a terminal result.
                pass
            saved = await db[COLLECTION].find_one({"_id":row["_id"]})
            if saved is None or _not_applied_editor_binding(saved) != expected: raise _held()
            if witness is not None:
                if saved.get("state") == "completed": raise _command_integrity_hold()
                if _not_applied_rejection(saved) != update["no_effect_proof"]: raise _held()
            elif saved.get("state") == "rejected" and saved.get("rejection_code") == _NOT_APPLIED_CODE:
                raise _command_integrity_hold()
            elif saved.get("state") != "completed": raise _held()
            # Recheck the opposite evidence before terminal publication, including races.
            _, confirmed = await observe_not_applied(saved,user,positive)
            if witness is not None and confirmed != witness: raise _held()
            return saved
        except HTTPException:
            raise
        except Exception as error:
            raise _held() from error

    async def recover(row, user, *, persist=True):
        # persist=False (#1888, the receipt read of an adapter with repair): what durable proof shows is answered and
        # nothing is written; the identical command, sent again, records it.
        if not_applied is not None:
            row = await recover_not_applied(row,user,close=True)
        if not_applied is None and row["state"] == "pending" and reconcile:
            proof = await reconcile(user, row["context"], row)
            if proof and proof.get("state") == "completed":
                result = validate_projection(proof.get("result"))
                if not persist:
                    return receipt_view({**row, "state": "completed", "result": result})
                await db[COLLECTION].update_one({"_id": row["_id"], "state": "pending"}, {"$set": {"state": "completed", "result": result, "completed_at": datetime.now(timezone.utc).isoformat(), "reconciled_from_domain_proof": True}})
                row = await db[COLLECTION].find_one({"_id": row["_id"]})
        # P01-E (R-420-D06, D11): a completed receipt whose audit verification is unknown
        # (the store could not be read, or the outcome row was not yet visible) is
        # re-read by its exact id, never coerced; only a found row settles it, an absent
        # row leaves it unknown and re-readable. The domain effect is unchanged.
        checked_binding = _not_applied_editor_binding(row) if not_applied is not None else None
        checked_result = _evidence_copy(row["result"],16384) if not_applied is not None and row["state"] == "completed" else None
        saved = (row or {}).get("result") or {}
        if row and row.get("state") == "completed" and "audit_outcome_recorded" in saved and saved.get("audit_outcome_recorded") is None and saved.get("audit_action_id"):
            from core import audit as _audit
            fresh = await _audit.outcome_status(saved["audit_action_id"])
            if fresh.get("audit_outcome_recorded") is True and not persist:
                return receipt_view({**row, "result": {**saved, **fresh}})
            if fresh.get("audit_outcome_recorded") is True:
                result = {**saved, **fresh}
                await db[COLLECTION].update_one({"_id": row["_id"], "state": "completed"}, {"$set": {"result": result}})
                row = await db[COLLECTION].find_one({"_id": row["_id"]})
        if not_applied is not None:
            try:
                if _not_applied_editor_binding(row) != checked_binding: raise _held()
            except CommandEvidenceUnavailable as error: raise _held() from error
            row = await recover_not_applied(row,user,fresh=checked_result)
        return receipt_view(row,not_applied_validated=not_applied is not None)

    async def answer(row, user):
        """What a stored receipt says to the person whose action it is."""
        if row["state"] == WITHDRAWN_STATE:
            return receipt_view(row)  # only that their own action never arrived, so no access to its record is needed
        await authorize(db, user, row["context"])
        if recovery_authorize is not None:
            await recovery_authorize(db, user, row, reading=True)
        return await recover(row, user, persist=repair is None)

    async def receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store"
        if protected_receipt_handler is not None:
            return await protected_read(identity(user, adapter, action, request_id), user)
        row = await db[COLLECTION].find_one(identity(user, adapter, action, request_id))
        if not row:
            raise HTTPException(404, {"code": "editor_receipt_unknown", "message": "The original action has no available receipt. Keep this input held.",
                                      "can_withdraw": can_withdraw})
        return await answer(row, user)

    async def withdraw(body: Withdraw, response: Response, user=Depends(get_current_user)):
        """Close an action that never arrived. Nothing is applied before its claim is inserted, and the closed receipt is
        inserted under the same key: if it goes in, the action can never be applied; if the action got there first,
        nothing changes and the person gets its receipt, as Check would show it."""
        response.headers["Cache-Control"] = "no-store"
        if resolve_barn_id({"barn_id": body.barn_id}) != resolve_barn_id(user):
            raise HTTPException(409, {"code": "editor_withdraw_other_barn",
                                      "message": "This action was sent from another barn. Switch back to that barn, then check it again."})
        from pymongo.write_concern import WriteConcern
        key = identity(user, adapter, action, body.request_id)
        # The fingerprint is no command's (those are sha256 hex), so a late copy is refused as different input.
        row = {**key, "context": {"adapter": adapter, **body.context.model_dump()}, "fingerprint": WITHDRAWN_CODE,
               "state": WITHDRAWN_STATE, "withdrawn_at": datetime.now(timezone.utc).isoformat()}
        try:
            # Majority: told "not sent", the person sends it again, so a failover must not lose this row.
            await db[COLLECTION].with_options(write_concern=WriteConcern("majority")).insert_one(dict(row))
        except DuplicateKeyError:
            row = await db[COLLECTION].find_one(key)
        return await answer(row, user)

    async def command(body: Command, request: Request, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store"
        context = {"adapter": adapter, **body.context.model_dump()}
        key = identity(user, adapter, action, body.request_id)
        try:
            await authorize(db, user, context)
        except HTTPException as error:
            await financial_attempt(user, context, body.request_id, 'denied')
            # Nothing was sent, unless another copy of this same request has claimed it.
            if await db[COLLECTION].find_one(key):
                raise
            raise _refused_before_claim(error) from error
        fingerprint = version({"context": context, "data": body.data, "base_version": body.base_version})
        prior = await db[COLLECTION].find_one(key)
        if prior:
            if protected_receipt_handler is not None:
                return await protected_read(key, user, fingerprint)
            if recovery_authorize is not None:
                await recovery_authorize(db, user, prior)
            if prior["fingerprint"] != fingerprint:
                raise HTTPException(409, {"code": "editor_command_mismatch", "message": "This request reference belongs to different input."})
            await financial_attempt(user, context, body.request_id, 'receipt_checked')
            if repair is not None:
                await repair(user, prior)
            return await recover(prior, user)
        try:
            allowed = set(data_fields) if data_fields is not None else (set(model.model_fields) if model is not dict else None)
            if allowed is not None and set(body.data) - allowed:
                raise HTTPException(422, "This editor cannot change those fields.")
            parsed = dict(body.data) if model is dict else model.model_validate(body.data)
            if preflight:
                await preflight(parsed, user, context, body.base_version)
        except (HTTPException, ValidationError, ValueError) as error:
            if await db[COLLECTION].find_one(key):  # another copy of this same request claimed it during these checks
                raise _held() from error
            await financial_attempt(user, context, body.request_id, 'rejected_before_effect')
            raise _refused_before_claim(error) from error
        row = {**key, **({"execution_actor": {"id": user["id"], "role": user.get("role")}} if adapter in {"financial_reconciliation", "financial_disclosure"} else {}), "context": context, "fingerprint": fingerprint, "base_version": body.base_version, "state": "pending", "started_at": datetime.now(timezone.utc).isoformat()}
        if claim_record is not None:
            row["operation"] = dict(claim_record(parsed, user, context) or {})
        try:
            await db[COLLECTION].insert_one(dict(row))
        except DuplicateKeyError:
            if protected_receipt_handler is not None:
                return await protected_read(key, user, fingerprint)
            prior = await db[COLLECTION].find_one(key)
            if not prior or prior["fingerprint"] != fingerprint:
                raise HTTPException(409, {"code": "editor_command_mismatch", "message": "This request reference belongs to different input."})
            if recovery_authorize is not None:
                await recovery_authorize(db, user, prior)
            if repair is not None:
                await repair(user, prior)
            return await recover(prior, user)
        # Only this new invocation's exact acknowledged zero-match invoice CAS
        # can supply a no-effect witness. Historical pending claims are never
        # rerun; all other post-claim failures (including HTTP409) stay unknown.
        try:
            result = await execute(parsed, request, user, context, body.base_version, body.request_id)
        except CommandNotApplied as error:
            if not_applied is None: raise _held() from error
            saved = await recover_not_applied(row,user,asserted=error.witness,cause=error.cause)
            if saved.get("state") != "rejected": raise _held()
            return receipt_view(saved,not_applied_validated=True)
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
        except ModuleActionNotApplied as error:
            if protected_receipt_handler is not None or adapter not in RELEASED_WORKSPACE_ADAPTERS:
                raise _held() from error
            expected = {"actor_id": user["id"], "barn_id": key["barn_id"], "request_id": body.request_id, "action": action,
                        "subject_id": context.get("subject_id"), "target_id": (body.data or {}).get("target_id"),
                        "effect": "not_recorded"}
            if any(error.proof.get(k) != v for k, v in expected.items()) or set(error.proof) != set(expected):
                raise _held() from error
            detail = error.detail.get("message") if isinstance(error.detail, dict) else error.detail
            safe_proof = validate_projection(expected)
            await db[COLLECTION].update_one({"_id": row["_id"], "state": "pending", "fingerprint": fingerprint},
                {"$set": {"state": "rejected", "rejection_code": MODULE_NOT_APPLIED_CODE, "no_effect_proof": safe_proof,
                          "rejection_message": detail[:500] if isinstance(detail, str) and detail.strip() else None,
                          "rejected_at": datetime.now(timezone.utc).isoformat()}})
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
        if not_applied is not None:
            saved = await recover_not_applied(row,user,fresh=safe)
        else:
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
        if not_applied is not None:
            try:
                if _not_applied_editor_binding(saved) != _not_applied_editor_binding(row): raise _held()
            except CommandEvidenceUnavailable as error: raise _held() from error
            await observe_not_applied(saved,user,safe)
        return receipt_view(saved)

    prefix = "/editor-commands/" + adapter + "/" + action
    router.add_api_route(prefix, command, methods=["POST"], name="editor_command_" + adapter + "_" + action, dependencies=dependencies)
    router.add_api_route(prefix + "/{request_id}", receipt, methods=["GET"], name="editor_receipt_" + adapter + "_" + action)
    if can_withdraw:
        # No route dependencies, as on the receipt: they decide who may act, and this only closes the person's own request.
        router.add_api_route(prefix + "/withdraw", withdraw, methods=["POST"], name="editor_withdraw_" + adapter + "_" + action)
