"""Private input recovery: ciphertext snapshots, never domain commands.

QR-088/090 permit unfinished and unconfirmed input preservation. Activation
requires an explicitly configured durable keyring and retention-policy pin;
this module invents no retention duration and performs no automatic purge.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core import barn_scope, billing_access, comms_features
from core.tenancy import resolve_barn_id
from core.permissions import require_permission

COLLECTION = "private_input_recovery"
MAX_BYTES = 256 * 1024
SCHEMA_VERSION = 1
AI_ROLES = {"admin", "barn_owner", "barn_manager", "trainer", "horse_owner"}
FIELDS = {
    "ai_care_intake": {"sourceIds", "sourceVersion", "photoJobId", "photoVersion", "suppliedDetails", "pendingCreate", "jobId"},
    "ai_care_review": {"clarifications", "pendingConfirmation"},
    "ai_invoice_preparation": {"preparationId", "scope", "sourceSelection", "edits", "selected", "pendingConfirmation", "issueDate", "dueDate"},
    "ai_workflow": {"workflowId", "title", "sources", "edits", "selectedUnitIds", "attempts"},
    "invoice_composer": {"form", "lines", "open", "pendingCreate"},
    "billing_responsibility": {"form", "pendingCreate"},
    "billing_age_confirmation": {"form", "pendingConfirmation"},
    "billing_payer_change": {"form", "pendingApply"},
    "support_ticket": {"form", "pendingCreate"},
    "invoice_quick_item": {"description", "unit_amount", "picked", "pendingCreate"},
    "invoice_send_date": {"due_date", "sendAttempt"},
    "invoice_send_attempts": {"attempts"},
    "ai_intake": {"sourceType", "sourceText", "prompt", "attachment", "pendingCreate"},
    "ai_review": {"reviewNote", "candidateEdits", "candidateDisposition", "pendingSave"},
    "quick_add_owner": {"form"}, "quick_add_rider": {"form"},
    "quick_add_horse": {"form"}, "quick_add_incident": {"form"},
    "care_daily_check": {"check_type", "status", "notes", "payload", "submission_id", "submission"},
    "owner_request": {"request_type", "preferred_contact", "message", "submission"},
    # FF-10-R010: the horse profile's medication order form (C54), and the save it sent whose outcome isn't known yet.
    "medication_order": {"form", "submission"},
}
FORM_FIELDS = {
    "billing_age_confirmation": {"birthdate", "confirm_accuracy", "policy_id"},
    "support_ticket": {"category", "severity", "subject", "message", "preferred_contact"},
    "billing_payer_change": {"source_assignment_id", "target_assignment_id", "effective_date", "items", "periods"},
    "billing_responsibility": {"request_id", "payer_user_id", "subject", "source_reference", "source_version", "reviewed_terms", "effective_from", "effective_through"},
    "invoice_composer": {"service_from", "service_through", "owner_id", "horse_id", "issue_date", "due_date", "notes", "payer_assignment_id", "payer_assignment_version", "rider_id", "student_profile_id", "billing_agreement_id", "attachment_refs"},
    "quick_add_owner": {"full_name", "email", "phone"},
    "quick_add_rider": {"full_name", "age", "skill_level", "goals", "emergency_contact"},
    "quick_add_horse": {"name", "barn_name", "owner_id", "breed", "age", "color", "height_hands", "discipline", "stall", "turnout_group", "status", "feed_plan", "turnout_schedule"},
    "quick_add_incident": {"type", "severity", "horse_id", "medication_name", "dose_given", "dose_expected", "route", "last_seen_location", "containment", "title", "occurred_at", "description", "follow_up"},
    "medication_order": {"name", "dosage", "frequency", "route", "times"},   # the horse is the draft's subject
}
# Per-feature allowlists and current-authority checks remain with their owners.
from core import recovery_profiles, recovery_communications, recovery_onboarding
from core import recovery_ai_care_handoff
from core import recovery_care_editors, recovery_finance, recovery_documents, recovery_workspace, recovery_notifications, recovery_admin_editors, recovery_provider_editors
from core import recovery_schedule_change, recovery_turnout
from core import recovery_horse_ownership
from core import recovery_care_hay
REGISTERED_EDITOR_MODULES = (recovery_turnout, recovery_schedule_change, recovery_ai_care_handoff, recovery_care_editors, recovery_finance, recovery_documents, recovery_workspace, recovery_notifications, recovery_admin_editors, recovery_provider_editors, recovery_horse_ownership, recovery_care_hay)
for module in REGISTERED_EDITOR_MODULES:
    FIELDS.update(module.FIELDS)
    FORM_FIELDS.update(module.FORM_FIELDS)
FIELDS.update(recovery_onboarding.FIELDS)
FIELDS.update(recovery_profiles.FIELDS)
FIELDS.update(recovery_communications.FIELDS)
FORM_FIELDS.update(recovery_onboarding.FORM_FIELDS)
FORM_FIELDS.update(recovery_profiles.FORM_FIELDS)
FORM_FIELDS.update(recovery_communications.FORM_FIELDS)
FIELDS["trainer_billing_binding"] = {"form", "pendingCreate"}
FORM_FIELDS["trainer_billing_binding"] = {"request_id", "program_id", "program_name", "agreement_id", "payer_user_id", "subject", "source_reference", "source_version", "reviewed_terms", "price_cents", "currency", "cadence", "allowance_count", "allowance_unit", "allowance_period", "effective_from", "effective_through", "price_amount", "price_input_version", "proration_method", "custom_count", "group_lesson_quarters"}

# Explicit mounted QuickAdd schemas; generic/unmounted workspaces are not
# registered. Permissions remain those of each existing command endpoint.
QUICK_MODULES = {
    "arena-schedule", "competitions", "emergency-contacts", "emergency-workflows",
    "equipment", "expenses", "forms-signatures", "handoff-reports", "health-documents",
    "health-reminders", "integrations", "pasture-schedule", "payments", "recurring-billing",
    "ride-gps", "staff-scheduling", "stall-map", "time-clock", "training-plans", "waitlist",
    "weight-trends", "farrier-history", "medication-logs", "injury-tracking", "offline-sync",
    "document-scans", "qr-horse-id",
}
QUICK_MODULE_ADAPTERS = {"quick_add_" + name.replace("-", "_"): name for name in QUICK_MODULES}
# Pinned to routes/backlog.py MODULES; tests compare this contract to that
# source registry without importing application startup or provider clients.
_MODULES = {'arena-schedule': {'fields': ['arena_name',
                               'title',
                               'date',
                               'start_time',
                               'end_time',
                               'rental_duration',
                               'status',
                               'visibility',
                               'horse_name',
                               'owner_name',
                               'notes',
                               'lesson_id'],
                    'write_permission': 'barn:manage'},
 'competitions': {'fields': ['show_name', 'horse_name', 'rider_name', 'start_date', 'entry_status', 'results'],
                  'write_permission': 'training:write'},
 'document-scans': {'fields': ['document_type', 'horse_name', 'file_url', 'linked_module', 'scan_status', 'notes'],
                    'write_permission': 'integration:write'},
 'emergency-contacts': {'fields': ['person_name', 'relationship', 'phone', 'horse_name', 'priority', 'notes'],
                        'write_permission': 'communication:write'},
 'emergency-workflows': {'fields': ['horse_name',
                                    'emergency_type',
                                    'primary_contact',
                                    'vet_status',
                                    'owner_status',
                                    'workflow_status',
                                    'started_at',
                                    'notes'],
                         'write_permission': 'communication:write'},
 'equipment': {'fields': ['name', 'category', 'assigned_to', 'condition', 'location', 'serial_number', 'notes'],
               'write_permission': 'operations:write'},
 'expenses': {'fields': ['vendor', 'category', 'amount', 'spent_at', 'receipt_url', 'notes'],
              'write_permission': 'financial:write'},
 'farrier-history': {'fields': ['horse_name',
                                'farrier_name',
                                'scheduled_at',
                                'completed_at',
                                'service_type',
                                'status',
                                'notes'],
                     'write_permission': 'health:write'},
 'forms-signatures': {'fields': ['form_name', 'recipient_name', 'status', 'signature_provider', 'signed_at'],
                      'write_permission': 'document_forms:write'},
 'handoff-reports': {'fields': ['shift_date',
                                'outgoing_staff',
                                'incoming_staff',
                                'area',
                                'summary',
                                'open_items',
                                'linked_task_ids',
                                'evidence_completion_ids',
                                'signoff_user_ids',
                                'priority',
                                'status'],
                     'write_permission': 'staff:write'},
 'health-documents': {'fields': ['horse_name', 'document_type', 'document_url', 'shared_with', 'expires_at', 'notes'],
                      'write_permission': 'health:write'},
 'health-reminders': {'fields': ['horse_name', 'reminder_type', 'due_date', 'provider', 'status', 'notes'],
                      'write_permission': 'health:write'},
 'injury-tracking': {'fields': ['horse_name', 'case_title', 'severity', 'observed_at', 'status', 'care_plan', 'notes'],
                     'write_permission': 'health:write'},
 'integrations': {'fields': ['provider', 'status', 'external_ref', 'notes'], 'write_permission': 'integration:write'},
 'medication-logs': {'fields': ['horse_name',
                                'medication_name',
                                'dosage',
                                'administered_at',
                                'administered_by',
                                'status',
                                'notes'],
                     'write_permission': 'health:write'},
 'offline-sync': {'fields': ['action_type', 'target_module', 'payload_summary', 'captured_at', 'sync_status'],
                  'write_permission': 'integration:write'},
 'pasture-schedule': {'fields': ['pasture',
                                 'group_name',
                                 'horse_names',
                                 'start_time',
                                 'end_time',
                                 'status',
                                 'weather_rule'],
                      'write_permission': 'operations:write'},
 'payments': {'fields': ['owner_name', 'provider', 'autopay_status', 'customer_ref', 'notes'],
              'write_permission': 'financial:write'},
 'qr-horse-id': {'fields': ['horse_name', 'qr_code', 'profile_url', 'stall_location', 'status'],
                 'write_permission': 'integration:write'},
 'recurring-billing': {'fields': ['name', 'owner_name', 'horse_name', 'amount', 'frequency', 'next_run_date', 'status'],
                       'write_permission': 'financial:write'},
 'ride-gps': {'fields': ['horse_name', 'rider_name', 'started_at', 'distance_miles', 'duration_minutes', 'track_url'],
              'write_permission': 'training:write'},
 'staff-scheduling': {'fields': ['staff_name', 'role', 'shift_start', 'shift_end', 'area', 'notes'],
                      'write_permission': 'staff:write'},
 'stall-map': {'fields': ['stall_id', 'horse_name', 'barn_area', 'row', 'column', 'status', 'notes', 'location_override_reason'],
               'write_permission': 'operations:write'},
 'time-clock': {'fields': ['staff_name', 'clock_in', 'clock_out', 'break_minutes', 'notes'],
                'write_permission': 'staff:write'},
 'training-plans': {'fields': ['horse_name', 'trainer_name', 'goal', 'plan_notes', 'target_date', 'status'],
                    'write_permission': 'training:write'},
 'waitlist': {'fields': ['client_name', 'horse_name', 'service_type', 'priority', 'status', 'target_date', 'notes'],
              'write_permission': 'operations:write'},
 'weight-trends': {'fields': ['horse_name', 'recorded_at', 'weight_lbs', 'body_condition', 'notes'],
                   'write_permission': 'health:write'}}
for _adapter, _module in QUICK_MODULE_ADAPTERS.items():
    FORM_FIELDS[_adapter] = set(_MODULES[_module]["fields"])
# RF8/RF9 callers submit stable identity IDs; the legacy module display
# registry still contains derived names. Preserve the actual raw form input.
FORM_FIELDS["quick_add_handoff_reports"].update({"outgoing_staff_user_id", "incoming_staff_user_id", "priority", "status"})
FORM_FIELDS["quick_add_staff_scheduling"].add("staff_user_id")
FORM_FIELDS["quick_add_time_clock"].add("staff_user_id")
FORM_FIELDS["quick_add_arena_schedule"].update({"start_fold", "end_fold"})
FORM_FIELDS["quick_add_training_plans"].update({"horse_id", "trainer_user_id"})
FORM_FIELDS.update({
    "quick_add_inventory": {"category", "name", "quantity", "unit", "reorder_at", "vendor", "cost_per_unit", "notes"},
    "quick_add_lesson": {"rider_id", "horse_id", "start_time", "duration_min", "focus"},
    "quick_add_training": {"horse_id", "date", "discipline", "exercises", "notes", "rating", "homework"},
    "quick_add_document_template": {"document_type", "provider_template_id", "version", "status"},
    "quick_add_document_request": {"template_id", "subject_user_id", "subject_student_profile_id", "minor_status",
                                   "guardian_user_ids", "facility_countersigner_user_id", "expires_at", "note",
                                   "boarding_effective_from", "boarding_effective_through", "purpose", "due_at",
                                   "authorization_horse_id"},   # #1588: the emergency vet authorization's horse
})
for _adapter in FORM_FIELDS:
    if _adapter.startswith("quick_add_"):
        FIELDS[_adapter] = {"form", "submission"}
FORBIDDEN_FIELDS = {"password", "password_hash", "token", "access_token", "refresh_token", "authorization", "secret", "secret_key", "key_b64", "upload_url", "signed_url", "confirmed", "officialsavechecked"}


def fail(status, code, message, **extra):
    raise HTTPException(status, {"code": code, "message": message, **extra})


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def b64(value):
    return base64.b64encode(value).decode()


def unb64(value, length=None):
    try:
        decoded = base64.b64decode(value, validate=True)
        if length is not None and len(decoded) != length:
            raise ValueError
        return decoded
    except (ValueError, TypeError):
        fail(422, "recovery_invalid", "Recovery encryption data is invalid.")


def configuration():
    """No generated defaults, JWT-derived keys, or plaintext fallback."""
    try:
        if os.environ.get("INPUT_RECOVERY_ENABLED", "").lower() != "true":
            raise ValueError
        policy = os.environ.get("INPUT_RECOVERY_RETENTION_POLICY_ID", "").strip()
        active = os.environ.get("INPUT_RECOVERY_ACTIVE_KEY_ID", "").strip()
        encoded = json.loads(os.environ.get("INPUT_RECOVERY_KEYRING_JSON", "{}"))
        keys = {key: base64.b64decode(value, validate=True) for key, value in encoded.items()}
        from core.recovery_disposition import resolve_policy
        resolve_policy(policy)
        if not active or active not in keys or any(len(value) != 32 for value in keys.values()):
            raise ValueError
        return active, keys, policy
    except (ValueError, TypeError, AttributeError):
        fail(503, "recovery_unavailable", "Protected recovery is not configured. Keep this screen open to retain unsaved input.")


def configured():
    """Whether configuration() succeeds, as one boolean for GET /api/health/ready: no key ID, policy ID or value."""
    try:
        configuration()
    except HTTPException:
        return False
    return True


def binding_for(row):
    return {key: row.get(key) for key in (
        "user_id", "barn_id", "adapter", "subject_id", "record_id", "source_version", "draft_id", "schema_version",
    )}


def snapshot_aad(row, revision):
    return canonical({**binding_for(row), "revision": revision})


def _wrap(key, row, active, master):
    nonce = secrets.token_bytes(12)
    return {"key_id": active, "nonce": b64(nonce), "ciphertext": b64(AESGCM(master).encrypt(nonce, key, canonical(binding_for(row))))}


def _unwrap(row, keys):
    wrapped = row["wrapped_key"]
    master = keys.get(wrapped["key_id"])
    if master is None:
        fail(503, "recovery_key_unavailable", "This protected draft's encryption key is unavailable.")
    try:
        return AESGCM(master).decrypt(unb64(wrapped["nonce"], 12), unb64(wrapped["ciphertext"]), canonical(binding_for(row)))
    except InvalidTag:
        fail(503, "recovery_key_unavailable", "This protected draft cannot currently be unlocked.")


def _object(value, allowed):
    if not isinstance(value, dict) or not set(value).issubset(allowed):
        fail(422, "recovery_schema_invalid", "These fields are not registered for private recovery.")


def validate_payload(adapter, payload, context=None):
    if isinstance(payload, dict) and "_recovery_completed" in payload:
        # Private lifecycle marker only: no business fields, command receipt,
        # consent or release authority. Keeping the active key lets a late
        # offline writer retain/decrypt its separate branch for review.
        if adapter not in FIELDS or set(payload) != {"_recovery_completed"} or payload["_recovery_completed"] is not True:
            fail(422, "recovery_schema_invalid", "The private completion marker must not contain form fields.")
        return
    _object(payload, FIELDS[adapter])
    def walk(value, depth=0):
        if depth > 12:
            fail(422, "recovery_schema_invalid", "Recovery data is too deeply nested.")
        if isinstance(value, dict):
            if len(value) > 500 or any(key.lower() in FORBIDDEN_FIELDS or key.startswith("$") or "." in key for key in value):
                fail(422, "recovery_schema_invalid", "Recovery data includes unregistered protected fields.")
            for item in value.values():
                walk(item, depth + 1)
        elif isinstance(value, list):
            if len(value) > 500:
                fail(422, "recovery_schema_invalid", "Recovery data has too many items.")
            for item in value:
                walk(item, depth + 1)
        elif isinstance(value, float) and not math.isfinite(value):
            fail(422, "recovery_schema_invalid", "Recovery data contains an invalid number.")
        elif value is not None and not isinstance(value, (str, int, float, bool)):
            fail(422, "recovery_schema_invalid", "Recovery data must contain field values only.")
    walk(payload)
    if adapter in {"ai_care_intake", "ai_care_review"}:
        from core.recovery_ai_care import validate
        validate(adapter, payload)
    if adapter == "ai_invoice_preparation":
        from core.recovery_ai_invoice import validate as validate_invoice_preparation
        validate_invoice_preparation(payload)
    if adapter == "ai_workflow":
        from core.recovery_ai_workflow import validate
        validate(payload)
    if adapter in FORM_FIELDS and "form" in payload:
        _object(payload["form"], FORM_FIELDS[adapter])
    if adapter == "billing_age_confirmation" and payload.get("pendingConfirmation") is not None:
        _object(payload["pendingConfirmation"], {"request_id", "state"})
    for module in REGISTERED_EDITOR_MODULES:
        if adapter in module.FIELDS:
            pending = payload.get("pendingCreate")
            if pending is not None:
                # Feature-owned opt-in only. A retained original selector is
                # transport data, never current action/read authority.
                retained_scope = adapter in getattr(module, "ORIGINAL_SCOPE_ADAPTERS", ())
                # The same for a held command's exact input (core/recovery_care_editors.EXACT_INPUT_ADAPTERS).
                exact_input = adapter in getattr(module, "EXACT_INPUT_ADAPTERS", ())
                _object(pending, {"request_id", "action", "state"}
                        | ({"original_scope"} if retained_scope else set()) | ({"data"} if exact_input else set()))
                if retained_scope:
                    original = pending.get("original_scope")
                    _object(original, {"actor_id", "barn_id"})
                    if (set(original) != {"actor_id", "barn_id"}
                            or any(type(value) is not str or not value.strip() or len(value) > 256
                                   for value in original.values())):
                        fail(422, "recovery_schema_invalid", "The original action context is unavailable.")
                if not isinstance(pending.get("action"), str) or not 1 <= len(pending["action"]) <= 128:
                    fail(422, "recovery_schema_invalid", "Invalid action reference.")
            module.validate_payload(adapter, payload, context)
    if adapter in recovery_onboarding.FIELDS:
        recovery_onboarding.validate_payload(adapter, payload, context)
    if adapter in recovery_profiles.FIELDS:
        recovery_profiles.validate_payload(adapter, payload)
    if adapter in recovery_communications.FIELDS or adapter in {"trainer_billing_binding", "billing_responsibility"}:
        if payload.get("pendingCreate") is not None:
            _object(payload["pendingCreate"], {"request_id", "state"})
    if payload.get("submission") is not None:
        if adapter == "care_daily_check":
            _object(payload["submission"], {"id", "kind", "path", "body"})
            _object(payload["submission"].get("body"), {"status", "client_write_id", "notes", "payload", "base_amended_at", "check_type", "checked_at"})
            # Nested care values obey the same raw care schema.
            body = payload["submission"]["body"]
            validate_payload("care_daily_check", {key: body[key] for key in ("status", "notes", "payload", "check_type") if key in body})
        elif adapter == "owner_request":
            _object(payload["submission"], {"state", "request_id", "body"})
            if "body" in payload["submission"]:
                _object(payload["submission"]["body"], {"request_type", "message", "preferred_contact", "service_type"})
        elif adapter == "medication_order":
            # The exact order a recovery sends again (FF-10-R010): its request id and the form's own fields, never a
            # horse, which is the draft's subject. The server's replay rechecks authority before it returns anything.
            submission = payload["submission"]
            _object(submission, {"state", "request_id", "body"})
            _object(submission.get("body"), FORM_FIELDS["medication_order"])
            from core.medication_orders import valid_request_id
            if submission.get("state") != "unknown" or not valid_request_id(submission.get("request_id")):
                fail(422, "recovery_schema_invalid", "Invalid pending order reference.")
        elif adapter == "engine_turnout":
            # Exact complete/skip bodies and source binding are checked by
            # the owning registered module above; this is not a generic send.
            pass
        else:
            _object(payload["submission"], {"state", "request_id", "started_at"})
    if adapter == "medication_order":   # each value's type and length (CodeRabbit on #2056): core/medication_orders
        from core.medication_orders import draft_problem
        problem = draft_problem(payload)
        if problem:
            fail(422, "recovery_schema_invalid", problem)
    if adapter == "invoice_send_attempts" and "attempts" in payload:
        if not isinstance(payload["attempts"], dict):
            fail(422, "recovery_schema_invalid", "Invoice send attempts must be an object.")
        for attempt in payload["attempts"].values():
            _object(attempt, {"request_id", "issue_date", "due_date", "attachment_review_hash", "aging_basis_version", "tax_review_version"})
            if "tax_review_version" in attempt and (not isinstance(attempt["tax_review_version"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", attempt["tax_review_version"])):
                fail(422, "recovery_schema_invalid", "Invalid invoice tax review reference.")
            if "aging_basis_version" in attempt and (not isinstance(attempt["aging_basis_version"], str) or not re.fullmatch(r"[0-9a-f]{64}", attempt["aging_basis_version"])):
                fail(422, "recovery_schema_invalid", "Invalid invoice timezone review reference.")
    if adapter == "invoice_composer":
        refs = (payload.get("form") or {}).get("attachment_refs", [])
        if not isinstance(refs, list) or len(refs) > 20:
            fail(422, "recovery_schema_invalid", "Choose at most 20 invoice attachments.")
        for ref in refs:
            _object(ref, {"private_draft_id", "private_attachment_id"})
    if adapter == "message_composer":
        # FF-28-R010 PR 1: as a participant reply's attachment_ids, at most 20 distinct ids of 1-256 characters.
        ids = (payload.get("form") or {}).get("draft_attachment_ids", [])
        if (not isinstance(ids, list) or len(ids) > 20 or any(not isinstance(x, str) or not x or len(x) > 256 for x in ids)
                or len(set(ids)) != len(ids)):
            fail(422, "recovery_schema_invalid", "A message draft keeps at most 20 different files.")
    if adapter == "invoice_composer" and "lines" in payload:
        if not isinstance(payload["lines"], list):
            fail(422, "recovery_schema_invalid", "Invoice recovery lines must be a list.")
        for line in payload["lines"]:
            _object(line, {"id", "description", "quantity", "unit_amount", "placeholder", "catalog_item_id", "service_from", "service_through"})
    if adapter == "billing_payer_change":
        if payload.get("pendingApply") is not None:
            _object(payload["pendingApply"], {"preview_id"})
        items = (payload.get("form") or {}).get("items", [])
        if not isinstance(items, list):
            fail(422, "recovery_schema_invalid", "Selected payer-change items must be a list.")
        for item in items:
            _object(item, {"kind", "id", "period"})
    if adapter == "ai_intake" and payload.get("attachment") is not None:
        _object(payload["attachment"], {"name", "size", "type", "source_id", "sha256", "status"})
    if adapter == "ai_review":
        edits_by_item = payload.get("candidateEdits") or {}
        if not isinstance(edits_by_item, dict):
            fail(422, "recovery_schema_invalid", "Candidate recovery edits must be an object.")
        for edits in edits_by_item.values():
            _object(edits, {"item_name", "name", "category", "quantity", "storage_location", "title", "description", "ticket_type", "priority", "assigned_to", "review_status", "source_confidence", "confidence"})
    if adapter == "care_daily_check" and "payload" in payload:
        sections = {
            "hay_net": {"nets_checked", "nets_refilled", "hay_net_id"},
            "hay_access": {"free_choice_available", "exception"},
            "water": {"bucket_ok", "automatic_waterer_ok", "refilled"},
            "feed": {"given", "missed_reason", "amount_value", "amount_unit"},
            "bedding": {"condition", "top_off_needed", "full_strip_needed"},
            "general": {"observation"},
        }
        _object(payload["payload"], set(sections))
        for section, fields in payload["payload"].items():
            _object(fields, sections[section])


def _daily_check_roles():
    """The ledger's daily-check creators (barn_scope.DAILY_CHECK_ROLES), read when used: test harnesses load this module
    beside a stubbed barn_scope."""
    from core.barn_scope import DAILY_CHECK_ROLES
    return DAILY_CHECK_ROLES


async def _check_experience(db, user, horse_id, kind):
    from core.barn_scope import is_barn_management
    if kind in {"feed", "hay", "hay_net", "water", "bedding"} and not is_barn_management(user):
        profile = await db.horse_care_profiles.find_one({"horse_id": horse_id}) or {}
        required = (profile.get("handling_behavior") or {}).get("required_staff_experience_level")
        ranks = {"novice": 0, "intermediate": 1, "experienced": 2, "advanced": 3}
        if required in ranks and ranks.get(user.get("experience_level") or "novice", 0) < ranks[required]:
            fail(403, "recovery_denied", "This recovery context is unavailable.")


async def authorize(db, user, context, *, allow_historical_ai=False, allow_changed_source=False):
    """Rechecked before every key release, snapshot read/write and discard."""
    adapter = context["adapter"]
    if adapter not in FIELDS:
        fail(422, "recovery_adapter_unknown", "This form does not support protected recovery yet.")
    if (not user.get("id") or user.get("disabled")
            or str(user.get("account_status") or "").strip().lower() in {"disabled", "deleted", "suspended"}
            or str(user.get("status") or "").strip().lower() in {"disabled", "deleted", "suspended"}):
        fail(403, "recovery_denied", "This recovery context is unavailable.")
    if adapter in {"ai_care_intake", "ai_care_review"}:
        from core.recovery_ai_care import authorize
        await authorize(db, user, context)
        return
    if adapter == "ai_invoice_preparation":
        from core.recovery_ai_invoice import authorize as authorize_invoice_preparation
        await authorize_invoice_preparation(db, user, context)
        return
    if adapter == "ai_workflow":
        from core.recovery_ai_workflow import authorize as authorize_workflow
        await authorize_workflow(db, user, context)
        return
    role = barn_scope.role_of(user)
    barn = resolve_barn_id(user)
    subject, record = context.get("subject_id"), context.get("record_id")
    for module in REGISTERED_EDITOR_MODULES:
        if adapter in module.FIELDS:
            await module.authorize(db, user, context)
            return
    if adapter in recovery_onboarding.FIELDS:
        await recovery_onboarding.authorize(db, user, context)
        return
    if adapter in recovery_profiles.FIELDS:
        recovery_profiles.authorize(user, context)
        return
    if adapter in recovery_communications.FIELDS:
        await recovery_communications.authorize(db, user, context)
        return
    if adapter == "trainer_billing_binding":
        from core.trainer_billing_authority import require_recovery_authority
        await require_recovery_authority(db, user, context)
        return
    if adapter == "billing_age_confirmation":
        from core import billing_age
        person = await billing_age.current_person(db, user)
        if (person.get("role") not in billing_age.CONFIRMING_ROLES or subject != person["id"]
                or record is not None or context.get("source_version") != billing_age.POLICY_ID
                or await billing_age.age_conflict(db, person)):
            fail(403, "recovery_denied", "This billing age confirmation is unavailable.")
        return
    if adapter == "support_ticket":
        # Support is the authenticated author's own request; the active-account
        # checks above and current user/barn binding apply on every operation.
        pass
    elif adapter in {"billing_responsibility", "billing_payer_change"}:
        from core.billing_responsibility import require_issuer
        require_issuer(user)
    elif adapter.startswith("invoice_"):
        if adapter == "invoice_composer" and user.get("role") not in billing_access.STAFF_ROLES:
            from core.billing_draft_preparation import require as require_draft
            await require_draft(db, user)
            if any(context.get(k) is not None for k in ("subject_id", "record_id", "source_version")):
                fail(403, "recovery_denied", "Draft preparation uses only the private invoice composer.")
        elif billing_access.billing_access(user) != "staff":
            fail(403, "recovery_denied", "This recovery context is unavailable.")
        if adapter == "invoice_send_date":
            invoice = await db.invoices.find_one({"id": subject, "barn_id": barn})
            if not invoice or invoice.get("status") not in {"draft", "open", "overdue"}:
                fail(404, "recovery_denied", "This recovery context is unavailable.")
    elif adapter.startswith("ai_"):
        if role not in AI_ROLES:
            fail(403, "recovery_denied", "This recovery context is unavailable.")
        if adapter == "ai_review":
            from routes.ai_assistant import _output_version
            job = await db.ai_draft_jobs.find_one({"id": record, "user_id": user["id"], "barn_id": barn})
            if not job or job.get("source_type") in {"care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}:
                fail(404, "recovery_denied", "This recovery context is unavailable.")
            from core.ai_original_sources import output_removed
            if await output_removed(db, job):  # FF-38-R014: no historical draft of a removed output either
                fail(404, "recovery_denied", "This recovery context is unavailable.")
            current_version = _output_version(job)
            historical = current_version != context.get("source_version")
            if historical and not allow_historical_ai:
                fail(409, "recovery_source_changed", "The source changed. Open its current review before restoring edits.")
            return {"historical": historical, "current_source_version": current_version}
    elif adapter in QUICK_MODULE_ADAPTERS:
        mod = _MODULES[QUICK_MODULE_ADAPTERS[adapter]]
        require_permission(user, mod["write_permission"])
    elif adapter == "quick_add_inventory":
        require_permission(user, "barn:manage")
    elif adapter in {"quick_add_lesson", "quick_add_training"}:
        require_permission(user, "training:write")
    elif adapter in {"quick_add_document_template", "quick_add_document_request"}:
        if role not in barn_scope.BARN_MANAGEMENT_ROLES:   # routes.document_signatures.DOCUMENT_MANAGER_ROLES
            fail(403, "recovery_denied", "This recovery context is unavailable.")
    elif adapter == "quick_add_owner":
        barn_scope.require_barn_management(user)
    elif adapter == "quick_add_rider":
        barn_scope.require_barn_lead(user)
    elif adapter == "quick_add_horse":
        if not barn_scope.is_barn_lead(user) and role != "horse_owner":
            fail(403, "recovery_denied", "This recovery context is unavailable.")
    elif adapter == "quick_add_incident":
        # Bound to the current web careWorkflow route, not a new grant.
        if role not in {"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"}:
            fail(403, "recovery_denied", "This recovery context is unavailable.")
    elif adapter == "medication_order":
        # FF-10-R010: the order form's draft is kept exactly where the form is offered, decided as the write decides it
        # (core/medication_orders.quick_entry), and only while both the form and its request ids are switched on.
        from core import medication_orders
        if not (medication_orders.operations_enabled() and medication_orders.quick_entry_enabled()):
            fail(422, "recovery_adapter_unknown", "This form does not support protected recovery yet.")   # as before
        if record is not None or context.get("source_version") is not None:
            fail(422, "recovery_context_invalid", "A medication order draft belongs to its horse alone.")
        if not (await medication_orders.quick_entry(db, user, subject)).get("can_order"):
            fail(404, "recovery_denied", "This recovery context is unavailable.")
    elif adapter in {"care_daily_check", "owner_request"}:
        horse = await db.horses.find_one({"id": subject, "barn_id": barn})
        from core.horse_ledger_grants import is_removed_custodian
        if not horse or is_removed_custodian(user, horse):
            fail(404, "recovery_denied", "This recovery context is unavailable.")
        if adapter == "owner_request":
            # FF-07-R004: a lessee through the lease itself, not the horse's lessee_user_ids.
            from core.provider_lessee_reads import is_active_lessee
            lessee = await is_active_lessee(db, user, horse)
            from core.leasee_grants import is_owner_of
            owner = lessee or is_owner_of(user, horse)
            # B7-5, as horse_ledger's owner request contract: a verified guardian through a link that stands.
            from core import care_item_instructions as cii
            guardian = lessee or (role == "parent" and await cii.guardian_of_minor_owner(db, user, horse, barn))
            if not ((role == "horse_owner" and owner) or (role == "parent" and guardian)):
                fail(404, "recovery_denied", "This recovery context is unavailable.")
        elif record:
            check = await db.horse_daily_check_logs.find_one({"id": record, "horse_id": subject, "barn_id": barn})
            from core.barn_scope import is_barn_management
            if not check or not (is_barn_management(user) or check.get("checked_by_user_id") == user["id"]):
                fail(404, "recovery_denied", "This recovery context is unavailable.")
            # The held-save exit asks by the context its drawer opened, the check as it was then: an amendment it holds
            # changes the check once it applies (RecoveryStore._held_check), so it may ask after the check changed.
            if not allow_changed_source and (check.get("amended_at") or "original") != context.get("source_version"):
                fail(409, "recovery_source_changed",
                     "This check changed. Review the current record before restoring edits.")
            await _check_experience(db, user, subject, check.get("check_type"))
        elif role not in _daily_check_roles():
            fail(403, "recovery_denied", "This recovery context is unavailable.")
        else:
            version = context.get("source_version") or ""
            kind = version.removeprefix("check_type:")
            if version != f"check_type:{kind}" or kind not in {"general", "feed", "hay", "hay_net", "water", "bedding"}:
                fail(422, "recovery_context_invalid", "The daily-check type must be bound to its recovery context.")
            await _check_experience(db, user, subject, kind)


CARE_PLAN_CHANGE = "care_editor_plan_change"
CARE_DAILY_CHECK = "care_daily_check"
# The held-save exit's answers (the lead's ruling on 6c169ce1, #1888, comment 7635444671; RecoveryStore._held_change).
HELD_CHANGES = ("saved", "not_saved", "not_confirmed")


def _held_change_recorded(cleared):
    """A cleared held save's answer as its tombstone recorded it; anything else recorded there confirms nothing."""
    change = cleared.get("change")
    return change if change in HELD_CHANGES else "not_confirmed"


