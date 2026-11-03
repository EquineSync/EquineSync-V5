"""Dormant Provider decision consumers; no routes or registrations.

The shared command engine owns claims, original-operation lookup and recovery
storage. Identity/HLC supply admitted, database-only authority evaluators. This
module does not infer authority from a role, age, alias, cached result or a
historical proof. In particular, its types are not production certificates.

K is the ORIGINAL common claim key, O its raw request_id, and R the domain
request. Trusted server construction must use the common engine's identity and
version functions. A current reader must never reconstruct K from their barn.
No notice or audit effect is performed by publication or reconciliation.
"""
from __future__ import annotations

import copy
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol
from weakref import WeakKeyDictionary

from core import provider_client_decisions as approval

ADAPTER = "provider_client_decision_editor"
SOURCE_VERSION = "provider-client-decision:v1"
ACTIONS = frozenset({"approve", "decline", "cancel"})
TERMINAL_PROOF = "pcl01_terminal_proof"
RECEIPT_FIELDS = frozenset({"request_id", "action", "decision_status", "decision_time",
                            "audit_state", "notice_state", "original_request_id"})
OWNER_FIELDS = frozenset({"id", "provider_name", "provider_category", "message", "created_at",
                          "expires_at", "status", "decided_at", "cancelled_at"})
PROVIDER_FIELDS = frozenset({"id", "owner_email", "owner_name", "awaiting_signup", "created_at",
                             "expires_at", "status", "decided_at", "cancelled_at"})
RECOVERY_FIELDS = frozenset({"form", "baseVersion", "pendingCreate"})
RECOVERY_FORM_FIELDS = frozenset({"client_request_id", "action", "horse_ids"})


def _object(value, fields):
    if not isinstance(value, dict) or not set(value) <= fields:
        raise approval.ContractError("Unexpected decision fields.")
    return value


def _action(value):
    if not isinstance(value, str) or value not in ACTIONS:
        raise approval.ContractError("An exact decision action is required.")
    return value


def selected_horses(action, data):
    """Validate raw command data before normalizing the domain selection."""
    _action(action)
    _object(data, {"horse_ids"} if action == "approve" else set())
    if action != "approve":
        return ()
    horses = data.get("horse_ids")
    if not isinstance(horses, list) or not horses:
        raise approval.ContractError("Explicit selected horses are required.")
    return tuple(sorted({approval._text(h) for h in horses}))


def decision_context(context):
    _object(context, {"adapter", "subject_id", "record_id", "source_version"})
    if context.get("adapter") != ADAPTER or context.get("source_version") != SOURCE_VERSION:
        raise approval.ContractError("Incorrect decision recovery context.")
    return approval._text(context.get("subject_id")), _action(context.get("record_id"))


@dataclass(frozen=True)
class OriginalOperation:
    key: str
    original_request_id: str
    request_id: str
    actor_id: str
    original_barn_id: str
    addressed_owner_id: str | None
    provider_id: str
    action: str
    horse_ids: tuple[str, ...]
    common_fingerprint: str
    envelope_json: str

    def __post_init__(self):
        for field in ("key", "original_request_id", "request_id", "actor_id", "original_barn_id",
                      "provider_id", "common_fingerprint"):
            approval._text(getattr(self, field))
        if self.addressed_owner_id is not None or self.action != "cancel":
            approval._text(self.addressed_owner_id)
        if not 6 <= len(self.original_request_id) <= 128:
            raise approval.ContractError("Invalid original command request ID.")
        _action(self.action)
        envelope = json.loads(self.envelope_json)
        _object(envelope, {"context", "data", "base_version"})
        request_id, action = decision_context(envelope.get("context"))
        if (request_id, action) != (self.request_id, self.action):
            raise approval.ContractError("Original context changed.")
        approval._text(envelope.get("base_version"))
        if self.horse_ids != selected_horses(self.action, envelope.get("data")):
            raise approval.ContractError("Original selection changed.")
        if self.action == "cancel" and self.actor_id != self.provider_id:
            raise approval.ContractError("Cancellation belongs to the requesting provider.")

    @property
    def descriptor_digest(self):
        return approval._digest(approval._json(asdict(self)))

    @property
    def domain_intent_digest(self):
        if self.action == "approve":
            return self.approval_intent().fingerprint
        return approval._digest(approval._json({
            "action": "provider_client." + self.action, "operation_id": self.key,
            "actor_id": self.actor_id, "request_id": self.request_id,
            "addressed_owner_id": self.addressed_owner_id, "provider_id": self.provider_id,
        }))

    def approval_intent(self):
        if self.action != "approve":
            raise approval.ContractError("This is not an approval.")
        return approval.Intent(self.key, self.actor_id, self.request_id,
                               self.addressed_owner_id, self.provider_id, self.horse_ids)


def bind_original_operation(*, key, original_request_id, actor_id, original_barn_id,
                            addressed_owner_id, provider_id, context, data, base_version,
                            common_fingerprint, common_identity, common_version):
    """Server-only binding to the existing engine; never API-deserialize this.

    common_identity(actor, barn, adapter, action, O) and common_version(envelope)
    must be the admitted shared engine functions. They have no effects. Passing
    these checks is identity consistency, not positive decision/read authority.
    """
    request_id, action = decision_context(context)
    envelope = {"context": copy.deepcopy(context), "data": copy.deepcopy(data),
                "base_version": base_version}
    if key != common_identity(actor_id, original_barn_id, ADAPTER, action, original_request_id):
        raise approval.ContractError("The original common claim identity does not match.")
    if common_fingerprint != common_version(envelope):
        raise approval.ContractError("The original raw command fingerprint does not match.")
    return OriginalOperation(key, original_request_id, request_id, actor_id, original_barn_id,
                             addressed_owner_id, provider_id, action, selected_horses(action, data),
                             common_fingerprint, approval._json(envelope))


@dataclass(frozen=True)
class TerminalAuthority:
    action: str
    actor_id: str
    request_id: str
    addressed_owner_id: str | None
    provider_id: str
    accepted_sources: tuple[str, ...]
    bindings: tuple[approval.Binding, ...]
    effective_from: str | None = None
    effective_until: str | None = None


@dataclass(frozen=True)
class ReadAccess:
    """A separate, currently evaluated business-field scope, not a raw proof."""
    reader_id: str
    request_id: str
    purpose: str
    accepted_sources: tuple[str, ...]
    bindings: tuple[approval.Binding, ...]
    fields: frozenset[str]
    effective_from: str | None = None
    effective_until: str | None = None


class DecisionAdapter(Protocol):
    """Admitted server dependency; no concrete authority adapter is installed.

    All methods are database-bound/no-effects and use the supplied ReadView.
    read_access must independently bind current principal/relationship/fields.
    verify_original must read the immutable original descriptor using this SAME
    view/session, verifying K/O/R, raw fingerprint, action and expected source.
    It returns observed bindings including purpose 'original_operation'. The
    storage representation and cross-writer fences remain custodian contracts.
    """
    contract_id: str

    async def approval(self, view, intent, now) -> approval.Authority: ...
    async def terminal(self, view, operation, now) -> TerminalAuthority: ...
    async def read_access(self, view, reader_id, request_id, purpose, now) -> ReadAccess: ...
    async def verify_original(self, view, operation, expected_source_digest, now) -> tuple[approval.Binding, ...]: ...
    async def recovery_access(self, view, reader_id, context, payload, now) -> ReadAccess: ...


def _verify_bindings(view, bindings):
    bound = approval._bindings(view, bindings, {})
    if "original_operation" not in bound:
        raise approval.ContractError("The immutable original operation must be observed.")
    return bindings


async def _read_access(view, adapter, reader_id, request_id, purpose, now, allowed):
    access = await adapter.read_access(view, reader_id, request_id, purpose, now)
    if (not isinstance(access, ReadAccess) or access.reader_id != reader_id
            or access.request_id != request_id or access.purpose != purpose):
        raise approval.ContractError("Independent current read authority is required.")
    approval._sources(access.accepted_sources)
    approval._bounds(access.effective_from, access.effective_until, now)
    approval._bindings(view, access.bindings, {"reader": ("users", reader_id),
                                              "request": (approval.REQUESTS, request_id)})
    if not isinstance(access.fields, frozenset) or not access.fields or not access.fields <= allowed:
        raise approval.ContractError("An explicit bounded business projection is required.")
    return access


def _terminal_basis(view, operation, authority, now):
    if not isinstance(authority, TerminalAuthority):
        raise approval.ContractError("Structured terminal authority is required.")
    if authority.action != "provider_client." + operation.action or operation.action == "approve":
        raise approval.ContractError("Authority is for another terminal action.")
    for field in ("actor_id", "request_id", "addressed_owner_id", "provider_id"):
        if getattr(authority, field) != getattr(operation, field):
            raise approval.ContractError("Terminal authority scope changed.")
    approval._sources(authority.accepted_sources)
    approval._bounds(authority.effective_from, authority.effective_until, now)
    bound = approval._bindings(view, authority.bindings, {
        "actor": ("users", operation.actor_id), "provider": ("users", operation.provider_id),
        "request": (approval.REQUESTS, operation.request_id)})
    row = approval._require_fields(bound["request"], {
        "owner_user_id", "provider_user_id", "status", "expires_at", approval.PROOF, TERMINAL_PROOF})
    if (row.get("owner_user_id") != operation.addressed_owner_id
            or row.get("provider_user_id") != operation.provider_id or row.get("status") != "pending"
            or approval.PROOF in row or TERMINAL_PROOF in row):
        raise approval.ContractError("The pending request or its terminal winner changed.")
    if (operation.action == "decline" and row.get("expires_at") is not None
            and approval._utc(now) > approval._time(row["expires_at"])):
        raise approval.ContractError("The owner's request deadline passed.")
    return bound


