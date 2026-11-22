"""Dormant HLC ownership write planning and transaction mechanics.

Nothing in this module certifies authority. Production entry points remain
closed until Identity, P0 receipts, source/link/range and proof-read bindings
are integrated. The private kernel is deliberately not called by any route.
Synthetic kernel tests establish mechanics, not Mongo isolation or permission.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re

from bson import ObjectId
from bson.int64 import Int64
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

ADAPTER = "horse_ownership_completion"
PLAN_SCHEMA = "hlc-ownership-plan:v1"
MAX_PLAN_BYTES = 65536
_HEX = re.compile(r"^[0-9a-f]{64}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_OWNER_NAMES = ("owner_id", "primary_owner_id", "owner_user_id",
                "secondary_owner_ids", "owner_user_ids")
_HORSE_FIELDS = ("id", "barn_id", *_OWNER_NAMES, "ownership_effect_epoch",
                 "ownership_transfer_last_id", "ownership_transfer_last_at",
                 "updated_at", "transfer_state", "pending_owner_id")
_TRANSFER_FIELDS = ("id", "horse_id", "source_barn_id", "destination_barn_id",
                    "from_owner_user_id", "to_owner_user_id", "status",
                    "requires_barn_approval", "categories", "policy_version",
                    "updated_at", "ownership_source_witness", "ownership_effect_proof")


class OwnershipHeld(ValueError):
    """Validation/integration hold; never a certificate of transaction abort."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class OwnershipOutcomeUnknown(RuntimeError):
    """The original operation must be retained; absence is not no effect."""


@dataclass(frozen=True)
class OwnershipWritePlan:
    """Immutable data, NOT an execution certificate or committed result."""
    json_text: str
    digest: str

    def document(self):
        return json.loads(self.json_text)


@dataclass(frozen=True)
class _StagedEffect:
    operation_id: str
    proof_id: str
    # This reference is internal. Staged rows do not prove commit or read access.


@dataclass(frozen=True)
class _CommittedEffect:
    operation_id: str
    proof_id: str
    # Still not a public receipt: current ProofAccess is required for disclosure.


def _json(value):
    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise OwnershipHeld("invalid_plan_json") from exc
    if len(text.encode()) > MAX_PLAN_BYTES:
        raise OwnershipHeld("plan_budget_exceeded")
    return text


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _token(value):
    if type(value) is not str or not value.strip() or len(value) > 256:
        raise OwnershipHeld("invalid_reference")
    return value


def _physical(value):
    if isinstance(value, ObjectId):
        return {"kind": "object_id", "value": str(value)}
    if type(value) is str:
        return {"kind": "string", "value": _token(value)}
    raise OwnershipHeld("physical_key_unbound")


def _physical_value(value):
    if type(value) is not dict or set(value) != {"kind", "value"}:
        raise OwnershipHeld("invalid_physical_key")
    token = _token(value["value"])
    if value["kind"] == "string":
        return token
    if value["kind"] == "object_id" and ObjectId.is_valid(token):
        return ObjectId(token)
    raise OwnershipHeld("invalid_physical_key")


def _bson_type(value):
    if value is None:
        return "null"
    if type(value) is bool:
        return "bool"
    if type(value) is str:
        return "string"
    if isinstance(value, Int64):
        return "long"
    if type(value) is int:
        if not -(2 ** 63) <= value < 2 ** 63:
            raise OwnershipHeld("unsupported_bson_integer")
        return "int" if -(2 ** 31) <= value < 2 ** 31 else "long"
    if type(value) is float:
        return "double"
    if type(value) is list:
        return "array"
    if type(value) is dict:
        return "object"
    raise OwnershipHeld("unsupported_preimage_type")


def _observe(row, fields):
    if type(row) is not dict or "_id" not in row:
        raise OwnershipHeld("physical_row_required")
    fields = {key: {"present": key in row,
                   **({"value": row[key], "bson_type": _bson_type(row[key])} if key in row else {})}
              for key in fields}
    return json.loads(_json({"physical_id": _physical(row["_id"]), "fields": fields}))


def _filter(observation):
    # Aggregation equality is exact array equality, unlike field-query $eq,
    # which can match a scalar against an element of an array. $type here is
    # the aggregation expression (not the array-traversing query operator).
    terms = [{"_id": {"$eq": _physical_value(observation["physical_id"])}}]
    for key, field in observation["fields"].items():
        terms.append({key: {"$exists": field["present"]}})
        if field["present"]:
            terms.append({"$expr": {"$and": [
                {"$eq": [{"$type": "$" + key}, field["bson_type"]]},
                {"$eq": ["$" + key, {"$literal": field["value"]}]},
            ]}})
    return {"$and": terms}


def _single_source(horse, source):
    source = _token(source)
    seen = False
    for name in _OWNER_NAMES:
        if name not in horse:
            continue
        value = horse[name]
        if name in ("secondary_owner_ids", "owner_user_ids"):
            if type(value) is not list or len(value) > 512:
                raise OwnershipHeld("invalid_owner_alias")
            values = value
        else:
            values = [value]
        for item in values:
            if _token(item) != source:
                raise OwnershipHeld("owner_interest_unresolved")
            seen = True
    if not seen:
        raise OwnershipHeld("source_owner_missing")