def held_tell(payload):
    """The care-plan save held in a protected draft's snapshot when it tells the owner (its exact input carries
    ``notify_owner`` or an ``owner_*`` field: the owner's copy, the version it was reviewed at, its readers), or None."""
    held = payload.get("pendingCreate") if isinstance(payload.get("pendingCreate"), dict) else {}
    data = held.get("data") if isinstance(held.get("data"), dict) else {}
    return held if data.get("notify_owner") or any(str(key).startswith("owner_") for key in data) else None


SERVICE_REQUEST_EDITOR = "service_request_editor"


async def require_horse_here(db, user, barn, horse_id):
    """A horse a form names: in this barn, and not one whose owner removed this person (FD-27)."""
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn})
    from core.horse_ledger_grants import is_removed_custodian
    if not horse or is_removed_custodian(user, horse):
        fail(404, "recovery_denied", "This recovery context is unavailable.")


async def _horse_here(db, user, row, horse_id, payload=None):
    await require_horse_here(db, user, row["barn_id"], horse_id)


def _unavailable():
    fail(404, "recovery_denied", "This recovery context is unavailable.")


async def _staff_here(db, user, row, user_id, payload=None):
    """A staff member a form names: a user of this barn who holds a staff role."""
    from core.permissions import STAFF_ROLES
    target = await db.users.find_one({"id": user_id, "barn_id": row["barn_id"]})
    if not target or target.get("role") not in STAFF_ROLES:
        _unavailable()