@dataclass(frozen=True)
class ReviewedDecision:
    operation: OriginalOperation
    contract_id: str
    structured_basis_json: str

    @property
    def source_digest(self):
        return approval._digest(self.structured_basis_json)


def reviewed_base_version(reviewed: ReviewedDecision, *, common_version):
    """Use the existing shared version function for the source-review token.

    Source review precedes the final raw command envelope/fingerprint. This
    digest excludes that envelope to avoid a circular base/fingerprint binding.
    Publication must compare the submitted base to this exact original review.
    """
    return approval._text(common_version({
        "operation_key": reviewed.operation.key,
        "intent_digest": reviewed.operation.domain_intent_digest,
        "source_digest": reviewed.source_digest,
        "authority_contract": reviewed.contract_id,
    }))


async def review_decision(db, *, adapter: DecisionAdapter, operation: OriginalOperation, clock, _guard=None):
    """No domain effects; optional admitted Identity storage orchestration.

    Retain the full reviewed basis, never only a caller-provided digest.
    """
    contract = approval._text(adapter.contract_id)
    if _guard is not None and (type(_guard) is not _SourceReviewGuard
            or _guard.operation != operation or type(adapter) is not _SourceReviewPolicy
            or adapter.guard is not _guard):
        raise approval.ContractError("The exact source-review facade is required.")
    if operation.action == "approve":
        reviewed = await approval.read_approval_source(
            db, adapter=adapter, intent=operation.approval_intent(), clock=clock, guard=_guard)
        return ReviewedDecision(operation, contract, reviewed.structured_basis_json)

    async def read(session):
        view, now = approval.ReadView(db, session), approval._utc(clock())
        if _guard is not None:
            await _guard.prepare(view, operation)
        authority = await adapter.terminal(view, operation, now)
        _terminal_basis(view, operation, authority, now)
        return ReviewedDecision(operation, contract, approval._basis(authority))

    return await approval._transaction(db, read)


def _validate_terminal(proof, request_id):
    fields = {"version", "action", "request_id", "actor_id", "addressed_owner_id", "provider_id",
              "operation_id", "original_request_id", "descriptor_digest", "common_fingerprint",
              "source_digest", "authority_contract", "authority_sources", "decision_checked_at"}
    if (not isinstance(proof, dict) or set(proof) != fields or type(proof["version"]) is not int
            or proof["version"] != 1 or proof["request_id"] != request_id
            or proof["action"] not in {"provider_client.decline", "provider_client.cancel"}):
        raise approval.ContractError("A complete canonical terminal proof is required.")
    for key in fields - {"version", "authority_sources", "addressed_owner_id"}:
        approval._text(proof[key])
    if proof["addressed_owner_id"] is not None or proof["action"] != "provider_client.cancel":
        approval._text(proof["addressed_owner_id"])
    for key in ("source_digest", "descriptor_digest"):
        if not approval.re.fullmatch(r"[0-9a-f]{64}", proof[key]):
            raise approval.ContractError("Malformed terminal proof digest.")
    if not isinstance(proof["authority_sources"], list):
        raise approval.ContractError("Canonical proof source list is required.")
    if proof["action"] == "provider_client.cancel" and proof["actor_id"] != proof["provider_id"]:
        raise approval.ContractError("Cancellation proof has a different actor.")
    approval._sources(tuple(proof["authority_sources"]))
    approval._time(proof["decision_checked_at"])


def _receipt(proof, operation, access):
    """Postcommit effects remain separate/unconfirmed; reads never send."""
    action = proof["action"].removeprefix("provider_client.")
    values = {"request_id": operation.request_id, "action": action,
              "decision_status": {"approve": "approved", "decline": "declined", "cancel": "cancelled"}[action],
              "decision_time": proof["decision_checked_at"], "audit_state": "unknown",
              "notice_state": "not_requested" if action == "cancel" else "held"}
    if access.reader_id == operation.actor_id and proof["operation_id"] == operation.key:
        values["original_request_id"] = operation.original_request_id
    return {key: copy.deepcopy(value) for key, value in values.items() if key in access.fields}


async def _project_winner(view, adapter, reviewed, reader_id, now, *, fence=False, _guard=None, _trace=None):
    op = reviewed.operation
    if _trace is not None:
        _trace_attempt(_trace, view, reviewed, _guard)
    access = await _read_access(view, adapter, reader_id, op.request_id, "receipt", now, RECEIPT_FIELDS)
    original = await _original_bindings(view, adapter, reviewed, now, _guard)
    row = await view.observe(approval.REQUESTS, op.request_id, (approval.PROOF, TERMINAL_PROOF, "status"))
    if _guard is not None:
        _guard.require(view, reader_id)
    values = row.values
    proofs = [values[field] for field in (approval.PROOF, TERMINAL_PROOF) if field in values]
    if not proofs:
        return {"outcome": "unknown", "receipt": None}
    if len(proofs) != 1:
        raise approval.ContractError("Terminal evidence is ambiguous.")
    proof = proofs[0]
    if approval.PROOF in values:
        approval._validate_proof(proof, op.request_id)
        matching = (op.action == "approve" and proof["intent_digest"] == op.approval_intent().fingerprint)
    else:
        _validate_terminal(proof, op.request_id)
        matching = (proof["operation_id"] == op.key and proof["action"] == "provider_client." + op.action
                    and proof["descriptor_digest"] == op.descriptor_digest
                    and proof["common_fingerprint"] == op.common_fingerprint
                    and all(proof[field] == getattr(op, field) for field in (
                        "actor_id", "addressed_owner_id", "provider_id", "original_request_id")))
    status = {"provider_client.approve": "approved", "provider_client.decline": "declined",
              "provider_client.cancel": "cancelled"}[proof["action"]]
    if values.get("status") != status:
        raise approval.ContractError("Proof and request winner disagree.")
    if matching and (proof["source_digest"] != reviewed.source_digest
                     or proof["authority_contract"] != reviewed.contract_id):
        raise approval.ContractError("Matching operation has different source evidence.")
    if fence:
        await approval._fence(view, (*access.bindings, *original))
    if _guard is not None:
        _guard.require(view, reader_id)
    result = {"outcome": "committed" if matching else "conflict", "receipt": _receipt(proof, op, access)}
    if _trace is not None:
        _trace_winner(_trace, view, reviewed, _guard, row, proof, result)
    return result


class _ApprovalConsumer:
    """Couple A's private validation and business projection in its ReadView."""
    def __init__(self, adapter, reviewed, guard=None, trace=None):
        self.adapter, self.reviewed, self.guard, self.trace = adapter, reviewed, guard, trace
        self.contract_id = reviewed.contract_id
        self.receipt = None

    async def approval(self, view, intent, now):
        self.receipt = None
        fields = (approval.PROOF, TERMINAL_PROOF, "status") if self.trace is not None else (TERMINAL_PROOF,)
        row = await view.observe(approval.REQUESTS, intent.request_id, fields)
        if self.trace is not None:
            _trace_absence(self.trace, view, self.reviewed, self.guard, row)
        if TERMINAL_PROOF in row.values:
            raise approval.ContractError("A terminal decision already exists.")
        return await self.adapter.approval(view, intent, now)

    async def proof_access(self, view, reader_id, request_id, now):
        result = await _project_winner(view, self.adapter, self.reviewed, reader_id, now,
                                       _guard=self.guard, _trace=self.trace)
        self.receipt = result
        access = await _read_access(view, self.adapter, reader_id, request_id, "receipt", now, RECEIPT_FIELDS)
        bindings = await _original_bindings(view, self.adapter, self.reviewed, now, self.guard)
        # A returns only a minimal internal projection; it is never the client DTO.
        return approval.ProofAccess(approval.READ_ACTION, reader_id, request_id,
                                    access.accepted_sources, (*access.bindings, *bindings),
                                    frozenset({"request_id"}), access.effective_from, access.effective_until)


