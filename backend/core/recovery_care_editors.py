"""Private raw input for mounted horse, care and community editors.

Private preservation does not widen any domain command's existing authority.
Raw invalid input is retained; current relationships are checked on every key
release and read. Domain validation still runs on explicit submission.
"""
from fastapi import HTTPException
from core import community_help as ch
from core.horse_scope import horse_read_filter
from core.permissions import require as require_capability
from core.tenancy import resolve_barn_id, barn_filter

SOURCE_VERSION = "everyday-editor:v1"
_PREFIX = "care_editor_"
FORMS = {
    "plan_change": {"section", "field", "value", "reason", "effective", "notify"},
    "miss": {"reason", "action"},
    "emergency": {"authorized", "max_amount", "call_owner_first", "conditions", "preferred_vet", "preferred_vet_phone", "notes"},
    "correction": {"field", "value", "reason", "evidence"},
    "reconcile": {"sourceId", "reason"},
    "passport": {"passport_number", "registry_name", "microchip_number", "issued_by", "document_url", "notes"},
    "incident": {"level", "note", "resolution", "evKind", "evText"},
    "stall_start": {"reason", "review_date", "turnout", "hand_walk_minutes", "restrictions_notes"},
    "stall_end": {"endReason", "outcome"},
    "task_evidence": {"files"},
    "provider": {"category", "name", "company", "phone", "email"},
    "assignment": {"provider_id", "category", "interval_days", "is_primary_for_horse", "notes", "status"},
    "visibility": {"allow"},
    "visibility_template": {"allow"},
    "alert_close": {"note"},
    "owner_status": {"requestId", "status"},
    "profile": {"grain_feed_type", "amount_value", "amount_unit", "schedule", "supplements", "meds_with_feed", "special_handling_notes", "hay_type", "quantity_per_feeding", "quantity_value", "quantity_unit", "access_type", "slow_feeder_used", "hay_nets", "stall_number", "bedding_type", "bedding_depth_preference", "muck_schedule", "stall_safety_notes", "pasture_paddock_assignment", "turnout_group", "buddies", "required_apparel", "handling_notes", "staff_only_warnings", "exercise_restrictions", "weekly_work_plan", "conditioning_plan"},
    "equipment": {"category", "label", "brand", "size", "fit_notes", "status"},
    "community_task": {"notes"},
    "community_alert": {"horseId", "kind", "message"},
    "community_review": {"notes"},
    "transfer": {"newOwnerUserId", "destinationBarnId", "categories", "createdId"},
}
from core.recovery_access_editors import FORMS as ACCESS_FORMS
FORMS.update(ACCESS_FORMS)
from core.recovery_transition_editors import FORMS as TRANSITION_FORMS
FORMS.update(TRANSITION_FORMS)
PROFILE_FIELDS = {'feeding': {'amount_unit',
             'amount_value',
             'grain_feed_type',
             'horse_preferences',
             'prep_instructions',
             'schedule',
             'sensitivities',
             'staff_only_warnings'},
 'handling_behavior': {'catching_notes',
                       'clipping_notes',
                       'farrier_behavior',
                       'grooming_sensitivities',
                       'injection_behavior',
                       'known_risks',
                       'required_staff_experience_level',
                       'tacking_preferences',
                       'trailer_loading_notes',
                       'vet_behavior'},
 'hay_access': {'access_type',
                'allergy_restriction_notes',
                'exception_notes',
                'hay_type',
                'quantity_per_feeding',
                'quantity_unit',
                'quantity_value',
                'slow_feeder_used',
                'source_location'},
 'riding_training': {'competition_goals',
                     'current_level',
                     'discipline',
                     'exercise_restrictions',
                     'goals_long_term',
                     'goals_short_term',
                     'trainer_notes',
                     'weekly_work_plan'},
 'stall_bedding': {'automatic_waterer_present',
                   'banked_bedding_required',
                   'barn_aisle_section',
                   'bedding_depth_preference',
                   'bedding_type',
                   'dust_sensitivity',
                   'stall_number',
                   'stall_safety_notes',
                   'stall_type'},
 'turnout': {'avoid',
             'buddies',
             'catching_notes',
             'grass_restrictions',
             'injury_risk_notes',
             'pasture_paddock_assignment',
             'required_apparel',
             'schedule',
             'turnout_group',
             'weather_rules'}}
