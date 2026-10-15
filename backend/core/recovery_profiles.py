"""Registered private role-profile editors and explicit saves with atomic receipts.

These are current-user intake records only, never operational membership,
lesson enrollment, guardian consent, or approval authority. The immutable
command receipt contains no duplicate profile body. Unknown responses can
only be checked; they cannot silently repeat a profile write.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pymongo.errors import DuplicateKeyError

from core.tenancy import resolve_barn_id

SOURCE_VERSION = "role-profile:v1"
RECEIPTS = "role_profile_command_receipts"
SPECS = {'role_profile_barn_owner': {'collection': 'barn_owner_intake_profiles',
                             'fields': ['facility_city_state',
                                        'facility_name',
                                        'facility_type',
                                        'horse_count_range',
                                        'notes',
                                        'preferred_contact',
                                        'preferred_name',
                                        'services_offered',
                                        'setup_goals',
                                        'staff_count_range',
                                        'timeline'],
                             'owner_key': 'user_id',
                             'roles': ['barn_owner']},
 'role_profile_guardian': {'collection': 'guardian_minor_rider_profiles',
                           'fields': ['availability_notes',
                                      'emergency_contact_name',
                                      'emergency_contact_phone',
                                      'experience_level',
                                      'goals',
                                      'guardian_preferred_contact',
                                      'medical_allergy_notes',
                                      'minor_age_range',
                                      'minor_birthdate',
                                      'minor_display_name',
                                      'riding_interests'],
                           'owner_key': 'guardian_user_id',
                           'roles': ['parent']},
 'role_profile_manager': {'collection': 'manager_intake_profiles',
                          'fields': ['emergency_operations_notes',
                                     'facility_connection_notes',
                                     'horse_care_oversight_notes',
                                     'notes',
                                     'operations_focus',
                                     'preferred_contact',
                                     'preferred_name',
                                     'shift_availability_notes',
                                     'task_board_goals',
                                     'team_coordination_notes'],
                          'owner_key': 'user_id',
                          'roles': ['barn_manager']},
 'role_profile_owner': {'collection': 'owner_intake_profiles',
                        'fields': ['facility_city_state',
                                   'facility_search_name',
                                   'horse_count_intent',
                                   'notes',
                                   'owner_type',
                                   'preferred_contact',
                                   'preferred_name',
                                   'primary_horse_name',
                                   'riding_or_care_goals'],
                        'owner_key': 'user_id',
                        'roles': ['horse_owner']},
 'role_profile_rider': {'collection': 'rider_profiles',
                        'fields': ['availability_notes',
                                   'disciplines',
                                   'emergency_contact_name',
                                   'emergency_contact_phone',
                                   'experience_level',
                                   'goals',
                                   'preferred_name'],
                        'owner_key': 'user_id',
                        'roles': ['rider']},
 'role_profile_staff': {'collection': 'staff_intake_profiles',
                        'fields': ['availability_notes',
                                   'care_area_comfort',
                                   'emergency_contact_preference',
                                   'experience_level',
                                   'notes',
                                   'preferred_contact',
                                   'preferred_name',
                                   'training_support_needs'],
                        'owner_key': 'user_id',
                        'roles': ['groom', 'working_student']},
 'role_profile_trainer': {'collection': 'trainer_intake_profiles',
                          'fields': ['availability_notes',
                                     'certification_insurance_notes',
                                     'disciplines',
                                     'facility_connection_notes',
                                     'goals',
                                     'notes',
                                     'preferred_contact',
                                     'preferred_name',
                                     'program_focus',
                                     'rider_levels_supported'],
                          'owner_key': 'user_id',
                          'roles': ['trainer']}}
FIELDS = {adapter: {"form", "baseVersion", "pendingSave"} for adapter in SPECS}
FORM_FIELDS = {adapter: set(spec["fields"]) for adapter, spec in SPECS.items()}


def deny(code, message, status=409):
    raise HTTPException(status, {"code": code, "message": message})


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def profile_version(profile):
    if not profile:
        return "new"
    # Hash the complete persisted public record: legacy routes can still edit
    # these fields, so their writes must also invalidate this editor's source.
    public = {k: v for k, v in profile.items() if k not in {"_id", "_recovery_receipts"}}
    return hashlib.sha256(canonical(public)).hexdigest()


def authorize(user, context):
    spec = SPECS[context["adapter"]]
    role = str(user.get("role") or "").strip().lower()
    if role not in spec["roles"] or context.get("subject_id") != user.get("id") or context.get("record_id") is not None:
        deny("recovery_denied", "This private profile belongs to a different account or role.", 403)
    if context.get("source_version") != SOURCE_VERSION:
        deny("recovery_context_invalid", "This profile editor requires its registered recovery context.", 422)


def validate_payload(adapter, payload):
    if "baseVersion" in payload and not isinstance(payload["baseVersion"], (str, type(None))):
        deny("recovery_schema_invalid", "The profile source version is invalid.", 422)
    pending = payload.get("pendingSave")
    if pending is not None and (not isinstance(pending, dict) or set(pending) != {"request_id"} or not isinstance(pending["request_id"], str) or not 1 <= len(pending["request_id"]) <= 120):
        deny("recovery_schema_invalid", "The profile save receipt reference is invalid.", 422)


class ProfileCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$")
    base_version: str = Field(min_length=1, max_length=64)
    profile: dict


def register_profile_commands(router, *, db, get_current_user, adapter, path, model, project, default_profile, require_role):
    spec = SPECS[adapter]
    collection = db[spec["collection"]]
    owner_key = spec["owner_key"]

    def require_active(user):
        require_role(user)
        if user.get("disabled") or any(str(user.get(k) or "").lower() in {"disabled", "deleted", "suspended"} for k in ("status", "account_status")):
            deny("profile_denied", "This profile is unavailable.", 403)

    def receipt_scope(user, request_id):
        scope = {"user_id": user["id"], "barn_id": resolve_barn_id(user), "adapter": adapter, "request_id": request_id}
        return {"_id": hashlib.sha256(canonical(scope)).hexdigest(), **scope}

    async def current_result(user, receipt):
        current = await collection.find_one({owner_key: user["id"]})
        return {"status": "saved", "request_id": receipt["request_id"], "saved_version": receipt["saved_version"],
                "profile": {**project(current or default_profile(user)), "recovery_version": profile_version(current)},
                "changed_since_save": profile_version(current) != receipt["saved_version"]}

    async def resolve_receipt(user, scope):
        claim = await db[RECEIPTS].find_one(scope)
        if not claim:
            deny("profile_receipt_pending", "The save receipt is not available. Keep the draft held and check again.", 404)
        if claim.get("status") == "saved":
            return claim
        if claim.get("status") == "rejected":
            deny("profile_source_changed", "This save was not applied because the profile changed. Review the current profile.")
        current = await collection.find_one({owner_key: user["id"]})
        embedded = (current or {}).get("_recovery_receipts", {}).get(scope["_id"])
        if embedded and embedded.get("fingerprint") == claim["fingerprint"]:
            # Recover only the acknowledgement. Never repeat the profile write.
            await db[RECEIPTS].update_one({"_id": scope["_id"], "status": "claimed"}, {"$set": {**embedded, "status": "saved"}})
            return {**claim, **embedded, "status": "saved"}
        deny("profile_receipt_pending", "The save outcome is not confirmed. The original request may still complete; keep this draft held and check again.")

    @router.get(path + "/save-receipts/{request_id}")
    async def read_profile_receipt(request_id: str, response: Response, user=Depends(get_current_user)):
        require_active(user)
        response.headers["Cache-Control"] = "no-store"
        return await current_result(user, await resolve_receipt(user, receipt_scope(user, request_id)))

    @router.post(path + "/save-commands")
    async def save_profile_command(body: ProfileCommand, response: Response, user=Depends(get_current_user)):
        require_active(user)
        response.headers["Cache-Control"] = "no-store"
        if set(body.profile) - set(spec["fields"]):
            deny("profile_field_invalid", "Only this role's editable profile fields can be saved.", 422)
        try:
            patch = model.model_validate(body.profile).model_dump(exclude_unset=True)
        except ValidationError as exc:
            raise HTTPException(422, "Review the profile fields before saving.") from exc
        scope = receipt_scope(user, body.request_id)
        fingerprint = hashlib.sha256(canonical({"base_version": body.base_version, "profile": body.profile})).hexdigest()
        existing_claim = await db[RECEIPTS].find_one(scope)
        if existing_claim:
            if existing_claim.get("fingerprint") != fingerprint:
                deny("profile_receipt_mismatch", "This save reference belongs to different input.")
            return await current_result(user, await resolve_receipt(user, scope))
        # One owner record is required for old and new writers alike. Duplicate
        # legacy profiles fail closed; neither row is silently selected to save.
        await collection.create_index([(owner_key, 1)], unique=True, name="recovery_profile_owner")
        current = await collection.find_one({owner_key: user["id"]})
        if profile_version(current) != body.base_version:
            deny("profile_source_changed", "This profile changed after the draft began. Review the current profile before saving.")
        if len((current or {}).get("_recovery_receipts", {})) >= 1000:
            deny("profile_receipt_capacity", "This profile needs save-history maintenance before another save.", 503)
        stamp = datetime.now(timezone.utc).isoformat()
        claim = {**scope, "fingerprint": fingerprint, "base_version": body.base_version, "status": "claimed", "started_at": stamp}
        try:
            await db[RECEIPTS].insert_one(claim)
        except DuplicateKeyError:
            prior = await db[RECEIPTS].find_one(scope)
            if not prior or prior.get("fingerprint") != fingerprint:
                deny("profile_receipt_mismatch", "This save reference belongs to different input.")
            return await current_result(user, await resolve_receipt(user, scope))
        saved = {**copy.deepcopy(current or default_profile(user)), **patch, "updated_at": stamp}
        if adapter == "role_profile_guardian":
            saved["consent_status"] = "pending_formal_consent"
        receipt = {"fingerprint": fingerprint, "saved_version": profile_version(saved), "saved_at": stamp}
        saved.setdefault("_recovery_receipts", {})[scope["_id"]] = receipt
        try:
            if current:
                # Include every persisted field and absent editable field so
                # a simultaneous legacy PATCH or a second editor cannot be
                # overwritten. The receipt lives in the very same atomic write.
                expected = copy.deepcopy(current)
                for field in spec["fields"]:
                    if field not in current:
                        expected[field] = {"$exists": False}
                changed = await collection.replace_one(expected, saved)
                applied = changed.matched_count == 1
            else:
                await collection.insert_one(saved)
                applied = True
        except DuplicateKeyError:
            applied = False
        if not applied:
            await db[RECEIPTS].update_one({"_id": scope["_id"], "status": "claimed"}, {"$set": {"status": "rejected"}})
            deny("profile_source_changed", "This profile changed while saving. Keep the draft and review the current profile.")
        # If acknowledgement fails, GET can recover from the embedded marker.
        await db[RECEIPTS].update_one({"_id": scope["_id"], "status": "claimed"}, {"$set": {**receipt, "status": "saved"}})
        return await current_result(user, {**claim, **receipt, "status": "saved"})