async def publish_decision(db, *, adapter: DecisionAdapter, reviewed: ReviewedDecision, common_version, clock,
                           _guard=None, _trace=None):
    """Unmounted publisher for the shared engine's one-shot execute callback.

    Receipt GET/replay/reconciliation never call this; they use independent
    current disclosure authority, with mechanical guards when configured.

    No outcome returned here authorizes a notice. All exceptions after entry
    are unknown, including a lost acknowledgement after a committed winner.
    """
    if not isinstance(reviewed, ReviewedDecision) or adapter.contract_id != reviewed.contract_id:
        raise approval.ContractError("The original reviewed contract is required.")
    op = reviewed.operation
    if _trace is not None:
        _trace_require(_trace, reviewed)
        if type(_guard) is not _DecisionEvaluationGuard or _guard.reviewed != reviewed:
            raise approval.ContractError("A private trace requires the exact guarded publisher.")
    if json.loads(op.envelope_json)["base_version"] != reviewed_base_version(reviewed, common_version=common_version):
        raise approval.ContractError("The submitted review version is stale; preserve the original operation.")
    if op.action == "approve":
        consumer = _ApprovalConsumer(adapter, reviewed, _guard, _trace)
        result = await approval.publish_owner_approval(
            db, adapter=consumer,
            reviewed=approval.ReviewedApproval(op.approval_intent(), reviewed.contract_id,
                                                reviewed.structured_basis_json), clock=clock, guard=_guard)
        if consumer.receipt is None or consumer.receipt["outcome"] != result["outcome"]:
            raise approval.OutcomeUnknown("The authorized business projection is unavailable.")
        if _trace is not None:
            _trace_acknowledge(_trace, reviewed, consumer.receipt, approval_result=result)
        return consumer.receipt

    async def publish(session):
        view, now = approval.ReadView(db, session), approval._utc(clock())
        row = await view.observe(approval.REQUESTS, op.request_id, (approval.PROOF, TERMINAL_PROOF, "status"))
        if approval.PROOF in row.values or TERMINAL_PROOF in row.values:
            if _guard is not None:
                await _guard.before_proof_access(view, op.actor_id, op.request_id, now)
            return await _project_winner(view, adapter, reviewed, op.actor_id, now, _guard=_guard, _trace=_trace)
        if _guard is not None:
            await _guard.before_terminal(view, op, now)
        if _trace is not None:
            _trace_absence(_trace, view, reviewed, _guard, row)
        original = await _original_bindings(view, adapter, reviewed, now, _guard)
        authority = await adapter.terminal(view, op, now)
        _terminal_basis(view, op, authority, now)
        if approval._basis(authority) != reviewed.structured_basis_json:
            raise approval.ContractError("Reviewed authority changed.")
        await approval._fence(view, (*authority.bindings, *original))
        final_view, checked_at = approval.ReadView(db, session), approval._utc(clock())
        if _guard is not None:
            await _guard.before_terminal(final_view, op, checked_at)
        current = await adapter.terminal(final_view, op, checked_at)
        bound = _terminal_basis(final_view, op, current, checked_at)
        await _original_bindings(final_view, adapter, reviewed, checked_at, _guard)
        if approval._basis(current) != reviewed.structured_basis_json:
            raise approval.ContractError("Authority changed before publication.")
        proof = {"version": 1, "action": "provider_client." + op.action, "request_id": op.request_id,
                 "actor_id": op.actor_id, "addressed_owner_id": op.addressed_owner_id,
                 "provider_id": op.provider_id, "operation_id": op.key,
                 "original_request_id": op.original_request_id, "descriptor_digest": op.descriptor_digest,
                 "common_fingerprint": op.common_fingerprint, "source_digest": reviewed.source_digest,
                 "authority_contract": reviewed.contract_id, "authority_sources": list(current.accepted_sources),
                 "decision_checked_at": checked_at.isoformat()}
        row = final_view.require_observed(bound["request"])
        status = "declined" if op.action == "decline" else "cancelled"
        time_field = "decided_at" if op.action == "decline" else "cancelled_at"
        result = await db[approval.REQUESTS].update_one(
            {"_id": row["_id"], "status": "pending", approval.PROOF: {"$exists": False},
             TERMINAL_PROOF: {"$exists": False}},
            {"$set": {"status": status, time_field: checked_at.isoformat(),
                      "updated_at": checked_at.isoformat(), TERMINAL_PROOF: proof}}, session=session)
        if result.matched_count != 1 or result.modified_count != 1:
            raise approval.ContractError("Another terminal writer won.")
        if _trace is not None:
            _trace_terminal_write(_trace, final_view, reviewed, _guard, row, proof, result)
        projection_view, projected_at = approval.ReadView(db, session), approval._utc(clock())
        if _guard is not None:
            await _guard.before_proof_access(projection_view, op.actor_id, op.request_id, projected_at)
        return await _project_winner(projection_view, adapter, reviewed,
                                     op.actor_id, projected_at, fence=True, _guard=_guard, _trace=_trace)

    try:
        result = await approval._transaction(db, publish)
        if _trace is not None:
            _trace_acknowledge(_trace, reviewed, result)
        return result
    except Exception:
        raise approval.OutcomeUnknown("Publication is unconfirmed; retain the original operation.") from None


async def read_decision(db, *, adapter: DecisionAdapter, reviewed: ReviewedDecision, reader_id, clock,
                        _guard=None):
    """Current projection with optional mechanical guards; absence is not abort."""
    if adapter.contract_id != reviewed.contract_id:
        raise approval.ContractError("The original authority contract is required.")

    async def read(session):
        view, now = approval.ReadView(db, session), approval._utc(clock())
        if _guard is not None:
            await _guard.before_proof_access(view, reader_id, reviewed.operation.request_id, now)
        return await _project_winner(view, adapter, reviewed,
                                     approval._text(reader_id), now, _guard=_guard)
    try:
        return await approval._transaction(db, read)
    except Exception:
        raise approval.OutcomeUnknown("Current authorized outcome is unavailable.") from None


async def project_request(view, *, adapter, reader_id, request_id, audience, now):
    """Allowlisted history; no proof, security rows, grants or horse roster."""
    if audience not in {"owner", "provider"}:
        raise approval.ContractError("An explicit request projection is required.")
    allowed = OWNER_FIELDS if audience == "owner" else PROVIDER_FIELDS
    access = await _read_access(view, adapter, reader_id, request_id, audience + "_request", now, allowed)
    row = await view.observe(approval.REQUESTS, request_id, tuple(sorted(allowed - {"id"})))
    values = {"id": request_id, **row.values}
    if (values.get("status") == "pending" and values.get("expires_at") is not None
            and approval._utc(now) > approval._time(values["expires_at"])):
        values["status"] = "expired"
    projected = {}
    for key in access.fields:
        if key not in values:
            continue
        value = values[key]
        if key == "awaiting_signup":
            if type(value) is not bool:
                raise approval.ContractError("Malformed business projection value.")
        elif value is not None and (not isinstance(value, str) or len(value) > 4096):
            raise approval.ContractError("Malformed or oversized business projection value.")
        projected[key] = value
    return projected


def validate_recovery_payload(payload, context):
    request_id, action = decision_context(context)
    _object(payload, RECOVERY_FIELDS)
    form = _object(payload.get("form"), RECOVERY_FORM_FIELDS)
    if form.get("client_request_id") != request_id or form.get("action") != action:
        raise approval.ContractError("Recovery payload belongs to another request/action.")
    selected_horses(action, {"horse_ids": form.get("horse_ids")} if action == "approve" else {})
    if action != "approve" and form.get("horse_ids", []) != []:
        raise approval.ContractError("This action has no selected horse payload.")
    base = payload.get("baseVersion")
    if base is not None:
        approval._text(base)
    pending = payload.get("pendingCreate")
    if pending is not None:
        _object(pending, {"request_id", "action", "state", "original_scope"})
        operation_id = approval._text(pending.get("request_id"))
        if (not 6 <= len(operation_id) <= 128 or pending.get("action") != action
                or pending.get("state") not in {"pending", "unknown"}):
            raise approval.ContractError("Invalid original pending operation marker.")
        # P0 needs the FIRST reviewed actor/barn, not the current reader's barn.
        # Missing old selectors hold; do not infer them from a restored draft.
        original_scope = _object(pending.get("original_scope"), {"actor_id", "barn_id"})
        if set(original_scope) != {"actor_id", "barn_id"}:
            raise approval.ContractError("Original command selectors are required.")
        for value in original_scope.values():
            if len(approval._text(value)) > 256:
                raise approval.ContractError("Original command selector exceeds its bound.")
    return copy.deepcopy(payload)


async def authorize_recovery_snapshot(view, *, adapter, reader_id, context, payload, now):
    """Whole response gate for the shared owner's eventual snapshot API.

    No metadata-only redaction of an encrypted payload. Adapter must authorize
    all selected references and the original marker in the supplied snapshot.
    There is no permissive fallback to the existing provider-dashboard gate.
    """
    clean = validate_recovery_payload(payload, context)
    request_id, _ = decision_context(context)
    access = await adapter.recovery_access(view, reader_id, copy.deepcopy(context), clean, now)
    if (not isinstance(access, ReadAccess) or access.reader_id != reader_id
            or access.request_id != request_id or access.purpose != "whole_recovery_snapshot"
            or access.fields != frozenset(clean)):
        raise approval.ContractError("The complete recovery snapshot must be currently authorized.")
    approval._sources(access.accepted_sources)
    approval._bounds(access.effective_from, access.effective_until, now)
    required = {"reader": ("users", reader_id), "request": (approval.REQUESTS, request_id)}
    required.update({"horse:" + h: ("horses", h) for h in clean["form"].get("horse_ids", [])})
    bound = approval._bindings(view, access.bindings, required)
    if clean.get("pendingCreate") is not None and "original_operation" not in bound:
        raise approval.ContractError("Recovery must bind the original operation marker.")
    return access


# Actual P0 / ID-W1 / HLC consumer seams. Lazy imports preserve all unmounted
# callers and avoid importing an application or installing a dependency binding.
# These are private storage/fact adapters, never a DecisionAdapter or permission.
PLAN_KIND = "provider_client_decision:v1"


def shared_receipt_locator(*, actor_id, barn_id, action, original_request_id):
    from core import editor_commands as commands
    _action(action)
    if (not isinstance(original_request_id, str)
            or not approval.re.fullmatch(r"[A-Za-z0-9_-]{6,128}", original_request_id)):
        raise approval.ContractError("Invalid original command request ID.")
    return commands.domain_receipt_locator(
        original_scope={"actor_id": actor_id, "barn_id": barn_id},
        adapter=ADAPTER, action=action, request_id=original_request_id)