FORMS["profile"] = set().union(*PROFILE_FIELDS.values())
FIELDS = {_PREFIX + name: {"form", "baseVersion", "pendingCreate", "acknowledged", "submittedAction"} for name in FORMS}
FORM_FIELDS = {_PREFIX + name: fields for name, fields in FORMS.items()}
MANAGERS = {"admin", "barn_manager"}  # parity with horse_ledger mutator gate
CHECK_ROLES = {"admin", "barn_manager", "groom", "trainer", "vet", "staff"}
PROFILE_SECTIONS = {"feeding", "hay_access", "stall_bedding", "turnout", "handling_behavior", "riding_training"}


def deny(message="This care editor is no longer available in this context.", status=403):
    raise HTTPException(status, {"code": "care_editor_context_unavailable", "message": message})


async def authorize(db, user, context):
    if context['adapter'].removeprefix('care_editor_') in TRANSITION_FORMS:
        from core.recovery_transition_editors import authorize as authorize_transition
        return await authorize_transition(db, user, context)
    if not user.get("id") or user.get("disabled") or any(str(user.get(k) or "").lower() in {"disabled", "deleted", "suspended"} for k in ("status", "account_status")):
        deny()
    name = str(context.get("adapter") or "").removeprefix(_PREFIX)
    if name not in FORMS or context.get("source_version") != SOURCE_VERSION:
        deny("This editor requires its registered source context.", 422)
    subject, record = context.get("subject_id"), context.get("record_id")
    role, barn = user.get("role"), resolve_barn_id(user)
    if not subject: deny("The care editor subject is required.", 422)
    if name in ACCESS_FORMS:
        from core.recovery_access_editors import authorize as authorize_access
        return await authorize_access(db, user, context)
    if name in {"visibility_template", "community_alert", "community_review"}:
        if subject != barn: deny()
        if name == "visibility_template" and role not in MANAGERS: deny()
        if name == "community_review" and not ch.is_reviewer_role(user): deny()
        if name == "community_alert":
            if not ch.scope_is_active(await ch.resolve_member_scope(db, barn, user)): deny()
        if record is not None: deny(status=422)
        return
    if name in {"community_task", "task_evidence"}:
        task = await db.tasks.find_one({"id": subject, "barn_id": barn}, {"_id": 0})
        if not task: deny(status=404)
        if name == "community_task":
            scope = await ch.resolve_member_scope(db, barn, user)
            if not ch.task_in_scope(scope, task) or not ch.is_community_help_eligible(task): deny()
        else:
            from core import barn_scope
            barn_scope.require_barn_staff(user)
        if record is not None: deny(status=422)
        return
    if name == "incident":
        require_capability(user, "incident:evidence")
        if not await db.incidents.find_one(barn_filter(user, {"id": subject}), {"id": 1}): deny(status=404)
        if record is not None: deny(status=422)
        return
    if name == "miss":
        require_capability(user, "care:acknowledge_miss")
        if not await db.care_misses.find_one(barn_filter(user, {"id": subject}), {"id": 1}): deny(status=404)
        if record is not None: deny(status=422)
        return
    if name == "emergency":
        from core.horse_documents import resolve_horse_for_reader, VIEWER_OWNER
        horse, viewer = await resolve_horse_for_reader(db, user, subject)
        if viewer != VIEWER_OWNER: deny()
    else:
        horse = await db.horses.find_one(horse_read_filter(user, {"id": subject}), {"_id": 0})
        if not horse or user.get("id") in (horse.get("removed_custodian_user_ids") or []): deny(status=404)
        if name == "transfer":
            from routes.horse_transfers import _is_owner
            if not _is_owner(user, horse): deny()
        elif name in {"correction", "reconcile", "passport"}: require_capability(user, "barn:manage")
        elif name in {"stall_start", "stall_end"}: require_capability(user, "stall_rest:manage")
        elif name == "alert_close":
            if role not in CHECK_ROLES: deny()
        elif role not in MANAGERS: deny()
    if name == "profile":
        if record not in PROFILE_SECTIONS: deny("Unknown care profile section.", 422)
    elif name in {"equipment", "assignment", "alert_close"}:
        if record:
            collection = {"equipment": "horse_equipment", "assignment": "horse_provider_assignments", "alert_close": "horse_ledger_alerts"}[name]
            if not await db[collection].find_one({"id": record, "horse_id": subject, "barn_id": barn}, {"id": 1}): deny(status=404)
        elif name == "alert_close": deny(status=422)
    elif record is not None: deny(status=422)