def compile_ownership_plan(*, receipt_key, fingerprint, context, base_version,
                           horse, source_owner_id, target_owner_id, recorded_at,
                           transfer=None, archive_snapshot=None, reason="",
                           effective_date=None):
    """Compile a bounded write plan from observed rows; grant no permission.

    Callers must eventually supply certified Identity/source evidence and freeze
    this plan through editor_commands. No production caller exists yet. Linked
    owner records and cross-barn effect sets remain explicit integration holds.
    """
    if type(receipt_key) is not dict or set(receipt_key) != {
            "_id", "actor_id", "barn_id", "adapter", "action", "request_id"}:
        raise OwnershipHeld("invalid_operation_identity")
    key = dict(receipt_key)
    if (key["adapter"] != ADAPTER or type(key["action"]) is not str
            or key["action"] not in {"accept", "complete"}):
        raise OwnershipHeld("invalid_operation_identity")
    for name in ("actor_id", "barn_id"):
        _token(key[name])
    if type(key["request_id"]) is not str or not _REQUEST_ID.fullmatch(key["request_id"]):
        raise OwnershipHeld("invalid_operation_identity")
    if key["_id"] != _digest({name: value for name, value in key.items() if name != "_id"}):
        raise OwnershipHeld("operation_identity_mismatch")
    if type(fingerprint) is not str or not _HEX.fullmatch(fingerprint):
        raise OwnershipHeld("invalid_fingerprint")
    if type(base_version) is not str or not _HEX.fullmatch(base_version):
        raise OwnershipHeld("source_review_required")
    if type(context) is not dict or set(context) != {
            "adapter", "subject_id", "record_id", "source_version"}:
        raise OwnershipHeld("invalid_context")
    if type(horse) is not dict:
        raise OwnershipHeld("invalid_horse")
    if context["adapter"] != ADAPTER or context["subject_id"] != horse.get("id"):
        raise OwnershipHeld("subject_mismatch")
    _token(context["source_version"])
    if len(context["source_version"]) > 128:
        raise OwnershipHeld("invalid_context")
    _token(horse.get("id"))
    _token(horse.get("barn_id"))
    _single_source(horse, source_owner_id)
    target = _token(target_owner_id)
    if target == source_owner_id:
        raise OwnershipHeld("unchanged_owner")
    epoch = horse.get("ownership_effect_epoch", 0)
    if type(epoch) not in (int, Int64) or not 0 <= epoch < (2 ** 63 - 1):
        raise OwnershipHeld("invalid_ownership_epoch")
    if type(recorded_at) is not str:
        raise OwnershipHeld("invalid_record_time")
    try:
        instant = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
        if instant.utcoffset() is None:
            raise ValueError("timezone required")
    except ValueError as exc:
        raise OwnershipHeld("invalid_record_time") from exc
    if type(reason) is not str or len(reason) > 2000:
        raise OwnershipHeld("invalid_reason")
    if effective_date is not None and (type(effective_date) is not str or len(effective_date) > 128):
        raise OwnershipHeld("invalid_effective_date")

    before = _observe(horse, _HORSE_FIELDS)
    transfer_before = None
    if key["action"] == "accept":
        if type(transfer) is not dict or context["record_id"] != transfer.get("id"):
            raise OwnershipHeld("transfer_mismatch")
        if transfer.get("horse_id") != horse["id"] or transfer.get("source_barn_id") != horse["barn_id"]:
            raise OwnershipHeld("transfer_source_changed")
        if transfer.get("to_owner_user_id") != target or key["actor_id"] != target:
            raise OwnershipHeld("recipient_mismatch")
        if transfer.get("from_owner_user_id") != source_owner_id:
            raise OwnershipHeld("legacy_source_unresolved")
        if transfer.get("status") not in {"pending_acceptance", "barn_approved"}:
            raise OwnershipHeld("transfer_ineligible")
        approval = transfer.get("requires_barn_approval", False)
        if type(approval) is not bool or (approval and transfer["status"] != "barn_approved"):
            raise OwnershipHeld("barn_approval_required")
        if transfer.get("destination_barn_id") not in (None, "", horse["barn_id"]):
            raise OwnershipHeld("cross_barn_range_unbound")
        # An old row's owner equality cannot establish a non-ABA source review.
        expected_witness = {"schema_version": 1, "horse": before}
        if _json(transfer.get("ownership_source_witness")) != _json(expected_witness):
            raise OwnershipHeld("source_witness_unbound_or_changed")
        if "ownership_effect_proof" in transfer:
            raise OwnershipHeld("effect_already_recorded")
        if type(archive_snapshot) is not dict:
            raise OwnershipHeld("snapshot_binding_required")
        categories = transfer.get("categories")
        if type(categories) is not list or not categories or any(
                type(item) is not str or item not in {"identity_public", "ownership_record", "care_summary", "health_documents"}
                for item in categories):
            raise OwnershipHeld("invalid_transfer_categories")
        _token(transfer.get("policy_version"))
        transfer_before = _observe(transfer, _TRANSFER_FIELDS)
        transfer_id = _token(transfer["id"])
    else:
        if transfer is not None or archive_snapshot is not None:
            raise OwnershipHeld("unexpected_controlled_transfer")
        if key["barn_id"] != horse["barn_id"]:
            raise OwnershipHeld("management_scope_changed")
        if context["record_id"] != "new":
            raise OwnershipHeld("invalid_management_context")
        transfer_id = "htc_" + key["_id"]

    after = {"owner_id": target, "primary_owner_id": target, "owner_user_id": target,
             "secondary_owner_ids": [], "owner_user_ids": [target],
             "ownership_effect_epoch": epoch + 1,
             "ownership_transfer_last_id": transfer_id, "ownership_transfer_last_at": recorded_at}
    if key["action"] == "complete":
        after.update(transfer_state="completed", pending_owner_id=None, updated_at=recorded_at)
    payload = {
        "schema_version": 1, "hlc_schema": PLAN_SCHEMA, "receipt_id": key["_id"],
        "proof_id": "htp_" + key["_id"], "receipt_key": key, "fingerprint": fingerprint,
        "context": context, "base_version": base_version, "horse": before,
        "transfer": transfer_before, "transfer_id": transfer_id,
        "source_owner_id": source_owner_id, "target_owner_id": target,
        "recorded_at": recorded_at, "horse_after": after,
        "archive_snapshot": archive_snapshot, "reason": reason, "effective_date": effective_date,
    }
    encoded = _json(payload)
    return OwnershipWritePlan(encoded, hashlib.sha256(encoded.encode()).hexdigest())


def _restore_row(observation):
    row = {name: Int64(value["value"]) if value["bson_type"] == "long" else value["value"]
           for name, value in observation["fields"].items() if value["present"]}
    row["_id"] = _physical_value(observation["physical_id"])
    return row