def _bind_shared_scope(scope, *, data, addressed_owner_id, provider_id):
    from core import editor_commands as commands
    if not isinstance(scope, dict) or set(scope) != {
            "receipt_key", "fingerprint", "context", "base_version"}:
        raise approval.ContractError("The exact shared operation scope is required.")
    key = scope["receipt_key"]
    if not isinstance(key, dict) or set(key) != {
            "_id", "actor_id", "barn_id", "adapter", "action", "request_id"}:
        raise approval.ContractError("The exact original shared key is required.")
    expected = shared_receipt_locator(actor_id=key["actor_id"], barn_id=key["barn_id"],
                                      action=key["action"], original_request_id=key["request_id"])
    if key != expected:
        raise approval.ContractError("Original shared key changed.")
    return bind_original_operation(
        key=key["_id"], original_request_id=key["request_id"], actor_id=key["actor_id"],
        original_barn_id=key["barn_id"], addressed_owner_id=addressed_owner_id,
        provider_id=provider_id, context=scope["context"], data=data,
        base_version=scope["base_version"], common_fingerprint=scope["fingerprint"],
        common_identity=lambda actor, barn, adapter, action, operation: shared_receipt_locator(
            actor_id=actor, barn_id=barn, action=action, original_request_id=operation)["_id"],
        common_version=commands.version)


def bind_command_operation(request, *, raw_data, addressed_owner_id, provider_id):
    """Consume P0's actual execute-only scope; raw_data is the ORIGINAL data.

    The source rows must supply the provider/addressed owner. No client-supplied
    actor, selected current barn or normalized DTO can replace the original raw
    fingerprint. This helper performs no authority check or database effect.
    """
    from core import editor_commands as commands
    return _bind_shared_scope(commands.command_operation(request), data=raw_data,
                              addressed_owner_id=addressed_owner_id, provider_id=provider_id)


def shared_operation_scope(operation):
    """Detached exact scope for the existing freeze/read helpers; never public."""
    if not isinstance(operation, OriginalOperation):
        raise approval.ContractError("The bound original operation is required.")
    envelope = json.loads(operation.envelope_json)
    scope = {"receipt_key": shared_receipt_locator(
        actor_id=operation.actor_id, barn_id=operation.original_barn_id,
        action=operation.action, original_request_id=operation.original_request_id),
        "fingerprint": operation.common_fingerprint, "context": envelope["context"],
        "base_version": envelope["base_version"]}
    if _bind_shared_scope(scope, data=envelope["data"],
                          addressed_owner_id=operation.addressed_owner_id,
                          provider_id=operation.provider_id) != operation:
        raise approval.ContractError("Original operation is not bound to the shared engine.")
    return scope


def decision_plan(reviewed):
    """Closed private payload for the existing shared operation_plan slot.

    It is a historical intent/source descriptor, not permission to execute,
    disclose or re-execute. proof_id is a deterministic internal plan reference,
    not a new collection, schema migration or independent command identity.
    """
    from core import editor_commands as commands
    if not isinstance(reviewed, ReviewedDecision):
        raise approval.ContractError("A structured reviewed decision is required.")
    scope = shared_operation_scope(reviewed.operation)
    approval._text(reviewed.contract_id)
    basis = json.loads(reviewed.structured_basis_json)
    if not isinstance(basis, dict) or not basis or approval._json(basis) != reviewed.structured_basis_json:
        raise approval.ContractError("Canonical structured source evidence is required.")
    if scope["base_version"] != reviewed_base_version(reviewed, common_version=commands.version):
        raise approval.ContractError("Original source-review token changed.")
    plan = {"schema_version": 1, "kind": PLAN_KIND, "receipt_id": reviewed.operation.key,
            "proof_id": "pcl01-plan:" + reviewed.operation.key,
            "operation": json.loads(approval._json(asdict(reviewed.operation))),
            "authority_contract": reviewed.contract_id, "source_basis": basis,
            "source_digest": reviewed.source_digest}
    if len(approval._json(plan).encode()) > 65536:
        raise approval.ContractError("Decision plan exceeds the shared storage bound.")
    return plan


def decode_decision_plan(snapshot, *, scope):
    """Validate a private shared plan; return historical data, not ProofAccess.

    In particular this parser neither observes an A row nor mints an
    original_operation binding for DecisionAdapter.verify_original.
    """
    from core import editor_commands as commands
    if not isinstance(snapshot, dict) or set(snapshot) != {"plan", "digest"}:
        raise approval.ContractError("The complete shared plan snapshot is required.")
    plan = snapshot["plan"]
    fields = {"schema_version", "kind", "receipt_id", "proof_id", "operation",
              "authority_contract", "source_basis", "source_digest"}
    if (not isinstance(plan, dict) or set(plan) != fields
            or type(plan["schema_version"]) is not int or plan["schema_version"] != 1
            or plan["kind"] != PLAN_KIND or snapshot["digest"] != commands.version(plan)):
        raise approval.ContractError("Malformed or changed private Provider plan.")
    descriptor = copy.deepcopy(plan["operation"])
    if (not isinstance(descriptor, dict) or set(descriptor) != set(OriginalOperation.__dataclass_fields__)
            or not isinstance(descriptor["horse_ids"], list)):
        raise approval.ContractError("A canonical original descriptor is required.")
    descriptor["horse_ids"] = tuple(descriptor["horse_ids"])
    operation = OriginalOperation(**descriptor)
    if shared_operation_scope(operation) != scope:
        raise approval.ContractError("Plan belongs to another original shared scope.")
    reviewed = ReviewedDecision(operation, plan["authority_contract"], approval._json(plan["source_basis"]))
    if decision_plan(reviewed) != plan:
        raise approval.ContractError("Private plan and original source binding disagree.")
    return reviewed


async def freeze_command_decision_plan(db, *, request, reviewed):
    """New execute callback only: acknowledge the existing immutable plan slot.

    This does not publish the domain outcome. No retry is added. Any failure
    after calling the shared writer is unknown; retain K/O/R. A restored plan
    or a prior pending claim is never authority to call the domain publisher.
    """
    from core import editor_commands as commands
    scope = commands.command_operation(request)
    if scope != shared_operation_scope(reviewed.operation):
        raise approval.ContractError("Execute scope differs from the reviewed original.")
    plan = decision_plan(reviewed)
    try:
        snapshot = await commands.freeze_operation_plan(db, **scope, candidate_plan=plan)
        return decode_decision_plan(snapshot, scope=scope)
    except Exception:
        raise approval.OutcomeUnknown("Original plan publication is unconfirmed; retain the operation.") from None


async def read_historical_decision_plan(db, *, scope):
    """Private preflight lookup only. Care's default reads with session=None.

    Do NOT use this for same-transaction proof/read authorization, a public
    receipt, or re-execution. Protected consumers use the same-session read
    and physical guard below; A observations cannot be forged from this DTO.
    """
    from core import editor_commands as commands
    snapshot = await commands.read_operation_plan(db, **scope)
    return decode_decision_plan(snapshot, scope=scope)


class OriginalOperationObservation:
    """Opaque same-attempt read provenance, never permission or an A Binding.

    Only registry membership authenticates this handle. The closed public
    constructor is convenience, not a security boundary against Python code.
    It contains no transferable data and cannot be copied or serialized.
    """
    __slots__ = ("__weakref__",)

    def __new__(cls):
        raise approval.ContractError("Original-operation observations must be read in this attempt.")

    def __copy__(self):
        raise approval.ContractError("Original-operation observations cannot be copied.")

    def __deepcopy__(self, memo):
        raise approval.ContractError("Original-operation observations cannot be copied.")

    def __reduce_ex__(self, protocol):
        raise approval.ContractError("Original-operation observations cannot be serialized.")


@dataclass(frozen=True)
class _OriginalReadAttempt:
    view: object
    database: object
    client: object
    session: object
    native_session: object
    server_session: object
    transaction_id: int


@dataclass(frozen=True)
class _OriginalReadRecord:
    attempt: _OriginalReadAttempt
    physical_id: str
    scope_json: str
    snapshot_json: str
    claim_state: str
    reviewed_json: str


# Values never reference their weak-key token. No database/schema store or
# registration API is introduced, and A's private observation registry is never
# touched. A token's lifetime ends with its attempt or explicit discard.
_ORIGINAL_READS = WeakKeyDictionary()


def _original_read_attempt(view):
    from bson.int64 import Int64
    _active_view(view)
    db, session = view._db, view._session
    client = getattr(db, "client", None)
    if client is None or getattr(session, "client", None) is not client:
        raise approval.ContractError("The original read must use its database's active session.")
    native = getattr(session, "delegate", session)
    server = getattr(native, "_server_session", None)
    transaction_id = getattr(server, "transaction_id", None)
    number_type = type(transaction_id)
    if server is None or (number_type is not int and number_type is not Int64) or transaction_id < 0:
        raise approval.ContractError("The original read's transaction attempt is unavailable.")
    return _OriginalReadAttempt(view, db, client, session, native, server, int(transaction_id))


def _require_original_attempt(view, attempt):
    current = _original_read_attempt(view)
    for field in ("view", "database", "client", "session", "native_session", "server_session"):
        if getattr(current, field) is not getattr(attempt, field):
            raise approval.ContractError("The original read's protected attempt changed.")
    if current.transaction_id != attempt.transaction_id:
        raise approval.ContractError("The original read cannot cross a transaction retry.")