def validate_payload(adapter, payload, context=None):
    if payload.get("baseVersion") is not None and not isinstance(payload["baseVersion"], str): deny("Invalid source version.", 422)
    for key in ("acknowledged", "submittedAction"):
        fingerprint = payload.get(key)
        if fingerprint is not None:
            import re
            if (not isinstance(fingerprint, dict) or set(fingerprint) != {"action", "input_hash", "data_hash"}
                or not isinstance(fingerprint.get("action"), str) or not 1 <= len(fingerprint["action"]) <= 100
                or any(not isinstance(fingerprint.get(k),str) or not re.fullmatch(r"[a-f0-9]{64}",fingerprint[k]) for k in ("input_hash","data_hash"))):
                deny("Invalid acknowledged input identity.",422)
    pending = payload.get("pendingCreate")
    if pending is not None:
        if not isinstance(pending, dict) or not isinstance(pending.get("request_id"), str) or not 6 <= len(pending["request_id"]) <= 128:
            deny("Invalid command identity.", 422)
        if pending.get("state") not in {None, "unknown", "pending"}: deny("Invalid command state.", 422)
    name = adapter.removeprefix(_PREFIX)
    form = payload.get("form") or {}
    if name == "profile" and context and set(form) - PROFILE_FIELDS.get(context.get("record_id"), set()): deny("These fields belong to another care section.", 422)
    if name in {"visibility", "visibility_template"}:
        allowed_sections = PROFILE_SECTIONS | {"identity", "equipment", "service_providers", "health.medications", "health.vet_records", "health.injuries", "health.wellness_latest"}
        allow = form.get("allow", {})
        if not isinstance(allow, dict) or set(allow) - allowed_sections: deny("Unknown visibility section.", 422)
        if any(not isinstance(v, list) or any(not isinstance(k, str) for k in v) for v in allow.values()): deny("Invalid visibility selection.", 422)
    if name == "community_review" and (not isinstance(form.get("notes", {}), dict) or any(not isinstance(v, str) for v in form.get("notes", {}).values())): deny("Invalid review input.", 422)
    if name == "transfer":
        categories = form.get("categories", [])
        if not isinstance(categories, list) or set(categories) - {"identity_public", "ownership_record", "care_summary"}: deny("Unsupported transfer category.", 422)


# Dormant Care authority contract. No production policy is registered here.
# Activation, concrete fact binding, driver qualification and consumer
# integration require a separate reviewed change. Legacy authorize is unchanged.
from copy import deepcopy as _care_copy
from dataclasses import dataclass as _care_dataclass
from datetime import datetime as _care_datetime, timezone as _care_timezone
from types import MappingProxyType as _CareMappingProxy
from weakref import WeakKeyDictionary as _CareWeakKeys

CARE_AUTHORITY_CONTRACT = "care-authority:dormant-v1"
_CARE_GUARD_FIELD = "_care_authority_guard_rev"
_CARE_MAX_REV = (1 << 63) - 1
_CARE_MINT = object()
_CARE_CONTEXTS = _CareWeakKeys()


class CareAuthorityUnavailable(RuntimeError):
    """A held contract or failed transaction attempt; never an allow decision."""


def _care_fail(reason):
    raise CareAuthorityUnavailable(reason)


class _CareHandle:
    __slots__ = ("__weakref__",)

    def __init__(self, mint):
        if mint is not _CARE_MINT:
            _care_fail("unminted_context")

    def __reduce__(self):
        raise TypeError("Care transaction contexts cannot be serialized")


@_care_dataclass(frozen=True)
class _CarePolicy:
    # Internal, compile-time binding only. No request-supplied callbacks and no
    # registration API. Synthetic tests may replace the empty registry locally.
    version: str
    kind: str
    prepare: object
    verify_staged: object
    authorize_at: object
    persist_decision: object = None