def _validated_plan(plan):
    if (type(plan) is not OwnershipWritePlan or type(plan.json_text) is not str
            or type(plan.digest) is not str or not _HEX.fullmatch(plan.digest)
            or hashlib.sha256(plan.json_text.encode()).hexdigest() != plan.digest):
        raise OwnershipHeld("plan_digest_mismatch")
    if len(plan.json_text.encode()) > MAX_PLAN_BYTES:
        raise OwnershipHeld("plan_budget_exceeded")
    try:
        doc = plan.document()
        rebuilt = compile_ownership_plan(
            receipt_key=doc["receipt_key"], fingerprint=doc["fingerprint"], context=doc["context"],
            base_version=doc["base_version"], horse=_restore_row(doc["horse"]),
            source_owner_id=doc["source_owner_id"], target_owner_id=doc["target_owner_id"],
            recorded_at=doc["recorded_at"], transfer=_restore_row(doc["transfer"]) if doc["transfer"] else None,
            archive_snapshot=doc["archive_snapshot"], reason=doc["reason"], effective_date=doc["effective_date"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise OwnershipHeld("invalid_frozen_plan") from exc
    if rebuilt != plan:
        raise OwnershipHeld("plan_schema_mismatch")
    return doc


def _proof(doc, digest):
    return {"schema_version": 1, "operation_id": doc["receipt_id"], "proof_id": doc["proof_id"],
            "plan_digest": digest, "fingerprint": doc["fingerprint"],
            "effect": "ownership", "effect_state": "committed",
            "recorded_at": doc["recorded_at"], "horse_before": doc["horse"],
            "horse_after": doc["horse_after"], "source_owner_id": doc["source_owner_id"],
            "target_owner_id": doc["target_owner_id"], "transfer_id": doc["transfer_id"],
            "case_closure": "unverified", "downstream_reconciliation": "unverified",
            "audit_intent": {"operation_id": doc["receipt_id"], "state": "not_attempted"}}


async def _matched(collection, query, changes, session):
    result = await collection.update_one(query, {"$set": changes}, session=session)
    if not result.acknowledged or result.matched_count != 1:
        raise OwnershipHeld("source_write_not_matched")


async def _insert(collection, document, session):
    result = await collection.insert_one(document, session=session)
    if not result.acknowledged or result.inserted_id != document["_id"]:
        raise OwnershipOutcomeUnknown("insert_not_acknowledged")


async def _apply_plan_in_session(db, *, session, plan):
    """Private mechanics only: caller must own current authority + transaction.

    There are NO production callers. Returning means staged, not committed.
    Snapshot-policy/uniqueness/read permission are not certified by this kernel.
    No audit, provider, notification or other outside effect is called here.
    """
    if session is None or getattr(session, "in_transaction", False) is not True:
        raise OwnershipHeld("explicit_session_required")
    doc = _validated_plan(plan)
    before = _restore_row(doc["horse"])
    # These exact reads distinguish mismatch before our first write. The CAS
    # still protects against a changed snapshot; reads alone are not locks.
    observed_horse = await db.horses.find_one(_filter(doc["horse"]), session=session)
    if (not observed_horse or _json(_observe(observed_horse, _HORSE_FIELDS)) != _json(doc["horse"])):
        raise OwnershipHeld("horse_source_changed")
    if doc["transfer"]:
        observed_request = await db.horse_transfer_requests.find_one(_filter(doc["transfer"]), session=session)
        if (not observed_request or _json(_observe(observed_request, _TRANSFER_FIELDS)) != _json(doc["transfer"])):
            raise OwnershipHeld("request_source_changed")
    # Read the previous instruction inside the transaction. The ownership plan and its receipts carry no private care text.
    from core import emergency_vet_record
    changes = {**doc["horse_after"], **await emergency_vet_record.transfer_updates_for(
        db, observed_horse, doc["target_owner_id"], doc["transfer_id"], doc["recorded_at"], session=session)}
    removed = observed_horse.get("removed_custodian_user_ids") or []
    if doc["target_owner_id"] in removed:   # FD-27: the owner removed them, and now they are the owner. Outside the frozen plan.
        changes = {**changes, "removed_custodian_user_ids": [uid for uid in removed if uid != doc["target_owner_id"]]}
    await _matched(db.horses, _filter(doc["horse"]), changes, session)
    proof = _proof(doc, plan.digest)
    if doc["transfer"]:
        request = _restore_row(doc["transfer"])
        archive_id = "hta_" + doc["receipt_id"]
        await _insert(db.horse_transfer_archives, {
            "_id": archive_id, "id": archive_id, "transfer_id": doc["transfer_id"],
            "horse_id": before["id"], "policy_version": request["policy_version"],
            "created_at": doc["recorded_at"], "snapshot": doc["archive_snapshot"]}, session)
        await _matched(db.horse_transfer_requests, _filter(doc["transfer"]), {
            "status": "accepted", "accepted_at": doc["recorded_at"], "updated_at": doc["recorded_at"],
            "acceptance_reason_provided": bool(doc["reason"]), "archive_id": archive_id,
            "ownership_effect_proof": proof}, session)
    else:
        # PRECONDITION FOR MOUNTING (the lead, 16 Nov 2026): neither row this module writes carries from_owner_people,
        # the people behind the owner fields at the moment of transfer, which the live accept paths and the management
        # route (routes/horses.py) record and the before-sale fence (F5a) reads by plain membership. Rows without it
        # read as fenced (fail closed), so before this adapter is mounted, both branches must record it as they do.
        history = {"_id": doc["transfer_id"], "id": doc["transfer_id"],
                   "horse_id": before["id"], "barn_id": before["barn_id"],
                   "from_owner_id": before.get("owner_id"), "to_owner_id": doc["target_owner_id"],
                   "reason": doc["reason"], "effective_date": doc["effective_date"], "status": "completed",
                   "created_at": doc["recorded_at"], "created_by_user_id": doc["receipt_key"]["actor_id"],
                   "ownership_effect_proof": proof}
        await _insert(db.horse_transfers, history, session)
        # Preserve the legacy event's public transfer payload without copying a
        # private ownership proof into lifecycle-event read surfaces.
        event_payload = {key: value for key, value in history.items()
                         if key not in {"_id", "ownership_effect_proof"}}
        event_id = "hle_" + doc["receipt_id"]
        await _insert(db.horse_lifecycle_events, {
            "_id": event_id, "id": event_id, "horse_id": before["id"], "barn_id": before["barn_id"],
            "actor_user_id": doc["receipt_key"]["actor_id"], "created_at": doc["recorded_at"],
            "event_type": "horse.transfer_completed", "payload": event_payload}, session)
    return _StagedEffect(doc["receipt_id"], doc["proof_id"])


async def _run_initial_transaction(db, *, plan):
    """Dormant native mechanics, never an outside retry/reconciliation API.

    No current authority binding or production caller exists. Future integration
    must evaluate real authority freshly inside each callback attempt. Do not
    mount this helper directly or mistake tests of it for that missing contract.
    """
    _validated_plan(plan)

    async def run():
        async with await db.client.start_session() as session:
            async def callback(current_session):
                return await _apply_plan_in_session(db, session=current_session, plan=plan)
            return await session.with_transaction(
                callback, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                max_commit_time_ms=10000)
    try:
        staged = await asyncio.wait_for(run(), timeout=30)
    except asyncio.CancelledError:
        raise  # Cancellation supplies no no-effect proof; caller retains operation.
    except Exception as exc:
        raise OwnershipOutcomeUnknown("retain_original_operation") from exc
    if type(staged) is not _StagedEffect:
        raise OwnershipOutcomeUnknown("missing_transaction_result")
    return _CommittedEffect(staged.operation_id, staged.proof_id)


# These adapters bind concrete shared APIs, not permission. Imports are local so
# an uncomposed candidate can still validate/map data without importing app/db.
# G3 composes Care P0 and Identity; no compatibility fallback is allowed.
def validate_ownership_command(action, data, context, base_version):
    """Closed request data; preserve original raw P0 fingerprint separately."""
    if action not in ("accept", "complete") or type(data) is not dict:
        raise OwnershipHeld("invalid_ownership_command")
    if (type(context) is not dict or set(context) != {
            "adapter", "subject_id", "record_id", "source_version"}
            or context.get("adapter") != ADAPTER):
        raise OwnershipHeld("invalid_context")
    for name in ("subject_id", "record_id", "source_version"):
        _token(context[name])
    if len(context["source_version"]) > 128:
        raise OwnershipHeld("invalid_context")
    if type(base_version) is not str or not _HEX.fullmatch(base_version):
        raise OwnershipHeld("source_review_required")
    allowed = {"reason"} if action == "accept" else {"to_owner_id", "reason", "effective_date"}
    if set(data) - allowed:
        raise OwnershipHeld("invalid_ownership_command")
    reason = data.get("reason", "")
    if type(reason) is not str or len(reason) > 2000:
        raise OwnershipHeld("invalid_reason")
    if action == "complete":
        if not {"to_owner_id", "reason"} <= set(data) or context["record_id"] != "new":
            raise OwnershipHeld("invalid_management_context")
        _token(data["to_owner_id"])
        effective = data.get("effective_date")
        if effective is not None and (type(effective) is not str or len(effective) > 128):
            raise OwnershipHeld("invalid_effective_date")
    elif context["record_id"] == "new":
        raise OwnershipHeld("transfer_mismatch")
    return json.loads(_json(data))


def _validated_operation(operation, *, action=None):
    from core.editor_commands import domain_receipt_locator
    if type(operation) is not dict or set(operation) != {
            "receipt_key", "fingerprint", "context", "base_version"}:
        raise OwnershipHeld("invalid_operation_scope")
    key = operation["receipt_key"]
    if type(key) is not dict or set(key) != {
            "_id", "actor_id", "barn_id", "adapter", "action", "request_id"}:
        raise OwnershipHeld("invalid_operation_identity")
    if (key["adapter"] != ADAPTER or key["action"] not in ("accept", "complete")
            or (action is not None and key["action"] != action)
            or type(key["request_id"]) is not str or not _REQUEST_ID.fullmatch(key["request_id"])):
        raise OwnershipHeld("invalid_operation_identity")
    for field in ("actor_id", "barn_id"):
        _token(key[field])
    expected = domain_receipt_locator(original_scope={k: key[k] for k in ("actor_id", "barn_id")},
                                      adapter=ADAPTER, action=key["action"], request_id=key["request_id"])
    if key != expected:
        raise OwnershipHeld("operation_identity_mismatch")
    if type(operation["fingerprint"]) is not str or not _HEX.fullmatch(operation["fingerprint"]):
        raise OwnershipHeld("invalid_fingerprint")
    # Validate context/base without inventing a new source view or action input.
    probe = {} if key["action"] == "accept" else {"to_owner_id": "shape-only", "reason": ""}
    validate_ownership_command(key["action"], probe, operation["context"], operation["base_version"])
    return json.loads(_json(operation))


def ownership_command_operation(request, *, action, context, base_version, request_id):
    """Consume P0's bound original scope; never re-fingerprint a parsed DTO."""
    from core.editor_commands import command_operation
    operation = _validated_operation(command_operation(request), action=action)
    if (operation["context"] != context or operation["base_version"] != base_version
            or operation["receipt_key"]["request_id"] != request_id):
        raise OwnershipHeld("original_operation_changed")
    return operation


async def _freeze_ownership_operation(db, *, operation, plan):
    """Private plan persistence only, for a newly claimed admitted invocation.

    Existing pending operations must use the read path. Neither this helper nor
    a stored plan supplies authority, no-effect evidence or permission to retry.
    """
    from core.editor_commands import freeze_operation_plan
    scope = _validated_operation(operation)
    document = _validated_plan(plan)
    if any(document[field] != value for field, value in scope.items()):
        raise OwnershipHeld("plan_operation_changed")
    frozen = await freeze_operation_plan(db, **scope, candidate_plan=document)
    if type(frozen) is not dict or set(frozen) != {"plan", "digest"}:
        raise OwnershipHeld("invalid_frozen_winner")
    encoded = _json(frozen["plan"])
    winner = OwnershipWritePlan(encoded, frozen["digest"])
    _validated_plan(winner)
    if winner != plan:
        raise OwnershipHeld("frozen_plan_changed")
    return winner


@dataclass(frozen=True)
class _OwnershipOperationEvidence:
    scope_json: str
    receipt_state: str
    plan: OwnershipWritePlan
    # Private descriptor evidence. Not a proof, public receipt or execution token.


async def _read_ownership_operation(db, *, locator, session, expected_fingerprint=None):
    """Use Care's actual explicit-session scope and frozen-winner readers.

    Mechanical descriptor evidence only: this grants no ProofAccess and returns
    no cached result. Both actual reads use the caller's same active transaction.
    Freeze remains outside that transaction; this path never calls freeze/execute.
    """
    from core.editor_commands import read_domain_operation, read_operation_plan
    if session is None or getattr(session, "in_transaction", False) is not True:
        raise OwnershipHeld("explicit_session_required")
    found = await read_domain_operation(db, locator=locator, session=session,
                                        expected_fingerprint=expected_fingerprint)
    scope = _validated_operation(found["scope"])
    if scope["receipt_key"] != locator:
        raise OwnershipHeld("original_operation_changed")
    frozen = await read_operation_plan(db, **scope, session=session)
    if type(frozen) is not dict or set(frozen) != {"plan", "digest"}:
        raise OwnershipHeld("invalid_frozen_winner")
    encoded = _json(frozen["plan"])
    plan = OwnershipWritePlan(encoded, hashlib.sha256(encoded.encode()).hexdigest())
    if frozen["digest"] != plan.digest:
        raise OwnershipHeld("plan_digest_mismatch")
    document = _validated_plan(plan)
    if any(document[field] != value for field, value in scope.items()):
        raise OwnershipHeld("plan_operation_changed")
    return _OwnershipOperationEvidence(_json(scope), found["state"], plan)


def _ownership_receipt_envelope(evidence, *, domain_proof):
    """Private I-03 shape adapter, ONLY after separately admitted ProofAccess.

    A proof-shaped object, cache state or _CommittedEffect is not read authority
    or storage/commit evidence. The future handler must read the immutable domain
    proof in its authorized fenced attempt and confirm finalization before using
    this conversion. No production caller exists; read_ownership_effect is shut.
    Absence stays unknown; mismatch holds and cannot authorize another effect.
    """
    if type(evidence) is not _OwnershipOperationEvidence:
        raise OwnershipHeld("original_operation_evidence_required")
    scope = _validated_operation(json.loads(evidence.scope_json))
    document = _validated_plan(evidence.plan)
    if any(document[field] != value for field, value in scope.items()):
        raise OwnershipHeld("plan_operation_changed")
    if domain_proof is None:
        return {"operation": scope, "response": {"state": "unknown"}}
    if (type(domain_proof) is not dict
            or _json(domain_proof) != _json(_proof(document, evidence.plan.digest))):
        raise OwnershipHeld("domain_proof_mismatch")
    # These four identifiers/statuses are the reviewed proposed HLC projection;
    # the public handler must separately admit their disclosure to this reader.
    # No private plan, owner evidence, care snapshot, cache or extra keys escape.
    result = {"operation_id": document["receipt_id"], "proof_id": document["proof_id"],
              "effect": "ownership", "effect_state": "committed"}
    return {"operation": scope, "response": {"state": "completed", "result": result}}


@dataclass(frozen=True)
class OwnershipPrincipalEvidence:
    principal: object
    logical_id: str
    physical_user_id: object

    def mapping_row(self):
        # Admitted physical types are immutable. Preserve the actual driver key;
        # do not replace it with a hash/string or infer a key for another owner.
        return {"id": self.logical_id, "_id": deepcopy(self.physical_user_id)}


def ownership_principal_evidence(principal):
    """I-04 exact Identity container conversion; not authority for any owner.

    Call separately for each actually resolved principal. Do not reuse a manager
    actor's context to fabricate source/target witnesses. Typed key and original
    immutable witness are retained for same-attempt revalidation, not flattened
    into a string DB key. No Identity policy/readiness binding is altered here.
    """
    from core.recovery_care_editors import CanonicalPrincipal, PrincipalContext
    if type(principal) is not CanonicalPrincipal or type(principal.context) is not PrincipalContext:
        raise OwnershipHeld("canonical_principal_required")
    logical_id = _token(principal.context.actor_id)
    if not _owner_physical_key(principal.physical_user_id):
        raise OwnershipHeld("physical_key_unbound")
    return OwnershipPrincipalEvidence(principal, logical_id, deepcopy(principal.physical_user_id))


async def _resolve_ownership_principal(db, *, original, session):
    """Resolve the actual current actor, NOT the original locator's actor.

    `original` is Identity's trusted PrincipalContext supplied by the server's
    authenticated request adapter. Never construct it from saved/client fields.
    Current reader and original command actor may be different principals.
    """
    from core.recovery_care_editors import PrincipalContext, resolve_canonical_principal
    if type(original) is not PrincipalContext:
        raise OwnershipHeld("trusted_principal_context_required")
    return await resolve_canonical_principal(db, original=original, session=session)


async def _revalidate_ownership_principal(db, *, principal, session):
    from core.recovery_care_editors import revalidate_canonical_principal
    # Identity checks exact physical identity and the original transaction
    # attempt. No cached principal or renewed intent is substituted here.
    return await revalidate_canonical_principal(db, principal=principal, session=session)


@dataclass(frozen=True)
class _OwnershipAttemptEvidence:
    """Private evidence, never authority or proof of a freshly acquired claim."""
    purpose: str
    principal: object
    operation: _OwnershipOperationEvidence
    claim_guard: object
    principal_evaluation: object


async def _prepare_ownership_attempt(db, *, current_context, locator, session, view,
                                     purpose, expected_operation=None, expected_plan=None,
                                     expected_fingerprint=None):
    from core.editor_commands import (
        domain_receipt_locator, guard_domain_operation, require_domain_operation_guard,
    )
    from core.recovery_care_editors import (
        PrincipalContext, prepare_principal_evaluation, require_principal_evaluation,
        discard_principal_evaluation,
    )

    if purpose not in ("action", "proof_read") or type(current_context) is not PrincipalContext:
        raise OwnershipHeld("trusted_current_principal_required")
    if (type(locator) is not dict or set(locator) != {
            "_id", "actor_id", "barn_id", "adapter", "action", "request_id"}
            or locator.get("adapter") != ADAPTER or locator.get("action") not in ("accept", "complete")):
        raise OwnershipHeld("invalid_operation_identity")
    detached_locator = domain_receipt_locator(
        original_scope={name: locator[name] for name in ("actor_id", "barn_id")},
        adapter=ADAPTER, action=locator["action"], request_id=locator["request_id"])
    if detached_locator != locator:
        raise OwnershipHeld("operation_identity_mismatch")
    locator = detached_locator
    if purpose == "action":
        scope = _validated_operation(expected_operation)
        document = _validated_plan(expected_plan)
        if (scope["receipt_key"] != locator
                or any(document[field] != value for field, value in scope.items())):
            raise OwnershipHeld("plan_operation_changed")
        # The eventual caller must bind P0's newly claimed execute callback.
        # Actor/scope equality and pending state do not prove fresh acquisition.
        # An unknown operation is a read/recovery subject, never fresh intent.
        if (current_context.actor_id != locator["actor_id"]
                or current_context.barn_id != locator["barn_id"]):
            raise OwnershipHeld("action_principal_scope_changed")
        expected_fingerprint = scope["fingerprint"]
    elif expected_operation is not None or expected_plan is not None:
        raise OwnershipHeld("reader_must_use_original_stored_operation")

    # Resolve the authenticated CURRENT principal before looking up the original
    # operation. Identity owns same-view preparation and supersession semantics.
    evaluation = await prepare_principal_evaluation(
        db, original=current_context, actor_id=current_context.actor_id,
        barn_id=current_context.barn_id, session=session, view=view)
    try:
        def require_principal():
            return require_principal_evaluation(
                evaluation, db=db, view=view, session=session,
                actor_id=current_context.actor_id, barn_id=current_context.barn_id)

        principal = require_principal()
        ownership_principal_evidence(principal)  # Preserve admitted typed physical keys.
        evidence = await _read_ownership_operation(
            db, locator=locator, session=session, expected_fingerprint=expected_fingerprint)
        stored_scope = _validated_operation(json.loads(evidence.scope_json))
        if purpose == "action":
            if stored_scope != scope or evidence.plan != expected_plan:
                raise OwnershipHeld("original_operation_changed")
            if evidence.receipt_state != "pending":
                raise OwnershipHeld("action_claim_not_pending")
        # This actual Care guard admits only its qualified transaction-owned view.
        # It supplies no selected-horse permission, proof or writer completeness.
        guard = await guard_domain_operation(
            db, locator=stored_scope["receipt_key"], expected_scope=stored_scope,
            expected_plan_digest=evidence.plan.digest, session=session, view=view)
        if require_principal() is not principal:
            raise OwnershipHeld("principal_evaluation_changed")
        require_domain_operation_guard(
            guard, db=db, locator=stored_scope["receipt_key"], expected_scope=stored_scope,
            expected_plan_digest=evidence.plan.digest, session=session, view=view)
        return _OwnershipAttemptEvidence(purpose, principal, evidence, guard, evaluation)
    except BaseException:
        # Local invalidation is not rollback. The owning transaction must abort.
        discard_principal_evaluation(evaluation)
        raise


async def _prepare_ownership_action_evidence(db, *, authenticated_user, operation, plan, session, view):
    """Private preparation for P0's newly claimed invocation; no execution.

    The caller still needs current HLC action admission, selected-horse and
    source/link/archive participants. No production caller or readiness is
    installed here. Real Identity/claim guards write revision fences in this
    transaction. Failures/cancellation require abort, not another operation.
    Pending state does not prove acquisition: the caller must preserve the real
    command_operation(request) from P0's new execute callback, never a replay.
    authenticated_user is current server authentication state, never request JSON.
    """
    from core.recovery_care_editors import principal_context_from_authenticated_user
    current_context = principal_context_from_authenticated_user(authenticated_user)
    scope = _validated_operation(operation)
    return await _prepare_ownership_attempt(
        db, current_context=current_context, locator=scope["receipt_key"],
        session=session, view=view, purpose="action", expected_operation=scope,
        expected_plan=plan)


async def _prepare_ownership_reader_evidence(db, *, authenticated_user, locator, session, view,
                                            expected_fingerprint=None):
    """Resolve an independent current reader without rewriting original scope.

    No actor/barn equality with the original operation is imposed on this path.
    That distinction is NOT ProofAccess. This helper never freezes a plan,
    reads a domain proof, releases a receipt/snapshot or replays an effect.
    Principal/claim revision guards are writes: abort on failure/cancellation.
    Only the actual current server principal is projected; original selectors
    are retained solely for operation lookup and binding, never current context.
    """
    from core.recovery_care_editors import principal_context_from_authenticated_user
    current_context = principal_context_from_authenticated_user(authenticated_user)
    return await _prepare_ownership_attempt(
        db, current_context=current_context, locator=locator, session=session,
        view=view, purpose="proof_read", expected_fingerprint=expected_fingerprint)


def _discard_ownership_attempt(evidence):
    """Invalidate local principal evidence; this does not abort storage writes."""
    from core.recovery_care_editors import discard_principal_evaluation
    if type(evidence) is not _OwnershipAttemptEvidence:
        raise OwnershipHeld("ownership_attempt_evidence_required")
    discard_principal_evaluation(evidence.principal_evaluation)


async def _revalidate_ownership_attempt(db, *, evidence, purpose, session, view):
    """Recheck original witnesses in the same attempt; grant no permission.

    Keep this separate from eventual HLC action/read finalization. A principal
    or shared-claim change must abort the owning attempt; never renew evidence
    from a new session/view or treat a failed check as proof of no effect.
    """
    from core.editor_commands import require_domain_operation_guard
    from core.recovery_care_editors import (
        PrincipalEvaluation, require_principal_evaluation, discard_principal_evaluation,
    )
    if type(evidence) is not _OwnershipAttemptEvidence:
        raise OwnershipHeld("ownership_attempt_evidence_required")
    try:
        if (purpose not in ("action", "proof_read") or evidence.purpose != purpose
                or type(evidence.operation) is not _OwnershipOperationEvidence):
            raise OwnershipHeld("ownership_attempt_evidence_required")
        scope = _validated_operation(json.loads(evidence.operation.scope_json))
        document = _validated_plan(evidence.operation.plan)
        if any(document[field] != value for field, value in scope.items()):
            raise OwnershipHeld("plan_operation_changed")
        current = ownership_principal_evidence(evidence.principal).principal.context
        if purpose == "action":
            if (current.actor_id != scope["receipt_key"]["actor_id"]
                    or current.barn_id != scope["receipt_key"]["barn_id"]):
                raise OwnershipHeld("action_principal_scope_changed")
            if evidence.operation.receipt_state != "pending":
                raise OwnershipHeld("action_claim_not_pending")
            # Recheck association rather than trusting a dataclass purpose tag.
            # Even matching evidence is not an unforgeable fresh-claim capability.

        def require_guard():
            require_domain_operation_guard(
                evidence.claim_guard, db=db, locator=scope["receipt_key"], expected_scope=scope,
                expected_plan_digest=evidence.operation.plan.digest, session=session, view=view)

        def require_principal():
            principal = require_principal_evaluation(
                evidence.principal_evaluation, db=db, view=view, session=session,
                actor_id=current.actor_id, barn_id=current.barn_id)
            if principal is not evidence.principal:
                raise OwnershipHeld("principal_evaluation_changed")

        require_guard()
        require_principal()
        await _revalidate_ownership_principal(db, principal=evidence.principal, session=session)
        require_principal()
        require_guard()
    except BaseException:
        if type(evidence.principal_evaluation) is PrincipalEvaluation:
            discard_principal_evaluation(evidence.principal_evaluation)
        raise


def _require_ownership_participants():
    # No runtime flag, readiness setter, fallback or caller-provided allow bit.
    # Missing: action/read admission, canonical owner/link+alias writers,
    # snapshot/range policy and installed-key/fence readiness. Identity facts
    # and the existence of P0 do not certify these independent contracts.
    raise OwnershipHeld("ownership_action_read_and_writer_contracts_unbound")


async def complete_ownership_effect(db, *, user, operation, data):
    """Typed execute boundary. Both actions remain closed before session/write."""
    _require_ownership_participants()


async def read_ownership_effect(db, user, locator, *, expected_fingerprint=None):
    """Exact P0 response-handler signature, closed before any claim/proof read."""
    _require_ownership_participants()


def register_ownership_editor(router, *, db, get_current_user, action):
    """Build a dormant P0 adapter; callers must NOT mount it yet.

    Both legacy terminal paths, source-view/client transport, current-reader
    admission and the participant fences must integrate together. Registering
    these routes on an isolated router does not activate that transition.
    """
    from fastapi import HTTPException
    from core.editor_commands import register_editor_command
    if action not in ("accept", "complete"):
        raise ValueError("Unknown ownership action")

    def held():
        return HTTPException(409, {"code": "ownership_integration_held",
                                   "message": "Ownership completion is not yet available."})

    async def authorize(db, user, context):
        try:
            _require_ownership_participants()
        except OwnershipHeld as error:
            raise held() from error

    async def preflight(data, user, context, base_version):
        try:
            validate_ownership_command(action, data, context, base_version)
        except OwnershipHeld as error:
            raise held() from error

    async def execute(data, request, user, context, base_version, request_id):
        operation = ownership_command_operation(request, action=action, context=context,
                                                base_version=base_version, request_id=request_id)
        return await complete_ownership_effect(db, user=user, operation=operation, data=data)

    async def receipt_handler(db, user, locator, *, expected_fingerprint=None):
        if type(locator) is not dict or locator.get("action") != action:
            raise held()
        try:
            return await read_ownership_effect(db, user, locator,
                                               expected_fingerprint=expected_fingerprint)
        except OwnershipHeld as error:
            raise held() from error

    fields = {"reason"} if action == "accept" else {"to_owner_id", "reason", "effective_date"}
    register_editor_command(router, db=db, get_current_user=get_current_user, adapter=ADAPTER,
                            action=action, model=dict, data_fields=fields, authorize=authorize,
                            preflight=preflight, execute=execute, receipt_handler=receipt_handler)


# Pure mapping classification; never an authority participant.
"""Pure ownership mapping candidates; this module never grants action permission.

``identity_principals`` is normalized mapping evidence supplied separately by
Identity: a finite list/tuple of rows with nonempty string ``id`` and an actual
string or ObjectId ``_id``. Other driver-key types remain explicitly unbound.
Logical IDs and typed physical keys remain distinct; no hash or stringified
ObjectId replaces the driver key. Row evidence grants no permission. No auth
flags or caller-supplied trust flag activate record-backed ownership here.
"""

from dataclasses import dataclass
from typing import Any, Optional, Tuple


OWNER_SCALAR_FIELDS = ("owner_id", "primary_owner_id", "owner_user_id")
OWNER_LIST_FIELDS = ("secondary_owner_ids", "owner_user_ids")
OWNER_FIELDS = OWNER_SCALAR_FIELDS + OWNER_LIST_FIELDS
OWNER_LINK_SCALARS = ("user_id", "owner_user_id", "account_user_id", "linked_user_id")
OWNER_LINK_FIELDS = OWNER_LINK_SCALARS + ("user_ids",)
MIXED_OWNER_FIELDS = frozenset(("owner_id", "primary_owner_id", "secondary_owner_ids"))
MAX_OWNER_EVIDENCE_ROWS = 512
MAX_OWNER_TOKEN_LENGTH = 256


@dataclass(frozen=True)
class OwnerWitness:
    state: str
    reason: str
    principal_id: Optional[str] = None
    raw_fields: Tuple[Any, ...] = ()
    candidate_refs: Tuple[Any, ...] = ()
    owner_rows: Tuple[Any, ...] = ()
    identity_rows: Tuple[Any, ...] = ()
    source_barn: Tuple[Any, ...] = ()


def _owner_token(value):
    return type(value) is str and 0 < len(value) <= MAX_OWNER_TOKEN_LENGTH and bool(value.strip())


def _owner_physical_key(value):
    return type(value) is ObjectId or _owner_token(value)


def _owner_freeze(value, active=None, depth=0):
    """Keep type/missingness evidence immutable without coercing identities.

    Unsupported/cyclic/overlarge values are marked, never presented as complete
    executable evidence. Their containing input is held by the shape checks.
    """
    if value is None:
        return ("null",)
    if type(value) is ObjectId:
        return ("ObjectId", deepcopy(value))  # typed detached key, no JSON round-trip
    if type(value) in (str, bool, int, float, bytes):
        return (type(value).__name__, value)
    if type(value) not in (list, tuple, dict):
        return ("unsupported", type(value).__module__, type(value).__qualname__)
    active = set() if active is None else active
    if id(value) in active:
        return ("cycle", type(value).__name__)
    if depth >= 32 or len(value) > MAX_OWNER_EVIDENCE_ROWS:
        return ("over_bound", type(value).__name__, len(value))
    active.add(id(value))
    try:
        if type(value) is dict:
            entries = tuple((_owner_freeze(k, active, depth + 1),
                             _owner_freeze(v, active, depth + 1))
                            for k, v in value.items())
            return ("dict", entries)
        return (type(value).__name__, tuple(_owner_freeze(v, active, depth + 1)
                                           for v in value))
    finally:
        active.remove(id(value))


def _owner_preimage(row, fields):
    if type(row) is not dict:
        return _owner_freeze(row)
    return tuple((name, "present", _owner_freeze(row[name])) if name in row
                 else (name, "missing") for name in fields)


def _owner_rows_preimage(rows, fields):
    if type(rows) not in (list, tuple) or len(rows) > MAX_OWNER_EVIDENCE_ROWS:
        return _owner_freeze(rows)
    return tuple(_owner_preimage(row, fields) for row in rows)


def _owner_field_tokens(row, scalar_fields, list_fields):
    tokens = []
    for field in scalar_fields:
        if field not in row:
            continue
        value = row[field]
        if not _owner_token(value):
            return (), "invalid_scalar"
        tokens.append((field, value))
    for field in list_fields:
        if field not in row:
            continue
        values = row[field]
        if type(values) is not list or len(values) > MAX_OWNER_EVIDENCE_ROWS:
            return (), "invalid_list"
        if any(not _owner_token(value) for value in values):
            return (), "invalid_list_member"
        tokens.extend((field, value) for value in values)
    return tuple(tokens), None


def resolve_owner_witness(horse, source_barn, exact_owner_rows, identity_principals):
    """Classify data as a direct singleton candidate or a no-effect hold.

    Every populated horse alias must resolve consistently to one principal.
    Record-backed links remain held until an actual producer/uniqueness/fence
    contract exists. No input field can assert that missing contract into being.
    Input objects are never modified; returned evidence is deeply immutable.
    """
    raw = _owner_preimage(horse, OWNER_FIELDS)
    owner_evidence = _owner_rows_preimage(exact_owner_rows, ("_id", "id", "barn_id") + OWNER_LINK_FIELDS)
    identity_evidence = _owner_rows_preimage(identity_principals, ("_id", "id"))
    refs = []

    def result(reason, principal=None):
        return OwnerWitness(
            state="candidate" if principal is not None else "held",
            reason=reason, principal_id=principal, raw_fields=raw,
            candidate_refs=tuple(refs), owner_rows=owner_evidence,
            identity_rows=identity_evidence, source_barn=_owner_freeze(source_barn),
        )

    if type(horse) is not dict:
        return result("invalid_horse")
    if not _owner_token(source_barn) or horse.get("barn_id") != source_barn:
        return result("invalid_source_barn")
    horse_refs, error = _owner_field_tokens(horse, OWNER_SCALAR_FIELDS, OWNER_LIST_FIELDS)
    if error:
        return result("horse_" + error)
    if not horse_refs:
        return result("no_owner_reference")
    if type(identity_principals) not in (list, tuple) or len(identity_principals) > MAX_OWNER_EVIDENCE_ROWS:
        return result("invalid_identity_rows")
    identities = {}
    physical_identity_ids = set()
    for row in identity_principals:
        if type(row) is not dict or not _owner_token(row.get("id")) or not _owner_physical_key(row.get("_id")):
            return result("invalid_identity_row")
        if row["id"] in identities:
            return result("duplicate_identity_logical_id")
        if row["_id"] in physical_identity_ids:
            return result("duplicate_identity_physical_id")
        identities[row["id"]] = row
        physical_identity_ids.add(row["_id"])

    if type(exact_owner_rows) not in (list, tuple) or len(exact_owner_rows) > MAX_OWNER_EVIDENCE_ROWS:
        return result("invalid_owner_rows")
    mixed_ids = {token for field, token in horse_refs if field in MIXED_OWNER_FIELDS}
    owners = {}
    physical_owner_ids = set()
    for row in exact_owner_rows:
        if type(row) is not dict or not _owner_token(row.get("id")) or not _owner_token(row.get("barn_id")):
            return result("invalid_owner_row")
        if row["id"] not in mixed_ids or row["barn_id"] != source_barn:
            continue  # Other barns and typed user references are not owner links.
        if not _owner_physical_key(row.get("_id")):
            return result("invalid_owner_physical_id")
        if row["id"] in owners:
            return result("duplicate_owner_logical_id")
        if row["_id"] in physical_owner_ids:
            return result("duplicate_owner_physical_id")
        owners[row["id"]] = row
        physical_owner_ids.add(row["_id"])

    all_principals = set()
    problems = set()
    used_owner_record = False
    for field, token in horse_refs:
        direct = {token} if token in identities else set()
        owner = owners.get(token) if field in MIXED_OWNER_FIELDS else None
        linked = set()
        if owner is not None:
            used_owner_record = True
            links, error = _owner_field_tokens(owner, OWNER_LINK_SCALARS, ("user_ids",))
            if error:
                problems.add("owner_" + error)
            else:
                linked = {value for _, value in links}
                if not linked:
                    problems.add("unlinked_owner_record")
                elif len(linked) != 1:
                    problems.add("owner_link_conflict")
                elif not linked <= identities.keys():
                    problems.add("unresolved_link_principal")
            if direct and linked != direct:
                problems.add("owner_namespace_conflict")
        elif not direct:
            problems.add("unresolved_owner_reference")
        candidates = direct | linked
        refs.append((field, token, "mixed" if field in MIXED_OWNER_FIELDS else "user",
                     tuple(sorted(candidates)), owner is not None))
        all_principals.update(candidates)

    # Explicit precedence keeps classification independent of row/reference order.
    for reason in ("owner_invalid_scalar", "owner_invalid_list", "owner_invalid_list_member",
                   "owner_namespace_conflict", "owner_link_conflict", "unlinked_owner_record",
                   "unresolved_link_principal", "unresolved_owner_reference"):
        if reason in problems:
            return result(reason)
    if len(all_principals) != 1:
        return result("multiple_source_principals")
    if used_owner_record:
        return result("linked_owner_unbound")
    return result("direct_singleton", next(iter(all_principals)))