def _record_original_operation(view, attempt, *, stored, snapshot, expected_scope, expected_fingerprint):
    """Private final phase after BOTH exact Care reads, never a caller codec.

    Success records read provenance only. It does not certify immutable storage,
    participants, a conditional write fence, authority, or domain completion.
    """
    _require_original_attempt(view, attempt)
    if (not isinstance(stored, dict) or set(stored) != {"scope", "state"}
            or stored["state"] not in {"pending", "completed"}):
        raise approval.ContractError("The exact original claim read is required.")
    scope_json = approval._json(stored["scope"])
    if scope_json != approval._json(expected_scope):
        raise approval.ContractError("The stored original operation changed.")
    if expected_fingerprint is not None and stored["scope"].get("fingerprint") != expected_fingerprint:
        raise approval.ContractError("The original raw fingerprint changed.")
    reviewed = decode_decision_plan(snapshot, scope=stored["scope"])
    # Care validates _id as the exact original string K in BOTH keyed reads.
    # Retain that native value; no synthetic id field or BSON stringification.
    physical_id = stored["scope"]["receipt_key"]["_id"]
    if type(physical_id) is not str or physical_id != reviewed.operation.key:
        raise approval.ContractError("The original physical claim key changed.")
    record = _OriginalReadRecord(attempt, physical_id, scope_json, approval._json(snapshot),
                                 stored["state"], approval._json(asdict(reviewed)))
    _require_original_attempt(view, attempt)
    token = object.__new__(OriginalOperationObservation)
    _ORIGINAL_READS[token] = record
    return token


async def observe_original_operation(view, *, scope, expected_fingerprint=None):
    """Read Care's actual original claim AND frozen winner in one attempt.

    Uses accepted read_operation_plan(..., session=...) from P0 12fad07. No
    historical/sessionless fallback exists. Recheck attempt identity across
    every await. These reads supply no physical-claim guard or permission;
    this unregistered helper does not alter any A/terminal/receipt evaluator.
    """
    from core import editor_commands as commands
    attempt = _original_read_attempt(view)
    if not isinstance(scope, dict) or set(scope) != {
            "receipt_key", "fingerprint", "context", "base_version"}:
        raise approval.ContractError("The exact original shared scope is required.")
    expected = copy.deepcopy(scope)
    if expected_fingerprint is not None and (
            not isinstance(expected_fingerprint, str)
            or not approval.re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint)
            or expected["fingerprint"] != expected_fingerprint):
        raise approval.ContractError("The original raw fingerprint does not match.")
    stored = await commands.read_domain_operation(
        attempt.database, locator=copy.deepcopy(expected["receipt_key"]),
        session=attempt.session, expected_fingerprint=expected_fingerprint)
    _require_original_attempt(view, attempt)
    if approval._json(stored["scope"]) != approval._json(expected):
        raise approval.ContractError("The stored original scope changed.")
    snapshot = await commands.read_operation_plan(attempt.database, **expected, session=attempt.session)
    _require_original_attempt(view, attempt)
    return _record_original_operation(view, attempt, stored=stored, snapshot=snapshot,
                                      expected_scope=expected, expected_fingerprint=expected_fingerprint)


def require_original_operation_observed(view, observation, reviewed):
    """Return detached internal evidence only for its authentic live attempt.

    Any invalid consumption discards the token; an ended/retried attempt cannot
    revive it. Detached data is not provenance, an A Binding, a guard, a client
    result or authority to execute/retry/send. Current disclosure stays separate.
    """
    if type(observation) is not OriginalOperationObservation:
        raise approval.ContractError("An authentic original-operation observation is required.")
    record = _ORIGINAL_READS.get(observation)
    if record is None:
        raise approval.ContractError("The original-operation observation is unavailable.")
    try:
        _require_original_attempt(view, record.attempt)
        if (not isinstance(reviewed, ReviewedDecision)
                or approval._json(asdict(reviewed)) != record.reviewed_json):
            raise approval.ContractError("The observed original descriptor/source changed.")
        # Authoritative data lives only in immutable strings in the registry.
        # Caller mutation of this detached copy cannot change the observation.
        return {"physical_id": record.physical_id, "scope": json.loads(record.scope_json),
                "snapshot": json.loads(record.snapshot_json), "claim_state": record.claim_state}
    except BaseException:
        _ORIGINAL_READS.pop(observation, None)
        raise


def discard_original_operation_observation(observation):
    """Drop internal read evidence without any database or other side effect."""
    if type(observation) is not OriginalOperationObservation or observation not in _ORIGINAL_READS:
        raise approval.ContractError("The original-operation observation is unavailable.")
    del _ORIGINAL_READS[observation]


class ReceiptAdapter(DecisionAdapter, Protocol):
    async def reviewed_from_original(self, view, *, scope, now) -> ReviewedDecision:
        """Load the exact protected plan in THIS attempt, with source binding.

        The storage/observation bridge must be supplied by the admitted shared
        custodian. read_historical_decision_plan(session=None) is NOT a valid
        implementation. No concrete adapter or readiness is installed here.
        verify_original still has to return observed original_operation row
        bindings for that same view; a digest or this returned DTO is not one.
        """
        ...


def make_receipt_handler(*, adapter: ReceiptAdapter, clock, _current_principal_context=None):
    """Produce Care's exact callback; do not register/mount it here.

    A concrete independently admitted ReceiptAdapter is required. The callback
    uses current read access, never the original actor's historical permission.
    It cannot publish a decision, send a notice, append audit, repair a claim,
    or use a missing proof to declare no effect. Shared finalization/release
    and participating writer contracts remain activation prerequisites.
    """
    approval._text(adapter.contract_id)
    if _current_principal_context is None and not callable(getattr(adapter, "reviewed_from_original", None)):
        raise approval.ContractError("The same-attempt protected original-plan reader is required.")

    async def receipt_handler(db, user, locator, *, expected_fingerprint=None):
        from core import editor_commands as commands
        if not isinstance(user, dict):
            raise approval.ContractError("An authenticated current reader is required.")
        reader_id = approval._text(user.get("id"))
        if (not isinstance(locator, dict) or locator.get("adapter") != ADAPTER
                or locator.get("action") not in ACTIONS):
            raise approval.ContractError("The exact Provider operation locator is required.")

        async def read(session):
            view, now = approval.ReadView(db, session), approval._utc(clock())
            _active_view(view)
            attempt = _original_read_attempt(view) if _current_principal_context is not None else None
            stored = await commands.read_domain_operation(
                db, locator=copy.deepcopy(locator), session=session,
                expected_fingerprint=expected_fingerprint)
            scope = stored["scope"]
            if _current_principal_context is None:
                reviewed = await adapter.reviewed_from_original(view, scope=copy.deepcopy(scope), now=now)
                active_adapter, guard = adapter, None
            else:
                _require_original_attempt(view, attempt)
                snapshot = await commands.read_operation_plan(db, **scope, session=session)
                _require_original_attempt(view, attempt)
                reviewed = decode_decision_plan(snapshot, scope=scope)
                context = await _current_principal_context(view, copy.deepcopy(user), now)
                _require_original_attempt(view, attempt)
                guard = _DecisionEvaluationGuard(reviewed, context)
                if context.actor_id != reader_id:
                    raise approval.ContractError("Current reader principal differs from authentication.")
                active_adapter = _GuardedPolicy(adapter, guard)
                await guard.before_proof_access(view, reader_id, reviewed.operation.request_id, now)
            if (not isinstance(reviewed, ReviewedDecision) or reviewed.contract_id != adapter.contract_id
                    or shared_operation_scope(reviewed.operation) != scope):
                raise approval.ContractError("The protected plan does not match the original operation.")
            # Parsing the plan is identity consistency only. The actual access
            # and original source observations happen below in this same view.
            decision_plan(reviewed)
            result = await _project_winner(view, active_adapter, reviewed, reader_id, now, fence=True, _guard=guard)
            state = {"committed": "completed", "conflict": "conflict", "unknown": "unknown"}[result["outcome"]]
            response = {"state": state}
            if result["receipt"] is not None:
                if not result["receipt"]:
                    raise approval.ContractError("No permitted business receipt fields are available.")
                response["result"] = result["receipt"]
            # Care strips this entire internal association before returning to
            # the caller. It is never merged into the allowed business result.
            return {"operation": scope, "response": response}

        try:
            return await approval._transaction(db, read)
        except Exception:
            raise approval.OutcomeUnknown("Current authorized receipt is unavailable; retain the operation.") from None

    return receipt_handler


def _active_view(view):
    if (not isinstance(view, approval.ReadView)
            or getattr(view._session, "in_transaction", None) is not True):
        raise approval.ContractError("An active consumer transaction is required.")


async def resolve_bound_principal(view, *, original, actor_id, barn_id):
    """Actual ID-W1 facts in this attempt; no authority or client projection.

    original must be the trusted server PrincipalContext. For a receipt reader
    use their independently validated CURRENT context, never the old actor's.
    For a mutation bind these expected IDs to the original command. Failure
    requires abort; a guard may already have been issued by Identity.
    This is an explicit orchestration phase, NOT an A/DecisionAdapter evaluator:
    those callbacks forbid writes, while Identity issues users-row guards.
    A now has an explicit orchestration hook; production readiness stays held.
    """
    from core import recovery_care_editors as identity
    _active_view(view)
    if (type(original) is not identity.PrincipalContext
            or original.actor_id != approval._text(actor_id)
            or original.barn_id != approval._text(barn_id)):
        raise approval.ContractError("The trusted principal context does not match its consumer.")
    result = await identity.resolve_canonical_principal(view._db, original=original, session=view._session)
    _active_view(view)
    return result


async def revalidate_bound_principal(view, *, principal):
    """Delegate ID-W1's exact db/session/attempt recheck, with no fallback."""
    from core import recovery_care_editors as identity
    _active_view(view)
    result = await identity.revalidate_canonical_principal(view._db, principal=principal, session=view._session)
    _active_view(view)
    return result