_CARE_POLICIES = _CareMappingProxy({})


@_care_dataclass
class _CareAttempt:
    db: object
    client: object
    session: object
    transaction_id: int
    action: str
    actor_id: str
    policy: object
    phase: str = "preparing"
    plan: object = None
    guards: object = None
    projection: object = None


def _care_transaction_id(db, session, *, active):
    # This narrow driver bridge is dormant and NOT runtime-qualified. Motor's
    # delegate and PyMongo's server-session transaction number must be certified
    # against the actual retained driver before any production binding. Unknown
    # shape denies; a session ID alone cannot distinguish transaction retries.
    client = getattr(db, "client", None)
    if client is None or getattr(session, "client", None) is not client:
        _care_fail("session_client_mismatch")
    if getattr(session, "in_transaction", None) is not active:
        _care_fail("transaction_state_mismatch")
    native = getattr(session, "delegate", session)
    server = getattr(native, "_server_session", None)
    number = getattr(server, "transaction_id", None)
    if not isinstance(number, int) or isinstance(number, bool) or number < 0:
        _care_fail("unbound_driver_transaction_identity")
    return number


def _care_check(attempt, db, session, *, active=True):
    if attempt.db is not db or attempt.session is not session:
        _care_fail("transaction_context_mismatch")
    if getattr(db, "client", None) is not attempt.client:
        _care_fail("session_client_mismatch")
    if _care_transaction_id(db, session, active=active) != attempt.transaction_id:
        _care_fail("transaction_attempt_changed")
    if (type(attempt.policy) is not _CarePolicy
            or _CARE_POLICIES.get(attempt.action) is not attempt.policy):
        _care_fail("policy_binding_changed")


def _care_handle(attempt):
    handle = _CareHandle(_CARE_MINT)
    _CARE_CONTEXTS[handle] = attempt
    return handle


def _care_context(handle, phase):
    if type(handle) is not _CareHandle:
        _care_fail("unminted_context")
    attempt = _CARE_CONTEXTS.get(handle)
    if attempt is None or attempt.phase != phase:
        _care_fail("invalid_context_phase")
    return attempt


async def _care_guard_row(attempt, collection_name, logical_id, expected_id, facts):
    """Private G1 primitive; only a fixed server policy may choose these facts.

    facts maps top-level field names to (present, value), retaining absence
    separately from null. No canonical role/status policy is inferred here.
    """
    from bson.int64 import Int64

    _care_check(attempt, attempt.db, attempt.session)
    if attempt.phase != "preparing":
        _care_fail("guard_outside_prepare")
    if collection_name not in {"users", "horses", "feed_templates"}:
        _care_fail("unbound_canonical_collection")
    if not isinstance(logical_id, str) or not logical_id or expected_id is None:
        _care_fail("unbound_canonical_identity")
    if not isinstance(facts, dict) or not facts:
        _care_fail("unbound_consumed_facts")
    for field, fact in facts.items():
        if (not isinstance(field, str) or not field or "." in field
                or field.startswith("$") or field in {"_id", "id", _CARE_GUARD_FIELD}
                or not isinstance(fact, tuple) or len(fact) != 2
                or type(fact[0]) is not bool):
            _care_fail("invalid_fact_binding")
    facts = _care_copy(facts)
    key = (collection_name, logical_id)
    if key in attempt.guards:
        _care_fail("duplicate_guard")
    # Deterministic ordering is the responsibility of the fixed policy's
    # complete guard plan, and must be proved before policy activation.
    collection = attempt.db[collection_name]
    projection = {"_id": 1, "id": 1, _CARE_GUARD_FIELD: 1}
    projection.update({field: 1 for field in facts})
    rows = await collection.find(
        {"id": {"$eq": logical_id}}, projection, session=attempt.session
    ).limit(2).to_list(length=2)
    _care_check(attempt, attempt.db, attempt.session)
    if len(rows) != 1 or rows[0].get("_id") != expected_id:
        _care_fail("ambiguous_or_changed_canonical_identity")
    row = rows[0]
    if row.get("id") != logical_id:
        _care_fail("changed_logical_identity")
    predicates = [{"_id": {"$eq": expected_id}}, {"id": {"$eq": logical_id}}]
    for field, (present, value) in facts.items():
        if (field in row) != present or (present and row[field] != value):
            _care_fail("consumed_fact_changed")
        predicate = {"$exists": present}
        if present:
            predicate["$eq"] = value
        predicates.append({field: predicate})
    if _CARE_GUARD_FIELD in row:
        revision = row[_CARE_GUARD_FIELD]
        if type(revision) is not Int64 or not 0 <= revision < _CARE_MAX_REV:
            _care_fail("invalid_or_exhausted_guard_revision")
        predicates.append({_CARE_GUARD_FIELD: {
            "$exists": True, "$type": "long", "$eq": revision,
        }})
    else:
        revision = Int64(0)
        predicates.append({_CARE_GUARD_FIELD: {"$exists": False}})
    result = await collection.update_one(
        {"$and": predicates},
        {"$inc": {_CARE_GUARD_FIELD: Int64(1)}},
        upsert=False, session=attempt.session,
    )
    _care_check(attempt, attempt.db, attempt.session)
    if result.matched_count != 1 or result.modified_count != 1:
        _care_fail("guard_conflict")
    attempt.guards[key] = (expected_id, Int64(revision + 1))
    return Int64(revision + 1)