async def _rider_here(db, user, row, rider_id, payload=None):
    if not await db.riders.find_one({"id": rider_id, "barn_id": row["barn_id"]}):
        _unavailable()


async def _plan_trainer(db, user, row, trainer_id, payload=None):
    """A training plan's trainer: a trainer names only themselves; anyone named is a trainer of this barn."""
    if user.get("role") == "trainer" and trainer_id != user["id"]:
        fail(403, "recovery_denied", "This recovery context is unavailable.")
    from core.barn_members import members
    barn = row["barn_id"]
    # A home trainer who has since left still passes: the save decides, and a plan outlives its trainer.
    if not isinstance(trainer_id, str) or (trainer_id not in await members(db, barn, {"trainer"}, only=[trainer_id])
                                           and not await db.users.find_one({"id": trainer_id, "barn_id": barn,
                                                                            "role": "trainer"})):
        _unavailable()


async def _document_template(db, user, row, template_id, payload=None):
    from core.document_workflows import DOCUMENT_TEMPLATES_COLLECTION
    if not await db[DOCUMENT_TEMPLATES_COLLECTION].find_one({"id": template_id, "barn_id": row["barn_id"]}):
        _unavailable()


def _document_person(collection, key):
    """A document request's subject, profile or countersigner: someone of this barn, or, for a boarding agreement's
    subject, an eligible guest; a proposed edit of a boarding (or template-less) request is answered as bad input."""
    async def check(db, user, row, value, payload=None):
        from core import boarding_agreement_terms
        from core.document_workflows import DOCUMENT_TEMPLATES_COLLECTION
        barn = row["barn_id"]
        if await db[collection].find_one({"id": value, "barn_id": barn}):
            return
        form = (payload or {}).get("form") or {}
        template = await db[DOCUMENT_TEMPLATES_COLLECTION].find_one(
            {"id": form["template_id"], "barn_id": barn}) if form.get("template_id") else None
        if form.get("template_id") and template is None:
            _unavailable()   # as before: a template no longer here was answered first
        boarding = (template or {}).get("document_type") == boarding_agreement_terms.DOCUMENT_TYPE
        if boarding and key == "subject_user_id" and await boarding_agreement_terms.eligible_guest_draft_owner(
                db, barn, form, template):
            return
        if (payload or {}).get("submission") is None and (boarding or template is None):
            fail(422, "boarding_draft_input_invalid", "Check the boarding request input and try again.")
        _unavailable()
    return check