class GuardedDecisionAdapter(Protocol):
    """Read-only action/read policy consuming actual guarded principal facts.

    All callbacks must authorize their exact action/selected horses or current
    business-field disclosure independently. CanonicalPrincipal is NOT allow.
    Return ordinary A bindings; never fabricate an original_operation binding.
    No writes, external effects, clock reads or mutable request context here.
    """
    contract_id: str

    async def approval(self, view, intent, now, *, principal) -> approval.Authority: ...
    async def terminal(self, view, operation, now, *, principal) -> TerminalAuthority: ...
    async def read_access(self, view, reader_id, request_id, purpose, now, *, principal) -> ReadAccess: ...


@dataclass(frozen=True)
class _DecisionGuardRecord:
    observation: OriginalOperationObservation
    physical_guard: object
    principal: object


class _DecisionEvaluationGuard:
    """Per-invocation post-freeze orchestration; never a registered authority.

    No public witness constructor, readiness flag or registry installation.
    This object lives only for one publish/read invocation. Every view receives
    fresh Care/Identity evidence; permission callbacks only consume it.
    """
    def __init__(self, reviewed, context):
        from core import recovery_care_editors as identity
        if (not isinstance(reviewed, ReviewedDecision)
                or type(context) is not identity.PrincipalContext):
            raise approval.ContractError("A protected review and trusted current principal context are required.")
        decision_plan(reviewed)
        approval._text(context.actor_id)
        approval._text(context.barn_id)
        self.reviewed, self.context = reviewed, context
        self._records = {}

    def __copy__(self):
        raise approval.ContractError("Consumer guards cannot be copied.")

    def __deepcopy__(self, memo):
        raise approval.ContractError("Consumer guards cannot be copied.")

    def __reduce_ex__(self, protocol):
        raise approval.ContractError("Consumer guards cannot be serialized.")

    def _association(self, view, observation, physical_guard):
        from core import editor_commands as commands
        evidence = require_original_operation_observed(view, observation, self.reviewed)
        commands.require_domain_operation_guard(physical_guard, db=view._db,
            locator=evidence["scope"]["receipt_key"], expected_scope=evidence["scope"],
            expected_plan_digest=evidence["snapshot"]["digest"], session=view._session, view=view)
        return evidence

    async def _prepare(self, view, actor_id):
        from core import editor_commands as commands
        from core import recovery_care_editors as identity
        if actor_id != self.context.actor_id:
            raise approval.ContractError("The current principal differs from the requested evaluation.")
        self._records.pop(view, None)
        observation = None
        try:
            scope = shared_operation_scope(self.reviewed.operation)
            observation = await observe_original_operation(view, scope=scope,
                expected_fingerprint=self.reviewed.operation.common_fingerprint)
            evidence = require_original_operation_observed(view, observation, self.reviewed)
            witness = await commands.guard_domain_operation(view._db,
                locator=evidence["scope"]["receipt_key"], expected_scope=evidence["scope"],
                expected_plan_digest=evidence["snapshot"]["digest"], session=view._session, view=view)
            self._association(view, observation, witness)
            principal = await resolve_bound_principal(view, original=self.context,
                actor_id=actor_id, barn_id=self.context.barn_id)
            self._association(view, observation, witness)
            if type(principal) is not identity.CanonicalPrincipal:
                raise approval.ContractError("Identity did not return its actual canonical principal.")
            current = await revalidate_bound_principal(view, principal=principal)
            self._association(view, observation, witness)
            if (type(current) is not identity.CanonicalPrincipal
                    or type(current.physical_user_id) is not type(principal.physical_user_id)
                    or current.physical_user_id != principal.physical_user_id
                    or type(current.physical_membership_id) is not type(principal.physical_membership_id)
                    or current.physical_membership_id != principal.physical_membership_id):
                raise approval.ContractError("The principal's native physical identity changed.")
            self._records[view] = _DecisionGuardRecord(observation, witness, current)
            self.require(view, actor_id)
        except BaseException:
            self._records.pop(view, None)
            if observation is not None and observation in _ORIGINAL_READS:
                discard_original_operation_observation(observation)
            raise

    def require(self, view, actor_id):
        """Pure provenance checks; never writes inside a policy callback."""
        from core import account_memberships as memberships
        from core import recovery_care_editors as identity
        record = self._records.get(view)
        if record is None or actor_id != self.context.actor_id:
            raise approval.ContractError("This exact view has no prepared current-principal guard.")
        try:
            self._association(view, record.observation, record.physical_guard)
            principal = record.principal
            if (type(principal) is not identity.CanonicalPrincipal
                    or not identity._principal_same_context(principal.context, self.context)
                    or principal._attempt.db is not view._db
                    or principal._attempt.session is not view._session):
                raise approval.ContractError("Current principal evidence differs from this view.")
            # Identity's actual side-effect-free attempt/binding validator; its
            # resolving/revalidating write APIs run only above in orchestration.
            memberships._principal_check(principal._attempt)
            return principal
        except BaseException:
            self._records.pop(view, None)
            raise

    async def before_approval(self, view, intent, now):
        op = self.reviewed.operation
        if op.action != "approve" or intent != op.approval_intent():
            raise approval.ContractError("Approval guard differs from the frozen original intent.")
        await self.before_terminal(view, op, now)

    async def before_terminal(self, view, operation, now):
        if (operation != self.reviewed.operation or self.context.actor_id != operation.actor_id
                or self.context.barn_id != operation.original_barn_id):
            raise approval.ContractError("Mutation principal differs from the original operation.")
        await self._prepare(view, operation.actor_id)

    async def before_proof_access(self, view, reader_id, request_id, now):
        if request_id != self.reviewed.operation.request_id:
            raise approval.ContractError("Proof request differs from the protected original.")
        # The reader's current barn need not be the original actor's old barn.
        await self._prepare(view, reader_id)


class _SourceReviewGuard:
    """Identity-only orchestration; no original claim, plan or positive policy."""
    def __init__(self, operation, context):
        from core import recovery_care_editors as identity
        if (type(operation) is not OriginalOperation
                or type(context) is not identity.PrincipalContext
                or context.actor_id != operation.actor_id
                or context.barn_id != operation.original_barn_id):
            raise approval.ContractError("Source review requires the trusted original principal selection.")
        self.operation, self.context = operation, context
        self.handles = {}

    def discard(self, view, handle):
        from core import recovery_care_editors as identity
        if self.handles.get(view) is handle:
            self.handles.pop(view, None)
        identity.discard_principal_evaluation(handle)

    def close(self):
        for view, handle in tuple(self.handles.items()):
            self.discard(view, handle)

    async def prepare(self, view, operation):
        from core import recovery_care_editors as identity
        if operation != self.operation:
            raise approval.ContractError("Source review differs from the original operation.")
        _active_view(view)
        previous = self.handles.get(view)
        if previous is not None:
            self.discard(view, previous)
        handle = await identity.prepare_principal_evaluation(view._db,
            original=self.context, actor_id=operation.actor_id,
            barn_id=operation.original_barn_id, session=view._session, view=view)
        self.handles[view] = handle
        try:
            self.require(view, handle, operation.actor_id)
        except BaseException:
            self.discard(view, handle)
            raise

    async def before_approval(self, view, intent, now):
        if self.operation.action != "approve" or intent != self.operation.approval_intent():
            raise approval.ContractError("Source review differs from the approval intent.")
        await self.prepare(view, self.operation)

    def require(self, view, handle, actor):
        from core import recovery_care_editors as identity
        _active_view(view)
        if handle is None or self.handles.get(view) is not handle or actor != self.operation.actor_id:
            raise approval.ContractError("The exact source-review evaluation is unavailable.")
        return identity.require_principal_evaluation(handle, db=view._db, view=view,
            session=view._session, actor_id=actor, barn_id=self.operation.original_barn_id)


class _SourceReviewPolicy:
    """Pure consumption around a read-only callback; cleanup is local only."""
    def __init__(self, adapter, guard):
        self.adapter, self.guard = adapter, guard
        self.contract_id = approval._text(adapter.contract_id)

    async def _evaluate(self, method, view, subject, now):
        actor = subject.actor_id
        handle = self.guard.handles.get(view)
        try:
            principal = self.guard.require(view, handle, actor)
            result = await getattr(self.adapter, method)(view, subject, now, principal=principal)
            self.guard.require(view, handle, actor)
            if any(getattr(binding, "purpose", None) == "original_operation"
                   for binding in getattr(result, "bindings", ())):
                raise approval.ContractError("Source review cannot fabricate an original claim binding.")
            return result
        finally:
            if handle is not None:
                self.guard.discard(view, handle)

    async def approval(self, view, intent, now):
        return await self._evaluate("approval", view, intent, now)

    async def terminal(self, view, operation, now):
        return await self._evaluate("terminal", view, operation, now)


async def review_guarded_decision(db, *, adapter: GuardedDecisionAdapter, operation,
                                  principal_context, clock):
    """Strict pre-freeze source review with the actual Identity-only guard.

    principal_context is trusted server selection, never client original_scope.
    Legacy review_decision remains unmounted/unchanged by default. This entry
    has no guard=None fallback and creates no provisional review or claim.
    Policy independently authorizes action/selected horses; principal evidence
    alone is not permission. Failure/cancellation aborts the owned transaction.
    """
    guard = _SourceReviewGuard(operation, principal_context)
    try:
        return await review_decision(db, adapter=_SourceReviewPolicy(adapter, guard),
            operation=operation, clock=clock, _guard=guard)
    finally:
        guard.close()


