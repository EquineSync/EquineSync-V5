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
    "emergency": {"authorized", "max_amount", "call_owner_first", "conditions", "preferred_vet", "preferred_vet_phone", "notes", "clause_applies",
                  "approved_vets", "excluded_vets",   # #1588, read only while CARE_EMERGENCY_VET_LISTS_ENABLED is on
                  # #1588: the procedure approvals, read only while CARE_EMERGENCY_PROCEDURES_ENABLED is on
                  "approvers", "surgery_or_referral", "referral_hospital", "transport", "insurance", "alternate_contact",
                  "euthanasia_if_unreachable", "drug_reactions", "euthanasia_wait_minutes", "aftercare_plan",
                  "other_instructions"},
    "correction": {"field", "value", "reason", "evidence"},
    "reconcile": {"sourceId", "reason"},
    "passport": {"passport_number", "registry_name", "microchip_number", "issued_by", "document_url", "notes"},
    "incident": {"level", "note", "resolution", "evKind", "evText", "exTaskId", "exReason", "exSubstitute"},
    "stall_start": {"reason", "review_date", "turnout", "hand_walk_minutes", "restrictions_notes"},
    "stall_end": {"endReason", "outcome"},
    "task_evidence": {"files"},
    "task_completion_queue": set(),
    "daily_check_queue": set(),
    "incident_queue": set(),
    "bulk_completion_queue": set(),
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
# This binding lends its per-task key to the local completion queue. It never
# accepts a command body as an account recovery snapshot.
FIELDS["care_editor_task_completion_queue"] = set()
# FF-39-R003: as the task key, this one per horse and person lends its key to the device queue's daily checks and
# amendments of that horse, and never keeps a queued body on the account.
FIELDS["care_editor_daily_check_queue"] = set()
# FF-39-R003: one key per barn and person each, lent to the device queue's incident reports and bulk task completions
# made in that barn. Neither ever keeps a queued body on the account.
FIELDS["care_editor_incident_queue"] = set()
FIELDS["care_editor_bulk_completion_queue"] = set()
# #1888, Question 1 (approved 9 Dec 2026): a held care-plan save keeps its exact input on its attempt, so the editor can send
# the identical command again once its receipt read finds the claim (useRegisteredEditor resendOnRecovery). Only the save's
# own fields are kept, each of its own kind; no other care editor keeps an input on its attempt.
EXACT_INPUT_ADAPTERS = frozenset({_PREFIX + "plan_change"})
_PLAN_INPUT = {"sections": dict, "reason": str, "effective_date": (str, type(None)), "notify_owner": bool,
               "owner_copy": str, "owner_reviewed_version": str, "owner_audience_user_ids": list}
_VALUE = (str, int, float, bool, type(None))


def _plan_sections(sections) -> bool:
    """Each section an object of its fields' values: a value, or a list of values."""
    return all(isinstance(fields, dict) and all(isinstance(value, _VALUE) or (isinstance(value, list)
                                                and all(isinstance(item, _VALUE) for item in value))
                                                for value in fields.values())
               for fields in sections.values())


FORM_FIELDS = {_PREFIX + name: fields for name, fields in FORMS.items()}
MANAGERS = {"admin", "barn_manager"}  # parity with horse_ledger mutator gate