def _care_validate_plan(plan, actor_id):
    # This fixes operation/proof identity, not a production source or anchor
    # schema. A future fixed policy still must validate every domain reference.
    if type(plan) is not dict or set(plan) != {
        "operation", "fingerprint", "expected_postimage"
    }:
        _care_fail("unbound_staged_invariant")
    operation = plan["operation"]
    if (type(operation) is not tuple or len(operation) != 5
            or any(type(part) is not str or not part for part in operation)
            or operation[0] != actor_id):
        _care_fail("invalid_operation_identity")
    fingerprint = plan["fingerprint"]
    if (type(fingerprint) is not str or len(fingerprint) != 64
            or any(c not in "0123456789abcdef" for c in fingerprint)):
        _care_fail("invalid_operation_fingerprint")
    if type(plan["expected_postimage"]) is not dict or not plan["expected_postimage"]:
        _care_fail("unbound_staged_invariant")
    return _care_copy(plan)


async def _prepare_care(db, *, actor, action, binding, expected, session, kind):
    policy = _CARE_POLICIES.get(action)
    if type(policy) is not _CarePolicy or policy.kind != kind:
        _care_fail("unbound_positive_policy")
    # Empty production registry rejects before session, actor or database reads.
    if (not policy.version or not all(callable(f) for f in (
            policy.prepare, policy.verify_staged, policy.authorize_at))
            or (kind == "mutation" and not callable(policy.persist_decision))):
        _care_fail("unbound_policy_contract")
    if type(actor) is not dict or type(actor.get("id")) is not str or not actor["id"]:
        _care_fail("unbound_actor_identity")
    number = _care_transaction_id(db, session, active=True)
    attempt = _CareAttempt(db, db.client, session, number, action, actor["id"],
                           policy, guards={})
    try:
        # Caller role/capability/disabled assertions are never passed to policy.
        plan = await policy.prepare(
            db, attempt=attempt, actor_id=actor["id"],
            binding=_care_copy(binding), expected=_care_copy(expected), session=session,
        )
        _care_check(attempt, db, session)
        if ("users", actor["id"]) not in attempt.guards:
            _care_fail("canonical_actor_not_guarded")
        attempt.plan = _care_validate_plan(plan, actor["id"])
        attempt.phase = "prepared"
        return _care_handle(attempt)
    except BaseException:
        attempt.phase = "invalid"
        raise


async def prepare_care_action(db, *, actor, action, binding, expected, session):
    if action not in {"A1", "A2", "A3"}:
        # R2 cannot manufacture a new mutation through a recovery/read gate.
        _care_fail("unbound_positive_policy")
    return await _prepare_care(
        db, actor=actor, action=action, binding=binding, expected=expected,
        session=session, kind="mutation",
    )


async def prepare_care_receipt_read(db, *, actor, receipt_context, session):
    return await _prepare_care(
        db, actor=actor, action="R1", binding=receipt_context, expected=None,
        session=session, kind="read",
    )