class _GuardedPolicy:
    """Read-only facade; real storage preparations occur in the separate hook."""
    def __init__(self, adapter, guard):
        if type(guard) is not _DecisionEvaluationGuard or adapter.contract_id != guard.reviewed.contract_id:
            raise approval.ContractError("The exact configured consumer guard is required.")
        self.adapter, self.guard = adapter, guard
        self.contract_id = adapter.contract_id

    def _checked(self, view, actor, result):
        self.guard.require(view, actor)
        if any(getattr(binding, "purpose", None) == "original_operation"
               for binding in getattr(result, "bindings", ())):
            raise approval.ContractError("A native claim witness cannot be represented by an A binding.")
        return result

    async def approval(self, view, intent, now):
        principal = self.guard.require(view, intent.actor_id)
        result = await self.adapter.approval(view, intent, now, principal=principal)
        return self._checked(view, intent.actor_id, result)

    async def terminal(self, view, operation, now):
        principal = self.guard.require(view, operation.actor_id)
        result = await self.adapter.terminal(view, operation, now, principal=principal)
        return self._checked(view, operation.actor_id, result)

    async def read_access(self, view, reader_id, request_id, purpose, now):
        if request_id != self.guard.reviewed.operation.request_id:
            raise approval.ContractError("Read request differs from the guarded original.")
        principal = self.guard.require(view, reader_id)
        result = await self.adapter.read_access(view, reader_id, request_id, purpose, now, principal=principal)
        return self._checked(view, reader_id, result)


async def _original_bindings(view, adapter, reviewed, now, guard):
    if guard is None:
        return _verify_bindings(view, await adapter.verify_original(
            view, reviewed.operation, reviewed.source_digest, now))
    if type(guard) is not _DecisionEvaluationGuard or guard.reviewed != reviewed:
        raise approval.ContractError("Original association requires the exact configured guard.")
    guard.require(view, guard.context.actor_id)
    # Ordinary authority/read bindings retain A's fences. The native shared
    # claim is separately fenced by Care, never inserted into A's registry.
    return ()


async def publish_guarded_decision(db, *, adapter: GuardedDecisionAdapter, reviewed,
                                   principal_context, common_version, clock, _trace=None):
    """Strict new execute consumer after acknowledged original plan freeze.

    Trusted PrincipalContext and read-only policy are mandatory. No guard=None
    option or fallback. Source review remains before claim creation/freeze; it
    needs separately bound Identity-only orchestration, not a provisional plan.
    """
    guard = _DecisionEvaluationGuard(reviewed, principal_context)
    if (principal_context.actor_id != reviewed.operation.actor_id
            or principal_context.barn_id != reviewed.operation.original_barn_id):
        raise approval.ContractError("Mutation requires the original principal selection.")
    return await publish_decision(db, adapter=_GuardedPolicy(adapter, guard), reviewed=reviewed,
        common_version=common_version, clock=clock, _guard=guard, _trace=_trace)


async def read_guarded_decision(db, *, adapter: GuardedDecisionAdapter, reviewed,
                                reader_id, principal_context, clock):
    """Independent current reader plus protected original; never effect replay."""
    if getattr(principal_context, "actor_id", None) != reader_id:
        raise approval.ContractError("Current reader differs from its trusted principal context.")
    guard = _DecisionEvaluationGuard(reviewed, principal_context)
    return await read_decision(db, adapter=_GuardedPolicy(adapter, guard), reviewed=reviewed,
        reader_id=reader_id, clock=clock, _guard=guard)


def make_guarded_receipt_handler(*, adapter: GuardedDecisionAdapter, current_principal_context, clock):
    """Use Care's existing receipt callback with mandatory guarded resolution.

    current_principal_context(view, authenticated_user, now) is a trusted
    read-only server resolver for the CURRENT selection, never a client payload
    or inference from the original actor. It supplies no action/read permission.
    """
    if not callable(current_principal_context):
        raise approval.ContractError("A trusted current-principal context resolver is required.")
    return make_receipt_handler(adapter=adapter, clock=clock,
                                _current_principal_context=current_principal_context)


class _DecisionInvocation:
    """Private lifetime handle, NOT an attestation of arbitrary Python calls."""
    __slots__ = ("__weakref__",)

    def __new__(cls):
        raise approval.ContractError("Only the controlled execute closure creates a trace.")

    def __copy__(self):
        raise approval.ContractError("Invocation handles cannot be copied.")

    def __deepcopy__(self, memo):
        raise approval.ContractError("Invocation handles cannot be copied.")

    def __reduce_ex__(self, protocol):
        raise approval.ContractError("Invocation handles cannot be serialized.")


# Registry membership prevents detached/copied handles from becoming evidence.
# Trusted in-process Python can introspect private objects: the accepted Care
# call graph, NOT this registry or request.state, establishes the entry premise.
_DECISION_INVOCATIONS = WeakKeyDictionary()


def _private_execute_arguments(scope, user, context, base_version, request_id):
    """Pure consistency check of retained callback arguments, not permission."""
    from core import editor_commands as commands
    if type(user) is not dict or type(user.get("id")) is not str:
        raise approval.ContractError("The configured callback requires its authenticated caller ID.")
    if type(context) is dict:
        context_value = context
    elif type(context) is commands.Context:
        context_value = context.model_dump()
    else:
        raise approval.ContractError("The configured callback context is unavailable.")
    if (user["id"] != scope["receipt_key"]["actor_id"] or scope["context"] != context_value
            or scope["base_version"] != base_version or scope["receipt_key"]["request_id"] != request_id):
        raise approval.ContractError("Caller or execute arguments differ from their original scope.")
    return approval._json({"actor_id": user["id"], "context": context_value,
                           "base_version": base_version, "request_id": request_id})


def _trace_require(trace, reviewed=None):
    from core import editor_commands as commands
    record = _DECISION_INVOCATIONS.get(trace) if type(trace) is _DecisionInvocation else None
    if record is None or record["phase"] not in {"open", "acknowledged"}:
        raise approval.ContractError("This private invocation is unavailable or already consumed.")
    if (reviewed is not None and reviewed != record["reviewed"]
            or approval._json(commands.command_operation(record["request"])) != record["scope_json"]
            or approval._json(decision_plan(record["reviewed"])) != record["plan_json"]
            or _private_execute_arguments(json.loads(record["scope_json"]), *record["arguments"])
                != record["arguments_json"]):
        _DECISION_INVOCATIONS.pop(trace, None)
        raise approval.ContractError("The private invocation's original scope or plan changed.")
    return record


def _trace_attempt(trace, view, reviewed, guard):
    record = _trace_require(trace, reviewed)
    if record["phase"] != "open" or type(guard) is not _DecisionEvaluationGuard or guard.reviewed != reviewed:
        raise approval.ContractError("A trace observation requires its active guarded publication.")
    guard.require(view, reviewed.operation.actor_id)
    current = _original_read_attempt(view)
    # Each view has its own guards. This tuple associates private bookkeeping
    # only; it is never substituted for an A observation or a shared witness.
    native = (current.database, current.client, current.session, current.native_session,
              current.server_session, current.transaction_id)
    prior = record["attempt"]
    if prior is None or any(left is not right for left, right in zip(prior[:5], native[:5])) or prior[5] != native[5]:
        record.update(attempt=native, absence_count=0, physical=None, written=None, winner=None)
    return record


def _same_physical(left, right):
    return type(left) is type(right) and left == right


def _trace_absence(trace, view, reviewed, guard, observation):
    record = _trace_attempt(trace, view, reviewed, guard)
    row = view.require_observed(observation)
    if (observation.collection != approval.REQUESTS or observation.row_id != reviewed.operation.request_id
            or not {approval.PROOF, TERMINAL_PROOF, "status"} <= set(observation.fields)
            or row.get("status") != "pending" or approval.PROOF in row or TERMINAL_PROOF in row):
        raise approval.ContractError("Fresh publication requires an observed pending request without either proof.")
    if record["absence_count"] and not _same_physical(record["physical"], row["_id"]):
        raise approval.ContractError("The publication's physical request changed.")
    record["physical"] = copy.deepcopy(row["_id"])
    record["absence_count"] += 1


def _trace_terminal_write(trace, view, reviewed, guard, row, proof, result):
    record = _trace_attempt(trace, view, reviewed, guard)
    if (reviewed.operation.action not in {"decline", "cancel"} or result.acknowledged is not True
            or result.matched_count != 1 or result.modified_count != 1 or record["absence_count"] != 1
            or not _same_physical(record["physical"], row["_id"])):
        raise approval.ContractError("The private terminal transition is not acknowledged in this attempt.")
    record["written"] = approval._json(proof)


def _trace_winner(trace, view, reviewed, guard, observation, proof, result):
    record = _trace_attempt(trace, view, reviewed, guard)
    row = view.require_observed(observation)
    # A prior winner still gets a matching private projection but never the
    # absent/new-write phases of this native attempt.
    proof_json = approval._json(proof)
    eligible = result["outcome"] == "committed" and _same_physical(record["physical"], row["_id"])
    if reviewed.operation.action == "approve":
        eligible = eligible and record["absence_count"] == 2
    else:
        eligible = (eligible and reviewed.operation.action == "decline"
                    and record["absence_count"] == 1 and record["written"] == proof_json)
    record["winner"] = {"proof_json": proof_json, "physical": copy.deepcopy(row["_id"]),
                        "result_json": approval._json(result), "eligible": bool(eligible)}