async def _plan_draft(db, user, horse, name, record) -> bool:
    """FF-08-R002: someone with turnout plan authority for the horse drafts a plan change, or a profile edit of a
    section holding plan fields; horse_ledger then accepts only the plan fields from them."""
    from core import care_plan_authority  # read when used: harnesses stub core modules
    if name == "profile" and record not in care_plan_authority.PLAN_FIELDS:
        return False
    return name in {"profile", "plan_change"} and await care_plan_authority.plan_editor(db, user, horse)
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
            if not ch.scope_is_active(await ch.resolve_alert_scope(db, barn, user)): deny()
        if record is not None: deny(status=422)
        return
    if name == "task_completion_queue":
        from core import barn_scope
        barn_scope.require_barn_staff(user)
        if record is not None: deny(status=422)
        if not await db.tasks.find_one({"id": subject, "barn_id": barn, "tenant_id": "default"}, {"id": 1}):
            deny(status=404)
        return
    if name in {"incident_queue", "bulk_completion_queue"}:
        # FF-39-R003: released only to barn staff (barn_scope.BARN_STAFF_ROLES: the incident screen's roles and the
        # bulk-complete route's) of the barn they are signed in to. The routes still decide each send.
        from core import barn_scope
        if not barn_scope.is_barn_staff(user): deny()
        if subject != barn: deny()
        if record is not None: deny(status=422)
        return
    if name == "daily_check_queue":
        # FF-39-R003: released only to someone the ledger takes a daily check from (barn_scope.DAILY_CHECK_ROLES), for a
        # horse of their barn they were not removed from. The daily-check routes still decide each send.
        from core.barn_scope import DAILY_CHECK_ROLES
        from core.horse_ledger_grants import is_removed_custodian
        if role not in DAILY_CHECK_ROLES: deny()
        if record is not None: deny(status=422)
        horse = await db.horses.find_one({"id": subject, "barn_id": barn})
        if not horse or is_removed_custodian(user, horse): deny(status=404)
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
        from core.horse_scope import fence_clause  # FD-27: a removed custodian opens no incident about that horse
        fence = await fence_clause(db, user, "horse_id")
        if not await db.incidents.find_one(barn_filter(user, {"id": subject, **fence}), {"id": 1}): deny(status=404)
        if record is not None: deny(status=422)
        return
    if name == "miss":
        require_capability(user, "care:acknowledge_miss")
        from core.horse_scope import fenced_horse_ids  # FD-27: a removed custodian acknowledges nothing for that horse
        fenced = await fenced_horse_ids(db, user)
        miss = await db.care_misses.find_one(barn_filter(user, {"id": subject, **({"horse_ids": {"$nin": fenced}} if fenced else {})}),
                                             {"_id": 0, "id": 1, "horse_ids": 1})
        if not miss: deny(status=404)
        # #1780: the delegator's reach too, for every horse the miss names, for its source, command, receipt and private draft
        from core.delegation import require_for_horse_ids
        await require_for_horse_ids(db, user, "care:acknowledge_miss", miss.get("horse_ids"))
        if record is not None: deny(status=422)
        return
    if name == "emergency":
        from core.horse_documents import resolve_horse_for_reader, VIEWER_OWNER
        horse, viewer = await resolve_horse_for_reader(db, user, subject)
        if viewer != VIEWER_OWNER: deny()
    else:
        horse = await db.horses.find_one(horse_read_filter(user, {"id": subject}), {"_id": 0})
        from core.horse_ledger_grants import is_removed_custodian
        if not horse or is_removed_custodian(user, horse): deny(status=404)
        if name == "transfer":
            from core.leasee_grants import may_write_as_owner  # founder C104: a minor's guardian, as POST /horse-transfers
            if not await may_write_as_owner(db, user, horse): deny()
        elif name in {"correction", "reconcile", "passport"}: require_capability(user, "barn:manage")
        elif name in {"stall_start", "stall_end"}:
            require_capability(user, "stall_rest:manage")
            # #1780: the delegator's reach too, for its source, command, receipt and private draft
            from core.delegation import require_for_horse
            await require_for_horse(db, user, "stall_rest:manage", horse)
        elif name == "alert_close":
            from core.barn_scope import DAILY_CHECK_ROLES  # read when used: harnesses stub barn_scope
            if role not in DAILY_CHECK_ROLES: deny()
        elif role not in MANAGERS and not await _plan_draft(db, user, horse, name, record): deny()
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
        state = pending.get("state")   # a list or a mapping is refused here, not raised as a TypeError (#1888)
        if not (state is None or isinstance(state, str) and state in {"unknown", "pending"}): deny("Invalid command state.", 422)
        if "data" in pending:
            data = pending["data"]
            if (adapter not in EXACT_INPUT_ADAPTERS or not isinstance(data, dict) or set(data) - set(_PLAN_INPUT)
                    or any(not isinstance(data[key], _PLAN_INPUT[key]) for key in data)
                    or any(not isinstance(uid, str) for uid in data.get("owner_audience_user_ids") or [])
                    or not _plan_sections(data.get("sections") or {})):
                deny("Invalid held input.", 422)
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
        # The safe transfer categories (routes/horse_transfers.SAFE_TRANSFER_CATEGORIES); health documents follow the horse (FD11).
        if not isinstance(categories, list) or set(categories) - {"identity_public", "ownership_record", "care_summary", "health_documents"}: deny("Unsupported transfer category.", 422)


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