async def _guardian_here(db, user, row, guardian_id, payload=None):
    if not await db.users.find_one({"id": guardian_id, "barn_id": row["barn_id"]}):
        _unavailable()


async def _request_here(db, user, row, target_id, payload=None):
    """A decision draft's service request, looked up as a decision would look it up (FD-27,
    ``service_request_fence.decision_clause``); one it can't reach is answered as an id that does not exist."""
    from core import service_request_fence
    from core.tenancy import barn_filter
    fence = await service_request_fence.decision_clause(db, user)
    if not await db.service_requests.find_one(barn_filter(user, {"id": target_id, **fence}), {"id": 1}):
        fail(404, "recovery_denied", "This service request is unavailable.")


async def _invoice_here(db, user, row, invoice_id, payload=None):
    if not await db.invoices.find_one({"id": invoice_id, "barn_id": row["barn_id"]}):
        _unavailable()


async def _billing_payer(db, user, row, payer_id, payload=None):
    from core import billing_responsibility
    await billing_responsibility.require_adult(db, user, payer_id)


async def _billing_subject(db, user, row, value, payload=None):
    kind, _, subject_id = str(value).partition(":")
    collection = {"horse": "horses", "rider": "riders", "student": "student_profiles"}.get(kind)
    if not collection or not subject_id or not await db[collection].find_one({"id": subject_id,
                                                                           "barn_id": row["barn_id"]}):
        _unavailable()


async def _trainer_program(db, user, row, program_id, payload=None):
    from core import trainer_billing_authority as tba
    await tba.require_program_owner(db, user, program_id)


async def _trainer_agreement(db, user, row, agreement_id, payload=None):
    """An active agreement of the draft's program, which the trainer still owns (asked again when the program
    changes)."""
    from core import trainer_billing_authority as tba
    from core.tenancy import barn_filter
    if _named(payload, "program_id"):
        await tba.require_program_owner(db, user, _named(payload, "program_id"))
    query = barn_filter(user, {"id": agreement_id, "program_id": _named(payload, "program_id"), "status": "active"})
    if not await db[tba.AGREEMENTS].find_one(query, {"_id": 0, "id": 1}):
        raise HTTPException(404, "Agreement unavailable")


async def _trainer_payer(db, user, row, payer_id, payload=None):
    from core import trainer_billing_authority as tba
    await tba.br.require_adult(db, user, payer_id)