def _trace_acknowledge(trace, reviewed, result, *, approval_result=None):
    record = _trace_require(trace, reviewed)
    winner = record["winner"]
    if (record["phase"] != "open" or winner is None or record["attempt"] is None
            or winner["result_json"] != approval._json(result)):
        raise approval.OutcomeUnknown("The final publication result has no matching private lineage.")
    proof = json.loads(winner["proof_json"])
    if reviewed.operation.action == "approve":
        # A intentionally returns only this minimal internal projection. The
        # full proof/physical key comes from the validated final private hook,
        # joined here under A's pinned no-effects-after-projection sequence.
        expected = {"outcome": result["outcome"], "proof": {"request_id": reviewed.operation.request_id}}
        if approval_result != expected:
            raise approval.OutcomeUnknown("The final A projection differs from its private winner.")
    if proof["request_id"] != reviewed.operation.request_id:
        raise approval.OutcomeUnknown("The final proof belongs to another domain request.")
    # Never revalidate an ended view or infer commit from native state. This
    # function is called only after the owning transaction await returned.
    record.update(phase="acknowledged", attempt=None, physical=None, written=None,
                  absence_count=0)


def _consume_decision_invocation(trace, result):
    """Internal one-use decision freshness only; never permission or a DTO.

    The unregistered execute closure consumes/discards this value. There is no
    notice continuation, exposed token, external callback or delivery claim.
    """
    record = _trace_require(trace)
    if record["phase"] != "acknowledged" or record["winner"]["result_json"] != approval._json(result):
        raise approval.ContractError("The acknowledged invocation result changed.")
    fresh = record["winner"]["eligible"]
    record["phase"] = "consumed"
    record["winner"] = None
    return fresh


def make_private_decision_execute(*, db, adapter, prepare, clock):
    """Build an UNREGISTERED Care execute callback with no notice effects.

    `prepare(parsed, request, user, context, base_version, request_id)` is a
    trusted server-only source resolver returning (ReviewedDecision,
    PrincipalContext). It must preserve the submitted original source/plan and
    authenticate the principal; it is not a client-deserialized allow value.
    The accepted Care call graph supplies fresh callback entry. Request scope
    checks below are consistency checks, NOT proof against arbitrary fabricated
    direct invocations of this closure. No shared-owned attestation exists.
    """
    if not callable(prepare) or not callable(clock):
        raise approval.ContractError("Configured server preparation and clock are required.")
    active = {}

    async def execute(parsed, request, user, context, base_version, request_id):
        from core import editor_commands as commands
        key, trace = id(request), None
        if key in active:
            raise approval.ContractError("This request already has an active private invocation.")
        active[key] = request
        try:
            scope = commands.command_operation(request)
            arguments = (user, context, base_version, request_id)
            arguments_json = _private_execute_arguments(scope, *arguments)
            scope_json = approval._json(scope)
            prepared = await prepare(parsed, request, user, context, base_version, request_id)
            if type(prepared) is not tuple or len(prepared) != 2 or type(prepared[0]) is not ReviewedDecision:
                raise approval.ContractError("The configured source resolver did not return the exact decision pair.")
            reviewed, principal_context = prepared
            if (approval._json(commands.command_operation(request)) != scope_json
                    or _private_execute_arguments(json.loads(scope_json), *arguments) != arguments_json
                    or approval._json(shared_operation_scope(reviewed.operation)) != scope_json):
                raise approval.ContractError("Prepared decision differs from the original callback.")
            plan_json = approval._json(decision_plan(reviewed))
            trace = object.__new__(_DecisionInvocation)
            _DECISION_INVOCATIONS[trace] = dict(request=request, reviewed=reviewed, scope_json=scope_json,
                plan_json=plan_json, arguments=arguments, arguments_json=arguments_json,
                phase="open", attempt=None, absence_count=0, physical=None,
                written=None, winner=None)
            frozen = await freeze_command_decision_plan(db, request=request, reviewed=reviewed)
            _trace_require(trace, reviewed)
            if frozen != reviewed:
                raise approval.ContractError("The frozen original decision changed.")
            result = await publish_guarded_decision(db, adapter=adapter, reviewed=reviewed,
                principal_context=principal_context, common_version=commands.version, clock=clock, _trace=trace)
            _consume_decision_invocation(trace, result)
            return result
        finally:
            if trace is not None:
                _DECISION_INVOCATIONS.pop(trace, None)
            if active.get(key) is request:
                active.pop(key)

    return execute


def selected_ownership_candidates(operation, *, horses, owner_rows, identity_principals):
    """Use HLC's actual alias mapper for EVERY selected horse; never allow.

    All rows are trusted source input, not client fields. Return held variants
    intact. This helper neither certifies query completeness/transfer fences nor
    equates the candidate principal with guardian or material-permission scope.
    """
    from core import horse_ownership_transfers as ownership
    if not isinstance(operation, OriginalOperation) or operation.action != "approve":
        raise approval.ContractError("Selected ownership evidence belongs to an approval.")
    if not isinstance(horses, (list, tuple)) or len(horses) != len(operation.horse_ids):
        raise approval.ContractError("Every selected horse must have exactly one source row.")
    rows = {}
    for horse in horses:
        if not isinstance(horse, dict) or horse.get("id") not in operation.horse_ids or horse["id"] in rows:
            raise approval.ContractError("Selected horse source is missing or ambiguous.")
        rows[horse["id"]] = horse
    return tuple((horse_id, ownership.resolve_owner_witness(
        rows[horse_id], rows[horse_id].get("barn_id"), owner_rows, identity_principals))
        for horse_id in operation.horse_ids)


def notice_key(operation: OriginalOperation):
    """Stable projection identity, never a dispatch authorization."""
    if operation.action == "cancel":
        return None
    event = "provider_client_request." + ("approved" if operation.action == "approve" else "declined")
    return "pcl-notice:" + approval._digest(approval._json([
        "pcl01-notice-v1", operation.request_id, "provider_client." + operation.action,
        operation.key, event, operation.provider_id, "inbox"]))


@dataclass(frozen=True)
class InboxAdmission:
    """Server-only, current transaction evidence; no constructor grants rights.

    The admitted notice evaluator must populate this from the protected original
    projection, fresh command admission and CURRENT disclosure/recipient facts.
    There is no concrete evaluator or route consumer in this dormant slice.
    Caller owns the one-shot transaction and its acknowledged commit. A domain
    committed/reconciled result alone is insufficient to construct this object.
    """
    operation: OriginalOperation
    view: approval.ReadView
    projection_json: str
    accepted_sources: tuple[str, ...]
    bindings: tuple[approval.Binding, ...]
    checked_at: datetime
    effective_from: str | None = None
    effective_until: str | None = None


async def write_stable_inbox(db, *, admission: InboxAdmission, projection):
    """Insert once under a caller-owned transaction; never retry or claim commit.

    This storage acknowledgement must NOT become admitted_local until the host
    confirms this exact transaction committed. An exception or missing/false
    acknowledgement is admission_unknown. There is no legacy/fresh-UUID fallback.
    """
    if not isinstance(admission, InboxAdmission):
        raise approval.ContractError("Current structured inbox admission is required.")
    op, view = admission.operation, admission.view
    if op.action == "cancel":
        return {"state": "not_requested"}
    if (not isinstance(view, approval.ReadView) or view._db is not db
            or getattr(view._session, "in_transaction", None) is not True):
        raise approval.ContractError("Inbox admission must share its authority transaction.")
    approval._sources(admission.accepted_sources)
    approval._bounds(admission.effective_from, admission.effective_until, admission.checked_at)
    fields = {"user_id", "event_id", "event_type", "category", "title", "summary", "task_id",
              "subject_horse_ids", "occurred_at", "created_at"}
    if (not isinstance(projection, dict) or set(projection) != fields
            or projection["task_id"] is not None or projection["subject_horse_ids"] != []):
        raise approval.ContractError("A closed local business notice projection is required.")
    for field in fields - {"task_id", "subject_horse_ids"}:
        if not isinstance(projection[field], str) or len(projection[field]) > 4096:
            raise approval.ContractError("Malformed local business notice value.")
    approval._time(projection["occurred_at"])
    approval._time(projection["created_at"])
    expected_event = "provider_client_request." + ("approved" if op.action == "approve" else "declined")
    if (projection.get("user_id") != op.provider_id or projection.get("event_id") != op.request_id
            or projection.get("event_type") != expected_event
            or approval._json(projection) != admission.projection_json):
        raise approval.ContractError("The original authorized notice projection changed.")
    bound = approval._bindings(view, admission.bindings, {
        "recipient": ("users", op.provider_id), "request": (approval.REQUESTS, op.request_id)})
    if not {"original_operation", "notice_projection", "fresh_admission"} <= set(bound):
        raise approval.ContractError("Protected original projection and fresh admission are required.")
    key = notice_key(op)
    try:
        existing = await db.notifications.find_one({"_id": key}, session=view._session)
        if existing is not None:
            if any(existing.get(field) != value for field, value in projection.items()):
                return {"state": "conflict"}
            approval._text(existing.get("id"))
        await approval._fence(view, admission.bindings)
        if getattr(view._session, "in_transaction", None) is not True:
            raise approval.ContractError("The notice authority transaction ended.")
        if existing is None:
            # Identity is deterministic but opaque; no proof/guardian/command
            # metadata becomes a normal notifications API field.
            public_id = "pcl_" + approval._digest(key)[:32]
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            result = await in_app_notices.insert_one(db, 
                {"_id": key, "id": public_id, **copy.deepcopy(projection), "read_at": None},
                session=view._session)
            if getattr(result, "acknowledged", None) is not True:
                return {"state": "admission_unknown"}
        else:
            public_id = existing["id"]
        return {"state": "admission_unknown", "write_acknowledged": True,
                "commit_required": True, "notification_id": public_id}
    except Exception:
        # The caller must resolve/abort its transaction; no second insert, lookup
        # retry, key change or notification rewrite is attempted here.
        return {"state": "admission_unknown"}
