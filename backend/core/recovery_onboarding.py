"""Private operational setup input; restoring input grants no write authority."""
from fastapi import HTTPException
from core import barn_scope, rider_access
from core.permissions import ADMIN_ROLES, require_permission
from core.tenancy import resolve_barn_id
from core.onboarding_import_kinds import IMPORT_KINDS

SOURCE_VERSION = "operational-onboarding:v1"
CRUD = {"locations", "feed_templates", "inventory"}
MODULES = {"stall-map", "pasture-schedule", "supply-inventory", "equipment"}
RECORDS = {"owners", "horses", "riders"}
FIELDS = {"onboarding_" + name: {"form", "baseVersion", "pendingCreate"}
          for name in ("barn", "crud", "operations", "records", "staff")}
FIELDS["onboarding_csv"] = {"csvText", "baseVersion", "pendingCreate", "lastResult", "retryBatchId", "retryIndexes"}
FORM_FIELDS = {
    "onboarding_barn": {"name", "facility_type", "disciplines", "address", "timezone", "contact_email", "contact_phone", "logo_url"},
    "onboarding_crud": {"type", "name", "capacity", "notes", "meal", "hay_type", "hay_lbs", "grain_type", "grain_lbs", "supplements", "med_timing", "instructions", "category", "quantity", "unit", "reorder_at", "vendor", "cost_per_unit"},
    "onboarding_operations": {"stall_id", "horse_name", "barn_area", "status", "pasture", "group_name", "horse_names", "start_time", "end_time", "name", "category", "quantity", "unit", "reorder_at", "assigned_to", "condition", "location", "title", "note"},
    "onboarding_records": {"full_name", "email", "phone", "emergency_contact", "billing_preferences", "name", "owner_id", "barn_name", "breed", "age", "color", "height_hands", "discipline", "stall", "turnout_group", "feed_plan", "skill_level", "goals"},
    "onboarding_staff": {"email", "full_name", "role", "message"},
}


def deny(message, status=403):
    raise HTTPException(status, {"code": "onboarding_context_unavailable", "message": message})


async def authorize(db, user, context):
    if not user.get("id") or user.get("disabled") or any(str(user.get(k) or "").lower() in {"disabled", "deleted", "suspended"} for k in ("status", "account_status")):
        deny("This setup context is unavailable.")
    if context.get("source_version") != SOURCE_VERSION or context.get("record_id") is not None:
        deny("This setup editor requires its registered context.", 422)
    adapter, subject = context.get("adapter"), context.get("subject_id")
    if adapter in {"onboarding_barn", "onboarding_staff"}:
        if subject != resolve_barn_id(user):
            deny("This setup belongs to a different facility.")
        barn_scope.require_barn_management(user)
    elif adapter == "onboarding_crud":
        if subject not in CRUD: deny("This setup kind is unavailable.", 422)
        barn_scope.require_barn_management(user)
    elif adapter == "onboarding_operations":
        if subject in {"location-share", "arena-share"}:
            if user.get("role") not in ADMIN_ROLES: deny("Only authorized management can publish this board.")
        elif subject in MODULES:
            from routes.backlog import MODULES as modules
            require_permission(user, modules[subject]["write_permission"])
        else: deny("This setup module is unavailable.", 422)
    elif adapter == "onboarding_csv":
        spec = IMPORT_KINDS.get(subject)
        if not spec: deny("This import kind is unavailable.", 422)
        # The same panel serves Settings import. Keep its domain authority:
        # trainers import their own training, staff record care, and setup
        # kinds remain management's. A recognized kind alone is not a grant.
        if subject == "training": require_permission(user, "training:write")
        elif subject == "medications": barn_scope.require_barn_staff(user)
        elif subject == "horses": barn_scope.require_barn_lead(user)
        elif subject == "riders":
            if user.get("role") not in rider_access.RIDER_MANAGE_ROLES: deny("Only authorized staff import rider records.")
        else: barn_scope.require_barn_management(user)
    elif adapter == "onboarding_records":
        if subject == "owners": barn_scope.require_barn_management(user)
        elif subject == "horses":
            if not barn_scope.is_barn_lead(user) and user.get("role") != "horse_owner": deny("This horse setup is unavailable.")
        elif subject == "riders":
            if user.get("role") not in rider_access.RIDER_MANAGE_ROLES: deny("This rider setup is unavailable.")
        else: deny("This record kind is unavailable.", 422)
    else: deny("This setup editor is unavailable.", 422)