async def _trainer_beneficiary(db, user, row, value, payload=None):
    """The service beneficiary: one of the payer's when a payer is named (asked again when the payer changes)."""
    from core import trainer_billing_authority as tba
    from core.tenancy import barn_filter
    kind, separator, subject_id = str(value).partition(":")
    if not separator or kind not in {"horse", "rider", "student"} or not subject_id:
        raise HTTPException(422, "Invalid service beneficiary")
    payer = _named(payload, "payer_user_id")
    if payer:
        await tba.subject(db, user, payer, kind, subject_id)
        return
    collection = {"horse": "horses", "rider": "riders", "student": "student_profiles"}[kind]
    if not await db[collection].find_one(barn_filter(user, {"id": subject_id}), {"_id": 0, "id": 1}):
        raise HTTPException(404, "Service beneficiary unavailable")


async def _provider_horse(db, user, row, horse_id, payload=None):
    from core import recovery_provider_editors
    await recovery_provider_editors.require_provider_horse_access(db, user, horse_id)


async def _provider_recipient(db, user, row, to_user_id, payload=None):
    """A provider message's recipient: still one for its horse (asked again when the horse changes)."""
    horse_id = _named(payload, "horse_id")
    if not horse_id:
        return
    from core.provider_messaging import recipients_for_horse
    if to_user_id not in (await recipients_for_horse(db, user, horse_id))["recipient_ids"]:
        raise HTTPException(403, "This recipient is no longer available for the selected horse")


# Add forms (the lead on #1700, 18 Dec 2026, 7825164368, item 2): a reference a barn-wide form's draft names is asked
# only of a save that newly names it (it differs from the snapshot it replaces, or there is none), never on opening,
# reading, export or restore; each command still asks on submit. One table, read by refuse_a_new_name and skipped by
# validate_subject_fields. Horses first; staff, billing and provider follow, one PR each.
NEW_NAME_REFERENCES = {adapter: {"horse_id": _horse_here} for adapter in (
    "quick_add_incident", "quick_add_lesson", "quick_add_training", "quick_add_training_plans",
    "invoice_composer", "message_composer")}
# People (PR 3): staff, the training plan's trainer, the lesson's rider, and the document request's template and people,
# asked in the order they were before (template first, then subject, countersigner and guardians).
NEW_NAME_REFERENCES.update({
    "quick_add_staff_scheduling": {"staff_user_id": _staff_here},
    "quick_add_time_clock": {"staff_user_id": _staff_here},
    "quick_add_handoff_reports": {"outgoing_staff_user_id": _staff_here, "incoming_staff_user_id": _staff_here},
    "quick_add_document_request": {
        "template_id": _document_template,
        "subject_student_profile_id": _document_person("student_profiles", "subject_student_profile_id"),
        "subject_user_id": _document_person("users", "subject_user_id"),
        "facility_countersigner_user_id": _document_person("users", "facility_countersigner_user_id"),
        "guardian_user_ids": _guardian_here,
        "authorization_horse_id": _horse_here},
})
NEW_NAME_REFERENCES["quick_add_lesson"]["rider_id"] = _rider_here
NEW_NAME_REFERENCES["quick_add_training_plans"]["trainer_user_id"] = _plan_trainer
# Billing, provider and the decision drafts (PR 4; the decision drafts on the lead's word on #2111, 7830347890), in the
# order they were asked before. Invoice send attempts name their invoices by the keys of ``attempts``.
NEW_NAME_REFERENCES.update({
    "service_decision_notice": {"target_id": _request_here},
    "service_decision_portal": {"target_id": _request_here},
    "invoice_send_attempts": {"attempts": _invoice_here},
    "billing_responsibility": {"payer_user_id": _billing_payer, "subject": _billing_subject},
    "trainer_billing_binding": {"program_id": _trainer_program, "agreement_id": _trainer_agreement,
                                "payer_user_id": _trainer_payer, "subject": _trainer_beneficiary},
    "provider_reminder_editor": {"horse_id": _provider_horse},
    "provider_document_editor": {"horse_id": _provider_horse},
    "provider_message_editor": {"horse_id": _provider_horse, "to_user_id": _provider_recipient},
})


# A name whose check reads other fields is asked again when they change: a document request's subject may be an eligible
# guest only for a boarding template and an adult profile (boarding_agreement_terms.eligible_guest_draft_owner).
ASKED_AGAIN_WITH = {"quick_add_document_request": {"subject_user_id": ("template_id", "subject_student_profile_id")},
                    "trainer_billing_binding": {"agreement_id": ("program_id",), "subject": ("payer_user_id",)},
                    "provider_message_editor": {"to_user_id": ("horse_id",)}}
# Names kept outside the form: invoice send attempts are keyed by the invoice they send.
OUTSIDE_FORM = {"attempts"}


def _named(snapshot, field):
    if field in OUTSIDE_FORM:
        value = (snapshot or {}).get(field)
        return list(value) if isinstance(value, dict) else value
    form = (snapshot or {}).get("form")
    return form.get(field) if isinstance(form, dict) else None


def _names(value, field):
    """The names a field holds: one id (none for an empty value, or a horse's "__none__"), or each of a guardian list,
    kept as a list or typed as comma-separated ids."""
    if field in ("guardian_user_ids", "attempts"):
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, (list, tuple, dict)):
            return list(value)
        return [value] if value else []
    return [] if not value or (field == "horse_id" and value == "__none__") else [value]


def _money(value):
    try:
        return None if value in (None, "") else Decimal(str(value)).normalize()
    except (InvalidOperation, ValueError, TypeError):
        return None


async def _withhold_quick_items(db, barn_id, payload):
    """The invoice composer's own fields: a line added from the barn's quick items (``catalog_item_id``) had its
    description and price filled from the barn's list, and the held create repeats them. A field is withheld while it
    still reads as the barn's item (its description, or its price now or before a change, ``price_history``); one the
    person retyped is theirs and stays. With the item gone the two can't be told apart, so both are withheld. The line
    keeps its id, quantity and dates, the held create its request id, so a pending create is still reconciled."""
    held = payload.get("pendingCreate")
    body = held.get("body") if isinstance(held, dict) else None
    rows = [*(payload.get("lines") if isinstance(payload.get("lines"), list) else []),
            *(body.get("items") if isinstance(body, dict) and isinstance(body.get("items"), list) else [])]
    ids = sorted({row.get("catalog_item_id") for row in rows
                  if isinstance(row, dict) and isinstance(row.get("catalog_item_id"), str)})
    items = {item["id"]: item for item in await db.invoice_quick_items.find(
        {"barn_id": barn_id, "id": {"$in": ids}}, {"_id": 0, "id": 1, "description": 1, "unit_amount": 1,
                                                    "price_history": 1}).to_list(len(ids))} if ids else {}

    def own(line, blank):
        if not isinstance(line, dict) or not line.get("catalog_item_id"):
            return line
        item = items.get(line["catalog_item_id"]) if isinstance(line["catalog_item_id"], str) else None
        withheld = {"description", "unit_amount"}
        if item is not None:
            prices = {_money(item.get("unit_amount"))} | {_money(entry.get("unit_amount"))
                                                         for entry in item.get("price_history") or []
                                                         if isinstance(entry, dict)}
            if str(line.get("description") or "").strip() != str(item.get("description") or "").strip():
                withheld.discard("description")
            if _money(line.get("unit_amount")) not in prices - {None}:
                withheld.discard("unit_amount")
        kept = {key: value for key, value in line.items() if key not in withheld}
        return kept | {key: value for key, value in blank.items() if key in withheld}
    released = dict(payload)
    if isinstance(released.get("lines"), list):
        released["lines"] = [own(line, {"description": "", "unit_amount": ""}) for line in released["lines"]]
    held = released.get("pendingCreate")
    body = held.get("body") if isinstance(held, dict) else None
    if isinstance(body, dict) and isinstance(body.get("items"), list):
        released["pendingCreate"] = {**held, "body": {**body, "items": [own(item, {}) for item in body["items"]]}}
    return released


# What a barn-wide draft can hold that the barn supplied, withheld once a reference it names is lost (the same ruling:
# FD-27 lets a person keep their own input). The other adapters in NEW_NAME_REFERENCES hold only their person's input.
# Each is ``async (db, barn_id, payload) -> payload``; every adapter here must be one in NEW_NAME_REFERENCES.
BARN_SUPPLIED = {"invoice_composer": _withhold_quick_items}


async def a_reference_is_lost(db, user, row, payload):
    """Whether a reference this draft names is one its person may no longer name (the check a new save would make)."""
    for field, check in NEW_NAME_REFERENCES.get(row["adapter"], {}).items():
        for value in _names(_named(payload, field), field):
            try:
                await check(db, user, row, value, payload)
            except HTTPException as exc:
                if exc.status_code in (403, 404, 422):
                    return True
                raise
    return False


async def own_input(db, user, row, payload):
    """The snapshot as it may be released: whole, or, once a reference it names is lost, without what the barn
    supplied. Opening, reading and export release this; the stored copy is not rewritten."""
    withhold = BARN_SUPPLIED.get(row["adapter"])
    if withhold is None or not await a_reference_is_lost(db, user, row, payload):
        return payload
    return await withhold(db, row["barn_id"], payload)


async def refuse_a_new_name(db, user, row, previous, payload):
    """FD-27 for a save (the lead on #1700, 17 Dec, 7809720224): a new snapshot may not newly name a record the person
    may no longer act on. Asked only when the name changes from the snapshot it replaces, so a draft from before a
    removal still opens, keeps its own words and can be changed, settled and cleared; opening, export and restore are
    unchanged. A decision draft's request is looked up as a decision would look it up
    (``service_request_fence.decision_clause``), and one it can't reach is answered as an id that does not exist. The
    service-request editor's horse is asked as it was on every save before, in the barn, unfenced and then
    ``authorize_horse`` (a lease that ended, for one), but only when it is a new name; ``create_preflight`` still
    refuses the request itself. The barn-wide forms in ``NEW_NAME_REFERENCES`` are asked the same way."""
    def named(snapshot, field="target_id"):
        return _named(snapshot, field)
    again = ASKED_AGAIN_WITH.get(row["adapter"], {})
    for field, check in NEW_NAME_REFERENCES.get(row["adapter"], {}).items():
        before = _names(named(previous, field), field)
        if any(named(payload, other) != named(previous, other) for other in again.get(field, ())):
            before = []
        for value in _names(named(payload, field), field):
            if value not in before:
                await check(db, user, row, value, payload)
    if row["adapter"] == SERVICE_REQUEST_EDITOR:
        horse_id = named(payload, "horse_id")
        if not horse_id or horse_id == "__none__" or horse_id == named(previous, "horse_id"):
            return
        await require_horse_here(db, user, row["barn_id"], horse_id)
        from core.service_editor_commands import authorize_horse
        await authorize_horse(db, user, horse_id)
        return
    # The decision drafts' request is in NEW_NAME_REFERENCES (_request_here), asked above.