def _care_check_finalizing(attempt, prepared, db, session):
    if (attempt.phase != "finalizing"
            or _CARE_CONTEXTS.get(prepared) is not attempt):
        _care_fail("finalization_context_invalidated")
    _care_check(attempt, db, session)


async def _finalize_care(db, *, prepared, staged, session, kind):
    attempt = _care_context(prepared, "prepared")
    # Close the phase before awaiting: concurrent/duplicate finalization denies.
    attempt.phase = "finalizing"
    try:
        _care_check_finalizing(attempt, prepared, db, session)
        if attempt.policy.kind != kind:
            _care_fail("decision_kind_mismatch")
        plan = _care_copy(attempt.plan)
        staged = _care_copy(staged)
        # A fixed future policy must read/check the actual exact staged proof
        # and successful pre-state CAS in this session. A request boolean is
        # insufficient. Its bounded projection is buffered until commit.
        projection = await attempt.policy.verify_staged(
            db, plan=plan, staged=staged, session=session,
        )
        _care_check_finalizing(attempt, prepared, db, session)
        if type(projection) is not dict:
            _care_fail("unbound_result_projection")
        # Own planned updates are compared to expected_postimage by the fixed
        # validator, not to stale pre-mutation predicates.
        t_auth = _care_datetime.now(_care_timezone.utc)
        await attempt.policy.authorize_at(
            db, actor_id=attempt.actor_id, plan=_care_copy(attempt.plan),
            t_auth=t_auth, session=session,
        )
        _care_check_finalizing(attempt, prepared, db, session)
        decision = {
            "contract": CARE_AUTHORITY_CONTRACT,
            "policy": attempt.policy.version,
            "action": attempt.action,
            "operation": attempt.plan["operation"],
            "fingerprint": attempt.plan["fingerprint"],
            "t_auth": t_auth,
        }
        if kind == "mutation":
            # May fill ONLY the exact staged proof's authorization slot;
            # no authority/source/payload changes after T_auth.
            await attempt.policy.persist_decision(
                db, plan=_care_copy(attempt.plan),
                decision=_care_copy(decision), session=session,
            )
            _care_check_finalizing(attempt, prepared, db, session)
        # Reads never call persist_decision or overwrite historical T_auth.
        attempt.projection = _care_copy(projection)
        attempt.phase = "finalized"
        pending = _care_handle(attempt)
        del _CARE_CONTEXTS[prepared]
        return pending
    except BaseException:
        attempt.phase = "invalid"
        attempt.projection = None
        raise


async def finalize_care_action(db, *, prepared, staged_invariant, session):
    return await _finalize_care(
        db, prepared=prepared, staged=staged_invariant, session=session, kind="mutation",
    )


async def finalize_care_receipt_read(db, *, prepared, exact_proof, session):
    return await _finalize_care(
        db, prepared=prepared, staged=exact_proof, session=session, kind="read",
    )


def resolve_care_decision(db, *, pending, session, outcome):
    """Internal caller-owned commit handoff; never expose outcome to a request.

    The integrating transaction wrapper must supply the actual driver outcome,
    and must never commit an accepted but unfinalized Care invariant. This helper
    neither starts nor commits/aborts transactions. Unknown is terminal here:
    reconciliation uses the same operation identity under fresh read authority.
    """
    attempt = _care_context(pending, "finalized")
    try:
        if outcome not in {"committed", "aborted", "unknown"}:
            _care_fail("invalid_commit_outcome")
        _care_check(attempt, db, session, active=False)
        attempt.phase = outcome
        if outcome == "committed":
            return _care_copy(attempt.projection)
        return None
    finally:
        attempt.phase = "resolved"
        attempt.projection = None
        _CARE_CONTEXTS.pop(pending, None)


def discard_care_context(context):
    """Invalidate a failed/aborted attempt without performing database actions."""
    if type(context) is not _CareHandle:
        _care_fail("unminted_context")
    attempt = _CARE_CONTEXTS.pop(context, None)
    if attempt is None:
        _care_fail("invalid_context_phase")
    attempt.phase = "invalid"
    attempt.projection = None