def _care_validate_plan(plan, actor_id, *, kind="mutation"):
    # This fixes operation/proof identity, not a production source or anchor
    # schema. A future fixed policy still must validate every domain reference.
    if kind not in {"mutation", "read"}:
        _care_fail("decision_kind_mismatch")
    if type(plan) is not dict or set(plan) != {
        "operation", "fingerprint", "expected_postimage"
    }:
        _care_fail("unbound_staged_invariant")
    operation = plan["operation"]
    if (type(operation) is not tuple or len(operation) != 5
            or any(type(part) is not str or not part for part in operation)
            or (kind == "mutation" and operation[0] != actor_id)):
        _care_fail("invalid_operation_identity")
    # R1 retains the original operation actor, independently of its current
    # reader. The fixed read policy must bind the exact sealed operation/proof
    # and authorize that reader; this shape check grants no access. The attempt
    # actor and required users guard remain the current reader's identity.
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
        attempt.plan = _care_validate_plan(plan, actor["id"], kind=kind)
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



# ID-W1: canonical facts only. This does not populate _CARE_POLICIES, certify
# installed indexes or authorize any consumer. Context must be constructed from
# authenticated server state and the original validated request, never a draft.
@_care_dataclass(frozen=True)
class PrincipalContext:
    actor_id: str
    requested_barn_id: str | None
    home_barn_id: str
    home_role: object
    barn_id: str
    role: object
    membership_id: str | None = None


@_care_dataclass(frozen=True)
class CanonicalPrincipal:
    context: PrincipalContext
    physical_user_id: object
    user_facts: object
    physical_membership_id: object
    membership_facts: object
    is_provider: bool
    _attempt: object


_PRINCIPAL_MEMBERSHIP_FIELDS = (
    "id", "user_id", "membership_status", "account_type", "barn_id",
    "account_id", "source", "role",
)


def _principal_facts(row, fields):
    # Keep absence distinct from null and prevent caller mutation of evidence.
    # Consumed principal/membership facts are scalar. Structured/malformed
    # authority inputs are unavailable, never normalized into permission.
    facts = {}
    for field in fields:
        value = row.get(field)
        if value is not None and type(value) not in {str, bool, int, float}:
            _care_fail("principal_fact_malformed")
        facts[field] = (field in row, value)
    return _CareMappingProxy(facts)


def _principal_same_facts(left, right):
    return (left.keys() == right.keys() and all(
        left[key][0] is right[key][0]
        and type(left[key][1]) is type(right[key][1])
        and left[key][1] == right[key][1] for key in left))


def _principal_same_context(left, right):
    return all(type(getattr(left, field)) is type(getattr(right, field))
               and getattr(left, field) == getattr(right, field)
               for field in PrincipalContext.__dataclass_fields__)