async def validate_subject_fields(db, user, row, payload):
    """Editable references cannot become a shortcut around subject access."""
    barn = row["barn_id"]
    form = payload.get("form") or {}
    horse_id = form.get("horse_id") if isinstance(form, dict) else None
    if row["adapter"] in recovery_provider_editors.FIELDS:
        # Their horse and message recipient are asked only of a new name (NEW_NAME_REFERENCES); each command still asks.
        return
    # The service-request editor's horse, and the horse of a barn-wide form in NEW_NAME_REFERENCES, are asked only of a
    # new name (refuse_a_new_name), never on opening. Every form naming a horse is one of those today; this stays for
    # any form added without an entry.
    if (horse_id and horse_id != "__none__" and row["adapter"] != SERVICE_REQUEST_EDITOR
            and "horse_id" not in NEW_NAME_REFERENCES.get(row["adapter"], {})):
        await require_horse_here(db, user, barn, horse_id)
    adapter = row["adapter"]
    if adapter == CARE_PLAN_CHANGE:
        # The B12 recheck of 93696836, correction 2: a held care-plan save that tells the owner keeps the owner's copy,
        # its reviewed version and its readers in its exact input. Its snapshot, its key and its export are released
        # only to someone who may tell the owner now, read as the save and its recovery read them (a manager demoted
        # to plan-only authority on the same account is refused, plan_fields_only); a plain draft, as before.
        if held_tell(payload) is not None:
            from core import owner_update_publication as publication
            await publication.confirm_publisher(db, user, row.get("subject_id"), may=publication.may_tell_the_owner,
                                                hold=False)
    if adapter == "participant_reply":
        from core.participant_replies import validate_recovery_fields
        await validate_recovery_fields(db, user, row, payload)
    # The decision drafts' request, the trainer billing and billing responsibility references and the invoices of send
    # attempts are asked only of a new name (NEW_NAME_REFERENCES, refuse_a_new_name). The trainer must still be one.
    if adapter == "trainer_billing_binding":
        from core import trainer_billing_authority
        await trainer_billing_authority.require_trainer(db, user)
    # Staff, the training plan's trainer, the lesson's rider and the document request's template and people are asked
    # only of a new name (NEW_NAME_REFERENCES, refuse_a_new_name), never on opening.
    if adapter == "care_daily_check" and payload.get("submission"):
        command = payload["submission"]
        expected_kind = "daily_check_amend" if row.get("record_id") else "daily_check"
        expected_path = f"/horse-ledger/{row['subject_id']}/daily-checks" + (f"/{row['record_id']}" if row.get("record_id") else "")
        if (command.get("kind") != expected_kind or command.get("path") != expected_path
                or not command.get("id") or command["body"].get("client_write_id") != command["id"]):
            fail(422, "recovery_context_invalid", "This submitted care action belongs to a different context.")
        if not row.get("record_id") and row.get("source_version") != f"check_type:{command['body'].get('check_type')}":
            fail(422, "recovery_context_invalid", "This submitted care action has a different check type.")
    if row["adapter"] == "care_daily_check" and not row.get("record_id"):
        kind = payload.get("check_type")
        if kind is not None and row.get("source_version") != f"check_type:{kind}":
            fail(422, "recovery_context_invalid", "These inputs belong to a different daily-check type.")


