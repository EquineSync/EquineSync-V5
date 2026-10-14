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