async def resolve_canonical_principal(db, *, original, session):
    """Resolve and witness fixed principal facts in an already active attempt.

    Requires a separately certified, fixed storage binding (empty by default).
    The result is internal evidence, not an allow decision or client receipt.
    This function neither starts/commits transactions nor installs indexes.
    Any failure requires caller abort; no permissive fallback is available.
    """
    from core import account_memberships as memberships

    # Readiness is checked before database access, even for malformed contexts.
    attempt = memberships._principal_attempt(db, session)
    if type(original) is not PrincipalContext:
        _care_fail("principal_context_unbound")
    if (not isinstance(original.actor_id, str) or not original.actor_id
            or (original.requested_barn_id is not None
                and not isinstance(original.requested_barn_id, str))):
        _care_fail("principal_context_malformed")
    row = await memberships._principal_user(attempt, original.actor_id)
    facts = _principal_facts(row, memberships._PRINCIPAL_USER_FIELDS)
    home_barn = row.get("barn_id") or "primary"
    home_role = row.get("role")
    if (not isinstance(home_barn, str) or not home_barn
            or (home_role and not isinstance(home_role, str))):
        _care_fail("principal_context_malformed")
    requested = (original.requested_barn_id or "").strip()
    selected = None
    member_facts = _CareMappingProxy({})
    physical_member = None
    effective_role, effective_barn = home_role, home_barn
    if requested and requested != home_barn:
        attempt = memberships._principal_attempt(db, session, memberships=True)
        # Follows active_barn's query and exclusions (mirror row, home barn), but
        # not all of its selection: active_barn (since #1465) also sorts by _id
        # before its cap, skips a role_status that is not active, and drops a
        # role-less row, so the oldest current row with a role decides. This read
        # keeps the stored order and takes the first row per barn. Where the two
        # pick different rows, the membership id differs from the request's
        # context and _principal_same_context refuses (principal_selection_changed):
        # it fails closed, never open. A role-less pick refuses below.
        rows = await db.account_memberships.find(
            {"user_id": original.actor_id, "membership_status": "active",
             "account_type": "facility"}, {"_id": 0}, session=session,
        ).to_list(length=100)
        memberships._principal_check(attempt)
        if len(rows) > 100:
            _care_fail("principal_membership_cap_invalid")
        by_barn = {}
        for member in rows:
            _principal_facts(member, _PRINCIPAL_MEMBERSHIP_FIELDS)
            barn = member.get("barn_id") or member.get("account_id")
            if not barn or barn == home_barn or member.get("source") == "users_mirror":
                continue
            if not isinstance(barn, str):
                _care_fail("principal_membership_malformed")
            by_barn.setdefault(barn, member)
        selected = by_barn.get(requested)
        if not selected or not isinstance(selected.get("id"), str) or not selected["id"]:
            _care_fail("principal_membership_unavailable")
        # Keep the selector projection intact, then resolve the stored unique ID
        # to its physical row. Never trust the generated upsert return ID.
        physical = await db.account_memberships.find(
            {"id": {"$eq": selected["id"]}},
            {"_id": 1, **{field: 1 for field in _PRINCIPAL_MEMBERSHIP_FIELDS}},
            session=session,
        ).limit(2).to_list(length=2)
        memberships._principal_check(attempt)
        member_facts = _principal_facts(selected, _PRINCIPAL_MEMBERSHIP_FIELDS)
        if (len(physical) != 1 or physical[0].get("_id") is None
                or not _principal_same_facts(
                    _principal_facts(physical[0], _PRINCIPAL_MEMBERSHIP_FIELDS), member_facts)):
            _care_fail("principal_membership_identity_changed")
        physical_member = _care_copy(physical[0]["_id"])
        # A membership with no role (no key, null, empty or only spaces, as
        # active_barn._role_of reads it) is not one the person can act in: it
        # refuses, and never takes the home role (lead, 13 Nov 2026, with #1465).
        role = selected.get("role")
        if not (isinstance(role, str) and role.strip()):
            _care_fail("principal_role_malformed")
        effective_role = role.strip()
        effective_barn = requested
    actual = PrincipalContext(
        original.actor_id, original.requested_barn_id, home_barn, home_role,
        effective_barn, effective_role, selected["id"] if selected else None,
    )
    if not _principal_same_context(actual, original):
        _care_fail("principal_selection_changed")
    if effective_role and not isinstance(effective_role, str):
        _care_fail("principal_role_malformed")
    provider = (effective_role or "").strip().lower() in {
        "service_provider", "veterinarian", "farrier",
    }
    # A users-row guard protects the membership set only with the certified
    # atomic participant contract; the empty binding cannot grant that claim.
    await memberships._guard_principal(attempt, row)
    return CanonicalPrincipal(actual, _care_copy(row["_id"]), facts,
                              physical_member, member_facts, provider, attempt)