class RecoveryStore:
    def __init__(self, db):
        self.db = db
        self.rows = db[COLLECTION]

    async def _owned(self, draft_id, user, *, active=True, discarding=False):
        query = {"draft_id": draft_id, "user_id": user["id"], "barn_id": resolve_barn_id(user)}
        if active:
            query["state"] = "active"
        row = await self.rows.find_one(query)
        if not row:
            fail(404, "recovery_not_found", "This private recovery draft is unavailable.")
        try:
            await authorize(self.db, user, row)
        except HTTPException as exc:
            # A person may always discard (tombstone) their own private copy: a 404 or 409
            # here means the record is gone, removed (FF-38-R014) or changed, or the person's
            # current access to it changed, and none of that may hold the copy indefinitely.
            # 401, 403 and 422 (session, account, unknown adapter) still stop the discard;
            # in-flight commands are refused by discard's own pending check.
            if not discarding or exc.status_code not in (404, 409):
                raise
        return row

    def _decrypt_snapshot(self, row, key):
        snapshot = row.get("snapshot")
        if snapshot is None:
            return {}
        try:
            plain = AESGCM(key).decrypt(unb64(snapshot["nonce_b64"], 12), unb64(snapshot["ciphertext_b64"]), snapshot_aad(row, snapshot["revision"]))
            return json.loads(plain)
        except (InvalidTag, ValueError, UnicodeDecodeError):
            fail(422, "recovery_invalid", "The encrypted recovery snapshot could not be verified.")

    async def _response(self, row, user, keys):
        from core.recovery_disposition import require_current_policy
        require_current_policy(row)
        key = _unwrap(row, keys)
        # Current referenced-subject and experience permissions also apply
        # before releasing an older snapshot/key, not only on its first write.
        payload = self._decrypt_snapshot(row, key)
        await validate_subject_fields(self.db, user, row, payload)
        from core.recovery_source_dependencies import record_snapshot_sources
        await record_snapshot_sources(self.db, row, payload)
        snapshot = row.get("snapshot")
        released = await own_input(self.db, user, row, payload)
        if snapshot is not None and released != payload:
            # Re-encrypted under the same per-draft key with a fresh nonce, as core/recovery_intake_redaction stores a
            # redacted copy; this one is not stored, so the full copy is back once the reference is.
            nonce = secrets.token_bytes(12)
            cipher = AESGCM(key).encrypt(nonce, canonical(released), snapshot_aad(row, snapshot["revision"]))
            snapshot = {**snapshot, "nonce_b64": b64(nonce), "ciphertext_b64": b64(cipher)}
        # The write the stored snapshot came from: the server may re-encrypt a snapshot it redacted
        # (core/recovery_intake_redaction), so a client recognises its own lost-response write by this id.
        last = row.get("last_write") or {}
        snapshot_write_id = last.get("write_id") if row.get("snapshot") and (last.get("receipt") or {}).get("revision") == row["snapshot"].get("revision") else None
        return {**{k: row.get(k) for k in ("draft_id", "adapter", "subject_id", "record_id", "source_version",
                                           "schema_version", "revision", "updated_at")},
                "snapshot": snapshot,
                "snapshot_write_id": snapshot_write_id,
                "binding": binding_for(row), "key_b64": b64(key), "retention_policy_id": row["retention_policy_id"]}

    @staticmethod
    def _scope(user, context):
        """The exact protected context a form opens its default draft in, and its key."""
        scope = {k: context.get(k) for k in ("adapter", "subject_id", "record_id", "source_version")}
        scope.update(user_id=user["id"], barn_id=resolve_barn_id(user))
        return scope, hashlib.sha256(canonical(scope)).hexdigest()

    async def open(self, user, context):
        active, keys, policy = configuration()
        await authorize(self.db, user, context)
        if context.get("draft_id"):
            row = await self._owned(context["draft_id"], user)
            if any(row.get(k) != context.get(k) for k in ("adapter", "subject_id", "record_id", "source_version")):
                fail(409, "recovery_context_changed", "This private draft belongs to another context.")
            return await self._response(row, user, keys)
        if context["adapter"] == comms_features.PAPERWORK_RENEWAL and not comms_features.enabled(comms_features.PAPERWORK_RENEWAL):
            fail(404, "recovery_not_offered", "Paperwork renewal changes are unavailable.")
        scope, scope_key = self._scope(user, context)
        # One active default draft per exact protected context. Concurrent
        # tab updates are revision fenced; a discarded row remains separate.
        await self.rows.create_index([("scope_key", 1)], unique=True, partialFilterExpression={"state": "active"}, name="active_recovery_scope")
        row = await self.rows.find_one({"scope_key": scope_key, "state": "active"})
        if row is None:
            stamp = now()
            row = {**scope, "_id": str(uuid.uuid4()), "scope_key": scope_key, "state": "active", "schema_version": SCHEMA_VERSION,
                   "revision": 0, "snapshot": None, "created_at": stamp, "updated_at": stamp, "retention_policy_id": policy}
            row["draft_id"] = row["_id"]
            row["wrapped_key"] = _wrap(secrets.token_bytes(32), row, active, keys[active])
            if row["adapter"] == "ai_review":
                from core.ai_historical_recovery import capture_original_output
                row["ai_original_output"] = await capture_original_output(self.db, user, row, _unwrap(row, keys))
            try:
                await self.rows.insert_one(row)
            except DuplicateKeyError:
                row = await self.rows.find_one({"scope_key": scope_key, "state": "active"})
                if row is None:
                    fail(409, "recovery_conflict", "The recovery context changed. Reopen this form.")
        return await self._response(row, user, keys)

    async def held_save(self, user, context, *, clear=False):
        """#1888, the lead's ruling on 4015cd75 (item 2): the way out for someone whose care-plan form holds a save that
        tells the owner once they may no longer tell the owner. The form does not open for them (its snapshot and key
        are the owner's copy, ``validate_subject_fields``), Check saved action is refused and discarding waits on the
        save. Asked by the form's own context, this says only what is known of their change (``_held_change``: saved,
        not saved, or not confirmed); with ``clear`` it also tombstones the held draft, as a discard does, so that the
        form opens empty for a plain change. It releases nothing of the owner's copy, the version it was reviewed at,
        its readers or the held input, and it neither completes, repeats nor publishes anything: an owner update
        already published stays published and readable in the app, and its email, if it was not queued, is not queued
        by this. The clear reconciles the held command: the tombstone is an ordinary discard to disposition (its 30-day
        window), and restoring it makes it the held save again (core/recovery_custody.restore_draft). A clear is
        answered again, as it was, while it is the newest discard of the form's context (its answer may be lost).
        Refused (409) to someone who may still tell the owner (their way is Check saved action) and for a held save
        that tells no owner (the form opens). The daily check's drawer asks it too, for the queued command its draft
        holds (``_held_check``, #1700): the same three answers, and the same clear."""
        _, keys, _ = configuration()
        if context.get("adapter") not in (CARE_PLAN_CHANGE, CARE_DAILY_CHECK):
            fail(404, "recovery_not_found", "This private recovery draft is unavailable.")
        await authorize(self.db, user, context, allow_changed_source=context["adapter"] == CARE_DAILY_CHECK)
        _, scope_key = self._scope(user, context)
        row = await self.rows.find_one({"scope_key": scope_key, "state": "active"})
        if row is None:
            # The fresh review of ed8b7a82 (finding 1): a clear whose answer was lost is answered again, as it was. Only
            # while it is this context's newest discard (the fresh review of 1b928830, finding 2): once the form has
            # opened a new draft and that draft is discarded too, or the cleared draft is restored, it is not.
            # Every plan-only Care Ledger asks this, so it reads an index (the fresh review of 4cb684ee, finding 6).
            await self.rows.create_index([("scope_key", 1), ("state", 1), ("discarded_at", -1)], name="recovery_scope_discards")
            done = await self.rows.find_one({"scope_key": scope_key, "user_id": user["id"], "barn_id": resolve_barn_id(user),
                                             "state": "discarded"},
                                            {"_id": 0, "held_save_cleared": 1}, sort=[("discarded_at", -1)])
            if done is None or not isinstance(done.get("held_save_cleared"), dict):
                fail(404, "recovery_not_found", "This private recovery draft is unavailable.")
            return {"change": _held_change_recorded(done["held_save_cleared"]), "cleared": True}
        from core.recovery_disposition import require_current_policy
        require_current_policy(row)
        snapshot = self._decrypt_snapshot(row, _unwrap(row, keys))
        if context["adapter"] == CARE_DAILY_CHECK:
            change = await self._held_check(user, snapshot)
        else:
            change = await self._held_tell_change(user, row, snapshot)
        if clear:
            updated = await self.rows.find_one_and_update(
                {"_id": row["_id"], "state": "active", "revision": row["revision"]},
                # The fresh review of 1b928830 (finding 1): the clear reconciles the held command, so disposition treats
                # the tombstone as an ordinary discard, not a command still waiting on its outcome.
                {"$set": {"state": "discarded", "discarded_at": now(), "discarded_revision": row["revision"],
                          "held_save_cleared": {"change": change},
                          "lifecycle.unresolved_command": False, "lifecycle.outcome": "held_save_cleared"},
                 "$inc": {"revision": 1}},
                return_document=ReturnDocument.AFTER)
            if updated is None:
                # The fresh review of 21ec116f (finding 4): a clear sent at the same time (another tab, or a retry while
                # the first still ran) cleared it first; this one is answered as that clear was.
                now_row = await self.rows.find_one({"_id": row["_id"]}, {"_id": 0, "state": 1, "held_save_cleared": 1})
                done = (now_row or {}).get("held_save_cleared")
                if (now_row or {}).get("state") == "discarded" and isinstance(done, dict):
                    return {"change": _held_change_recorded(done), "cleared": True}
                fail(409, "recovery_conflict", "This draft changed before it could be cleared.")
        return {"change": change, "cleared": bool(clear)}

    async def _held_tell_change(self, user, row, snapshot):
        """The care-plan form's held save (#1888): only a save that tells the owner, held by someone who may no longer
        tell the owner, and what is known of its change (``_held_change``)."""
        held = held_tell(snapshot)
        # A held save always carries its request id: the draft refuses one without
        # (recovery_care_editors.validate_payload, 422 "Invalid command identity"), so the form's open and this exit
        # judge the same saves.
        if held is None or not isinstance(held.get("request_id"), str) or not held["request_id"]:
            fail(409, "held_save_not_told", "This form holds no save that tells the owner. Open the form to continue.")
        from core import owner_update_publication as publication
        try:
            await publication.confirm_publisher(self.db, user, row.get("subject_id"),
                                                may=publication.may_tell_the_owner, hold=False)
        except HTTPException as refused:
            if refused.status_code != 403:
                raise
        else:
            fail(409, "held_save_still_yours",
                 "You may still tell the owner. Open the form and use Check saved action.")
        return await self._held_change(user, row, held)

    async def _held_check(self, user, snapshot):
        """The daily check's held command (#1700, the lead's word 7883259487): its drawer saves the draft holding the
        queued command, hands it to the device's write queue, then completes the draft. A tab closed in between leaves
        the draft holding a command the queue may already have sent and retired, so Record Check is refused and the
        draft cannot be deleted. What is known of it, from this barn's records and this person's own: ``saved`` where
        their check with the command's id is on the ledger (staff writing it from the duplicate review records it so,
        routes/sync_conflicts._write_held_daily_check) or its amendment is recorded on the check; ``not_confirmed``
        where it went to that review and is not on the ledger (still held, the existing record kept, or the check it
        wrote is not here), or for an amendment, where it is held for review as a change that arrived after a newer
        edit; otherwise ``not_saved``: not on the ledger now. It reads only; nothing is recorded."""
        command = snapshot.get("submission") if isinstance(snapshot, dict) else None
        if not isinstance(command, dict) or not isinstance(command.get("id"), str) or not command["id"]:
            fail(409, "held_check_not_held", "This check holds no sent action. Open the form to continue.")
        barn, command_id = resolve_barn_id(user), command["id"]
        checks = self.db.horse_daily_check_logs
        if command.get("kind") == "daily_check_amend":
            # The drawer's draft is bound to the check it amends (validate_subject_fields: its kind and path), so the
            # check is the one named in the command's path.
            check_id = command.get("path", "").rsplit("/", 1)[-1]
            check = await checks.find_one({"id": check_id, "barn_id": barn}, {
                "_id": 0, "last_amend_client_write_id": 1, "applied_amend_client_write_ids": 1})
            applied = (check or {}).get("applied_amend_client_write_ids") or []
            recorded = bool(check) and (check.get("last_amend_client_write_id") == command_id or command_id in applied)
            if recorded:
                return "saved"
            # FF-39-R006 D5: a change that arrived after a newer edit is held for staff review, not applied.
            from core import field_reliability as fr
            review = await self.db[fr.SYNC_CONFLICTS].find_one(
                {"barn_id": barn, "kind": "daily_check_amend", "incoming_client_write_id": command_id,
                 "queued_by_user_id": user["id"]}, {"_id": 1})
            return "not_saved" if review is None else "not_confirmed"
        if await checks.find_one({"barn_id": barn, "client_write_id": command_id, "checked_by_user_id": user["id"]},
                                 {"_id": 1}):
            return "saved"
        from core import field_reliability as fr
        review = await self.db[fr.SYNC_CONFLICTS].find_one(
            {"barn_id": barn, "kind": "daily_check", "incoming_client_write_id": command_id,
             "queued_by_user_id": user["id"]}, {"_id": 1})
        return "not_saved" if review is None else "not_confirmed"

    async def _held_change(self, user, row, held):
        """What is known of the held save's change (the lead's ruling on 6c169ce1, #1888, comment 7635444671).
        ``saved`` where it is proven: a care-plan change of this horse and barn made by its command (as the receipt read
        finds it, routes/horse_ledger._claimed_change), or named by its completed result. ``not_saved`` only where no
        claim of the held request exists: the save was never received. Otherwise ``not_confirmed``: claimed, with no
        history row and no completed result, the save may still be running, or may have stopped after its care-profile
        write and before its history row (routes/horse_ledger.py), so the change may be partly recorded (as the direct
        route's ``care_plan_change_unfinished`` says)."""
        from core import editor_commands
        claim = await self.db[editor_commands.COLLECTION].find_one(
            editor_commands.identity(user, CARE_PLAN_CHANGE, held.get("action") or "save", held["request_id"]),
            {"_id": 1, "state": 1, "result": 1})
        if claim is None:
            return "not_saved"
        scope = {"horse_id": row.get("subject_id"), "barn_id": resolve_barn_id(user)}
        if await self.db.care_plan_changes.find_one({**scope, "editor_command_id": claim["_id"]}, {"_id": 1}):
            return "saved"
        named = (claim.get("result") or {}).get("id") if isinstance(claim.get("result"), dict) else None
        if (claim.get("state") == "completed" and isinstance(named, str) and named
                and await self.db.care_plan_changes.find_one({**scope, "id": named}, {"_id": 1})):
            return "saved"
        return "not_confirmed"

    async def _holds_input(self, row):
        """Whether the server itself knows of input on this row: text, a completion marker, a preserved file, or a device
        that reported unsaved words. False doesn't make it empty. Opening a conversation makes a row before a word is typed,
        and words typed after a correction are refused, so they may exist only on the device (see discover)."""
        if row.get("snapshot") or row.get("revision") or row.get("lifecycle"):
            return True
        from core.recovery_attachments import COLLECTION
        scope = {"draft_id": row["draft_id"], "state": {"$ne": "discarded"}}
        return (await self.db[COLLECTION].find_one(scope, {"_id": 1}) is not None
                or await self.db.private_recovery_branches.find_one(scope, {"_id": 1}) is not None)

    async def discover(self, user, adapter, after=None, subject_id=None, device_check=False):
        # Metadata only. Every candidate receives current authorization;
        # plaintext input, wrapped keys and key material are never listed.
        configuration()
        paperwork = adapter == comms_features.PAPERWORK_RENEWAL
        if not paperwork and adapter not in {"ai_review", "ai_care_handoff", "owner_update_edit", "owner_update_review", "participant_reply"}:
            fail(422, "recovery_adapter_unknown", "Discovery is not registered for this form.")
        if paperwork:
            if subject_id != resolve_barn_id(user):
                fail(403, "recovery_context_invalid", "Choose the current barn to review paperwork drafts.")
            await authorize(self.db, user, {
                "adapter": adapter, "subject_id": subject_id, "record_id": None, "source_version": "everyday-editor:v1",
            })
        if adapter == "participant_reply" and subject_id is None:
            fail(422, "recovery_context_required", "Choose a current conversation before reviewing its saved replies.")
        # Participant recovery is contextual metadata only. A prior completed
        # own reply can retain its original request/version without granting a
        # fresh send. Current authority is checked even on an empty page.
        participant_context = None
        participant_root_version = None
        if adapter == "participant_reply":
            from core import participant_inbox
            participant_context = await participant_inbox.current_context(self.db, user)
            if participant_context is None:
                participant_inbox.deny(403)
            if subject_id is not None:
                from core import participant_replies
                _, _, current_root = await participant_replies.state(self.db, user, subject_id)
                participant_root_version = current_root["context_version"]
        if subject_id is not None and adapter != "participant_reply" and not paperwork:
            fail(422, "recovery_context_invalid", "Context filtering is not registered for this form.")
        query = {"user_id": user["id"], "barn_id": resolve_barn_id(user), "adapter": adapter, "state": "active"}
        if subject_id is not None:
            query["subject_id"] = subject_id
        if after:
            query["draft_id"] = {"$gt": after}
        rows = await self.rows.find(query).sort("draft_id", 1).to_list(100)
        drafts = []
        held_drafts = False
        unconfirmed = []
        stuck = []
        other_hold = False        # a hold discarding can't lift: then it isn't offered at all, on any page
        for row in rows:
            try:
                access = await authorize(self.db, user, row, allow_historical_ai=True)
                if paperwork:
                    from core.recovery_disposition import require_current_policy

                    require_current_policy(row)
            except HTTPException as exc:
                if exc.status_code in {403, 404, 409}:
                    # A stale binding may hold another reply only after the
                    # exact requested root was positively current-readable.
                    # With nothing on the server it may still hold words on a
                    # device, which only that device can tell: it's named back
                    # to its own author, never called empty. A client that
                    # doesn't look (an older bundle, a native shell) stays held.
                    if adapter == "participant_reply" and subject_id is not None and exc.status_code == 409:
                        holds = not device_check or await self._holds_input(row)
                        if holds:
                            held_drafts = True
                        else:
                            unconfirmed.append(row["draft_id"])
                        # This author can't open it any more, so it's theirs to discard (founder, 4 Nov). The device
                        # decides for a row only it can speak for, so a copy on another device isn't offered here.
                        if (row.get("lifecycle") or {}).get("unresolved_command"):
                            other_hold = True
                        stuck.append({"draft_id": row["draft_id"], "revision": row["revision"], "on_server": holds})
                    continue
                raise
            item = {key: row.get(key) for key in ("draft_id", "subject_id", "record_id", "source_version")}
            if row["adapter"] == "ai_review":
                item.update(historical=bool((access or {}).get("historical")),
                            read_only=bool((access or {}).get("historical")),
                            unconfirmed=True, current_source_version=(access or {}).get("current_source_version"))
            if adapter == "participant_reply" and (row.get("lifecycle") or {}).get("version") == 1 and (row.get("lifecycle") or {}).get("kind") == "completion_marker":
                from core import participant_replies
                claims = await self.db.message_send_commands.find({"action": participant_replies.ACTION, "actor_id": user["id"],
                    "barn_id": participant_context["barn_id"], "root_id": row.get("subject_id"), "parent_id": row.get("record_id"),
                    "source_version": row.get("source_version"), "state": "completed"}).to_list(2)
                if len(claims) == 1 and isinstance(claims[0].get("request_id"), str):
                    try:
                        receipt = await participant_replies.get_receipt(self.db, user, row["subject_id"], claims[0]["request_id"])
                        if receipt.get("state") == "completed" and receipt.get("result", {}).get("id") == claims[0].get("resource_id"):
                            item["completed_reply"] = True
                    except HTTPException as exc:
                        if exc.status_code not in {403, 404, 409}: raise
                if item.get("completed_reply") is not True and subject_id is not None:
                    held_drafts = True
                    other_hold = True
            drafts.append(item)
        if adapter == "participant_reply":
            # No private key/plaintext is projected, and a changed stored
            # binding cannot survive the per-row authorization awaits.
            keys = ("draft_id", "subject_id", "record_id", "source_version", "lifecycle")
            before = {row["draft_id"]: {key: row.get(key) for key in keys} for row in rows}
            fresh = await self.rows.find({**query, "draft_id": {"$in": list(before)}}).to_list(100)
            current = {row["draft_id"]: {key: row.get(key) for key in keys} for row in fresh}
            if current != before:
                fail(409, "recovery_context_changed", "The saved reply changed. Refresh its current context.")
            if await participant_inbox.current_context(self.db, user) != participant_context:
                participant_inbox.deny(403)
            if subject_id is not None:
                _, _, current_root = await participant_replies.state(self.db, user, subject_id)
                if current_root["context_version"] != participant_root_version:
                    fail(409, "recovery_context_changed", "The conversation changed. Refresh its current context.")
        return {"drafts": drafts, "has_more": len(rows) == 100, "next_after": rows[-1]["draft_id"] if len(rows) == 100 else None,
                **({"held_drafts": held_drafts, "unconfirmed_draft_ids": unconfirmed} if adapter == "participant_reply" else {}),
                **({"stuck_drafts": stuck, "other_hold": other_hold} if device_check and comms_features.enabled(comms_features.SAVED_REPLY_DISCARD) else {})}

    async def get(self, draft_id, user):
        _, keys, _ = configuration()
        return await self._response(await self._owned(draft_id, user), user, keys)

    async def save(self, draft_id, user, body):
        _, keys, _ = configuration()
        row = await self._owned(draft_id, user)
        from core.recovery_disposition import require_current_policy, lifecycle_metadata
        require_current_policy(row)
        # Exact retries remain scoped even when a referenced record's access
        # changed after the prior acknowledgement was lost.
        previous = self._decrypt_snapshot(row, _unwrap(row, keys))
        await validate_subject_fields(self.db, user, row, previous)
        request_hash = hashlib.sha256(canonical(body)).hexdigest()
        if (row.get("last_write") or {}).get("write_id") == body["write_id"]:
            if row["last_write"]["hash"] != request_hash:
                fail(409, "recovery_conflict", "This save identity was already used with different input.", current_revision=row["revision"])
            return {**row["last_write"]["receipt"], "replayed": True}
        if row["revision"] != body["expected_revision"]:
            fail(409, "recovery_conflict", "Another tab or device saved this draft. Your input has not replaced it.", current_revision=row["revision"])
        revision = row["revision"] + 1
        snapshot = {"revision": revision, "nonce_b64": body["nonce_b64"], "ciphertext_b64": body["ciphertext_b64"]}
        cipher = unb64(snapshot["ciphertext_b64"])
        if len(cipher) > MAX_BYTES + 16:
            fail(413, "recovery_too_large", "This recovery draft exceeds the supported size.")
        # Schema verification does not persist plaintext or call an adapter's
        # domain endpoint. Incomplete values are deliberately permitted.
        payload = self._decrypt_snapshot({**row, "snapshot": snapshot}, _unwrap(row, keys))
        validate_payload(row["adapter"], payload, context=row)
        await validate_subject_fields(self.db, user, row, payload)
        await refuse_a_new_name(self.db, user, row, previous, payload)
        # Barn walk notes and voice transcripts: young riders' names are withheld from the stored copy too
        # (core/recovery_intake_redaction). Re-encrypted under the same per-draft key with a fresh random nonce,
        # never the client's; a refusal stores nothing.
        from core.recovery_intake_redaction import redact_snapshot
        payload, redaction, redacted = await redact_snapshot(self.db, user, row, payload)
        if redacted:
            nonce = secrets.token_bytes(12)
            cipher = AESGCM(_unwrap(row, keys)).encrypt(nonce, canonical(payload), snapshot_aad(row, revision))
            if len(cipher) > MAX_BYTES + 16:
                fail(413, "recovery_too_large", "This recovery draft exceeds the supported size.")
            snapshot = {"revision": revision, "nonce_b64": b64(nonce), "ciphertext_b64": b64(cipher)}
        from core.recovery_source_dependencies import record_snapshot_sources
        await record_snapshot_sources(self.db, row, payload)
        stamp = now()
        receipt = {"draft_id": draft_id, "revision": revision, "updated_at": stamp, "replayed": False}
        result = await self.rows.update_one({"_id": row["_id"], "state": "active", "revision": row["revision"]}, {"$set": {
            "snapshot": snapshot, "revision": revision, "updated_at": stamp,
            "last_write": {"write_id": body["write_id"], "hash": request_hash, "receipt": receipt},
            "lifecycle": lifecycle_metadata(payload), **(redaction or {}),
        }})
        if result.matched_count != 1:
            current = await self._owned(draft_id, user)
            if (current.get("last_write") or {}).get("hash") == request_hash:
                return {**current["last_write"]["receipt"], "replayed": True}
            fail(409, "recovery_conflict", "Another tab or device saved this draft. Your input has not replaced it.", current_revision=current["revision"])
        return receipt

    async def discard(self, draft_id, user, expected_revision):
        _, keys, _ = configuration()
        row = await self._owned(draft_id, user, active=False, discarding=True)
        from core.recovery_disposition import require_current_policy
        require_current_policy(row)
        if row["state"] == "discarded" and row.get("discarded_revision") == expected_revision:
            return self.discard_receipt(row)
        payload = self._decrypt_snapshot(row, _unwrap(row, keys))
        if any(payload.get(key) for key in ("pendingCreate", "pendingApply", "pendingSave", "pendingConfirmation", "sendAttempt", "submission", "attempts")):
            fail(409, "recovery_submission_unresolved", "Check the submitted action's outcome before discarding its recovery copy.")
        updated = await self.rows.find_one_and_update(
            {"_id": row["_id"], "state": "active", "revision": expected_revision},
            {"$set": {"state": "discarded", "discarded_at": now(), "discarded_revision": expected_revision}, "$inc": {"revision": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            fail(409, "recovery_conflict", "This draft changed before it could be discarded.", current_revision=row["revision"])
        # Tombstone only: no key destruction, object deletion or invented TTL.
        # Legal holds and physical disposition belong to the pinned policy.
        return self.discard_receipt(updated)

    @staticmethod
    def discard_receipt(row):
        # Identifies only the acknowledged server snapshot, never every local
        # branch sharing its draft key. No ciphertext or key leaves this receipt.
        return {"draft_id": row["draft_id"], "discarded": True, "revision": row["revision"],
                "discarded_revision": row.get("discarded_revision"),
                "snapshot_revision": (row.get("snapshot") or {}).get("revision"),
                "write_id": (row.get("last_write") or {}).get("write_id"),
                "binding": binding_for(row), "retention_policy_id": row.get("retention_policy_id")}