def validate_payload(adapter, payload, context=None):
    if "baseVersion" in payload and not isinstance(payload["baseVersion"], (str, type(None))):
        deny("The setup source reference is invalid.", 422)
    if "csvText" in payload and not isinstance(payload["csvText"], str):
        deny("CSV recovery must contain text.", 422)
    if adapter == "onboarding_csv" and payload.get("lastResult") is not None:
        result = payload["lastResult"]
        if not isinstance(result, dict) or set(result) - {"created", "skipped", "held", "errors", "kind", "batch_id", "pending", "not_started"}:
            deny("The import result reference is invalid.", 422)
        if any(not isinstance(result.get(key, 0), int) or isinstance(result.get(key, 0), bool) or result.get(key, 0) < 0 for key in ("created", "skipped", "held", "errors", "pending", "not_started")):
            deny("The import result counts are invalid.", 422)
    pending = payload.get("pendingCreate")
    if pending is not None:
        if not isinstance(pending, dict) or set(pending) - {"request_id", "state"} or not isinstance(pending.get("request_id"), str) or not 6 <= len(pending["request_id"]) <= 128:
            deny("The setup command receipt reference is invalid.", 422)
        if pending.get("state") not in {None, "pending", "unknown"}:
            deny("The setup command state is invalid.", 422)
    variants = {
        "locations": {"type", "name", "capacity", "notes"},
        "feed_templates": {"meal", "hay_type", "hay_lbs", "grain_type", "grain_lbs", "supplements", "med_timing", "instructions"},
        "inventory": {"category", "name", "quantity", "unit", "reorder_at", "vendor", "cost_per_unit", "notes"},
        "stall-map": {"stall_id", "horse_name", "barn_area", "status"},
        "pasture-schedule": {"pasture", "group_name", "horse_names", "start_time", "end_time", "status"},
        "supply-inventory": {"name", "category", "quantity", "unit", "reorder_at"},
        "equipment": {"name", "category", "assigned_to", "condition", "location"},
        "location-share": {"title", "note"},
        "arena-share": {"title", "note"},
        "owners": {"full_name", "email", "phone", "emergency_contact", "billing_preferences"},
        "horses": {"name", "owner_id", "barn_name", "breed", "age", "color", "height_hands", "discipline", "stall", "turnout_group", "feed_plan"},
        "riders": {"full_name", "age", "skill_level", "goals", "emergency_contact"},
    }
    allowed = variants.get((context or {}).get("subject_id"))
    if allowed is not None and set(payload.get("form") or {}) - allowed:
        deny("These fields belong to a different setup editor.", 422)


def command_context(action, user):
    if action == "barn": adapter, subject = "onboarding_barn", resolve_barn_id(user)
    elif action == "staff-invite": adapter, subject = "onboarding_staff", resolve_barn_id(user)
    elif action in CRUD: adapter, subject = "onboarding_crud", action
    elif action in MODULES | {"location-share", "arena-share"}: adapter, subject = "onboarding_operations", action
    elif action in RECORDS: adapter, subject = "onboarding_records", action
    elif action.startswith("csv-"): adapter, subject = "onboarding_csv", action[4:]
    else: deny("This setup action is unavailable.", 422)
    return {"adapter": adapter, "subject_id": subject, "record_id": None, "source_version": SOURCE_VERSION}