async def revalidate_canonical_principal(db, *, principal, session):
    """Recheck original identity/facts in the SAME attempt before consumption.

    Never renew the original authority basis after a transaction retry. A new
    attempt needs a freshly reviewed consumer contract; errors require abort.
    """
    from core import account_memberships as memberships

    if type(principal) is not CanonicalPrincipal:
        _care_fail("principal_context_unbound")
    attempt = principal._attempt
    if attempt.db is not db or attempt.session is not session:
        _care_fail("principal_attempt_changed")
    memberships._principal_check(attempt)
    current = await resolve_canonical_principal(db, original=principal.context, session=session)
    if (type(current.physical_user_id) is not type(principal.physical_user_id)
            or current.physical_user_id != principal.physical_user_id
            or not _principal_same_facts(current.user_facts, principal.user_facts)
            or type(current.physical_membership_id) is not type(principal.physical_membership_id)
            or current.physical_membership_id != principal.physical_membership_id
            or not _principal_same_facts(current.membership_facts, principal.membership_facts)
            or current.is_provider != principal.is_provider):
        _care_fail("principal_facts_changed")
    return current


def principal_context_from_authenticated_user(user):
    """Project a CURRENT authenticated server principal, never request JSON.

    This pure conversion cannot establish authentication provenance, refresh
    database facts or grant permission. The later guarded resolver must compare
    this selection with canonical rows. Do not pass historical receipt selectors
    or synthesize missing home context from the current effective barn.
    """
    if (type(user) is not dict or not {"id", "home_barn_id", "home_role", "barn_id"} <= user.keys()
            or any(type(user[key]) is not str or not user[key]
                   for key in ("id", "home_barn_id", "barn_id"))):
        _care_fail("principal_server_context_unavailable")
    home_role, role = user["home_role"], user.get("role")
    if any(value is not None and type(value) is not str for value in (home_role, role)):
        _care_fail("principal_server_context_unavailable")
    home, barn = user["home_barn_id"], user["barn_id"]
    membership_id = user.get("active_membership_id")
    if barn == home:
        if membership_id is not None or type(role) is not type(home_role) or role != home_role:
            _care_fail("principal_server_context_inconsistent")
        requested = None
    else:
        if type(membership_id) is not str or not membership_id:
            _care_fail("principal_server_context_inconsistent")
        requested = barn
    return PrincipalContext(user["id"], requested, home, home_role, barn, role, membership_id)


def _principal_evaluation_view(db, session, view):
    if (view is None or db is None or session is None
            or getattr(view, "_db", None) is not db
            or getattr(view, "_session", None) is not session):
        _care_fail("principal_evaluation_view_mismatch")


async def current_principal_context(view, authenticated_user, now):
    """Read-only Provider/Care callback shape; returns selection, not authority.

    `now` belongs to the caller's evaluation; it is not read or certified here.
    No database read/write, clock access, permission/default inference or receipt
    lookup occurs. The consumer must subsequently run guarded orchestration.
    """
    from core import account_memberships as memberships

    db, session = getattr(view, "_db", None), getattr(view, "_session", None)
    _principal_evaluation_view(db, session, view)
    memberships._principal_attempt(db, session)
    return principal_context_from_authenticated_user(authenticated_user)


class PrincipalEvaluation:
    """Opaque same-view evidence of actual principal resolution; never allow."""
    __slots__ = ("__weakref__",)

    def __new__(cls):
        _care_fail("principal_evaluation_unminted")

    def __copy__(self):
        raise TypeError("Principal evaluations cannot be copied")

    def __deepcopy__(self, memo):
        raise TypeError("Principal evaluations cannot be copied")

    def __reduce_ex__(self, protocol):
        raise TypeError("Principal evaluations cannot be serialized")


@_care_dataclass(frozen=True)
class _PrincipalEvaluationRecord:
    db: object
    session: object
    view: object
    original: PrincipalContext
    principal: CanonicalPrincipal


