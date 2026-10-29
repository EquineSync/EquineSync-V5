"""Unmounted provider approval publication mechanics (PCL01-A).

There is deliberately NO production authority adapter or caller here. A trusted,
server-constructed adapter must supply the accepted action-specific authority,
selected-horse consent and separately authorized proof projection. This module
does not interpret ownership aliases, age, guardian links, roles or paid plans.
Adapters may only read the supplied session-bound view: no external effects.

The original reviewed structured basis is retained across transaction retries.
Positive authority rows are conditionally written, even for reused grants or an
already-present viewer. Missing/uncertain authority never produces a grant.
All exceptions after publication starts are conservatively outcome-unknown;
absence of proof does not certify an abort or authorize automatic resubmission.
Source/proof reads may issue explicitly configured mechanical storage guards.
They perform no domain action and are not dispatch-time permission checks.
Legacy terminal writers must be integrated separately before this can be wired.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Protocol

from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

REQUESTS = "provider_client_requests"
GRANTS = "horse_access_grants"
FENCE = "pcl01_decision_revision"
PROOF = "pcl01_approval_proof"
ACTION = "provider_client.approve"
READ_ACTION = "provider_client.proof.read"
PROOF_FIELDS = frozenset({
    "version", "action", "operation_id", "request_id", "actor_id",
    "addressed_owner_id", "provider_id", "horse_ids", "intent_digest",
    "source_digest", "authority_contract", "authority_sources",
    "decision_checked_at", "grants",
})
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class ContractError(ValueError):
    """Incomplete, unavailable or inconsistent authority; never affirmative."""


class OutcomeUnknown(RuntimeError):
    """Keep the original operation. Reconcile; do not automatically resubmit."""


def _text(value):
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ContractError("An exact non-empty identifier is required.")
    return value


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ContractError("An aware authority time is required.")
    return value.astimezone(timezone.utc)


def _time(value):
    if not isinstance(value, str):
        raise ContractError("An explicit effective bound is required.")
    try:
        return _utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (ValueError, TypeError):
        raise ContractError("Invalid effective bound.") from None


def _encode(value):
    if isinstance(value, datetime):
        return {"__pcl_datetime__": _utc(value).isoformat()}
    raise ContractError("Authority evidence must have a canonical value.")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=_encode)


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _bounds(start, end, now):
    now = _utc(now)
    if start is not None and now < _time(start):
        raise ContractError("Authority is not effective yet.")
    if end is not None and now >= _time(end):
        raise ContractError("Authority is no longer effective.")


@dataclass(frozen=True)
class Intent:
    operation_id: str
    actor_id: str
    request_id: str
    addressed_owner_id: str
    provider_id: str
    horse_ids: tuple[str, ...]

    def __post_init__(self):
        for field in ("operation_id", "actor_id", "request_id",
                      "addressed_owner_id", "provider_id"):
            _text(getattr(self, field))
        if not isinstance(self.horse_ids, tuple) or not self.horse_ids:
            raise ContractError("Explicit selected horses are required.")
        object.__setattr__(self, "horse_ids", tuple(sorted({_text(h) for h in self.horse_ids})))

    @property
    def fingerprint(self):
        return _digest(_json({"action": ACTION, **asdict(self)}))


@dataclass(frozen=True)
class Observation:
    collection: str
    row_id: str
    fields: tuple[str, ...]
    values_json: str
    missing: tuple[str, ...]

    @property
    def values(self):
        return json.loads(self.values_json)


@dataclass(frozen=True)
class Binding:
    purpose: str
    row: Observation


@dataclass(frozen=True)
class GrantPlan:
    horse_id: str
    reuse_id: str | None = None
    # For a new grant the accepted adapter supplies canonical static terms.
    # Generated identity/time/history fields are supplied by publication only.
    terms_json: str | None = None


@dataclass(frozen=True)
class Authority:
    action: str
    actor_id: str
    request_id: str
    addressed_owner_id: str
    provider_id: str
    horse_ids: tuple[str, ...]
    accepted_sources: tuple[str, ...]
    bindings: tuple[Binding, ...]
    grants: tuple[GrantPlan, ...]
    effective_from: str | None = None
    effective_until: str | None = None


@dataclass(frozen=True)
class ProofAccess:
    action: str
    reader_id: str
    request_id: str
    accepted_sources: tuple[str, ...]
    bindings: tuple[Binding, ...]
    fields: frozenset[str]
    effective_from: str | None = None
    effective_until: str | None = None


class AuthorityAdapter(Protocol):
    """Trusted server dependency, never constructed from a client payload.

    The contract owner must admit its source references, relevant projections,
    positive authority rows and grant terms before production use. A Boolean,
    cached permission or caller digest cannot satisfy either method. No external
    effects, writes, clock reads or mutable request context in either evaluator.
    """
    contract_id: str

    async def approval(self, view: ReadView, intent: Intent, now: datetime) -> Authority: ...

    async def proof_access(self, view: ReadView, reader_id: str,
                           request_id: str, now: datetime) -> ProofAccess: ...


class EvaluationGuard(Protocol):
    """Separate trusted orchestration, never authority or a client dependency.

    Run only admitted mechanical storage guards in this view's transaction.
    No nested transaction, commit, external effect, clock read or mutable request
    context is permitted. Recreate/revalidate evidence for each call and attempt;
    do not modify the view's observation registry. Guard revisions must stay out
    of the immutable authority basis. Failures must propagate, never be replaced
    with a permissive result. Return values supply no authority or proof access.

    Legacy callers may omit this hook. A concrete consumer that requires guarded
    evidence must require its configured guard, never use the legacy fallback.
    """
    async def before_approval(self, view: ReadView, intent: Intent, now: datetime) -> None: ...

    async def before_proof_access(self, view: ReadView, reader_id: str,
                                  request_id: str, now: datetime) -> None: ...


class ReadView:
    """Only observed, uniquely addressed rows can become conditional fences.

    An adapter must include every field on which its decision depends. The core
    cannot discover omitted domain rules; admission of that adapter remains B.
    The per-row counter is mechanical. Cross-writer compatibility is not claimed.
    """
    def __init__(self, db, session):
        self._db, self._session = db, session
        self._records = {}

    async def observe(self, collection, row_id, fields):
        if not isinstance(collection, str) or not _NAME.fullmatch(collection):
            raise ContractError("An explicit collection is required.")
        _text(row_id)
        fields = tuple(sorted(set(fields)))
        if not fields or any(not isinstance(f, str) or not _NAME.fullmatch(f)
                             or f == FENCE for f in fields):
            raise ContractError("Explicit relevant source fields are required.")
        projection = {f: 1 for f in fields}
        projection.update({"_id": 1, "id": 1, FENCE: 1})
        rows = await self._db[collection].find(
            {"id": row_id}, projection, session=self._session).to_list(length=2)
        if len(rows) != 1 or "_id" not in rows[0]:
            raise ContractError("Authority row is missing or ambiguous.")
        row = rows[0]
        if row.get("id") != row_id:
            raise ContractError("Authority row identity changed.")
        version = row.get(FENCE, 0)
        if type(version) is not int or version < 0:
            raise ContractError("Authority fence version is unavailable.")
        values = {f: row[f] for f in fields if f in row}
        observation = Observation(collection, row_id, fields, _json(values),
                                  tuple(f for f in fields if f not in row))
        self._records[id(observation)] = (observation, copy.deepcopy(row))
        return observation

    def require_observed(self, observation):
        record = self._records.get(id(observation))
        if record is None or record[0] is not observation:
            raise ContractError("Authority must be read in this transaction.")
        return record[1]


@dataclass(frozen=True)
class ReviewedApproval:
    intent: Intent
    contract_id: str
    structured_basis_json: str

    @property
    def source_digest(self):
        return _digest(self.structured_basis_json)


def _bindings(view, bindings, required):
    if not isinstance(bindings, tuple) or not bindings:
        raise ContractError("Explicit authority row bindings are required.")
    result = {}
    for binding in bindings:
        if not isinstance(binding, Binding) or binding.purpose in result:
            raise ContractError("Ambiguous authority binding.")
        _text(binding.purpose)
        view.require_observed(binding.row)
        result[binding.purpose] = binding.row
    for purpose, identity in required.items():
        row = result.get(purpose)
        if row is None or (row.collection, row.row_id) != identity:
            raise ContractError("Required authority row is not bound.")
    return result


def _sources(sources):
    if not isinstance(sources, tuple) or not sources:
        raise ContractError("Accepted action-specific source references are required.")
    for source in sources:
        _text(source)


def _require_fields(row, names):
    if not set(names).issubset(row.fields):
        raise ContractError("Required source fields were not observed.")
    return row.values


def _authority(view, intent, authority, now):
    if not isinstance(authority, Authority):
        raise ContractError("A structured authority evaluation is required.")
    for field in ("actor_id", "request_id", "addressed_owner_id", "provider_id", "horse_ids"):
        if getattr(authority, field) != getattr(intent, field):
            raise ContractError("Authority scope does not match the original intent.")
    if authority.action != ACTION:
        raise ContractError("Authority is for another action.")
    _sources(authority.accepted_sources)
    _bounds(authority.effective_from, authority.effective_until, now)
    required = {"actor": ("users", intent.actor_id),
                "provider": ("users", intent.provider_id),
                "request": (REQUESTS, intent.request_id)}
    required.update({"horse:" + h: ("horses", h) for h in intent.horse_ids})
    if not isinstance(authority.grants, tuple) or len(authority.grants) != len(intent.horse_ids):
        raise ContractError("One exact grant plan per selected horse is required.")
    if tuple(p.horse_id for p in authority.grants) != intent.horse_ids:
        raise ContractError("Grant plans must follow the exact selected scope.")
    for plan in authority.grants:
        if not isinstance(plan, GrantPlan):
            raise ContractError("Invalid grant plan.")
        if plan.reuse_id is not None:
            _text(plan.reuse_id)
            if plan.terms_json is not None:
                raise ContractError("Reused grant terms cannot be replaced.")
            required["grant:" + plan.reuse_id] = (GRANTS, plan.reuse_id)
        elif plan.terms_json is None:
            raise ContractError("Explicit accepted grant terms are required.")
    bound = _bindings(view, authority.bindings, required)
    request = _require_fields(bound["request"], {
        "owner_user_id", "provider_user_id", "status", "expires_at", PROOF})
    if (request.get("owner_user_id") != intent.addressed_owner_id
            or request.get("provider_user_id") != intent.provider_id
            or request.get("status") != "pending" or request.get(PROOF) is not None):
        raise ContractError("The addressed pending request changed.")
    # Preserve request expiry strictly AFTER the deadline, unlike grant expiry.
    if request.get("expires_at") is not None and _utc(now) > _time(request["expires_at"]):
        raise ContractError("The request expired.")
    for plan in authority.grants:
        if plan.reuse_id is not None:
            grant = _require_fields(bound["grant:" + plan.reuse_id], {
                "horse_id", "grantee_user_id", "grant_type", "category", "status",
                "starts_at", "ends_at", "redactions", "scope", "history"})
        else:
            grant = json.loads(plan.terms_json)
            if not isinstance(grant, dict) or any(k in grant for k in (
                    "_id", "id", "history", "starts_at", "created_at", "updated_at", "activated_at", FENCE)):
                raise ContractError("Generated grant metadata is reserved.")
            # No defaults for grantor identity, role, terms or retention policy.
            if not {"granted_by_user_id", "granted_by_role", "scope", "redactions",
                    "ends_at", "retained_after_revocation"}.issubset(grant):
                raise ContractError("Accepted canonical grant terms are incomplete.")
        if (grant.get("horse_id") != plan.horse_id
                or grant.get("grantee_user_id") != intent.provider_id
                or grant.get("grant_type") != "ledger_view"
                or grant.get("category") != "provider" or grant.get("status") != "active"):
            raise ContractError("Grant plan does not match this publication.")
        _bounds(grant.get("starts_at"), grant.get("ends_at"), now)
    return bound


def _basis(authority):
    # The full reviewed structure, including observed fields and absent fields,
    # is retained. A digest is only its stable comparison/index representation.
    data = asdict(authority)
    data["bindings"] = sorted(data["bindings"], key=lambda b: b["purpose"])
    return _json(data)


async def _fence(view, bindings):
    seen = set()
    for binding in sorted(bindings, key=lambda b: (b.row.collection, b.row.row_id, b.purpose)):
        observation = binding.row
        key = (observation.collection, observation.row_id)
        if key in seen:
            continue
        seen.add(key)
        row = view.require_observed(observation)
        predicates = [{"_id": row["_id"]}]
        for field in (*observation.fields, FENCE):
            predicates.append({field: {"$eq": row[field]}} if field in row
                              else {field: {"$exists": False}})
        result = await view._db[observation.collection].update_one(
            {"$and": predicates}, {"$inc": {FENCE: 1}}, session=view._session)
        if result.matched_count != 1 or result.modified_count != 1:
            raise ContractError("Authority changed at its conditional write fence.")


async def _transaction(db, callback):
    # No transaction-unsupported sequential fallback. No application imports.
    async def run():
        async with await db.client.start_session() as session:
            return await session.with_transaction(
                callback, read_concern=ReadConcern("snapshot"),
                write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    return await asyncio.wait_for(run(), timeout=30)


async def read_approval_source(db, *, adapter: AuthorityAdapter, intent: Intent, clock,
                               guard: EvaluationGuard | None = None):
    """Server-only review; optional storage guards, no domain effects.

    Never accept the returned review or either dependency from a client.
    """
    contract_id = _text(adapter.contract_id)

    async def read(session):
        view = ReadView(db, session)
        now = _utc(clock())
        if guard is not None:
            await guard.before_approval(view, intent, now)
        authority = await adapter.approval(view, intent, now)
        _authority(view, intent, authority, now)
        return ReviewedApproval(intent, contract_id, _basis(authority))

    return await _transaction(db, read)


async def _proof_projection(view, adapter, reader_id, request_id, now, proof, *, fence=False,
                            guard: EvaluationGuard | None = None):
    if guard is not None:
        await guard.before_proof_access(view, reader_id, request_id, now)
    access = await adapter.proof_access(view, reader_id, request_id, now)
    if (not isinstance(access, ProofAccess) or access.action != READ_ACTION
            or access.reader_id != reader_id or access.request_id != request_id):
        raise ContractError("Current action-specific proof access is required.")
    _sources(access.accepted_sources)
    _bounds(access.effective_from, access.effective_until, now)
    _bindings(view, access.bindings, {"reader": ("users", reader_id),
                                    "request": (REQUESTS, request_id)})
    if not isinstance(access.fields, frozenset) or not access.fields or not access.fields <= PROOF_FIELDS:
        raise ContractError("An explicit bounded proof projection is required.")
    if fence:
        await _fence(view, access.bindings)
    return None if proof is None else {k: copy.deepcopy(proof[k]) for k in access.fields if k in proof}


def _new_grant(plan, intent, now):
    document = json.loads(plan.terms_json)
    stamp = now.isoformat()
    document.update({
        "id": "pca_" + _digest(intent.fingerprint + ":" + plan.horse_id)[:32],
        "starts_at": stamp, "created_at": stamp, "updated_at": stamp,
        "activated_at": stamp,
        "history": [{"event": "granted", "at": stamp,
                     "actor_user_id": document["granted_by_user_id"],
                     "granted_by_role": document["granted_by_role"],
                     "category": document["category"], "status": document["status"],
                     "redactions": document["redactions"], "ends_at": document["ends_at"]}],
    })
    return document


def _validate_proof(proof, request_id):
    if (not isinstance(proof, dict) or not PROOF_FIELDS.issubset(proof)
            or type(proof["version"]) is not int or proof["version"] != 1
            or proof["action"] != ACTION or proof["request_id"] != request_id):
        raise ContractError("Complete canonical approval proof is required.")
    original = Intent(proof["operation_id"], proof["actor_id"], proof["request_id"],
                      proof["addressed_owner_id"], proof["provider_id"], tuple(proof["horse_ids"]))
    if (list(original.horse_ids) != proof["horse_ids"]
            or original.fingerprint != proof["intent_digest"]
            or not isinstance(proof["source_digest"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", proof["source_digest"])):
        raise ContractError("Approval proof identity is inconsistent.")
    _text(proof["authority_contract"])
    sources = proof["authority_sources"]
    if not isinstance(sources, list):
        raise ContractError("Approval proof requires the canonical source-reference list.")
    _sources(tuple(sources))
    _time(proof["decision_checked_at"])
    effects = proof["grants"]
    if not isinstance(effects, list) or len(effects) != len(original.horse_ids):
        raise ContractError("Approval proof has an incomplete effect set.")
    if tuple(e["horse_id"] for e in effects) != original.horse_ids:
        raise ContractError("Approval proof effects do not match selected horses.")
    for effect in effects:
        _text(effect["grant_id"])
        if type(effect["created"]) is not bool:
            raise ContractError("Approval proof has no exact effect provenance.")
    if len({e["grant_id"] for e in effects}) != len(effects):
        raise ContractError("Approval proof effects are ambiguous.")


async def publish_owner_approval(db, *, adapter: AuthorityAdapter,
                                 reviewed: ReviewedApproval, clock,
                                 guard: EvaluationGuard | None = None):
    """Only admitted server callers may bind adapter/reviewed/clock.

    A result is returned only after the driver confirms commit. Any failure
    after entry remains unknown; it is not a receipt's proven-no-effect code.
    """
    if not isinstance(reviewed, ReviewedApproval) or _text(adapter.contract_id) != reviewed.contract_id:
        raise ContractError("The original reviewed authority contract is required.")
    intent = reviewed.intent

    async def publish(session):
        view = ReadView(db, session)
        request_row = await view.observe(REQUESTS, intent.request_id, (PROOF, "status"))
        existing = request_row.values.get(PROOF)
        if existing is not None:
            projection = await _proof_projection(view, adapter, intent.actor_id, intent.request_id,
                                                 _utc(clock()), existing, guard=guard)
            _validate_proof(existing, intent.request_id)
            if (existing.get("intent_digest") != intent.fingerprint
                    or existing.get("source_digest") != reviewed.source_digest
                    or existing.get("authority_contract") != reviewed.contract_id):
                return {"outcome": "conflict", "proof": projection}
            return {"outcome": "committed", "proof": projection}

        now = _utc(clock())
        if guard is not None:
            await guard.before_approval(view, intent, now)
        authority = await adapter.approval(view, intent, now)
        _authority(view, intent, authority, now)
        if _basis(authority) != reviewed.structured_basis_json:
            raise ContractError("The reviewed source changed; retain the original operation.")
        await _fence(view, authority.bindings)

        # A new view forces all evidence to be re-read, including the final time
        # gate. The original reviewed basis never changes on a driver retry.
        final_view = ReadView(db, session)
        checked_at = _utc(clock())
        if guard is not None:
            await guard.before_approval(final_view, intent, checked_at)
        current = await adapter.approval(final_view, intent, checked_at)
        final_bindings = _authority(final_view, intent, current, checked_at)
        if _basis(current) != reviewed.structured_basis_json:
            raise ContractError("Authority changed before publication.")
        effects = []
        for plan in current.grants:
            if plan.reuse_id is None:
                grant = _new_grant(plan, intent, checked_at)
                await db[GRANTS].insert_one(grant, session=session)
                grant_id = grant["id"]
            else:
                grant_id = plan.reuse_id
            # Always fence the horse above; this can legitimately be a no-op.
            horse_row = final_view.require_observed(final_bindings["horse:" + plan.horse_id])
            result = await db["horses"].update_one(
                {"_id": horse_row["_id"]}, {"$addToSet": {"ledger_viewer_user_ids": intent.provider_id}},
                session=session)
            if result.matched_count != 1:
                raise ContractError("Selected horse disappeared.")
            effects.append({"horse_id": plan.horse_id, "grant_id": grant_id,
                            "created": plan.reuse_id is None})
        proof = {"version": 1, "action": ACTION, **asdict(intent),
                 "horse_ids": list(intent.horse_ids), "intent_digest": intent.fingerprint,
                 "source_digest": reviewed.source_digest, "authority_contract": reviewed.contract_id,
                 "authority_sources": list(current.accepted_sources),
                 "decision_checked_at": checked_at.isoformat(), "grants": effects}
        request_row = final_view.require_observed(final_bindings["request"])
        result = await db[REQUESTS].update_one(
            {"_id": request_row["_id"], "status": "pending", PROOF: {"$exists": False}},
            {"$set": {"status": "approved", "horse_ids": list(intent.horse_ids),
                      "grant_ids": [e["grant_id"] for e in effects],
                      "decided_at": checked_at.isoformat(), "updated_at": checked_at.isoformat(),
                      PROOF: proof}}, session=session)
        if result.matched_count != 1:
            raise ContractError("Another terminal writer won.")
        projection = await _proof_projection(ReadView(db, session), adapter, intent.actor_id,
                                             intent.request_id, _utc(clock()), proof, fence=True, guard=guard)
        return {"outcome": "committed", "proof": projection}

    try:
        return await _transaction(db, publish)
    except Exception:
        raise OutcomeUnknown("Publication is not confirmed. Preserve this operation and reconcile its proof.") from None


async def read_approval_proof(db, *, adapter: AuthorityAdapter, reader_id: str,
                              intent: Intent, clock, guard: EvaluationGuard | None = None):
    """Authorized projection with optional storage guards; no domain repair."""
    _text(adapter.contract_id)
    _text(reader_id)

    async def read(session):
        view = ReadView(db, session)
        row = await view.observe(REQUESTS, intent.request_id, (PROOF, "status"))
        proof = row.values.get(PROOF)
        projection = await _proof_projection(view, adapter, reader_id, intent.request_id,
                                             _utc(clock()), proof, guard=guard)
        if proof is None:
            return {"outcome": "unknown", "proof": None}
        _validate_proof(proof, intent.request_id)
        matching = (proof.get("intent_digest") == intent.fingerprint
                    and proof.get("authority_contract") == adapter.contract_id)
        return {"outcome": "committed" if matching else "conflict", "proof": projection}

    try:
        return await _transaction(db, read)
    except Exception:
        raise OutcomeUnknown("Current authorized proof could not be read; no outcome is inferred.") from None