_PRINCIPAL_EVALUATIONS = _CareWeakKeys()
# Hold a view only while preparation is pending; its identity need not be
# hashable or weak-referenceable. A newer attempt supersedes pending work too.
_PRINCIPAL_PREPARATIONS = {}


async def prepare_principal_evaluation(db, *, original, actor_id, barn_id, session, view):
    """Identity-only storage orchestration BEFORE a read-only policy callback.

    No provisional/frozen plan, proof or receipt is required or created. Bind
    actor/barn to the original reviewed command for source review, or to the
    independently validated CURRENT reader for disclosure. This helper supplies
    neither rule. `original` is that principal's context, not receipt selectors.
    Caller owns the transaction and must abort on failure/cancellation. Never
    call this write-bearing phase from a write-free authority evaluator.
    """
    from core import account_memberships as memberships

    pending = (view, object())
    _PRINCIPAL_PREPARATIONS[id(view)] = pending
    try:
        # Invalidate minted AND in-flight evidence before validation/await. Even
        # a failed or cancelled refresh must supersede an older preparation.
        for previous, record in list(_PRINCIPAL_EVALUATIONS.items()):
            if record.view is view:
                _PRINCIPAL_EVALUATIONS.pop(previous, None)
        _principal_evaluation_view(db, session, view)
        if (type(original) is not PrincipalContext
                or type(actor_id) is not str or not actor_id
                or type(barn_id) is not str or not barn_id
                or original.actor_id != actor_id or original.barn_id != barn_id):
            _care_fail("principal_evaluation_context_mismatch")
        original = _care_copy(original)
        principal = await resolve_canonical_principal(db, original=original, session=session)
        _principal_evaluation_view(db, session, view)
        memberships._principal_check(principal._attempt)
        if not _principal_same_context(principal.context, original):
            _care_fail("principal_evaluation_context_mismatch")
        if _PRINCIPAL_PREPARATIONS.get(id(view)) is not pending:
            _care_fail("principal_evaluation_superseded")
        handle = object.__new__(PrincipalEvaluation)
        _PRINCIPAL_EVALUATIONS[handle] = _PrincipalEvaluationRecord(
            db, session, view, original, principal,
        )
        return handle
    finally:
        # An older completion/cancellation cannot clear a newer pending call.
        if _PRINCIPAL_PREPARATIONS.get(id(view)) is pending:
            _PRINCIPAL_PREPARATIONS.pop(id(view), None)


def require_principal_evaluation(handle, *, db, view, session, actor_id, barn_id):
    """Pure same-view/attempt provenance check for a read-only evaluator.

    Returns the actual guarded CanonicalPrincipal, not a policy decision or an
    A/receipt observation. No reads/writes or clock access. Recreate evidence for
    each transaction/view; a principal handle cannot be restored from a draft.
    """
    from core import account_memberships as memberships

    if type(handle) is not PrincipalEvaluation:
        _care_fail("principal_evaluation_unminted")
    record = _PRINCIPAL_EVALUATIONS.get(handle)
    if record is None:
        _care_fail("principal_evaluation_unavailable")
    try:
        _principal_evaluation_view(db, session, view)
        if (record.db is not db or record.session is not session or record.view is not view
                or type(actor_id) is not str or type(barn_id) is not str
                or record.original.actor_id != actor_id or record.original.barn_id != barn_id
                or not _principal_same_context(record.principal.context, record.original)
                or record.principal._attempt.db is not db
                or record.principal._attempt.session is not session):
            _care_fail("principal_evaluation_context_mismatch")
        memberships._principal_check(record.principal._attempt)
        return record.principal
    except BaseException:
        _PRINCIPAL_EVALUATIONS.pop(handle, None)
        raise


def discard_principal_evaluation(handle):
    """Idempotent cleanup of a local handle; no transaction or storage effect."""
    if type(handle) is not PrincipalEvaluation:
        _care_fail("principal_evaluation_unminted")
    _PRINCIPAL_EVALUATIONS.pop(handle, None)
