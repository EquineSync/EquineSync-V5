"""routes/horse_ledger.py — Phase HorseOps-1A.

The Horse Ledger (compact UI label: "Care Ledger") — a composed read-only
view of a horse's operational profile. This module is the FIRST surface
of the HorseOps phase tree.

1-A SCOPE (LOCKED):
  * 1 endpoint only: GET /api/horse-ledger/{horse_id}
  * READ ONLY — no writes to any collection.
  * Composes from existing `horses` + care/health collections.
  * 8 new collections (`horse_care_profiles`, `horse_equipment`,
    `service_providers`, `horse_provider_assignments`,
    `horse_daily_check_logs`, `horse_ledger_alerts`,
    `horse_owner_visibility_policy`, `horse_ledger_audit`) are read
    from when present; absent rows yield safe-empty sub-sections.
  * Role-driven response shape (fail-closed):
      - user.role == "horse_owner"  → ALWAYS owner-filtered shape,
        no query string can escalate.
      - Other barn-scoped roles in the same barn → full staff/manager shape.
      - Cross-barn caller (any role, incl. platform admins) → 404.
  * Disabled-facility enforcement comes from `PRODUCT_FACILITY_DEPS` at
    the `include_router(...)` site in `server.py`. Platform admins
    bypass per Admin-4b R1-C semantics; barn scoping is NOT bypassed
    by this product route.
  * No Stripe-shaped substring may leak in any string value. The
    `_redact_stripe_in_string` helper from Admin-4b R1-B runs on every
    outbound string.

OUT OF SCOPE for 1-A (lands in 1-B..1-E):
  * Edits, drawer UIs, mutation endpoints.
  * Daily-check writes, hay-net refills, bedding logs.
  * Alerts worker, escalations.
  * Owner request-more-visibility flow.
  * Cross-facility platform Ledger inspection (deferred to a future
    Admin Portal surface; NOT this product route).
"""
from __future__ import annotations

from core.training_projection import owner_training_summary

from core import care_editor_commands

from datetime import datetime, timezone
import uuid
import hashlib
import json
import re
from pymongo.errors import DuplicateKeyError
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from core import field_reliability as _fr

from core.provider_access import service_provider_user_exists, strip_account_ids
from core.onboarding_import_kinds import PROVIDER_CATEGORIES
from core.tenancy import barn_filter, resolve_barn_id
from core import barn_scope
from core import leasee_grants as fd08  # FF-07-R004: lessee reads go through the lease
from core.horse_ledger_grants import is_removed_custodian, owns_in_own_right
from core.horse_scope import NOT_MERGED
from core.provider_lessee_reads import is_active_lessee
from routes.admin_portal._helpers import _redact_stripe_in_string


# ---------------------------------------------------------------------
# Owner-visibility defaults (hardcoded for 1-A; per-barn templates land
# in a later phase). Per founder direction: fail-closed / conservative.
# ---------------------------------------------------------------------
_OWNER_VISIBLE_SECTIONS = frozenset({
    # Visible — public-facing or owner-relevant.
    "identity_public",
    "feeding_summary",
    "supplements_names_only",
    "hay_summary",
    "turnout_summary",
    "riding_training",
    "equipment",
    "service_providers",
    "health_owner_safe",
    # Hidden by default in 1-A:
    #   identity_private (microchip / tattoo / registry / required_staff_experience)
    #   feeding_full / hay_full / handling_behavior / stall_bedding
    #   daily_checks_recent / alerts_open / audit_recent
})


# ---------------------------------------------------------------------
# Owner-safe key registry (Phase 1-B Round-1 fix).
#
# The READ path is backend-authoritative. The effective owner allowlist
# per section is computed as:
#     (policy_allowlist ∩ _OWNER_SAFE_KEYS[section]) ∪ _DEFAULT_OWNER_POLICY[section]
#         minus  any FORBIDDEN owner key (incl. underscore-prefixed)
#
# `_OWNER_SAFE_KEYS` is the *universe* of keys a manager could ever
# expose to an owner for a given section. Anything not in this set is
# treated as staff-only on read, regardless of what the policy doc
# says. This is defense-in-depth: even a stale or tampered policy doc
# cannot surface keys the registry doesn't bless.
#
# `_DEFAULT_OWNER_POLICY` is the conservative fail-closed default
# applied when no policy doc exists for the horse.
# ---------------------------------------------------------------------
_OWNER_SAFE_KEYS: Dict[str, frozenset] = {
    "feeding": frozenset({
        "grain_feed_type", "schedule", "supplements",
        "amount_value", "amount_unit",
    }),
    "hay_access": frozenset({
        "access_type", "hay_type", "quantity_per_feeding",
        "quantity_value", "quantity_unit",
    }),
    "turnout": frozenset({
        "schedule", "pasture_paddock_assignment", "turnout_group",
        "buddies", "required_apparel", "turnout_schedule",
    }),
    "riding_training": frozenset({
        "discipline", "current_level", "competition_goals",
        "goals_short_term", "goals_long_term",
    }),
    "equipment": frozenset({"category", "label"}),
    # Sections explicitly NOT exposable to owners under any policy:
    #   stall_bedding, handling_behavior, service_providers
}

_DEFAULT_OWNER_POLICY: Dict[str, frozenset] = {
    "feeding":         frozenset({"grain_feed_type", "schedule", "supplements"}),
    "hay_access":      frozenset({"access_type", "hay_type", "quantity_per_feeding"}),
    "turnout":         frozenset({"schedule", "pasture_paddock_assignment", "turnout_group", "turnout_schedule"}),
    "riding_training": frozenset({"discipline", "current_level", "competition_goals"}),
    "equipment":       frozenset({"category", "label"}),
}


def _effective_owner_keys(section: str,
                          policy_doc: Optional[Dict[str, Any]]) -> set:
    """Return the effective owner-visible key set for a section.

    Intersects the policy's allowlist with the backend safe-key
    registry. If the policy doc is missing OR has no entry for this
    section, the conservative default is used (fail-closed)."""
    safe = _OWNER_SAFE_KEYS.get(section, frozenset())
    if not safe:
        return set()
    default = _DEFAULT_OWNER_POLICY.get(section, frozenset())
    if policy_doc is None:
        return set(default)
    sections = (policy_doc or {}).get("sections") or {}
    spec = sections.get(section)
    if not isinstance(spec, dict):
        return set(default)
    allow_raw = spec.get("allowlist")
    if not isinstance(allow_raw, list):
        return set(default)
    # Filter to safe keys AND drop underscore-prefixed / non-strings.
    cleaned = {k for k in allow_raw if isinstance(k, str) and not k.startswith("_")}
    return cleaned & safe


def _project_supplements(supplements: Any) -> List[Dict[str, Any]]:
    """Owner-safe supplement projection: name-only, no dosage/notes."""
    if not isinstance(supplements, list):
        return []
    out = []
    for s in supplements:
        if isinstance(s, dict) and s.get("name"):
            out.append({"name": s["name"]})
        elif isinstance(s, str):
            out.append({"name": s})
    return out


# Round-2 P0: schedule subkeys are restricted to a tiny, owner-safe
# registry per section. Both the read projection AND the PATCH
# validator use this registry — at write time we 422 on unknown subkeys
# so a staff note keyed `staff_note` (or anything else) never even
# lands in the DB. The read projection then strips any unknown subkey
# as defense-in-depth in case a doc was hand-planted.
_SCHEDULE_SUBKEYS: Dict[str, frozenset] = {
    "feeding": frozenset({"time", "label", "amount"}),
    "turnout": frozenset({"time", "label", "duration", "paddock"}),
}


def _project_schedule(section: str, schedule: Any) -> List[Any]:
    """Owner-safe schedule projection. Lists of primitives pass
    through; dict entries are restricted to the section's
    `_SCHEDULE_SUBKEYS` allowlist. Anything else is dropped so a
    free-form `staff_note` (or any other unsanctioned key) can never
    surface to an owner."""
    if not isinstance(schedule, list):
        return []
    allowed = _SCHEDULE_SUBKEYS.get(section, frozenset())
    out: List[Any] = []
    for item in schedule:
        if isinstance(item, (str, int, float, bool)):
            out.append(item)
        elif isinstance(item, dict):
            cleaned = {k: v for k, v in item.items()
                       if k in allowed and isinstance(v, (str, int, float, bool))}
            if cleaned:
                out.append(cleaned)
    return out


def _project_owner_safe(section: str,
                        structured: Optional[Dict[str, Any]],
                        policy_keys: Optional[set]) -> Optional[Dict[str, Any]]:
    """Project a structured payload to the owner-safe view for a
    section using the effective key set."""
    if not structured:
        return None
    keys = policy_keys if policy_keys is not None else set(_DEFAULT_OWNER_POLICY.get(section, set()))
    if not keys:
        return None
    out: Dict[str, Any] = {}
    for k in keys:
        if k not in structured:
            continue
        v = structured[k]
        if k == "supplements":
            out[k] = _project_supplements(v)
        elif k == "schedule":
            out[k] = _project_schedule(section, v)
        else:
            out[k] = v
    return out or None


# Daily-check reads leave out the replay bookkeeping (up to 50 client ids) and the record of whose change was last
# applied and when it was made, which orders a late change (FF-39-R006 D5).
_CHECK_READ_PROJECTION = {"_id": 0, "applied_amend_client_write_ids": 0, "amended_by_user_id": 0,
                          "last_amend_made_at": 0, "amend_made_at_by": 0, "last_reviewed_amended_at": 0}
# The owner reads the recorded check, not the AI review behind it (lead, 1 Nov 2026): that record is staff working
# material and its actual_snapshot can quote a transcript with other people's words or minors' names.
_OWNER_CHECK_READ_PROJECTION = {**_CHECK_READ_PROJECTION, "ai_care_review": 0, "notes_review": 0}
# The barn's review of a legacy note (core.care_note_release.REVIEW_FIELD) is staff-side: an owner is never told
# whether a note was released or kept as a staff note (founder, 1 Nov 2026 05:14Z).
_OWNER_ALERT_READ_PROJECTION = {"_id": 0, "notes_review": 0}


def _scrub_strings(obj: Any) -> Any:
    """Recursively run `_redact_stripe_in_string` on every string in
    nested dicts/lists. Reuses the Admin-4b R1-B primitive so a
    Stripe-shaped substring pasted into a free-text horse field can
    never leak through this read endpoint."""
    if isinstance(obj, str):
        return _redact_stripe_in_string(obj)
    if isinstance(obj, dict):
        return {k: _scrub_strings(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_strings(v) for v in obj]
    return obj


def _legacy_envelope(structured: Any, legacy: Any) -> Optional[Dict[str, Any]]:
    """Compose the locked envelope shape when a section MAY carry both
    a structured value (from `horse_care_profiles`) and a legacy value
    (from the original `horses` doc). One side may be `None`."""
    has_struct = structured not in (None, {}, [])
    has_legacy = legacy not in (None, "", [])
    if not has_struct and not has_legacy:
        return None
    return {"structured": structured if has_struct else None,
            "legacy":     legacy     if has_legacy else None}


# ---------------------------------------------------------------------
# Section builders. Pure functions — no DB writes, no mutation of args.
# ---------------------------------------------------------------------
def _build_identity(horse: Dict[str, Any], owner_view: bool) -> Dict[str, Any]:
    """Identity section. Microchip/tattoo/registry numbers and the
    required-staff-experience field are operator-private and hidden
    in the owner view (founder decision §3.8)."""
    public = {
        "id":              horse.get("id"),
        "barn_id":         horse.get("barn_id"),
        "name":            horse.get("name"),
        "barn_name":       horse.get("barn_name"),
        "breed":           horse.get("breed"),
        "age":             horse.get("age"),
        "dob":             horse.get("dob"),
        "color":           horse.get("color"),
        "height_hands":    horse.get("height_hands"),
        "discipline":      horse.get("discipline"),
        "sex":             horse.get("sex"),
        "markings":        horse.get("markings"),
        "photo_url":       horse.get("photo_url"),
        "registered_name": horse.get("registered_name"),
        "show_name":       horse.get("show_name"),
        "stall":           horse.get("stall"),
        "status":          horse.get("status"),
        "ownership_structure": horse.get("ownership_structure"),
        "primary_owner_id":    horse.get("primary_owner_id") or horse.get("owner_id"),
    }
    if owner_view:
        return public
    return {
        **public,
        "microchip_number":  horse.get("microchip_number"),
        "tattoo_number":     horse.get("tattoo_number"),
        "registry_numbers":  horse.get("registry_numbers") or [],
        "secondary_owner_ids": horse.get("secondary_owner_ids") or [],
        "emergency_contact_ids": horse.get("emergency_contact_ids") or [],
        "document_ids":      horse.get("document_ids") or [],
        "required_staff_experience_level": horse.get("required_staff_experience_level"),
        "ledger_initialized_at": horse.get("ledger_initialized_at"),
    }


def _build_feeding(horse: Dict[str, Any], profile: Optional[Dict[str, Any]],
                   owner_view: bool,
                   policy_keys: Optional[set] = None) -> Optional[Dict[str, Any]]:
    structured = (profile or {}).get("feeding")
    legacy_str = horse.get("feed_plan")
    envelope = _legacy_envelope(structured, legacy_str)
    if envelope is None:
        return None
    if not owner_view:
        return envelope
    # Owner-filtered feeding.
    #
    # The legacy `horses.feed_plan` field is FREE TEXT and may contain
    # prep instructions, soaking details, medication notes, or staff-
    # only handling warnings. It is NEVER surfaced raw to owners. The
    # owner view exposes ONLY the keys in the effective policy
    # intersection (policy_keys ∩ _OWNER_SAFE_KEYS["feeding"]).
    safe_struct = _project_owner_safe("feeding", structured, policy_keys)
    if safe_struct is None:
        return None
    # legacy is intentionally DROPPED in the owner envelope.
    return {"structured": safe_struct, "legacy": None}


def _build_hay_access(profile: Optional[Dict[str, Any]],
                      owner_view: bool,
                      policy_keys: Optional[set] = None) -> Optional[Dict[str, Any]]:
    structured = (profile or {}).get("hay_access")
    if not structured:
        return None
    if not owner_view:
        return {"structured": structured, "legacy": None}
    # Owner-filtered: only keys in the effective allowlist surface.
    # `restriction_flags`, `staff_only_warnings`, and all hay-net
    # operational state are excluded by the FORBIDDEN registry and by
    # not being in `_OWNER_SAFE_KEYS["hay_access"]`.
    safe = _project_owner_safe("hay_access", structured, policy_keys)
    if safe is None:
        return None
    return {"structured": safe, "legacy": None}


def _build_stall_bedding(profile: Optional[Dict[str, Any]],
                         owner_view: bool, horse: Optional[Dict[str, Any]] = None,
                         show_had: bool = False) -> Optional[Dict[str, Any]]:
    # With C72 on the stall is the horse record's; the ledger shows it, never stores it.
    from core.care_ledger_turnout import project
    structured = project("stall_bedding", (profile or {}).get("stall_bedding"), horse or {}, show_had,
                         (profile or {}).get("barn_id"))
    if not structured:
        return None
    if owner_view:
        # Entire bedding section is operations-only (founder decision).
        return None
    return {"structured": structured, "legacy": None}


def _build_turnout(horse: Dict[str, Any], profile: Optional[Dict[str, Any]],
                   owner_view: bool,
                   policy_keys: Optional[set] = None, show_had: bool = False) -> Optional[Dict[str, Any]]:
    # With C72 on the turnout group and time are the horse record's; the ledger shows them, never stores them.
    from core.care_ledger_turnout import project
    structured = project("turnout", (profile or {}).get("turnout"), horse, show_had, (profile or {}).get("barn_id"))
    # With C72 on the structured group is the horse record's own value, so the legacy line would repeat it.
    from core.care_ledger_turnout import enabled as c72_on
    legacy_group = None if c72_on() else horse.get("turnout_group")
    envelope = _legacy_envelope(structured, legacy_group)
    if envelope is None:
        return None
    if not owner_view:
        return envelope
    # Owner-filtered. Avoid list / injury risk notes / catching notes
    # are forbidden via the FORBIDDEN registry and dropped automatically
    # by `_project_owner_safe`.
    safe_struct = _project_owner_safe("turnout", structured, policy_keys) if structured else None
    return _legacy_envelope(safe_struct, legacy_group)


def _build_handling_behavior(horse: Dict[str, Any],
                             profile: Optional[Dict[str, Any]],
                             owner_view: bool) -> Optional[Dict[str, Any]]:
    structured = (profile or {}).get("handling_behavior")
    legacy_flags = horse.get("behavior_flags") or []
    if owner_view:
        # ENTIRE section is staff-only — never surface to owners.
        return None
    return _legacy_envelope(structured, legacy_flags)


def _build_riding_training(horse: Dict[str, Any],
                           profile: Optional[Dict[str, Any]],
                           owner_view: bool,
                           policy_keys: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """Riding & Training. Phase 1-B introduced manager-writable
    operational fields (`trainer_notes`, `exercise_restrictions`,
    `weekly_work_plan`, `rider_compatibility_notes`,
    `conditioning_plan`, `lesson_schedule`) that MUST NOT leak to
    owners. Staff view returns the full structured envelope; owner view
    is projected to the intersection of `policy_keys` and the section's
    `_OWNER_SAFE_KEYS` set, with the staff-only fields excluded.

    Legacy `horses.training_goals` is intentionally dropped in the
    owner view to avoid surfacing free-text staff annotations.
    """
    structured = (profile or {}).get("riding_training")
    legacy_goals = horse.get("training_goals")
    if not owner_view:
        return _legacy_envelope(structured, legacy_goals)
    safe_struct = _project_owner_safe(
        "riding_training", structured, policy_keys,
    ) if structured else None
    if not safe_struct:
        return None
    return {"structured": safe_struct, "legacy": None}


def _build_equipment_summary(equipment_rows: List[Dict[str, Any]],
                             owner_view: bool) -> List[Dict[str, Any]]:
    """Equipment list. In 1-A this is always empty because
    `horse_equipment` is not written until 1-B; the index exists, the
    collection is queryable, but no rows are present yet."""
    if owner_view:
        return [
            {"category": r.get("category"), "label": r.get("label")}
            for r in equipment_rows if r.get("status") != "retired"
        ]
    return list(equipment_rows)


async def build_owner_safe_transfer_care_summary(db, horse: Dict[str, Any]) -> Dict[str, Any]:
    """Care-summary projection shared by owner ledger and passport transfer.

    Passport transfer must not grow its own definition of owner-safe care data;
    it should inherit the same section allowlists, schedule key filtering, and
    Stripe-string scrubbing used by the owner Ledger projection.
    """
    horse_id = horse.get("id")
    owner_view = True
    profile = await db.horse_care_profiles.find_one(
        {"horse_id": horse_id}, {"_id": 0},
    )
    policy_doc = await db.horse_owner_visibility_policy.find_one(
        {"horse_id": horse_id}, {"_id": 0},
    )
    eff = lambda s: _effective_owner_keys(s, policy_doc)  # noqa: E731
    equipment_keys = eff("equipment")
    equipment = [
        {k: r.get(k) for k in sorted(equipment_keys)}
        for r in (await db.horse_equipment.find(
            {"horse_id": horse_id, "barn_id": horse.get("barn_id"),
             "status": {"$ne": "retired"}},
            {"_id": 0, "category": 1, "label": 1},
        ).to_list(20))
    ] if equipment_keys else []
    return _scrub_strings({
        "feeding": _build_feeding(horse, profile, owner_view, eff("feeding")),
        "hay_access": _build_hay_access(profile, owner_view, eff("hay_access")),
        "turnout": _build_turnout(horse, profile, owner_view, eff("turnout")),
        "riding_training": _build_riding_training(
            horse, profile, owner_view, eff("riding_training"),
        ),
        "equipment": equipment,
    })


def _has_recorded_summary_value(value: Any) -> bool:
    """Section presence only; empty wrappers do not establish recorded care.

    Zero and False are recorded values, unlike missing or blank input. This
    does not determine clinical status, care completion or record freshness.
    """
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(_has_recorded_summary_value(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_recorded_summary_value(item) for item in value)
    return True


from core.tenancy import current_barn_rows as barns_rows   # noqa: E402 (kept beside its readers)


async def build_owner_full_care_summary(db, horse: Dict[str, Any]) -> Dict[str, Any]:
    """FD-2026-09-09-28: the owner's care summary is the full care profile,
    not the owner-safe projection (which ``build_owner_safe_transfer_care_summary``
    keeps for the passport-transfer snapshot handed to a new owner)."""
    horse_id = horse.get("id")
    profile = await db.horse_care_profiles.find_one({"horse_id": horse_id}, {"_id": 0})
    equipment = await db.horse_equipment.find(
        {"horse_id": horse_id, "barn_id": horse.get("barn_id"), "status": {"$ne": "retired"}},
        {"_id": 0},
    ).to_list(50)
    return _scrub_strings({
        "feeding": _build_feeding(horse, profile, False),
        "hay_access": _build_hay_access(profile, False),
        "stall_bedding": _build_stall_bedding(profile, False, horse),
        "turnout": _build_turnout(horse, profile, False),
        "handling_behavior": _build_handling_behavior(horse, profile, False),
        "riding_training": _build_riding_training(horse, profile, False),
        "equipment": list(equipment),
    })


def _build_health(meds: List[Dict[str, Any]],
                  med_logs: List[Dict[str, Any]],
                  vet_records: List[Dict[str, Any]],
                  injuries: List[Dict[str, Any]],
                  wellness: List[Dict[str, Any]],
                  legacy_allergies: Optional[List[str]],
                  owner_view: bool) -> Dict[str, Any]:
    if owner_view:
        # Owner-safe projection. Each sub-field is an EXPLICIT allowlist
        # — never a whole document. Codex round-1 P1: previously
        # `wellness[0]` was returned raw, which can leak staff notes,
        # actor fields, internal observations. We now project to a
        # fixed set of safe display fields.
        wellness_safe: Optional[Dict[str, Any]] = None
        if wellness:
            w = wellness[0] or {}
            wellness_safe = {
                "id":         w.get("id"),
                "created_at": w.get("created_at"),
                "status":     w.get("status"),
                "score":      w.get("score"),
                "summary":    w.get("summary"),     # owner-safe display string if present
            }
        return {
            "medications": [
                {"id": m.get("id"), "name": m.get("name"),
                 "dosage": m.get("dosage"), "frequency": m.get("frequency")}
                for m in meds
            ],
            "vet_records_recent": [
                {"id": v.get("id"), "title": v.get("title"),
                 "date": v.get("date")}
                for v in vet_records
            ],
            "injuries_active": [
                {"id": i.get("id"), "title": i.get("title"),
                 "status": i.get("status")}
                for i in injuries
            ],
            "wellness_latest": wellness_safe,
            "allergies_legacy": legacy_allergies or [],
        }
    return {
        "medications":         list(meds),
        "medication_logs_30d": list(med_logs),
        "vet_records_recent":  list(vet_records),
        "injuries_active":     list(injuries),
        "wellness_latest":     wellness[0] if wellness else None,
        "allergies_legacy":    legacy_allergies or [],
    }


# ---------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------
def build_router(*, db, get_current_user, held_change_appliers=None) -> APIRouter:
    """``held_change_appliers``, when given, receives the step that applies a held daily-check change a reviewer
    chose to apply (routes/sync_conflicts.py), so that change goes through this ledger's own amendment path."""
    router = APIRouter(tags=["horse_ledger"])

    @router.get("/horse-ledger/{horse_id}", response_model=None)
    async def get_horse_ledger(
        horse_id: str,
        user=Depends(get_current_user),
    ) -> Dict[str, Any]:
        """Composed read-only Ledger view.

        Response shape is decided server-side by `user.role` +
        ownership + barn scoping. The `?view=` query string is
        intentionally NOT read here — it would be a display hint at
        most. See Δ1 / Δ4 of the locked HorseOps-1A plan.
        """
        # ---- Barn scoping (NO platform-role bypass on this route) ----
        # Use barn_filter() so a cross-barn id returns 404 rather than
        # leaking existence. This is the same primitive horses.py uses
        # and is intentionally identical to keep the surface boring.
        horse = await db.horses.find_one(
            barn_filter(user, {"id": horse_id}), {"_id": 0},
        )
        if not horse:
            raise HTTPException(404, "Horse not found")

        # A custodian the owner removed (FD-2026-09-09-27) has no forward
        # access to this horse; the miss reads like any other.
        if is_removed_custodian(user, horse):
            raise HTTPException(404, "Horse not found")

        # ---- Role branch (fail-closed) ----
        # A horse_owner who is not in the ownership set 404s — never a 403
        # (which would leak existence). An owner in the set gets the owner
        # view, and under FD-2026-09-09-28 the owner view is the FULL
        # ledger: every document, event, and item about the horse. The
        # earlier owner-side filtering (identity-private fields, staff-only
        # sections, hard-hidden daily checks and alerts, the per-horse
        # owner-visibility policy) no longer applies to the owner; the only
        # things withheld are platform internals (Stripe-shaped strings are
        # scrubbed below) and other people's private data, of which this
        # response carries none.
        # Audit finding 8 (2 Oct 2026): only horse_owner was special-cased, so
        # a rider, a parent or a care provider fell through to the staff view
        # of any horse in the barn. Now: barn staff get the staff view; anyone
        # else must be in the ownership set (owner view) or 404s. A care
        # provider reads through /horses/{id}/ledger-view and its grant.
        owner_view = False
        if not barn_scope.is_barn_staff(user):
            if not _rider_owner(user, horse) and ((user.get("role") or "").strip().lower() not in ("horse_owner", "parent")
                                                  or not fd08.is_owner_of(user, horse)):
                raise HTTPException(404, "Horse not found")
            owner_view = True

        # ---- Read side composition (NO writes) ----
        profile = await db.horse_care_profiles.find_one(
            {"horse_id": horse_id}, {"_id": 0},
        )
        # FD-28: no owner-side filtering. The builders take ``owner_filter``
        # (always False here); ``owner_view`` only labels the response.
        owner_filter = False
        eff = lambda s: None  # noqa: E731 — no policy key sets apply to the owner any more
        show_had = barn_scope.is_barn_management(user)
        # In 1-A, horse_equipment, service_providers, daily_check_logs,
        # alerts, and audit are queryable but empty by definition (no
        # 1-A writer exists). We still issue the reads so the response
        # shape is identical from day-one.
        # The horse's current barn only: a move copies what travels (horse_moves.CARRIED_FIELDS) and leaves the rest,
        # and the old barn's own rows, behind.
        here = barns_rows(horse)
        equipment_rows = [
            r async for r in db.horse_equipment.find(
                {**here, "status": {"$ne": "retired"}},
                {"_id": 0},
            )
        ]
        provider_rows = [
            r async for r in db.horse_provider_assignments.find(
                here, {"_id": 0},
            ).sort("next_due_date", 1)
        ]
        # The lead, 11 Nov 2026: a guardian's dormancy reason tells whoever reads it that the horse has a minor owner,
        # so it reads "Removed" outside whoever ended it and the minor owner's guardians, and so does the adult owner's
        # outside the owner side, or "Removed" alone would mark the minor's horse (core/provider_dormancy.shown_reasons).
        # Before the account ids are stripped below: it reads who ended each one.
        from core import provider_dormancy
        provider_rows = await provider_dormancy.shown_reasons(db, user, horse, provider_rows, field="revoked_reason")

        # Existing care/health collections.
        from routes.care import without_author   # FF-06-R008: another barn's authors stay with that barn
        meds = without_author([
            m async for m in db.medications.find(
                here, {"_id": 0},
            )
        ], keep_barn=horse.get("barn_id"))
        med_logs = await _medication_logs(user, horse)
        vet_records = without_author([
            v async for v in db.vet_records.find(
                here, {"_id": 0},
            ).sort("date", -1).limit(20)
        ], keep_barn=horse.get("barn_id"))
        injuries = without_author([
            i async for i in db.injuries.find(
                {**here, "status": {"$ne": "resolved"}},
                {"_id": 0},
            )
        ], keep_barn=horse.get("barn_id"))
        # FF-06-R008-A: staff read their barn's rows whole; the owner side reads them as core/clinical_corrections says.
        from core import clinical_corrections
        vet_records = await clinical_corrections.for_a_reader(db, user, vet_records)
        injuries = await clinical_corrections.for_a_reader(db, user, injuries)
        wellness = [
            w async for w in db.wellness.find(
                here, {"_id": 0},
            ).sort("created_at", -1).limit(10)
        ]

        response: Dict[str, Any] = {
            "horse_id":     horse_id,
            "view":         "owner" if owner_view else "staff",
            "section_capabilities_version": "1a",
            # FF-08-R002: this staff viewer may change only the plan fields (turnout_plans authority, not a mutator).
            "plan_fields_editor": not owner_view and await _plan_editor(user, horse),
            "plan_fields": _plan_fields_shape(),

            # FD-2026-09-09-28: the owner view carries the full ledger.
            "owner_visibility": "full" if owner_view else None,
            "owner_visibility_decision": "FD-2026-09-09-28" if owner_view else None,
            "listing": (horse.get("listing") or {}).get("state") or "not_listed",

            "identity":         _build_identity(horse, owner_filter),
            "feeding":          _build_feeding(horse, profile, owner_filter, eff("feeding")),
            "hay_access":       _build_hay_access(profile, owner_filter, eff("hay_access")),
            # C72: the "Care Ledger had" note on a turnout or stall field is barn management's to see (lead, 3 Nov).
            "stall_bedding":    _build_stall_bedding(profile, owner_filter, horse, show_had),
            "turnout":          _build_turnout(horse, profile, owner_filter, eff("turnout"), show_had),
            "handling_behavior": _build_handling_behavior(horse, profile, owner_filter),
            "riding_training":  _build_riding_training(horse, profile, owner_filter, eff("riding_training")),

            "equipment":        _build_equipment_summary(equipment_rows, owner_filter),
            # The lead, 11 Nov 2026, under 4b's ruling that a decider never reads a provider's account id: the horse's
            # owners and the barn's staff read this (a share reads compose_granted_view, which already leaves account
            # ids out), so an assignment keeps what it shows (category, notes, dates, status, an ended one's reason)
            # and the barn's own catalogue entry (provider_id, which the staff editor needs), never an account id:
            # the provider's, or whoever ended it. At any depth: the assignment routes check names, not values.
            "service_providers": strip_account_ids(provider_rows),

            "health":           _build_health(
                                    meds, med_logs, vet_records,
                                    injuries, wellness,
                                    horse.get("allergies"),
                                    owner_filter,
                                ),

            # The 20 most recent daily check logs, newest first, for staff
            # and (FD-28) for the owner.
            "daily_checks_recent": (
                await db.horse_daily_check_logs.find(
                    {"horse_id": horse_id, "barn_id": horse["barn_id"]},
                    _OWNER_CHECK_READ_PROJECTION if owner_view else _CHECK_READ_PROJECTION,
                ).sort("checked_at", -1).to_list(20)
            ),
            # Top 20 active (open + acknowledged) alerts, severity desc then
            # last_seen desc, for staff and (FD-28) for the owner.
            "alerts_open": (
                await db.horse_ledger_alerts.find(
                    {"horse_id": horse_id, "barn_id": horse["barn_id"],
                     "status": {"$in": ["open", "acknowledged"]}},
                    _OWNER_ALERT_READ_PROJECTION if owner_view else {"_id": 0},
                ).sort([("severity_rank", -1), ("last_seen_at", -1)]).to_list(20)
            ),
            "audit_recent":        [],
        }

        # Final defense-in-depth scrub for Stripe-shaped substrings
        # (R1-B parity) on every string in the response.
        return _scrub_strings(response)

    # =================================================================
    # Phase HorseOps-1B — manager edit flows + first writes.
    # =================================================================
    # 5 operational first-write collections + audit rows in
    # `horse_ledger_audit`. Owner-visibility policy is backend-
    # authoritative on every read; manager writes never expand owner
    # view beyond the allowlist intersected with the forbidden set.
    # =================================================================

    def _require_mutator(user, horse):
        """Mutator gate: only `admin` or `barn_manager` in the horse's
        barn may mutate. Owners (even primary) are read-only. Cross-
        barn or wrong role → 403."""
        role = (user.get("role") or "").strip().lower()
        if role not in {"admin", "barn_manager"}:
            raise HTTPException(403, "Insufficient role for Care Ledger edit.")
        # barn_filter already enforced via the horse fetch.

    def _field_sets(updates, existing):
        from core import care_plan_authority
        return care_plan_authority.field_sets(updates, existing)

    def _plan_fields_shape():
        from core import care_plan_authority
        return {k: sorted(v) for k, v in care_plan_authority.PLAN_FIELDS.items()}

    async def _plan_editor(user, horse) -> bool:
        """FF-08-R002 (QR-094): plan authority for this horse held by someone who is not a mutator."""
        from core import care_plan_authority  # read when used: harnesses stub core modules
        return await care_plan_authority.plan_editor(db, user, horse)

    async def _require_profile_writer(user, horse) -> bool:
        """The mutator gate, widened for plan authority. True when the writer may change only the plan fields."""
        if (user.get("role") or "").strip().lower() in {"admin", "barn_manager"}:
            return False
        if await _plan_editor(user, horse):
            return True
        raise HTTPException(403, "Insufficient role for Care Ledger edit.")

    def _plan_fields_of(updates: Dict[str, Any], existing: Dict[str, Any]):
        """A plan-only writer's write (core.care_plan_authority.plan_write): only the plan fields it changes, and their
        paths; anything else it would change is refused, and what it sends unchanged is not written or recorded."""
        from core import care_plan_authority
        kept = care_plan_authority.plan_write(updates, existing)
        return kept, [f"{s}.{k}" for s, b in kept.items() for k in b]

    async def _emit_audit(horse_id, barn_id, user, *, section, action,
                          field_paths, sensitivity, store=None, audit_id=None):
        """Append a privacy-first audit row. NO before/after, NO notes,
        NO hay-net instructions, NO behavior warnings — field-path
        only + section + sensitivity enum."""
        import uuid as _uuid
        row = {
            "id": audit_id or f"hla_{_uuid.uuid4().hex[:24]}",
            "horse_id": horse_id, "barn_id": barn_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "actor_user_id": user.get("id"),
            "actor_role":    user.get("role"),
            "section":   section,
            "action":    action,
            "field_paths": sorted(field_paths),
            "sensitivity": sensitivity,
            "owner_visible_eligible": sensitivity == "owner_visible",
        }
        if audit_id:
            row["_id"] = audit_id   # a fixed id is written once, even by two requests at the same moment
        try:
            await (store if store is not None else db).horse_ledger_audit.insert_one(row)
        except DuplicateKeyError:
            if not audit_id:
                raise

    # Per-section writable whitelists (every other field → 422).
    _SECTION_WRITABLE: Dict[str, set] = {
        "feeding": {
            "grain_feed_type", "amount", "amount_value", "amount_unit",
            "schedule", "prep_instructions", "soaking", "supplements",
            "meds_with_feed", "water_source", "water_check_required",
            "special_handling_notes", "horse_preferences", "sensitivities",
            "staff_only_warnings",
        },
        "hay_access": {
            "access_type", "hay_type", "quantity_per_feeding",
            "quantity_value", "quantity_unit", "target_level",
            "source_location", "allergy_restriction_notes",
            "slow_feeder_used", "restriction_flags", "hay_nets",
            "exception_notes",
        },
        "stall_bedding": {
            "stall_number", "barn_aisle_section", "stall_type",
            "bedding_type", "bedding_type_other",
            "bedding_depth_preference", "banked_bedding_required",
            "dust_sensitivity", "respiratory_restriction_notes",
            "bedding_allergy_notes", "spot_clean_frequency",
            "muck_schedule", "full_strip_schedule", "add_bedding_threshold",
            "stall_safety_notes", "water_bucket_check_required",
            "automatic_waterer_present",
        },
        "turnout": {
            "schedule", "pasture_paddock_assignment", "turnout_group",
            "buddies", "avoid", "grass_restrictions", "mud_restrictions", "turnout_schedule",
            "weather_rules", "required_apparel", "injury_risk_notes",
            "catching_notes",
        },
        "handling_behavior": {
            "catching_notes", "grooming_sensitivities", "tacking_preferences",
            "trailer_loading_notes", "clipping_notes", "injection_behavior",
            "farrier_behavior", "vet_behavior", "known_risks",
            "required_staff_experience_level",
        },
        "riding_training": {
            "discipline", "current_level", "goals_short_term",
            "goals_long_term", "weekly_work_plan", "ride_schedule",
            "lesson_schedule", "trainer_notes", "exercise_restrictions",
            "conditioning_plan", "competition_goals",
            "rider_compatibility_notes",
        },
    }

    # Sensitivity classifier per section (default fail-closed staff_only).
    _SECTION_SENSITIVITY: Dict[str, str] = {
        "feeding":           "operational",
        "hay_access":        "operational",
        "stall_bedding":     "staff_only",
        "turnout":           "operational",
        "handling_behavior": "staff_only",
        "riding_training":   "owner_visible",
        "equipment":         "operational",
        "service":           "operational",
        "visibility_policy": "operational",
    }

    # Forbidden owner-allowlist keys — even a manager cannot add these.
    _FORBIDDEN_OWNER_KEYS = {
        "feeding": {"legacy", "soaking", "soaking.*", "prep_instructions",
                    "staff_only_warnings", "sensitivities", "meds_with_feed",
                    "meds_with_feed.*", "horse_preferences",
                    "special_handling_notes", "water_check_required",
                    "water_source"},
        "hay_access": {"restriction_flags", "staff_only_warnings",
                       "hay_nets", "hay_nets.*", "allergy_restriction_notes",
                       "exception_notes", "slow_feeder_used",
                       "source_location", "target_level"},
        "stall_bedding": {"*"},
        "handling_behavior": {"*"},
        "turnout": {"avoid", "injury_risk_notes", "catching_notes",
                    "grass_restrictions", "mud_restrictions",
                    "weather_rules"},
        # Round-1 P0 fix: riding_training gained writable operational
        # fields in 1-B. These MUST NOT leak to owners — neither
        # through a policy expansion nor through a direct projection.
        "riding_training": {"trainer_notes", "exercise_restrictions",
                            "weekly_work_plan", "rider_compatibility_notes",
                            "conditioning_plan", "lesson_schedule",
                            "ride_schedule"},
        "identity": {"microchip_number", "tattoo_number", "registry_numbers",
                     "required_staff_experience_level",
                     "emergency_contact_ids", "document_ids",
                     "secondary_owner_ids"},
        "health.medication_logs_30d": {"*"},
        "health.injuries": {"notes"},
        "health.vet_records": {"notes"},
        "health.wellness_latest": {"staff_note", "internal_observation",
                                   "actor_user_id", "actor_name",
                                   "raw_vet_dictation"},
        "service_providers": {"*"},
        # Phase 1-C: daily checks are hard-hidden from owners. Any
        # attempt to expose `daily_checks_recent` via the owner-
        # visibility policy must 422.
        "daily_checks_recent": {"*"},
        # Phase 1-D: alerts are hard-hidden from owners. Owner-
        # visibility policy PUT 422s on this section.
        "alerts_open": {"*"},
    }

    def _is_forbidden_owner_key(section: str, key: str) -> bool:
        forb = _FORBIDDEN_OWNER_KEYS.get(section, set())
        if "*" in forb:
            return True
        if key.startswith("_"):
            return True
        if key in forb:
            return True
        # Wildcard prefix match (e.g., "hay_nets.*" forbids "hay_nets.foo")
        for f in forb:
            if f.endswith(".*") and key.startswith(f[:-1]):
                return True
        return False

    def _hay_nets_ok(value):
        """Hay-nets must be a list of dicts (≤6). Each item must be an
        object so we don't accept random scalars masquerading as nets."""
        if not isinstance(value, list) or len(value) > 6:
            return False
        return all(isinstance(item, dict) for item in value)

    def _supplements_ok(value):
        """Supplements must be a list of objects, each with a string
        `name`. Free-text strings, nested arrays, or non-dict items
        are rejected so owner projection can never accidentally pull
        a staff note into the supplement payload."""
        if not isinstance(value, list):
            return False
        for item in value:
            if not isinstance(item, dict):
                return False
            if "name" in item and not isinstance(item["name"], str):
                return False
        return True

    def _schedule_ok(section: str, value):
        """Schedule must be a list of primitives (str/number/bool) or
        dicts whose keys are in the section's `_SCHEDULE_SUBKEYS`
        allowlist with primitive values. This is what stops a payload
        like `[{"time": "AM", "staff_note": "..."}]` from ever landing
        in the DB."""
        if not isinstance(value, list):
            return False
        allowed = _SCHEDULE_SUBKEYS.get(section, frozenset())
        for item in value:
            if isinstance(item, (str, int, float, bool)):
                continue
            if isinstance(item, dict):
                if not item:
                    return False
                for k, v in item.items():
                    if k not in allowed:
                        return False
                    if not isinstance(v, (str, int, float, bool)):
                        return False
                continue
            return False
        return True

    _NESTED_VALIDATORS: Dict[str, Dict[str, Any]] = {
        "feeding": {
            "supplements": lambda v: _supplements_ok(v),
            "schedule":    lambda v: _schedule_ok("feeding", v),
        },
        "hay_access": {
            "hay_nets": lambda v: _hay_nets_ok(v),
        },
        "turnout": {
            "schedule": lambda v: _schedule_ok("turnout", v),
        },
    }

    async def _medication_logs(user, horse):
        """This barn's newest logs for the horse. A log stays in the barn that wrote it when the horse moves, and on the
        old profile when it's merged, where the kept horse reads it through the pointer. How a record changed is for barn
        staff and the owner side (see routes/care.py): a lessee on the owner summary reads it as it stands."""
        barn_id = horse.get("barn_id")
        horse_ids, frontier = [horse["id"]], [horse["id"]]
        while frontier:
            merged = await db.horses.find({"barn_id": barn_id, "merged_into_horse_id": {"$in": frontier}},
                                          {"_id": 0, "id": 1}).to_list(100)
            frontier = [row["id"] for row in merged if row["id"] not in horse_ids]
            horse_ids += frontier
        logs = await db.medication_logs.find({"barn_id": barn_id, "horse_id": {"$in": horse_ids}},
                                             {"_id": 0}).sort("completed_at", -1).to_list(50)
        if barn_scope.is_barn_staff(user):
            return logs
        from core import care_item_instructions as ci  # read when used: harnesses stub core modules
        if await ci.speaks_for_horse(db, user, horse, barn_id or ""):
            return logs
        return [{k: v for k, v in row.items() if k not in ("corrections", "void_reason")} for row in logs]

    async def _load_horse_or_404(horse_id, user, *, store=None):
        horse = await (store if store is not None else db).horses.find_one(
            barn_filter(user, {"id": horse_id}), {"_id": 0},
        )
        if not horse:
            raise HTTPException(404, "Horse not found")
        # FD-2026-09-09-27: a custodian the owner removed from this horse has
        # no forward access to its ledger.
        if is_removed_custodian(user, horse):
            raise HTTPException(404, "Horse not found")
        return horse

    async def _refuse_merged(horse, user, *, then="make the change there"):
        """FF-06-R005 (core.horse_scope.refuse_merged): nothing new is written to a merged profile."""
        from core.horse_scope import refuse_merged
        await refuse_merged(db, user, horse, then=then)

    def _owner_of(user, horse) -> bool:
        """FD-2026-09-09-28: the horse's owner reads everything about the
        horse, including history, daily checks, and alerts."""
        if _rider_owner(user, horse):
            return True
        return (user.get("role") or "").strip().lower() == "horse_owner" and fd08.is_owner_of(user, horse)

    async def _owner_side_reader(user, horse) -> Optional[str]:
        """Founder, 31 Oct 2026 15:21Z: the owner side reads every care item on the horse.
        Returns "owner" (the direct owner, who has read notes since FD-28), "owner_side" (a linked
        owner record, a minor owner's verified guardian, or an active lessee (founder Q2, 31 Oct
        18:21Z): notes held until the reviewed notes release), or None for barn staff, who keep their
        own gate. Anyone else is refused."""
        role = (user.get("role") or "").strip().lower()
        if role in _STAFF_CREATE_ROLES:
            _require_check_creator(user, horse)
            return None
        if _owner_of(user, horse):
            return "owner"
        from core.care_item_instructions import speaks_for_horse
        if await speaks_for_horse(db, user, horse, horse["barn_id"]) or await is_active_lessee(db, user, horse):
            return "owner_side"
        if role == "horse_owner":
            raise HTTPException(404, "Horse not found")
        _require_check_creator(user, horse)  # 403, as before, for other roles
        return None

    # What a newly admitted owner-side reader sees of a check or an alert: structured facts only, so nothing
    # typed while owners never saw it (notes, payload, an AI review's quoted transcript, triggers) gets through.
    _OWNER_SIDE_CHECK_FIELDS = ("id", "horse_id", "barn_id", "task_id", "check_type", "status", "checked_at",
                                "created_at", "amended_at", "checked_by_user_id")
    _OWNER_SIDE_ALERT_FIELDS = ("id", "horse_id", "barn_id", "alert_type", "severity", "severity_rank", "status",
                                "title", "first_seen_at", "last_seen_at", "acknowledged_at", "closed_at",
                                "occurrence_count")
    # Owner transparency T4 (founder Q1-Q4, 31 Oct 2026 18:21Z): what "Show notes" adds for the owner side, as
    # written, once core.care_note_release says the row's text may be read. An AI review stays out (AI path).
    _OWNER_SIDE_CHECK_NOTE_FIELDS = ("notes", "payload")
    _OWNER_SIDE_ALERT_NOTE_FIELDS = ("resolution_note", "triggers")
    # The typed text a row can hold and when it was written: core.care_note_release keeps the rule, shared with
    # the barn's legacy-note review (T5). Only a row with typed text says it is held.
    def _check_text(r):
        from core import care_note_release
        return bool(care_note_release.check_texts(r))

    def _alert_text(r):
        from core import care_note_release
        return bool(care_note_release.alert_texts(r))

    def _check_written_at(r):
        from core import care_note_release
        return care_note_release.check_written_at(r)

    def _alert_written_at(r):
        from core import care_note_release
        return care_note_release.alert_written_at(r)

    def _notes_offer(reader) -> Dict[str, Any]:
        """Whether this reader has notes to show (the "Show notes" control): the direct owner always (FD-28),
        the owner side once the release is on. Said only when true; staff read notes in their own views."""
        from core import care_note_release
        if reader in ("owner", "owner_side") and care_note_release.enabled():
            return {"notes_available": True}
        return {}  # dormant: every response as before

    def _owner_side_rows(rows, fields, note_fields, has_text, show_notes, written_at):
        from core import care_note_release
        out = []
        for r in rows:
            row = {k: r[k] for k in fields if k in r}
            if show_notes and care_note_release.enabled() and has_text(r):
                if care_note_release.releasable(r, written_at(r)):
                    row.update({k: r[k] for k in note_fields if k in r})
                elif care_note_release.held_state(r):
                    row["notes_state"] = care_note_release.held_state(r)
            out.append(row)
        return out

    # ---------------- PATCH care-profile (section-scoped) ----------------
    def _validate_care_profile_body(body: Any):
        """Shared by the section PATCH and the reasoned care-plan change
        (G1 WS-E, ES-FEAT-CARE-016): the same sections, keys and shapes."""
        if not isinstance(body, dict) or not body:
            raise HTTPException(422, "Empty body.")
        unknown_sections = [s for s in body if s not in _SECTION_WRITABLE]
        if unknown_sections:
            raise HTTPException(422, f"Unknown section: {unknown_sections[0]!r}")
        updates = {}
        changed_paths = []
        for section, section_body in body.items():
            if not isinstance(section_body, dict):
                raise HTTPException(422, f"Section {section!r} must be an object.")
            allowed = _SECTION_WRITABLE[section]
            for k in section_body:
                if k not in allowed:
                    raise HTTPException(422, f"Field {section}.{k!r} not editable.")
            if section == "hay_access" and "hay_nets" in section_body:
                if not _hay_nets_ok(section_body["hay_nets"]):
                    raise HTTPException(422, "Max 6 hay nets per horse.")
            for nested_key, validator in _NESTED_VALIDATORS.get(section, {}).items():
                if nested_key in section_body and not validator(section_body[nested_key]):
                    raise HTTPException(422, f"Invalid shape for {section}.{nested_key}.")
            updates[section] = section_body
            for k in section_body:
                changed_paths.append(f"{section}.{k}")
        return updates, changed_paths

    def _owner_visible_change_labels(updates: Dict[str, Any]) -> set:
        out = set()
        for section, section_body in updates.items():
            safe = _OWNER_SAFE_KEYS.get(section)
            if safe and any(k in safe for k in section_body):
                out.add(section.replace("_", " "))
        return out

    async def _owner_copy(horse: Dict[str, Any], body: Dict[str, Any], effective: Optional[str] = None,
                          author: Optional[str] = None, *, named: bool = True) -> Dict[str, Any]:
        """FF-11-R005: what telling the owner about this care-plan change would publish. The exact owner-facing text
        (built from the owner-visible sections, the effective date and the reason, as before), the version of the
        horse's care profile it was built against, and the horse's owners and lessees now (FF11-1), the update's
        readers (``audience_user_ids``, bound by the save). ``audience`` names only those of them who can read it today
        (#1888, item 3 and the recheck's correction 3: a current account whose role reads owner updates, or the guardian
        reading for a minor it is hidden from, written by ``author``); ``named=False`` (the save's own check) skips it.
        ``effective``: the day a save with no effective date takes effect, read once by the save (#1888); the preview,
        which saves nothing, reads today."""
        from core import care_ledger_turnout  # read when used: harnesses stub core modules
        from core import owner_update_publication as publication
        updates, _paths = _validate_care_profile_body((body or {}).get("sections"))
        updates, _taken = care_ledger_turnout.split_horse_fields(updates)
        reason = str((body or {}).get("reason") or "").strip()
        effective = (body or {}).get("effective_date") or effective or datetime.now(timezone.utc).isoformat()[:10]
        labels = ", ".join(sorted(_owner_visible_change_labels(updates)))
        existing = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0, "updated_at": 1}) or {}
        audience = await publication.audience_at_publish(db, horse)
        readers = await publication.readers_now(
            db, {"barn_id": horse.get("barn_id"), "horse_id": horse["id"], "author_user_id": author}, audience) \
            if named else []
        return {"body": f"Care plan updated ({labels or 'care routine'}) from {effective}: {reason[:400]}",
                "reviewed_version": existing.get("updated_at") or "", "audience_user_ids": audience,
                "audience": readers}

    async def _check_owner_copy(horse: Dict[str, Any], body: Dict[str, Any],
                                effective: Optional[str] = None) -> Dict[str, Any]:
        """FF-11-R005: telling the owner needs the copy, version and readers the owner preview showed, unchanged.
        Checked before anything is written (and, for the editor command, before it is claimed)."""
        copy, version, shown = (body or {}).get("owner_copy"), (body or {}).get("owner_reviewed_version"), \
            (body or {}).get("owner_audience_user_ids")
        if not isinstance(copy, str) or not isinstance(version, str) or not isinstance(shown, list):
            raise HTTPException(422, "Review the owner's copy and who will read it before telling the owner.")
        now = await _owner_copy(horse, body, effective, named=False)
        if copy != now["body"] or version != now["reviewed_version"]:
            raise HTTPException(409, "The owner's copy changed since you reviewed it. Review it again before saving.")
        if sorted(set(str(uid) for uid in shown)) != now["audience_user_ids"]:
            raise HTTPException(409, "Who reads this update changed since you reviewed it. Review it again before saving.")
        return {**now, "audience_shown": sorted(set(str(uid) for uid in shown))}

    def _told_fingerprint(body: Dict[str, Any]) -> str:
        """FF-11-R005: a save that tells the owner, as sent: the change, and the owner's copy, version and readers."""
        body = body or {}
        shown = body.get("owner_audience_user_ids")
        sent = {"sections": body.get("sections"), "reason": str(body.get("reason") or "").strip(),
                "effective_date": body.get("effective_date"), "urgent": bool(body.get("urgent")),
                "owner_copy": body.get("owner_copy"), "owner_reviewed_version": body.get("owner_reviewed_version"),
                "owner_audience_user_ids": sorted(set(str(uid) for uid in shown)) if isinstance(shown, list) else shown}
        return hashlib.sha256(json.dumps(sent, sort_keys=True, default=str).encode("utf-8")).hexdigest()

    TOLD_MARK = "_owner_told"   # on the care profile: the save that moved it from a version and told the owner
    # On a change whose telling the owner was refused when it was committed (#1888): it stays a change the owner was not
    # told about, and its claimed editor command completes as one.
    OWNER_UPDATE_REFUSED = "owner_update_refused_at"
    # On a change, once every step that follows its history row has run (#1888, the consolidated corrections on
    # a4f1cd79, item 1): the owners' turnout notices, the material-change instruction review (whether it was recorded)
    # and the sections' audit rows. A save that does not tell the owner is proven complete only by it; a told save's
    # publication or recorded refusal comes after those steps, so either proves them too.
    FOLLOWED_UP = "follow_ups_recorded"
    # The claimed editor command a change carries out, stamped for its recovery (#1888, carried), and the mark above:
    # internal, so no answer or history returns them.
    STAFF_HIDDEN = {"editor_command_id": 0, FOLLOWED_UP: 0}
    _REVIEW_NOT_RECORDED = {"code": "care_plan_review_not_recorded", "message":
                            "The change is saved, but the review it asks of the horse's workers was not recorded. "
                            "Check the care-plan history before saving it again."}
    # The saved editor's repair that still cannot queue the email. Shown through Check saved action, which says to check
    # again later and not to submit again, so it gives no instruction of its own (the review of this successor, 7).
    _EMAIL_NOT_QUEUED = {"code": "owner_update_email_not_queued", "message":
                         "The owner update is published, but its email is still not queued."}
    # The B12 recheck of 93696836, correction 1: the first answer to a saved editor's told save whose publication
    # committed but whose email event did not queue. Its command is left pending (its receipt reads completed, from the
    # publication), so the held attempt's identical command queues the email (``repair_plan_change``).
    _DELIVERY_PENDING = {"code": "owner_update_email_not_queued", "publication": "committed", "delivery": "pending",
                         "message": "The change is saved and the owner update is published, but its email is not "
                                    "queued yet. Use Check saved action to finish it. Do not save the change again."}

    def _told_someone(update: Optional[Dict[str, Any]]) -> bool:
        """#1888, the lead's review of 93696836, item 5: one answer, for the save's acknowledgment and the history,
        to whether the owner was told. An owner update published to someone told them; one published to no one (the
        horse had no owner or lessee then) told no one. One from before readers were recorded was answered as told,
        and still is, as is a link whose update cannot be found."""
        from core import owner_update_publication as publication
        audience = publication.recorded(update) if update else None
        return bool(audience) if audience is not None else True

    async def _told_outcome(update: Optional[Dict[str, Any]], readers: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        """The owner outcome a save that told the owner answers with (items 3 and 5): whether the owner was told, and
        who can read the update now (``readers``, read before the save's writes, or read here). Read here, they are
        named only for an update still published with its readers recorded, and only if they can be read: one archived
        since is read by no one now, one from before readers were recorded is read by dated evidence, and readers that
        cannot be read are not guessed (the review of this successor, findings 1, 3 and 5). The answer then names no
        one and claims nothing about who reads it, as the owner-update replay answers."""
        from core import owner_update_publication as publication
        if not update:
            return {"owner_told": False}
        told = {"owner_told": _told_someone(update)}
        if readers is None:
            recorded = publication.recorded(update)
            if update.get("status") != "published" or recorded is None:
                return told
            try:
                readers = await publication.readers_now(db, update, recorded)
            except Exception:  # noqa: BLE001 - the answer only; the save, its receipt and its repair stand
                import logging
                logging.getLogger(__name__).exception("owner update readers unreadable for update=%s", update.get("id"))
                return told
        return {**told, "owner_readers": readers}
    _UNFINISHED = {"code": "care_plan_change_unfinished", "message":
                   "Your earlier save of this change is still being recorded, or stopped before the owner was told. "
                   "Check the care-plan history and the owner updates before saving it again."}

    async def _finish_told(horse: Dict[str, Any], change: Dict[str, Any], update: Dict[str, Any],
                           user, *, strict: bool = False) -> Dict[str, Any]:
        """Care-plan replay (#1888, r4841719299): the answer to a save that told the owner, sent again, from what the
        first one committed. Only while the person retrying may still tell the owner, read as the commit reads them
        (replay authority, #1888): refused, nothing is written, queued or returned. Then the change's link to the update
        it published is restored if recording it was lost (only where none is recorded), and the update's email event
        is queued in case the first save's never was: from the update as it is stored and keyed by it, so nothing is
        delivered twice, and none for an update archived since or that no one it was published to reads now. Returns
        the change as it is stored now. ``strict`` (the saved editor's repair, #1888 item 2): an event that still cannot
        be queued is answered (503, send the same command again), not only logged."""
        from core import owner_update_publication as publication
        await publication.confirm_publisher(db, user, horse["id"], may=publication.may_tell_the_owner)
        query = {"id": change["id"], "horse_id": horse["id"], "barn_id": horse["barn_id"]}   # r4866141507
        if change.get("owner_update_id") != update["id"]:
            await db.care_plan_changes.update_one({**query, "owner_update_id": None},
                                                  {"$set": {"owner_update_id": update["id"]}})
        fresh = await db.care_plan_changes.find_one(query, {"_id": 0, **STAFF_HIDDEN})
        if not fresh or fresh.get("owner_update_id") != update["id"]:
            raise HTTPException(409, dict(_UNFINISHED))
        # r4866141498: the update as it is stored after the authority check, so one archived meanwhile queues nothing.
        stored = await db.owner_updates.find_one({"id": update["id"], "horse_id": horse["id"], "barn_id": horse["barn_id"]},
                                                 {"_id": 0})
        from core import owner_update_email as oue
        if oue.enabled() and stored and stored.get("status") == "published":
            try:
                await oue.emit_care_update(db, stored, user.get("id"))
            except Exception as error:
                import logging
                logging.getLogger(__name__).exception("owner update email event failed for update=%s", update["id"])
                if strict:
                    raise HTTPException(503, dict(_EMAIL_NOT_QUEUED)) from error
                fresh["owner_update_delivery"] = "pending"   # correction 1, the direct route's retry
        return {**fresh, **await _told_outcome(stored or update)}

    async def _told_already(horse: Dict[str, Any], body: Dict[str, Any], user) -> Optional[Dict[str, Any]]:
        """FF-11-R005: the save route carries no request id. A save sent again after its answer was lost names a care
        profile version the owner was already told about. The same person's identical save is answered with the change
        and owner update the first one wrote, and nothing is written or sent again. If the first is still recording
        them, or stopped before it finished, the retry is told so (409 care_plan_change_unfinished), never asked to
        review the copy again. Anything else gets None, and the owner-copy check then refuses it (the version moved:
        every save moves it, and no route deletes a profile). Called after the authority checks.

        The told save marks the profile in the same write that moves its version; a later told save replaces the mark,
        and then the owner update's receipt still names the version."""
        version = (body or {}).get("owner_reviewed_version")
        if not isinstance(version, str):
            return None
        profile = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0, TOLD_MARK: 1}) or {}
        mark = profile.get(TOLD_MARK) or {}
        if mark.get("reviewed_version") != version:
            told = await db.owner_updates.find_one(
                {"horse_id": horse["id"], "barn_id": horse["barn_id"], "publication.action": "care_plan_change",
                 "publication.reviewed_version": version},
                {"_id": 0, "id": 1, "publication": 1}, sort=[("publication.published_at", -1)])
            receipt = (told or {}).get("publication") or {}
            mark = {"reviewed_version": receipt.get("reviewed_version"), "request_sha256": receipt.get("request_sha256"),
                    "by": receipt.get("published_by"), "care_plan_change_id": receipt.get("care_plan_change_id"),
                    "owner_update_id": (told or {}).get("id")}
        if mark.get("reviewed_version") != version or mark.get("by") != user.get("id") \
                or mark.get("request_sha256") != _told_fingerprint(body):
            return None
        # r4866141507: the change and the update of this horse's own barn only, as every other read of them.
        change = await db.care_plan_changes.find_one(
            {"id": mark.get("care_plan_change_id"), "horse_id": horse["id"], "barn_id": horse["barn_id"]}, {"_id": 0})
        update = await db.owner_updates.find_one(
            {"id": mark.get("owner_update_id"), "horse_id": horse["id"], "barn_id": horse["barn_id"],
             "publication.care_plan_change_id": mark.get("care_plan_change_id")}, {"_id": 0})
        if change and update:
            if care_editor_commands.current_command() \
                    and (change.get(FOLLOWED_UP) or {}).get("instruction_review_recorded") is False:
                # r4866141517: another saved command answered by a change whose material-change review did not record
                # is not completed by it, as that change's own command is not (it stays pending).
                raise HTTPException(503, dict(_REVIEW_NOT_RECORDED))
            return await _finish_told(horse, change, update, user)
        raise HTTPException(409, dict(_UNFINISHED))

    @router.post("/horse-ledger/{horse_id}/care-plan-changes/owner-preview")
    async def preview_care_plan_owner_copy(horse_id: str, body: Dict[str, Any], user=Depends(get_current_user)):
        """FF-11-R005: shown when "Tell the owner" is ticked, before saving: the exact text, its version and who reads
        it. Writes nothing."""
        horse = await _load_horse_or_404(horse_id, user)
        if await _require_profile_writer(user, horse):  # an owner update is published by barn management
            raise HTTPException(403, {"code": "plan_fields_only",
                                      "message": "Ask a barn manager to tell the owner about this change."})
        await _refuse_merged(horse, user)
        if not str((body or {}).get("reason") or "").strip():
            raise HTTPException(422, "A care-plan change needs its reason.")
        return JSONResponse(await _owner_copy(horse, body, author=user.get("id")),
                            headers={"Cache-Control": "no-store, private"})

    @router.post("/horse-ledger/{horse_id}/ledger-had/dismiss")
    async def dismiss_ledger_had(horse_id: str, body: Dict[str, Any], user=Depends(get_current_user)):
        """C72 (lead, 3 Nov): barn management dismisses a "Care Ledger had" note, where it is shown (C72 on, at the
        horse's own barn). A note already gone is a no-op. One audit row, field path only."""
        from core import care_ledger_turnout  # read when used: harnesses stub core modules
        if not care_ledger_turnout.enabled():
            raise HTTPException(404, "Not found")
        horse = await _load_horse_or_404(horse_id, user)
        if not barn_scope.is_barn_management(user):
            raise HTTPException(403, "Barn management dismisses a Care Ledger note.")
        await _refuse_merged(horse, user)
        section, field = str((body or {}).get("section") or ""), str((body or {}).get("field") or "")
        dismissed = await care_ledger_turnout.dismiss_note(db, horse, section, field)
        if dismissed:
            await _emit_audit(horse_id, horse["barn_id"], user, section=section, action="ledger_had_dismissed",
                              field_paths=[f"{section}.{field}"], sensitivity=_SECTION_SENSITIVITY.get(section, "staff_only"))
        return {"ok": True, "dismissed": dismissed}

    @router.post("/horse-ledger/{horse_id}/care-plan-changes")
    async def create_care_plan_change(horse_id: str, body: Dict[str, Any], request: Request,
                                      user=Depends(get_current_user)):
        """G1 WS-E (ES-FEAT-CARE-016): a care-plan change is the section PATCH
        with a reason, an effective date, the values it replaced kept on the
        record, and (when asked) a published owner update. Owners read the
        history through GET; staff see the values, owners the fields."""
        horse = await _load_horse_or_404(horse_id, user)
        plan_only = await _require_profile_writer(user, horse)
        await _refuse_merged(horse, user)
        reason = str((body or {}).get("reason") or "").strip()
        if not reason:
            raise HTTPException(422, "A care-plan change needs its reason.")
        updates, changed_paths = _validate_care_profile_body((body or {}).get("sections"))
        from core import care_ledger_turnout  # read when used: harnesses stub core modules
        # C72: turnout group, stall and time are the horse record's; they are taken out and written there.
        updates, taken = care_ledger_turnout.split_horse_fields(updates)
        changed_paths = [p for p in changed_paths if p not in care_ledger_turnout.HORSE_FIELDS or not taken]
        existing = await db.horse_care_profiles.find_one({"horse_id": horse_id}, {"_id": 0}) or {}
        horse_changes = care_ledger_turnout.horse_changes(horse, taken, plan_only)
        if plan_only:
            if (body or {}).get("notify_owner"):  # an owner update is published by barn management
                raise HTTPException(403, {"code": "plan_fields_only",
                                          "message": "Ask a barn manager to tell the owner about this change."})
            updates, changed_paths = _plan_fields_of(updates, existing)
        # The effective date (#1888, r4841719280): with none given, the day this save started, read once, for both the
        # owner's copy checked below and the change saved, so the copy reviewed names the day the history records.
        effective = (body or {}).get("effective_date") or datetime.now(timezone.utc).isoformat()[:10]
        # FF-11-R005: telling the owner publishes only the copy and readers the owner preview showed; checked first.
        # The same person's identical save, sent again after the owner was told, gets the first save's answer.
        if (body or {}).get("notify_owner"):
            replay = await _told_already(horse, body, user)
            if replay:
                return replay
        told = await _check_owner_copy(horse, body, effective) if (body or {}).get("notify_owner") else None
        previous = {section: {k: (existing.get(section) or {}).get(k) for k in section_body}
                    for section, section_body in updates.items()}
        from core import care_instruction_reviews as cir
        # C72 (Facilities #992): turnout location and stall go through the owner's standing care authority.
        await care_ledger_turnout.gate_save(db, user, horse, existing,
                                            cir.profile_after(existing, _field_sets(updates, existing)), horse_changes)
        from core import owner_update_publication as publication
        now_iso = datetime.now(timezone.utc).isoformat()
        audience, readers = None, None
        if (body or {}).get("notify_owner"):
            # FF-11-R005, FF11-1: the update's readers are the horse's as it is at its publication time, taken first,
            # read again after the checks and before anything is written: a change of hands while the save was checked
            # gives readers other than the owner preview showed and is refused (part B), and one that lands after this
            # read is dated after the update. A read that fails, finds the horse no longer in this barn, or finds a
            # change of hands dated after the publication time, saves nothing.
            current = await db.horses.find_one({"id": horse_id, "barn_id": horse["barn_id"]}, {"_id": 0})
            if current is None:
                raise HTTPException(409, "The horse changed while this was being saved. Open it again before saving.")
            if publication.changed_hands_after(current, now_iso):
                raise HTTPException(409, "The horse's last change of hands is dated after this save. Check who owns "
                                         "it before telling the owner.")
            audience = await publication.audience_at_publish(db, current, now_iso)   # a lease begun after it is no reader
            if audience != told["audience_user_ids"]:   # FF-11-R005 B: only to the readers the preview showed
                raise HTTPException(409, "Who reads this update changed since you reviewed it. Review it again before "
                                         "saving.")
            # #1888 item 3, correction 3: who of them can read it now, read with them, before anything is written. It is
            # for the answer only: if it cannot be read, the save goes on and its answer names no one (the fresh review
            # of this successor, finding 3), rather than its claim being left pending with nothing written.
            try:
                readers = await publication.readers_now(
                    db, {"barn_id": horse["barn_id"], "horse_id": horse_id, "author_user_id": user.get("id")}, audience)
            except Exception:  # noqa: BLE001 - the answer only; _told_outcome tries once more after the writes
                import logging
                logging.getLogger(__name__).exception("owner update readers unreadable for the care-plan save of "
                                                      "horse=%s", horse_id)
                readers = None
        delivery_pending = False
        import uuid as _uuid
        change_id, update_id = f"cpc_{_uuid.uuid4().hex[:24]}", f"ou_{_uuid.uuid4().hex[:24]}"
        profile_query: Dict[str, Any] = {"horse_id": horse_id}
        told_mark: Dict[str, Any] = {}
        if told:  # FF-11-R005: written only over the version the owner's copy was built against (else 409), and marked
            profile_query["updated_at"] = told["reviewed_version"] or {"$in": [None, ""]}
            told_mark = {TOLD_MARK: {"reviewed_version": told["reviewed_version"], "request_sha256": _told_fingerprint(body),
                                     "by": user.get("id"), "care_plan_change_id": change_id, "owner_update_id": update_id}}
        try:
            await care_editor_commands.update_one(db, "horse_care_profiles",
                profile_query,
                {"$set": {**_field_sets(updates, existing),
                          "updated_at": now_iso, "updated_by": user.get("id"), "barn_id": horse["barn_id"], **told_mark},
                 "$setOnInsert": {"id": f"hcp_{_uuid.uuid4().hex[:24]}", "horse_id": horse_id, "created_at": now_iso}},
                upsert=True,
            )
        except HTTPException as refused:
            # The same save racing this one moved the version first: its answer, or that it is still being recorded.
            replay = await _told_already(horse, body, user) if told and refused.status_code == 409 else None
            if replay:
                return replay
            raise
        change = {
            "id": change_id,
            "horse_id": horse_id, "barn_id": horse["barn_id"],
            "sections": {s: dict(b) for s, b in updates.items()}, "previous": previous, "changed_paths": changed_paths,
            "reason": reason[:1000],
            "effective_date": effective,
            "notify_owner": bool((body or {}).get("notify_owner")),
            "created_at": now_iso, "created_by_user_id": user.get("id"), "created_by_name": user.get("full_name"),
        }
        command = care_editor_commands.current_command()
        if command:   # #1888 (carried): the claimed editor command this change carries out, for its recovery to find
            from core.editor_commands import identity
            change["editor_command_id"] = identity(user, command["adapter"], command["action"], command["request_id"])["_id"]
        await care_ledger_turnout.write_horse_fields(db, horse, horse_changes, taken)
        horse_paths = sorted(p for p, f in care_ledger_turnout.HORSE_FIELDS.items() if f in horse_changes)
        for path in horse_paths:
            section, _, key = path.partition(".")
            await _emit_audit(horse_id, horse["barn_id"], user, section=section, action="care_plan_changed",
                              field_paths=[path], sensitivity=_SECTION_SENSITIVITY.get(section, "staff_only"))
            change["sections"].setdefault(section, {})[key] = horse_changes[care_ledger_turnout.HORSE_FIELDS[path]]
            change["previous"].setdefault(section, {})[key] = horse.get(care_ledger_turnout.HORSE_FIELDS[path])
        if horse_paths:
            change["changed_paths"] = sorted(set(change["changed_paths"]) | set(horse_paths))
        await db.care_plan_changes.insert_one(change)
        await care_ledger_turnout.send_notices(db)
        if cir.enabled():  # FF-08-R005: a material change asks the horse's workers to review the new version
            change["instruction_review"] = await cir.after_write(
                db, horse=horse, actor=user, source="care_plan_change", source_id=change["id"], reason=reason,
                paths=cir.material_paths(existing, cir.profile_after(existing, _field_sets(updates, existing)), updates)
                + horse_paths,
                urgent=bool((body or {}).get("urgent")))
        for section in updates:
            await _emit_audit(horse_id, horse["barn_id"], user, section=section, action="care_plan_changed",
                              field_paths=[p for p in changed_paths if p.startswith(section + ".")],
                              sensitivity=_SECTION_SENSITIVITY.get(section, "staff_only"))
        # #1888 item 1: every step after the history row has run; recorded on the change, for its recovery to read.
        review = change.get("instruction_review")
        review_recorded = None if review is None else bool(review.get("recorded"))
        await db.care_plan_changes.update_one({"id": change["id"]}, {"$set": {FOLLOWED_UP: {
            "at": datetime.now(timezone.utc).isoformat(), "instruction_review_recorded": review_recorded}}})
        if change["notify_owner"] and told:
            update_doc = {
                "id": update_id, "horse_id": horse_id, "barn_id": horse["barn_id"],
                "body": told["body"],
                "kind": "routine", "visibility": "owner_facing", "sensitive": False,
                "author_user_id": user.get("id"), "status": "published", "published_at": now_iso, "published_by": user.get("id"),
                "reviewed_by": None, "review_note": None, "archived_at": None, "archived_by": None,
                "source": {"kind": "care_plan_change", "id": change["id"]},
                "created_at": now_iso, "updated_at": now_iso,
            }
            from core import owner_update_readers  # C47 row 13: may the author reach a minor reader
            update_doc.update(await owner_update_readers.stamp(db, horse["barn_id"], user.get("id")))
            update_doc[publication.AUDIENCE] = audience   # FF-11-R005, FF11-1: its readers, as read before the writes
            # FF-11-R005: the receipt binds the copy, the version it was built against and the readers shown.
            update_doc["publication"] = {
                "action": "care_plan_change", "care_plan_change_id": change["id"],
                "body_sha256": hashlib.sha256(told["body"].encode("utf-8")).hexdigest(),
                "reviewed_version": told["reviewed_version"], "audience_shown": told["audience_shown"],
                "audience_user_ids": audience, "published_by": user.get("id"), "published_at": now_iso,
                "request_sha256": _told_fingerprint(body)}
            async def publish(session):
                await db.owner_updates.insert_one(update_doc, session=session)
            # The B12 correction and round D (#1864): published only while this person may still read the horse (FD-27)
            # and still tells the owner by a role they hold now, in this barn. Refused, the change stays saved and says
            # no owner was told (no owner_update_id); nothing is sent.
            try:
                await publication.commit_as_publisher(db, user, horse_id, publish, may=publication.may_tell_the_owner)
            except HTTPException:
                # #1888 (carried): refused, the change records that it was, so its claimed editor command completes as
                # a change the owner was not told about rather than staying pending.
                await db.care_plan_changes.update_one({"id": change["id"], "owner_update_id": None},
                                                      {"$set": {OWNER_UPDATE_REFUSED: datetime.now(timezone.utc).isoformat()}})
                raise
            change["owner_update_id"] = update_doc["id"]
            change.update(await _told_outcome(update_doc, readers))
            # FF-29-R009 (COMMS_FEATURES=owner_update_email): readers who chose
            # an email for each update are told. Never blocks the change.
            from core import owner_update_email as oue
            if oue.enabled():
                try:
                    await oue.emit_care_update(db, update_doc, user.get("id"))
                except Exception:
                    import logging
                    logging.getLogger(__name__).exception("owner update email event failed for update=%s", update_doc["id"])
                    delivery_pending = True
            await care_editor_commands.update_one(db, "care_plan_changes", {"id": change["id"]}, {"$set": {"owner_update_id": update_doc["id"]}})
        if review_recorded is False and command:
            # #1888 item 1 (the review of the successor): the material-change review did not record (logged; the
            # change stands, and this route's own answer says so). Nothing durable covers it, so the saved editor's
            # command is not completed: it stays pending, as its recovery reads it. If the email did not queue either,
            # it says so too (the review of this successor, finding 4: correction 1 holds for every first answer).
            detail = dict(_REVIEW_NOT_RECORDED)
            if delivery_pending:
                detail.update(publication="committed", delivery="pending", message=f"{detail['message']} The owner "
                              "update is published, but its email is not queued yet.")
            raise HTTPException(503, detail)
        if delivery_pending:
            # The B12 recheck, correction 1: the publication committed and its email is not queued. A saved editor's
            # first answer says so and leaves its command pending, for its held attempt to finish (one change, one
            # publication, one event); the direct route says so in its answer, and its identical retry queues it.
            if command:
                raise HTTPException(503, dict(_DELIVERY_PENDING))
            change["owner_update_delivery"] = "pending"
        change.pop("_id", None)
        for field in STAFF_HIDDEN:
            change.pop(field, None)
        return change

    @router.get("/horse-ledger/{horse_id}/care-plan-changes")
    async def list_care_plan_changes(horse_id: str, user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        role = (user.get("role") or "").strip().lower()
        owns = await owns_in_own_right(db, user, horse)
        owner_view = role in {"horse_owner", "parent"} or (role == "rider" and owns) or await _rider_guardian(user, horse)
        from core import care_item_instructions as cii  # read when used: harnesses stub core modules
        if owner_view and not owns and not await is_active_lessee(db, user, horse) \
                and not await cii.guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "", known_only=True):
            raise HTTPException(404, "Horse not found")
        if not owner_view and not barn_scope.is_barn_staff(user):
            raise HTTPException(404, "Horse not found")  # audit finding 18: full rows are the staff's
        rows = await db.care_plan_changes.find({"horse_id": horse_id, "barn_id": horse["barn_id"]}, {"_id": 0, **STAFF_HIDDEN}).sort("created_at", -1).to_list(200)
        if not owner_view:
            # #1888 item 5: each change gives the acknowledgment's one answer to whether the owner was told. The update
            # is found as the acknowledgment finds it: by the change's link, or, where recording the link failed, by the
            # change its publication records (the fresh review of this successor, finding 4).
            from core import owner_update_publication as publication
            linked = sorted({r["owner_update_id"] for r in rows if isinstance(r.get("owner_update_id"), str)})
            unlinked = sorted({r["id"] for r in rows if not r.get("owner_update_id") and isinstance(r.get("id"), str)})
            ways = ([{"id": {"$in": linked}}] if linked else []) + \
                ([{"publication.care_plan_change_id": {"$in": unlinked}}] if unlinked else [])
            found = await db.owner_updates.find(
                {"horse_id": horse_id, "barn_id": horse["barn_id"], "$or": ways},
                {"_id": 0, "id": 1, publication.AUDIENCE: 1, "publication.care_plan_change_id": 1}).to_list(None) \
                if ways else []
            updates = {u["id"]: u for u in found}
            marked = {(u.get("publication") or {}).get("care_plan_change_id"): u for u in found
                      if isinstance(u.get("publication"), dict)}
            for row in rows:
                if row.get("owner_update_id"):   # a link whose update cannot be found still reads as told, as before
                    row["owner_told"] = _told_someone(updates.get(row["owner_update_id"]))
                else:
                    row["owner_told"] = row.get("id") in marked and _told_someone(marked[row["id"]])
            return {"owner_view": False, "changes": rows}
        # Founder, 31 Oct 2026 15:21Z: the owner sees every care-plan change and every field it touched.
        # The values (and what they replaced) wait for the reviewed notes release.
        # The reason is staff's typed text: it reaches the owner only where it did before (a change touching a
        # field owners already saw, or one the owner was told about, as that update carried it).
        # FF-11-R005, FF11-1: a reason released because the owner was told goes only to the readers that update was
        # published to (the reader, or the minors a guardian reads for); one told before audiences were recorded, only
        # with evidence that they were among them (core/owner_update_publication), and withheld without it.
        from core import owner_update_publication as publication
        from core import owner_update_readers
        told_ids = [r["owner_update_id"] for r in rows if r.get("notify_owner") and r.get("owner_update_id")]
        # An owner or lessee of the horse reads as themselves. A guardian reads for a ward ("on behalf of a qualifying
        # minor", the lead, 6 Dec 2026), judged as the ward, as routes/owner_updates judges them: by the C47 link
        # (owner_update_readers) or, as this view admits them, as the verified guardian of the horse's minor owner
        # (care_item_instructions). A guardian who also owns or leases the horse is judged both ways, so keeps what was
        # told to their ward; a co-owner with no such ward reads only what was told to them.
        # If the updates cannot be read, nothing shows who was told: the history still reads, and only the reasons that
        # telling them released are withheld. Each way of reading is found on its own: one that cannot be found proves
        # nothing, and the others still count.
        import logging
        try:
            told = {u["id"]: u for u in await db.owner_updates.find(
                {"id": {"$in": told_ids}},
                {"_id": 0, "id": 1, "horse_id": 1, "barn_id": 1, "published_at": 1, publication.AUDIENCE: 1}).to_list(len(told_ids) or 1)} \
                if told_ids else {}
        except Exception:
            logging.getLogger(__name__).exception("told updates unreadable for the care history of horse=%s", horse_id)
            told = {}

        async def own_reading():
            return [user.get("id")] if owns or await is_active_lessee(db, user, horse) else []

        async def c47_wards():
            return [uid for uid, _name in (await owner_update_readers.guardian_horses(
                db, user, horse_ids=[horse_id])).get(horse_id, [])]

        async def verified_wards():
            return await cii.guarded_minor_owner_ids(db, user, horse, horse.get("barn_id") or "", known_only=True)

        reader_ids: list = []
        for source in (own_reading, c47_wards, verified_wards) if told else ():
            try:
                reader_ids += await source()
            except Exception:
                logging.getLogger(__name__).exception("told readers (%s) unreadable for the care history of horse=%s",
                                                      source.__name__, horse_id)
        proof: dict = {}
        projected = []
        for r in rows:
            fields = {}
            shown_before = False
            for section, section_body in (r.get("sections") or {}).items():
                keys = [k for k in (section_body or {}) if isinstance(k, str) and not k.startswith("_")]
                if keys:
                    fields[section] = keys
                shown_before = shown_before or any(k in (_OWNER_SAFE_KEYS.get(section) or ()) for k in keys)
            if not fields:
                continue
            was_told = r.get("notify_owner") and await publication.reaches(db, told.get(r.get("owner_update_id")) or {}, reader_ids, proof)
            reason = r.get("reason") if shown_before else ((r.get("reason") or "")[:400] or None) if was_told else None
            projected.append({"id": r["id"], "effective_date": r.get("effective_date"), "reason": reason,
                              "created_at": r.get("created_at"), "created_by_name": r.get("created_by_name"), "fields": fields})
        return {"owner_view": True, "changes": projected}

    @router.patch("/horse-ledger/{horse_id}/care-profile")
    async def patch_care_profile(horse_id: str, body: Dict[str, Any],
                                 user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        plan_only = await _require_profile_writer(user, horse)
        await _refuse_merged(horse, user)
        if not isinstance(body, dict) or not body:
            raise HTTPException(422, "Empty body.")
        unknown_sections = [s for s in body if s not in _SECTION_WRITABLE]
        if unknown_sections:
            raise HTTPException(422, f"Unknown section: {unknown_sections[0]!r}")

        updates = {}
        changed_paths = []
        for section, section_body in body.items():
            if not isinstance(section_body, dict):
                raise HTTPException(422, f"Section {section!r} must be an object.")
            allowed = _SECTION_WRITABLE[section]
            for k in section_body:
                if k not in allowed:
                    raise HTTPException(422, f"Field {section}.{k!r} not editable.")
            if section == "hay_access" and "hay_nets" in section_body:
                if not _hay_nets_ok(section_body["hay_nets"]):
                    raise HTTPException(422, "Max 6 hay nets per horse.")
            # Nested validation pass — reject obvious shape violations
            # so the read path can safely project structured fields.
            for nested_key, validator in _NESTED_VALIDATORS.get(section, {}).items():
                if nested_key in section_body and not validator(section_body[nested_key]):
                    raise HTTPException(
                        422,
                        f"Invalid shape for {section}.{nested_key}.",
                    )
            updates[section] = section_body
            for k in section_body:
                changed_paths.append(f"{section}.{k}")

        from core import care_instruction_reviews as cir  # read when used: harnesses stub core modules
        from core import care_ledger_turnout
        # C72: turnout group, stall and time are the horse record's; they are taken out and written there.
        updates, taken = care_ledger_turnout.split_horse_fields(updates)
        changed_paths = [p for p in changed_paths if p not in care_ledger_turnout.HORSE_FIELDS or not taken]
        existing = None
        # The ledger as stored: for a plan-only writer, reviews and C72, and for a turnout or stall section whose
        # "Care Ledger had" note a whole-section save must keep (C72 on or off).
        if plan_only or cir.enabled() or care_ledger_turnout.enabled() or {"turnout", "stall_bedding"} & set(updates):
            existing = await db.horse_care_profiles.find_one({"horse_id": horse_id}, {"_id": 0}) or {}
        horse_changes = care_ledger_turnout.horse_changes(horse, taken, plan_only)
        if plan_only:
            updates, changed_paths = _plan_fields_of(updates, existing)
        # A section is replaced whole by its editor; a plan-only writer sets just the plan fields it sent, so the
        # rest of the section (written by barn management) stays as it was.
        written = _field_sets(updates, existing) if plan_only else updates
        if not plan_only and existing:   # C72: a section saved whole keeps its "Care Ledger had" note for unsent fields
            written = care_ledger_turnout.carry_notes(written, existing, horse_changes)
        # C72 (Facilities #992): turnout location and stall go through the owner's standing care authority.
        await care_ledger_turnout.gate_save(db, user, horse, existing, cir.profile_after(existing, written), horse_changes)
        now_iso = datetime.now(timezone.utc).isoformat()
        import uuid as _uuid
        await care_editor_commands.update_one(db, "horse_care_profiles",
            {"horse_id": horse_id},
            {"$set": {**written, "updated_at": now_iso,
                      "updated_by": user.get("id"),
                      "barn_id": horse["barn_id"]},
             "$setOnInsert": {"id": f"hcp_{_uuid.uuid4().hex[:24]}",
                              "horse_id": horse_id, "created_at": now_iso}},
            upsert=True,
        )
        # Emit one audit row per touched section.
        for section in updates:
            sens = _SECTION_SENSITIVITY.get(section, "staff_only")
            await _emit_audit(
                horse_id, horse["barn_id"], user,
                section=section, action="updated",
                field_paths=[p for p in changed_paths if p.startswith(section + ".")],
                sensitivity=sens,
            )
        await care_ledger_turnout.write_horse_fields(db, horse, horse_changes, taken)
        horse_paths = sorted(p for p, f in care_ledger_turnout.HORSE_FIELDS.items() if f in horse_changes)
        for path in horse_paths:
            section = path.partition(".")[0]
            await _emit_audit(horse_id, horse["barn_id"], user, section=section, action="updated",
                              field_paths=[path], sensitivity=_SECTION_SENSITIVITY.get(section, "staff_only"))
        await care_ledger_turnout.send_notices(db)
        out = {"ok": True, "horse_id": horse_id,
               "sections_updated": sorted(set(updates) | {p.partition(".")[0] for p in horse_paths})}
        if cir.enabled():  # FF-08-R005: the same test of what is material as a care-plan change
            review = await cir.after_write(
                db, horse=horse, actor=user, source="care_profile_edit", source_id=None,
                paths=cir.material_paths(existing, cir.profile_after(existing, written), updates)
                + horse_paths)
            if review is not None:
                out["instruction_review"] = review
        return out

    # ---------------- PUT owner-visibility-policy ----------------
    # FD-2026-09-09-28 (10 Sep 2026): the owner reads the full ledger, so
    # this per-horse policy and the barn template no longer narrow what the
    # OWNER sees. The routes stay (the policy still shapes the passport-
    # transfer care snapshot handed to a new owner) and say so in their
    # response.
    _POLICY_SECTIONS = frozenset({
        "identity", "feeding", "hay_access", "stall_bedding", "turnout",
        "handling_behavior", "riding_training", "equipment",
        "service_providers", "health.medications", "health.vet_records",
        "health.injuries", "health.wellness_latest",
    })

    def _require_barn_template_manager(user) -> str:
        role = (user.get("role") or "").strip().lower()
        if role not in {"admin", "barn_manager"}:
            raise HTTPException(403, "Insufficient role for Care Ledger edit.")
        return resolve_barn_id(user)

    def _validate_policy_sections(sections: Any) -> Dict[str, Any]:
        if not isinstance(sections, dict):
            raise HTTPException(422, "Body must contain `sections` object.")
        cleaned: Dict[str, Any] = {}
        for section, spec in sections.items():
            if section not in _POLICY_SECTIONS:
                raise HTTPException(422, f"Unknown policy section: {section!r}")
            if not isinstance(spec, dict) or "allowlist" not in spec:
                raise HTTPException(422, f"Section {section!r} missing allowlist.")
            allowlist = spec["allowlist"]
            if not isinstance(allowlist, list):
                raise HTTPException(422, f"Allowlist for {section!r} must be a list.")
            out_keys: List[str] = []
            for key in allowlist:
                if not isinstance(key, str):
                    raise HTTPException(422, f"Allowlist key must be string: {key!r}")
                if _is_forbidden_owner_key(section, key):
                    raise HTTPException(
                        422, f"Key {section}.{key!r} is forbidden for owner allowlist."
                    )
                # Round-2 P1: unknown allowlist keys (outside the safe
                # registry) must be rejected up-front so a manager
                # cannot save ineffective policy values that the UI
                # then implies were accepted.
                safe = _OWNER_SAFE_KEYS.get(section)
                if safe is not None and key not in safe:
                    raise HTTPException(
                        422,
                        f"Key {section}.{key!r} is not an owner-safe key.",
                    )
                if safe is None:
                    # Section has no owner-exposable keys (e.g.
                    # stall_bedding, handling_behavior, service_providers).
                    raise HTTPException(
                        422,
                        f"Section {section!r} cannot be exposed to owners.",
                    )
                if key not in out_keys:
                    out_keys.append(key)
            cleaned[section] = {"allowlist": out_keys}
        return cleaned

    def _policy_field_paths(sections: Dict[str, Any]) -> List[str]:
        paths: List[str] = []
        for section, spec in sections.items():
            for key in spec.get("allowlist") or []:
                paths.append(f"{section}.{key}")
        return sorted(paths or sections.keys())

    @router.put("/horse-ledger/{horse_id}/owner-visibility-policy")
    async def put_visibility_policy(horse_id: str, body: Dict[str, Any],
                                    user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_mutator(user, horse)
        await _refuse_merged(horse, user)
        sections = _validate_policy_sections((body or {}).get("sections"))
        now_iso = datetime.now(timezone.utc).isoformat()
        import uuid as _uuid
        await care_editor_commands.update_one(db, "horse_owner_visibility_policy",
            {"horse_id": horse_id},
            {"$set": {"sections": sections, "updated_at": now_iso,
                      "updated_by": user.get("id"),
                      "barn_id": horse["barn_id"]},
             "$inc":  {"policy_version": 1},
             "$setOnInsert": {"id": f"hovp_{_uuid.uuid4().hex[:24]}",
                              "horse_id": horse_id}},
            upsert=True,
        )
        await _emit_audit(
            horse_id, horse["barn_id"], user,
            section="visibility_policy", action="updated",
            field_paths=_policy_field_paths(sections),
            sensitivity="operational",
        )
        return {"ok": True, "horse_id": horse_id,
                "sections": sorted(sections.keys()),
                "applies_to_owner": False, "owner_visibility_decision": "FD-2026-09-09-28"}

    # ---------------- Phase 1-F: barn-wide owner visibility template ----------------
    @router.get("/horse-ledger/templates/owner-visibility")
    async def get_owner_visibility_template(user=Depends(get_current_user)):
        barn_id = _require_barn_template_manager(user)
        row = await db.horse_owner_visibility_templates.find_one(
            {"barn_id": barn_id}, {"_id": 0},
        )
        if not row:
            return {"barn_id": barn_id, "sections": {}, "template_version": 0}
        return _scrub_strings({
            "barn_id": barn_id,
            "sections": row.get("sections") or {},
            "template_version": row.get("template_version") or 0,
            "updated_at": row.get("updated_at"),
        })

    @router.put("/horse-ledger/templates/owner-visibility")
    async def put_owner_visibility_template(body: Dict[str, Any],
                                            user=Depends(get_current_user)):
        barn_id = _require_barn_template_manager(user)
        sections = _validate_policy_sections((body or {}).get("sections"))
        if not sections:
            raise HTTPException(422, "Template must contain at least one section.")
        now_iso = datetime.now(timezone.utc).isoformat()
        await care_editor_commands.update_one(db, "horse_owner_visibility_templates",
            {"barn_id": barn_id},
            {"$set": {"sections": sections, "updated_at": now_iso,
                      "updated_by": user.get("id")},
             "$inc": {"template_version": 1},
             "$setOnInsert": {"id": f"hovt_{uuid.uuid4().hex[:24]}",
                              "barn_id": barn_id, "created_at": now_iso}},
            upsert=True,
        )
        await db.horse_ledger_audit.insert_one({
            "id": f"hla_{uuid.uuid4().hex[:24]}",
            "horse_id": None, "barn_id": barn_id,
            "ts": now_iso,
            "actor_user_id": user.get("id"),
            "actor_role": user.get("role"),
            "section": "visibility_template",
            "action": "updated",
            "field_paths": _policy_field_paths(sections),
            "sensitivity": "operational",
            "owner_visible_eligible": False,
        })
        return {"ok": True, "barn_id": barn_id,
                "sections": sorted(sections.keys())}

    @router.post("/horse-ledger/templates/owner-visibility/apply")
    async def apply_owner_visibility_template(body: Dict[str, Any],
                                              user=Depends(get_current_user)):
        barn_id = _require_barn_template_manager(user)
        body = body or {}
        horse_ids = body.get("horse_ids")
        if horse_ids is not None:
            if not isinstance(horse_ids, list) or not all(isinstance(h, str) for h in horse_ids):
                raise HTTPException(422, "horse_ids must be a list of strings.")
            if not horse_ids:
                raise HTTPException(422, "horse_ids cannot be empty.")
            horse_filter = {"barn_id": barn_id, "id": {"$in": sorted(set(horse_ids))}}
        else:
            horse_filter = {"barn_id": barn_id, "status": {"$ne": "archived"}}
        template = await db.horse_owner_visibility_templates.find_one(
            {"barn_id": barn_id}, {"_id": 0},
        )
        if not template:
            raise HTTPException(404, "No owner visibility template configured.")
        sections = _validate_policy_sections(template.get("sections"))
        if not sections:
            raise HTTPException(422, "Owner visibility template is empty.")
        horses = await db.horses.find(horse_filter, {"_id": 0, "id": 1, "lifecycle_state": 1}).to_list(500)
        if horse_ids is not None and len(horses) != len(set(horse_ids)):
            raise HTTPException(404, "One or more horses were not found.")
        if horse_ids is not None and any(h.get("lifecycle_state") == "merged" for h in horses):
            raise HTTPException(409, {"code": "horse_merged", "message": "One of these profiles was merged into another "
                                      "horse; apply the template there."})
        # FF-06-R005: a merged profile keeps its record as it was, so the whole barn's apply passes it by.
        found_ids = [h["id"] for h in horses if h.get("id") and h.get("lifecycle_state") != "merged"]
        now_iso = datetime.now(timezone.utc).isoformat()
        for horse_id in found_ids:
            await care_editor_commands.update_one(db, "horse_owner_visibility_policy",
                {"horse_id": horse_id},
                {"$set": {"sections": sections, "updated_at": now_iso,
                          "updated_by": user.get("id"),
                          "barn_id": barn_id,
                          "source": "barn_visibility_template"},
                 "$inc": {"policy_version": 1},
                 "$setOnInsert": {"id": f"hovp_{uuid.uuid4().hex[:24]}",
                                  "horse_id": horse_id}},
                upsert=True,
            )
            await _emit_audit(
                horse_id, barn_id, user,
                section="visibility_policy", action="template_applied",
                field_paths=_policy_field_paths(sections),
                sensitivity="operational",
            )
        return {"ok": True, "barn_id": barn_id,
                "applied_count": len(found_ids),
                "horse_ids": found_ids}

    # ---------------- Phase 1-F: manager pulse ----------------
    @router.get("/horse-ledger/pulse/manager")
    async def manager_pulse(user=Depends(get_current_user)):
        barn_id = _require_barn_template_manager(user)
        rows = await db.horse_ledger_alerts.find(
            {"barn_id": barn_id, "status": {"$in": ["open", "acknowledged"]}},
            {"_id": 0, "horse_id": 1, "severity": 1, "severity_rank": 1,
             "last_seen_at": 1},
        ).sort([("severity_rank", -1), ("last_seen_at", -1)]).to_list(500)
        horse_ids = sorted({r.get("horse_id") for r in rows if r.get("horse_id")})
        names = {}
        if horse_ids:
            horses = await db.horses.find(
                {"barn_id": barn_id, "id": {"$in": horse_ids}},
                {"_id": 0, "id": 1, "name": 1},
            ).to_list(len(horse_ids))
            names = {h.get("id"): h.get("name") for h in horses}
        grouped: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            hid = row.get("horse_id")
            if not hid:
                continue
            entry = grouped.setdefault(hid, {
                "horse_id": hid,
                "horse_name": names.get(hid) or "Horse",
                "open_count": 0,
                "urgent_count": 0,
                "attention_count": 0,
                "top_severity": "info",
                "top_severity_rank": 0,
                "last_seen_at": None,
            })
            entry["open_count"] += 1
            sev = row.get("severity") or "info"
            if sev == "urgent":
                entry["urgent_count"] += 1
            elif sev == "attention":
                entry["attention_count"] += 1
            rank = int(row.get("severity_rank") or 0)
            if rank > entry["top_severity_rank"]:
                entry["top_severity_rank"] = rank
                entry["top_severity"] = sev
            ts = row.get("last_seen_at")
            if ts and (entry["last_seen_at"] is None or ts > entry["last_seen_at"]):
                entry["last_seen_at"] = ts
        items = sorted(
            grouped.values(),
            key=lambda x: (x["top_severity_rank"], x.get("last_seen_at") or ""),
            reverse=True,
        )
        return _scrub_strings({"barn_id": barn_id, "items": items[:20]})

    # ---------------- equipment ----------------
    _EQUIPMENT_WRITABLE = {"category", "label", "brand", "size", "fit_notes",
                           "location", "restrictions", "cleaning_care_notes",
                           "saddle_fit_history", "status"}
    _EQUIPMENT_STATUS = {"active", "retired"}

    @router.post("/horse-ledger/{horse_id}/equipment")
    async def add_equipment(horse_id: str, body: Dict[str, Any],
                            user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_mutator(user, horse)
        await _refuse_merged(horse, user)
        if not isinstance(body, dict) or not body.get("category"):
            raise HTTPException(422, "category is required.")
        bad = [k for k in body if k not in _EQUIPMENT_WRITABLE]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        if body.get("status") and body["status"] not in _EQUIPMENT_STATUS:
            raise HTTPException(422, "status must be active|retired.")
        import uuid as _uuid
        eq_id = f"eq_{_uuid.uuid4().hex[:24]}"
        doc = {**body, "id": eq_id, "horse_id": horse_id,
               "barn_id": horse["barn_id"],
               "status": body.get("status") or "active",
               "created_at": datetime.now(timezone.utc).isoformat()}
        await db.horse_equipment.insert_one(doc)
        await _emit_audit(horse_id, horse["barn_id"], user,
                          section="equipment", action="created",
                          field_paths=sorted(body.keys()),
                          sensitivity="operational")
        return {"ok": True, "id": eq_id}

    @router.patch("/horse-ledger/{horse_id}/equipment/{equipment_id}")
    async def patch_equipment(horse_id: str, equipment_id: str,
                              body: Dict[str, Any],
                              user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_mutator(user, horse)
        await _refuse_merged(horse, user)
        bad = [k for k in (body or {}) if k not in _EQUIPMENT_WRITABLE]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        if body.get("status") and body["status"] not in _EQUIPMENT_STATUS:
            raise HTTPException(422, "status must be active|retired.")
        r = await care_editor_commands.update_one(db, "horse_equipment",
            {"id": equipment_id, "horse_id": horse_id,
             "barn_id": horse["barn_id"]},
            {"$set": {**body, "updated_at": datetime.now(timezone.utc).isoformat()}},
        )
        if r.matched_count == 0:
            raise HTTPException(404, "Equipment not found.")
        action = "archived" if body.get("status") == "retired" else "updated"
        await _emit_audit(horse_id, horse["barn_id"], user,
                          section="equipment", action=action,
                          field_paths=sorted(body.keys()),
                          sensitivity="operational")
        return {"ok": True}

    # ---------------- service providers + assignments ----------------
    _PROVIDER_CATS = PROVIDER_CATEGORIES  # shared with the CSV import (core/onboarding_import_kinds.py)
    _PROVIDER_WRITABLE = {"category", "name", "company", "phone", "email",
                          "address", "notes", "is_primary_for_barn", "status",
                          "provider_user_id"}
    _PROVIDER_STATUS = {"active", "archived"}
    _ASSIGNMENT_WRITABLE = {"provider_id", "provider_user_id", "category", "last_service_date",
                            "next_due_date", "interval_days", "notes",
                            "is_primary_for_horse", "status"}
    _ASSIGNMENT_STATUS = {"active", "archived"}

    @router.post("/horse-ledger/{horse_id}/service-providers")
    async def add_provider(horse_id: str, body: Dict[str, Any],
                           user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_mutator(user, horse)
        await _refuse_merged(horse, user, then="add the provider there")
        if (body or {}).get("category") not in _PROVIDER_CATS:
            raise HTTPException(422, "category must be a known provider type.")
        if not body.get("name"):
            raise HTTPException(422, "name is required.")
        bad = [k for k in body if k not in _PROVIDER_WRITABLE]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        if body.get("status") and body["status"] not in _PROVIDER_STATUS:
            raise HTTPException(422, "status must be active|archived.")
        if not await service_provider_user_exists(db, user, body.get("provider_user_id")):
            raise HTTPException(422, "provider_user_id must reference a same-barn provider user.")
        import uuid as _uuid
        sp_id = f"sp_{_uuid.uuid4().hex[:24]}"
        await db.service_providers.insert_one({
            **body, "id": sp_id, "barn_id": horse["barn_id"],
            "status": body.get("status") or "active",
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        await _emit_audit(horse_id, horse["barn_id"], user,
                          section="service", action="created",
                          field_paths=sorted(body.keys()),
                          sensitivity="operational")
        return {"ok": True, "id": sp_id}

    @router.get("/horse-ledger/{horse_id}/provider-catalog")
    async def provider_catalog(horse_id: str, user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_mutator(user, horse)
        items = await db.service_providers.find({"barn_id": horse["barn_id"], "status": {"$ne": "archived"}}, {"_id": 0, "id": 1, "name": 1, "category": 1}).sort("name", 1).to_list(1000)
        return {"items": items}

    @router.post("/horse-ledger/{horse_id}/provider-assignments")
    async def add_assignment(horse_id: str, body: Dict[str, Any],
                             user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_mutator(user, horse)
        await _refuse_merged(horse, user, then="add the provider there")
        if not (body or {}).get("provider_id"):
            raise HTTPException(422, "provider_id is required.")
        if body.get("category") and body["category"] not in _PROVIDER_CATS:
            raise HTTPException(422, "category must be a known provider type.")
        bad = [k for k in body if k not in _ASSIGNMENT_WRITABLE]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        if body.get("status") and body["status"] not in _ASSIGNMENT_STATUS:
            raise HTTPException(422, "status must be active|archived.")
        # Provider must be in same barn.
        prov = await db.service_providers.find_one(
            {"id": body["provider_id"], "barn_id": horse["barn_id"]},
            {"_id": 0, "id": 1, "provider_user_id": 1},
        )
        if not prov:
            raise HTTPException(404, "Provider not found.")
        if body.get("provider_user_id") and prov.get("provider_user_id") and body["provider_user_id"] != prov["provider_user_id"]:
            raise HTTPException(422, "provider_user_id must match the linked provider.")
        if not await service_provider_user_exists(db, user, body.get("provider_user_id") or prov.get("provider_user_id")):
            raise HTTPException(422, "provider_user_id must reference a same-barn provider user.")
        import uuid as _uuid
        hpa_id = f"hpa_{_uuid.uuid4().hex[:24]}"
        await db.horse_provider_assignments.insert_one({
            **body, "id": hpa_id, "horse_id": horse_id,
            "provider_user_id": body.get("provider_user_id") or prov.get("provider_user_id"),
            "barn_id": horse["barn_id"],
            "status": body.get("status") or "active",
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        await _emit_audit(horse_id, horse["barn_id"], user,
                          section="service", action="created",
                          field_paths=sorted(body.keys()),
                          sensitivity="operational")
        return {"ok": True, "id": hpa_id}

    @router.patch("/horse-ledger/{horse_id}/provider-assignments/{assignment_id}")
    async def patch_assignment(horse_id: str, assignment_id: str,
                               body: Dict[str, Any],
                               user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_mutator(user, horse)
        if not care_editor_commands.merged_ending("assignment", "update", body or {}):   # ending a grant only takes access away
            await _refuse_merged(horse, user, then="add the provider there")
        bad = [k for k in (body or {}) if k not in _ASSIGNMENT_WRITABLE]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        if body.get("category") and body["category"] not in _PROVIDER_CATS:
            raise HTTPException(422, "category must be a known provider type.")
        if body.get("status") and body["status"] not in _ASSIGNMENT_STATUS:
            raise HTTPException(422, "status must be active|archived.")
        if not await service_provider_user_exists(db, user, body.get("provider_user_id")):
            raise HTTPException(422, "provider_user_id must reference a same-barn provider user.")
        r = await care_editor_commands.update_one(db, "horse_provider_assignments",
            {"id": assignment_id, "horse_id": horse_id,
             "barn_id": horse["barn_id"]},
            {"$set": {**body, "updated_at": datetime.now(timezone.utc).isoformat()}},
        )
        if r.matched_count == 0:
            raise HTTPException(404, "Assignment not found.")
        await _emit_audit(horse_id, horse["barn_id"], user,
                          section="service", action="updated",
                          field_paths=sorted(body.keys()),
                          sensitivity="operational")
        return {"ok": True}

    # =================================================================
    # Phase HorseOps-1C — staff daily checks.
    # =================================================================
    # Immutable observation log layered on top of the existing task
    # engine. Daily checks live in `horse_daily_check_logs`. A check
    # may optionally reference a `task_id` for trail linkage, but
    # creating a check does NOT auto-complete the task and does NOT
    # touch the task engine in any way. No new scheduler. No alerts
    # worker (1-D). Owner visibility is HARD-HIDDEN — `daily_checks_
    # recent` is never projected to owners and the visibility-policy
    # PUT 422s on any attempt to expose it.
    # =================================================================
    _CHECK_TYPES  = {"feed", "hay", "hay_net", "water", "bedding", "general"}
    _CHECK_STATUS = {"ok", "needs_attention", "missed", "not_applicable"}
    # WS-D4 (FD-2026-09-20-06): a queued field write carries a client id and
    # the time it was queued; an amendment may carry the amended_at it was
    # based on so a late write can be audited.
    _CHECK_TOP_WRITABLE = {"check_type", "status", "notes", "payload",
                           "task_id", "checked_at", "client_write_id", "queued_at"}
    _CHECK_PATCH_WRITABLE = {"status", "notes", "payload",
                             "client_write_id", "queued_at", "base_amended_at"}

    # Per-check_type payload subkey whitelists. Anything outside →
    # 422. Defense-in-depth on read also drops unknown keys via
    # `_project_check_payload`.
    _CHECK_PAYLOAD_SUBKEYS = {
        "hay_net":   {"nets_checked", "nets_refilled", "hay_net_id"},
        "hay_access":{"free_choice_available", "exception"},
        "water":     {"bucket_ok", "automatic_waterer_ok", "refilled"},
        "feed":      {"given", "missed_reason", "amount_value", "amount_unit"},
        "bedding":   {"condition", "top_off_needed", "full_strip_needed"},
        "general":   {"observation"},
    }
    _BEDDING_CONDITIONS = {"clean", "damp", "soiled"}

    # Staff roles that may CREATE a daily check (hybrid gate). PATCH is
    # restricted further to the original author or barn management (admin, barn owner or manager).
    # The barn's staff record daily checks (a barn owner running their own barn and a working student too, as
    # everywhere else in Care): barn_scope.DAILY_CHECK_ROLES, shared with the recovery and editor gates.
    _STAFF_CREATE_ROLES = set(barn_scope.DAILY_CHECK_ROLES)

    def _require_check_creator(user, horse):
        role = (user.get("role") or "").strip().lower()
        if role not in _STAFF_CREATE_ROLES:
            raise HTTPException(403, "Insufficient role for daily checks.")

    def _require_check_amender(user, horse, existing_log):
        if barn_scope.is_barn_management(user):  # admin, barn owner or manager (lead, 31 Oct)
            return
        if existing_log.get("checked_by_user_id") == user.get("id"):
            return
        raise HTTPException(403, "Only the author or a manager may amend.")

    # =================================================================
    # Phase HorseOps-1D — staff experience gate.
    # =================================================================
    # `users.experience_level` is the new field (default null → treated
    # as `novice`). Admin / barn_manager always bypass. `general` check
    # type bypasses. 403 message is INTENTIONALLY GENERIC — it must NOT
    # reveal that this horse has elevated handling risk.
    _EXP_RANK = {"novice": 0, "intermediate": 1, "experienced": 2, "advanced": 3}
    _EXP_GATED_CHECK_TYPES = {"feed", "hay", "hay_net", "water", "bedding"}
    _EXP_GATE_403 = "Insufficient permission for this care action."

    async def _enforce_experience_gate(user, horse, check_type, *, store=None):
        role = (user.get("role") or "").strip().lower()
        if barn_scope.is_barn_management(user):  # barn management bypasses it; a working student does not
            return
        if check_type not in _EXP_GATED_CHECK_TYPES:
            return
        prof = await (store if store is not None else db).horse_care_profiles.find_one(
            {"horse_id": horse["id"]}, {"_id": 0, "handling_behavior": 1},
        )
        required = ((prof or {}).get("handling_behavior") or {}).get(
            "required_staff_experience_level")
        if not required:
            return
        required_rank = _EXP_RANK.get(required)
        if required_rank is None:
            return  # Unknown level → fail open (data drift).
        caller_level = (user.get("experience_level") or "novice")
        caller_rank = _EXP_RANK.get(caller_level, 0)
        if caller_rank < required_rank:
            # NO alert, NO audit row, NO history event on denial
            # (locked HorseOps convention — denied attempts leave no
            # operational artifact).
            raise HTTPException(403, _EXP_GATE_403)

    # =================================================================
    # Phase HorseOps-1D — alert minting (event-driven from daily checks).
    # =================================================================
    _ALERT_TYPES = {"feed", "hay", "hay_net", "water", "bedding", "general"}
    _ALERT_STATUSES = {"open", "acknowledged", "closed"}
    # Severity ladder: info < attention < urgent. Repeats may upgrade
    # but never downgrade.
    _SEVERITY_RANK = {"info": 0, "attention": 1, "urgent": 2}

    def _derive_alert_triggers(check_type, status, payload):
        """Return (severity, triggers[]) for a daily-check row, or
        (None, []) if no alert should mint. Per the founder spec, only
        the listed triggers create alerts; pure `ok` checks do not."""
        triggers = []
        severity = None
        if status == "missed":
            triggers.append("status.missed")
            severity = "urgent" if check_type in {"feed", "water"} else "attention"
        elif status == "needs_attention":
            triggers.append("status.needs_attention")
            severity = "attention"
        p = payload or {}
        water = p.get("water") or {}
        if water.get("bucket_ok") is False:
            triggers.append("water.bucket_ok=false")
            severity = "urgent"
        if water.get("automatic_waterer_ok") is False:
            triggers.append("water.automatic_waterer_ok=false")
            severity = "urgent"
        feed = p.get("feed") or {}
        if feed.get("given") is False:
            triggers.append("feed.given=false")
            severity = "urgent"
        bedding = p.get("bedding") or {}
        if bedding.get("full_strip_needed") is True:
            triggers.append("bedding.full_strip_needed=true")
            severity = severity or "attention"
        if bedding.get("top_off_needed") is True:
            triggers.append("bedding.top_off_needed=true")
            severity = severity or "attention"
        hay_net = p.get("hay_net") or {}
        if hay_net.get("nets_checked", 0) and not hay_net.get("nets_refilled"):
            triggers.append("hay_net.nets_refilled=0")
            severity = severity or "attention"
        hay_access = p.get("hay_access") or {}
        if hay_access.get("free_choice_available") is False:
            triggers.append("hay_access.free_choice_available=false")
            severity = severity or "attention"
        return (severity, triggers)

    async def _mint_alert_for_check(horse, check_doc, *, store=None):
        """Idempotent alert minting from a daily-check row. Dedupe key
        is `(horse_id, alert_type, status != "closed")`. Repeats bump
        `occurrence_count` and `last_seen_at`; severity may upgrade.
        `source_check_id + alert_type` never produces a duplicate
        ROW, but it MAY upgrade the existing alert's severity and
        merge new triggers (Round-1 fix — a PATCH amend that flips
        `feed.given` from true to false must escalate the alert)."""
        store = store if store is not None else db
        severity, triggers = _derive_alert_triggers(
            check_doc["check_type"], check_doc["status"], check_doc.get("payload"),
        )
        if not severity:
            return  # No alert needed.
        alert_type = check_doc["check_type"]
        horse_id = horse["id"]
        barn_id  = horse["barn_id"]
        source_check_id = check_doc["id"]
        now_iso = datetime.now(timezone.utc).isoformat()
        # 1. Exact (source_check_id, alert_type) — same check row.
        #    Do NOT bump occurrence_count (it's the same source), but
        #    DO upgrade severity and merge triggers so a PATCH amend
        #    that worsens the condition is reflected on the alert.
        existing_exact = await store.horse_ledger_alerts.find_one(
            {"horse_id": horse_id, "alert_type": alert_type,
             "source_check_id": source_check_id},
            {"_id": 0},
        )
        if existing_exact:
            cur_rank = _SEVERITY_RANK.get(existing_exact.get("severity"), -1)
            new_rank = _SEVERITY_RANK.get(severity, 0)
            sev_to_set = severity if new_rank > cur_rank else existing_exact["severity"]
            sev_rank   = _SEVERITY_RANK[sev_to_set]
            merged = sorted(set((existing_exact.get("triggers") or []) + triggers))
            updates = {
                "last_seen_at": now_iso,
                "severity": sev_to_set,
                "severity_rank": sev_rank,
                "triggers": merged,
            }
            if updates["severity"] != existing_exact.get("severity") or \
               merged != (existing_exact.get("triggers") or []):
                await store.horse_ledger_alerts.update_one(
                    {"id": existing_exact["id"]}, {"$set": updates},
                )
                await store.horse_ledger_alert_events.insert_one({
                    "id": f"hlae_{uuid.uuid4().hex[:24]}",
                    "alert_id": existing_exact["id"],
                    "horse_id": horse_id, "barn_id": barn_id, "ts": now_iso,
                    "event_type": "amended",
                    "actor_user_id": check_doc.get("checked_by_user_id"),
                    "actor_role":    None,
                    "source_check_id": source_check_id,
                    "notes_present": bool(check_doc.get("notes")),
                })
            return
        # 2. Open/acknowledged alert exists for this (horse, type) →
        #    update last_seen + occurrence_count + merge triggers.
        existing_open = await store.horse_ledger_alerts.find_one(
            {"horse_id": horse_id, "alert_type": alert_type,
             "status": {"$in": ["open", "acknowledged"]}},
            {"_id": 0},
        )
        if existing_open:
            # Severity upgrade only.
            cur_rank = _SEVERITY_RANK.get(existing_open.get("severity"), -1)
            new_rank = _SEVERITY_RANK.get(severity, 0)
            sev_to_set = severity if new_rank > cur_rank else existing_open["severity"]
            sev_rank   = _SEVERITY_RANK[sev_to_set]
            merged = sorted(set((existing_open.get("triggers") or []) + triggers))
            await store.horse_ledger_alerts.update_one(
                {"id": existing_open["id"]},
                {"$set": {
                    "last_seen_at": now_iso,
                    "severity": sev_to_set,
                    "severity_rank": sev_rank,
                    "triggers": merged,
                    "last_source_check_id": source_check_id,
                },
                 "$inc": {"occurrence_count": 1}},
            )
            await store.horse_ledger_alert_events.insert_one({
                "id": f"hlae_{uuid.uuid4().hex[:24]}",
                "alert_id": existing_open["id"],
                "horse_id": horse_id, "barn_id": barn_id, "ts": now_iso,
                "event_type": "reoccurred",
                "actor_user_id": check_doc.get("checked_by_user_id"),
                "actor_role":    None,
                "source_check_id": source_check_id,
                "notes_present": bool(check_doc.get("notes")),
            })
            return
        # 3. Otherwise create a new alert.
        alert_id = f"hla_{uuid.uuid4().hex[:24]}"
        await store.horse_ledger_alerts.insert_one({
            "id": alert_id,
            "horse_id": horse_id, "barn_id": barn_id,
            "alert_type": alert_type,
            "severity":     severity,
            "severity_rank": _SEVERITY_RANK[severity],
            "status":     "open",
            "source_check_id": source_check_id,
            "last_source_check_id": source_check_id,
            "first_seen_at": now_iso,
            "last_seen_at":  now_iso,
            "occurrence_count": 1,
            "triggers": sorted(set(triggers)),
            "acknowledged_at": None, "acknowledged_by_user_id": None,
            "closed_at": None, "closed_by_user_id": None,
            "resolution_note": None,
            "next_escalation_at": None,  # informational only, populated by manual escalate
        })
        await store.horse_ledger_alert_events.insert_one({
            "id": f"hlae_{uuid.uuid4().hex[:24]}",
            "alert_id": alert_id,
            "horse_id": horse_id, "barn_id": barn_id, "ts": now_iso,
            "event_type": "opened",
            "actor_user_id": check_doc.get("checked_by_user_id"),
            "actor_role":    None,
            "source_check_id": source_check_id,
            "notes_present": bool(check_doc.get("notes")),
        })

    def _validate_check_body(body, *, is_patch):
        """Raises HTTPException(422) on any shape violation. Used for
        both POST (full body) and PATCH (subset)."""
        if not isinstance(body, dict) or not body:
            raise HTTPException(422, "Empty body.")
        allowed = _CHECK_PATCH_WRITABLE if is_patch else _CHECK_TOP_WRITABLE
        bad = [k for k in body if k not in allowed]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        # check_type only on POST
        if not is_patch:
            ct = body.get("check_type")
            if ct not in _CHECK_TYPES:
                raise HTTPException(422, "check_type invalid.")
        # status on either path
        if "status" in body and body["status"] not in _CHECK_STATUS:
            raise HTTPException(422, "status invalid.")
        # notes length cap, staff-only free text
        if "notes" in body and body["notes"] is not None:
            if not isinstance(body["notes"], str):
                raise HTTPException(422, "notes must be a string.")
            if len(body["notes"]) > 500:
                raise HTTPException(422, "notes too long (max 500).")
        # task_id shape (full validation incl. barn match happens later)
        if "task_id" in body and body["task_id"] is not None:
            if not isinstance(body["task_id"], str) or not body["task_id"]:
                raise HTTPException(422, "task_id must be a non-empty string.")
        # checked_at: ISO string only
        if "checked_at" in body and body["checked_at"] is not None:
            if not isinstance(body["checked_at"], str):
                raise HTTPException(422, "checked_at must be ISO string.")

    # Phase 1-C Round-2: each check_type owns exactly one payload
    # section. The validator rejects any mismatched section so a
    # `feed` check cannot carry `payload.bedding`, etc. The mapping
    # is also enforced on PATCH using the existing log's check_type
    # (the field is immutable on PATCH, so the mapping is stable).
    _CHECK_TYPE_PAYLOAD_SECTION = {
        "feed":    "feed",
        "hay":     "hay_access",
        "hay_net": "hay_net",
        "water":   "water",
        "bedding": "bedding",
        "general": "general",
    }

    def _validate_check_payload(payload, *, check_type):
        """Validate nested payload sections against the subkey
        whitelist + value enums. Each `check_type` may only carry
        its own paired payload section — feed→feed, water→water,
        bedding→bedding, hay→hay_access, hay_net→hay_net,
        general→general. payload may be None/empty."""
        if payload is None:
            return
        if not isinstance(payload, dict):
            raise HTTPException(422, "payload must be an object.")
        expected_section = _CHECK_TYPE_PAYLOAD_SECTION.get(check_type)
        for section, section_body in payload.items():
            allowed = _CHECK_PAYLOAD_SUBKEYS.get(section)
            if allowed is None:
                raise HTTPException(422, f"Unknown payload section: {section!r}")
            if expected_section is not None and section != expected_section:
                raise HTTPException(
                    422,
                    f"payload.{section} not allowed for check_type {check_type!r} "
                    f"(expected payload.{expected_section}).",
                )
            if not isinstance(section_body, dict):
                raise HTTPException(422, f"payload.{section} must be an object.")
            bad = [k for k in section_body if k not in allowed]
            if bad:
                raise HTTPException(
                    422, f"Field not editable: payload.{section}.{bad[0]}")
            # bedding.condition enum check
            if section == "bedding" and "condition" in section_body:
                if section_body["condition"] not in _BEDDING_CONDITIONS:
                    raise HTTPException(422, "bedding.condition invalid.")
            # primitive-only values
            for k, v in section_body.items():
                if v is None:
                    continue
                if not isinstance(v, (str, int, float, bool)):
                    raise HTTPException(
                        422, f"payload.{section}.{k} must be primitive.")

    def _check_field_paths(body):
        """Build the audit field_paths list — keys only, no values."""
        paths = []
        for k in body:
            if k == "payload" and isinstance(body[k], dict):
                for section, sub in body[k].items():
                    if isinstance(sub, dict):
                        for nk in sub:
                            paths.append(f"payload.{section}.{nk}")
                    else:
                        paths.append(f"payload.{section}")
            else:
                paths.append(k)
        return sorted(paths)

    @router.post("/horse-ledger/{horse_id}/daily-checks")
    async def create_daily_check(horse_id: str, body: Dict[str, Any],
                                 user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        _require_check_creator(user, horse)
        _validate_check_body(body, is_patch=False)
        _validate_check_payload(body.get("payload"), check_type=body["check_type"])
        # Phase 1-D: experience gate runs AFTER role+shape checks so a
        # malformed body still 422s instead of leaking gate behavior.
        await _enforce_experience_gate(user, horse, body["check_type"])
        await _refuse_merged(horse, user)   # FF-06-R005, after the experience gate's refusal
        # Optional task linkage — must be a task in the same barn.
        # Real tasks (materialized by `task_engine.py`) carry
        # `tenant_id="default"` and `barn_id=<barn_id>`. We match on
        # `barn_id` so the existing task-engine shape is accepted.
        task_id = body.get("task_id")
        if task_id:
            task = await db.tasks.find_one(
                {"id": task_id, "barn_id": horse["barn_id"]},
                {"_id": 0, "id": 1, "barn_id": 1},
            )
            if not task:
                # The 1-C founder spec calls for 422 (a *known* invalid
                # body), not 404 (the parent resource). Cross-barn task
                # ids are treated as malformed input.
                raise HTTPException(422, "task_id not in this barn.")
        # WS-D4: idempotent repeat on the client key, then the duplicate
        # check for a queued write (same horse, same check type, same window).
        client_write_id = body.get("client_write_id")
        if client_write_id is not None and not _fr.valid_client_write_id(client_write_id):
            raise HTTPException(422, "client_write_id must be a stable id of 6 to 128 characters.")
        repeat = await _fr.find_repeat(db, "horse_daily_check_logs", horse["barn_id"], client_write_id)
        if repeat:
            _fr.require_replay_author(repeat, "checked_by_user_id", user)
            return {"ok": True, "id": repeat["id"], "duplicate": True}
        held = await _fr.held_repeat(db, kind="daily_check", barn_id=horse["barn_id"],
                                     client_write_id=client_write_id, user=user)
        if held:
            return JSONResponse(status_code=held[0], content=held[1])
        now_iso = datetime.now(timezone.utc).isoformat()
        checked_at = body.get("checked_at") or now_iso
        if _fr.is_queued_write(body):
            window = _fr.window_bounds(checked_at, _fr.DAILY_CHECK_WINDOW_MINUTES)
            match_q: Dict[str, Any] = {"horse_id": horse_id, "barn_id": horse["barn_id"],
                                       "check_type": body["check_type"],
                                       "client_write_id": {"$ne": client_write_id}}
            if task_id:
                match_q["$or"] = [{"task_id": task_id}, {"checked_at": window}] if window else [{"task_id": task_id}]
            elif window:
                match_q["checked_at"] = window
            match = await db.horse_daily_check_logs.find_one(match_q, {"_id": 0})
            if match:
                conflict = await _fr.open_sync_conflict(
                    db, kind="daily_check", barn_id=horse["barn_id"], horse_id=horse_id,
                    existing=match, incoming={**body, "checked_at": checked_at},
                    client_write_id=client_write_id, queued_at=body.get("queued_at"), user=user,
                    compare_keys=("status", "notes", "payload"), item_label=body["check_type"],
                )
                return JSONResponse(status_code=202, content=_fr.conflict_response(conflict))
        return await _record_daily_check(db, horse, user, body)

    async def _record_daily_check(store, horse, user, body, *, check_id=None, provenance=None):
        # One owning persistence path for manual input and explicitly reviewed
        # AI candidates. Handoff callers supply a transaction-bound store.
        horse_id = horse["id"]
        task_id = body.get("task_id")
        client_write_id = body.get("client_write_id")
        now_iso = datetime.now(timezone.utc).isoformat()
        checked_at = body.get("checked_at") or now_iso
        import uuid as _uuid
        check_id = check_id or f"hdcl_{_uuid.uuid4().hex[:24]}"
        doc = {
            "id": check_id,
            "horse_id": horse_id,
            "barn_id":  horse["barn_id"],
            "task_id":  task_id or None,
            "check_type": body["check_type"],
            "status":     body.get("status") or "ok",
            "notes":      body.get("notes"),
            "payload":    body.get("payload") or {},
            "created_at": now_iso,
            "checked_at": checked_at,
            "checked_by_user_id": user.get("id"),
            "amended_at": None,
        }
        if client_write_id:
            doc["client_write_id"] = client_write_id
            if body.get("queued_at"):
                doc["queued_at"] = body["queued_at"]
        if provenance is not None:
            doc["_id"] = check_id
            doc["ai_care_review"] = provenance
        await store.horse_daily_check_logs.insert_one(doc)
        sensitivity = "operational" if body["check_type"] == "feed" else "staff_only"
        await _emit_audit(
            horse_id, horse["barn_id"], user,
            section="daily_checks", action="created",
            field_paths=_check_field_paths(body),
            sensitivity=sensitivity, store=store,
        )
        # Phase 1-D: mint/update alert side-effect AFTER the daily-check
        # row + audit row are persisted, so the alert is always linked
        # to a real source_check_id.
        await _mint_alert_for_check(horse, doc, store=store)
        return {"ok": True, "id": check_id}

    from core.ai_care_handoffs import register as register_care_handoffs
    register_care_handoffs(router, db=db, get_current_user=get_current_user,
        load_horse=_load_horse_or_404, require_creator=_require_check_creator,
        experience_gate=_enforce_experience_gate, record_check=_record_daily_check)
    # FF-38-R011 B2: a walk's care observation reaches this log only when a care editor records it.
    from core.ai_barn_walk import register as register_barn_walk
    register_barn_walk(router, db=db, get_current_user=get_current_user,
        load_horse=_load_horse_or_404, require_creator=_require_check_creator,
        experience_gate=_enforce_experience_gate, record_check=_record_daily_check)

    @router.get("/horse-ledger/{horse_id}/daily-checks")
    async def list_daily_checks(horse_id: str,
                                limit: int = 20,
                                check_type: Optional[str] = None,
                                notes: bool = False,
                                user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        # FD-28 and the founder's 31 Oct ruling: the owner side reads daily checks; staff need an in-barn role.
        reader = await _owner_side_reader(user, horse)
        q: Dict[str, Any] = {"horse_id": horse_id, "barn_id": horse["barn_id"]}
        if check_type is not None:
            if check_type not in _CHECK_TYPES:
                raise HTTPException(422, "check_type invalid.")
            q["check_type"] = check_type
        limit = max(1, min(int(limit or 20), 100))
        # The owner side's rows keep the AI review internally: it dates their text (T4) and is never returned.
        rows = await db.horse_daily_check_logs.find(q, _OWNER_CHECK_READ_PROJECTION if reader == "owner"
                                                    else _CHECK_READ_PROJECTION) \
            .sort("checked_at", -1).to_list(limit)
        if reader == "owner_side":  # notes on "Show notes" once released (T4); held otherwise
            rows = _owner_side_rows(rows, _OWNER_SIDE_CHECK_FIELDS, _OWNER_SIDE_CHECK_NOTE_FIELDS, _check_text, notes,
                                    _check_written_at)
        return _scrub_strings({"items": rows, **_notes_offer(reader)})

    @router.patch("/horse-ledger/{horse_id}/daily-checks/{check_id}")
    async def patch_daily_check(horse_id: str, check_id: str,
                                body: Dict[str, Any],
                                user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        existing = await db.horse_daily_check_logs.find_one(
            {"id": check_id, "horse_id": horse_id,
             "barn_id": horse["barn_id"]}, {"_id": 0},
        )
        if not existing:
            raise HTTPException(404, "Daily check not found.")
        _require_check_amender(user, horse, existing)
        await _refuse_merged(horse, user)
        _validate_check_body(body, is_patch=True)
        # PATCH cannot change check_type, so the existing row's type
        # determines which payload section is allowed.
        _validate_check_payload(body.get("payload"),
                                check_type=existing.get("check_type"))
        # Experience gate also applies to PATCH amend.
        await _enforce_experience_gate(user, horse, existing["check_type"])
        # WS-D4: an amendment repeated with the same client key is a no-op.
        client_write_id = body.get("client_write_id")
        if client_write_id is not None and not _fr.valid_client_write_id(client_write_id):
            raise HTTPException(422, "client_write_id must be a stable id of 6 to 128 characters.")
        # Checked against every recent amendment, not only the last one: a
        # retry after a lost reply must not reapply over someone's later edit.
        if client_write_id and (existing.get("last_amend_client_write_id") == client_write_id
                                or client_write_id in (existing.get("applied_amend_client_write_ids") or [])):
            return {"ok": True, "duplicate": True}
        # A change held for review answers its replay with its review (its author only), before any match logic.
        held = await _fr.held_repeat(db, kind="daily_check_amend", barn_id=horse["barn_id"],
                                     client_write_id=client_write_id, user=user)
        if held:
            return JSONResponse(status_code=held[0], content=held[1])
        if not _amendment_updates(existing, body):
            raise HTTPException(422, "No editable fields supplied.")
        # FF-39-R006 D5: a queued change made before the check's newer edit is held for staff review, not written
        # over it (this replaces WS-D4's last write wins). Its base is the check's amended_at as the person saw it (null
        # for a check never amended): the server's own stamp, so it decides when sent. Only a client that sends no
        # base is judged by the device time it was queued. The person's own earlier change is not a newer edit:
        # their changes, sent in the order they made them, apply. A change a reviewer applied is the reviewer's.
        if not _fr.is_queued_write(body):
            late = False
        elif "base_amended_at" in body:
            late = (body.get("base_amended_at") or None) != (existing.get("amended_at") or None)
        else:
            late = _fr.landed_late(body.get("queued_at"), existing.get("amended_at"))
        own_earlier = (existing.get("amended_by_user_id") == user.get("id")
                       and _fr.made_no_later(existing.get("last_amend_made_at"), body.get("queued_at")))
        async def _hold(check):
            conflict = await _fr.open_sync_conflict(
                db, kind="daily_check_amend", barn_id=horse["barn_id"], horse_id=horse_id, existing=check,
                incoming={k: body[k] for k in _CHECK_PATCH_WRITABLE if k in body},
                client_write_id=client_write_id, queued_at=body.get("queued_at"), user=user,
                compare_keys=[k for k in ("status", "notes", "payload") if k in body],
                item_label=check.get("check_type"),
            )
            return JSONResponse(status_code=202, content=_fr.conflict_response(conflict))

        if late and not own_earlier:
            return await _hold(existing)
        queued = _fr.is_queued_write(body)
        # A queued change is written only over the check it was judged against.
        written = await _write_check_amendment(horse, existing, body, user, author_id=user.get("id"),
                                               made_at=body.get("queued_at") if queued else None,
                                               expect_amended_at=existing.get("amended_at") if queued else _ANY_VERSION)
        if written is None:
            fresh = await db.horse_daily_check_logs.find_one({"id": check_id, "barn_id": horse["barn_id"]}, {"_id": 0})
            if not queued or (fresh and client_write_id in (fresh.get("applied_amend_client_write_ids") or [])):
                return {"ok": True, "duplicate": True}
            if not fresh:
                raise HTTPException(404, "Daily check not found.")
            # Edited while this change was being saved: it never saw that edit, so it is held for review.
            return await _hold(fresh)
        if late:
            await _fr.record_late_write(
                db, record="daily_check", barn_id=horse["barn_id"], resource_id=check_id, user=user,
                client_write_id=client_write_id, queued_at=body.get("queued_at"),
                changed_fields=[k for k in written if k not in _AMEND_BOOKKEEPING],
            )
        return {"ok": True}

    # Set with every applied change; never a field a person changed.
    _AMEND_BOOKKEEPING = ("amended_at", "last_amend_client_write_id", "amended_by_user_id", "last_amend_made_at",
                          "amend_made_at_by", "last_reviewed_amended_at")
    _ANY_VERSION = object()

    def _amendment_updates(existing, body):
        """The check's new field values: status and notes as sent, the payload merged section by section so a partial
        change does not blow away prior subkeys (section-level replace, subkey-level merge)."""
        updates: Dict[str, Any] = {}
        for k in ("status", "notes"):
            if k in body:
                updates[k] = body[k]
        if "payload" in body and isinstance(body["payload"], dict):
            merged = dict(existing.get("payload") or {})
            for section, sub in body["payload"].items():
                cur = dict(merged.get(section) or {})
                cur.update(sub)
                merged[section] = cur
            updates["payload"] = merged
        return updates

    async def _write_check_amendment(horse, existing, body, user, *, author_id, made_at, reviewed=False,
                                     expect_amended_at=_ANY_VERSION, audit_id=None):
        """Apply one change to a daily check: its fields, the ledger audit row and the alert it calls for. ``author_id``
        made the change at ``made_at`` (its queued time; the server time for a change sent at once), which orders the
        next late change (FF-39-R006 D5). A held change a reviewer applies (``reviewed``) is recorded as the reviewer's,
        at the time of the review: the check may hold a newer edit beside it, so it lets none of its author's later
        changes skip review. With ``expect_amended_at`` it is written only over that version of the check. Returns what
        was set, or None when nothing was written (a concurrent retry applied it first, or the version moved)."""
        check_id = existing["id"]
        client_write_id = body.get("client_write_id")
        updates = _amendment_updates(existing, body)
        updates["amended_at"] = datetime.now(timezone.utc).isoformat()
        made_at = made_at or updates["amended_at"]
        updates["amended_by_user_id"] = user.get("id") if reviewed else author_id
        updates["last_amend_made_at"] = updates["amended_at"] if reviewed else made_at
        if reviewed:   # the version a reviewer's Apply wrote: any later write moves amended_at past it
            updates["last_reviewed_amended_at"] = updates["amended_at"]
        # The latest change each person has on the check, by when they made it (never moved back), so an older held
        # change of theirs is not applied over it whoever edited since. One field per person: a concurrent write by
        # someone else keeps its own mark.
        mark = {}
        if isinstance(author_id, str) and author_id and "." not in author_id and not author_id.startswith("$") \
                and not _fr.landed_late(made_at, (existing.get("amend_made_at_by") or {}).get(author_id)):
            mark[f"amend_made_at_by.{author_id}"] = made_at
        where = {"id": check_id}
        if expect_amended_at is not _ANY_VERSION:
            where["amended_at"] = expect_amended_at   # null also matches a check never amended
        if client_write_id:
            updates["last_amend_client_write_id"] = client_write_id
            # Conditional on the id not already applied, so two concurrent
            # retries cannot both apply. The list keeps the last 50 ids, so
            # a retry arriving after 50 later amendments would apply again.
            applied = [client_write_id]
            legacy = existing.get("last_amend_client_write_id")
            if legacy and legacy != client_write_id and "applied_amend_client_write_ids" not in existing:
                applied.insert(0, legacy)   # a row from before the list keeps its last id
            written = await db.horse_daily_check_logs.update_one(
                {**where, "applied_amend_client_write_ids": {"$ne": client_write_id}},
                {"$set": {**updates, **mark}, "$push": {"applied_amend_client_write_ids": {"$each": applied, "$slice": -50}}},
            )
            if not written.modified_count:
                return None
        else:
            written = await db.horse_daily_check_logs.update_one(where, {"$set": {**updates, **mark}})
            if expect_amended_at is not _ANY_VERSION and not written.modified_count:
                return None
        sensitivity = "operational" if existing.get("check_type") == "feed" else "staff_only"
        await _emit_audit(
            horse["id"], horse["barn_id"], user,
            section="daily_checks", action="updated",
            field_paths=_check_field_paths(body),
            sensitivity=sensitivity, audit_id=audit_id,
        )
        # Mint/update alert from the merged view of the doc.
        merged_doc = {**existing, **updates, "id": check_id}
        # Status defaults to existing if PATCH didn't change it.
        if "status" not in updates:
            merged_doc["status"] = existing.get("status") or "ok"
        # Re-derive triggers off the merged doc; reuses the dedupe
        # logic, so a `feed.given=false` PATCH on an `ok` row will
        # mint a new alert.
        await _mint_alert_for_check(horse, merged_doc)
        return updates

    async def _apply_held_check_change(conflict, user):
        """A reviewer chose to apply a held change (FF-39-R006 D5): it is applied to the check as it is now, through
        the same step as any change, in its author's name and at the time they made it. Returns the check's id."""
        current = await db.horse_daily_check_logs.find_one(
            {"id": conflict.get("existing_id"), "barn_id": conflict["barn_id"]}, {"_id": 0})
        if not current:
            raise HTTPException(404, "Daily check not found.")
        horse = await _load_horse_or_404(current["horse_id"], user)
        await _refuse_merged(horse, user)
        held_version = conflict.get("existing_amended_at")
        held_id = conflict.get("incoming_client_write_id")
        incoming = {k: v for k, v in (conflict.get("incoming") or {}).items() if k in _CHECK_PATCH_WRITABLE}
        incoming["client_write_id"] = held_id
        audit_id = f"hla_{conflict['id']}"   # one ledger audit row per applied held change
        if held_id and held_id in (current.get("applied_amend_client_write_ids") or []):
            # Already on the check: an Apply that wrote it but did not finish, or a concurrent one. Finish it.
            if not await db.horse_ledger_audit.find_one({"id": audit_id}, {"_id": 0, "id": 1}):
                await _emit_audit(horse["id"], horse["barn_id"], user, section="daily_checks", action="updated",
                                  field_paths=_check_field_paths(incoming),
                                  sensitivity="operational" if current.get("check_type") == "feed" else "staff_only",
                                  audit_id=audit_id)
            await _mint_alert_for_check(horse, current)   # dedupes on the check
            if current.get("last_amend_client_write_id") == held_id \
                    and current.get("last_reviewed_amended_at") == current.get("amended_at"):   # nothing written since
                await _carry_siblings(conflict, held_version, current)
            return current["id"]
        # Edited after the hold: the reviewer chose without seeing that edit.
        if (current.get("amended_at") or None) != (held_version or None):
            raise HTTPException(409, _EDITED_SINCE_HOLD)
        # Older than a change of the same person's already on the check: applying it would put back their older values.
        if _fr.landed_late(conflict.get("queued_at"),
                           (current.get("amend_made_at_by") or {}).get(conflict.get("queued_by_user_id"))):
            raise HTTPException(409, "A later change by the same person is already on this check, so this older "
                                     "change cannot be applied. Choose Keep Existing.")
        written = await _write_check_amendment(horse, current, incoming, user, author_id=conflict.get("queued_by_user_id"),
                                               made_at=conflict.get("queued_at"), reviewed=True,
                                               expect_amended_at=held_version, audit_id=audit_id)
        if written is None:   # the same compare as above, made by the write: only an apply already made passes
            again = await db.horse_daily_check_logs.find_one({"id": current["id"]}, {"_id": 0})
            if incoming["client_write_id"] not in ((again or {}).get("applied_amend_client_write_ids") or []):
                raise HTTPException(409, _EDITED_SINCE_HOLD)
            return current["id"]
        await _carry_siblings(conflict, held_version, {**current, **written})
        return current["id"]

    async def _carry_siblings(conflict, held_version, check):
        """Other changes held on the check at the version this Apply wrote over move to the version it wrote, with
        their differences named against the check as it is now, so applying one does not shut the rest out. The
        same person's older change is still refused. Between two reviewers the later Apply stands, as with any two
        edits; a screen opened before the first Apply is not told of it (the review screen of FF-39-R006 D4 sends the
        version it shows)."""
        siblings = await db[_fr.SYNC_CONFLICTS].find(
            {"kind": "daily_check_amend", "status": "open", "barn_id": conflict["barn_id"],
             "existing_id": conflict.get("existing_id"), "existing_amended_at": held_version,
             "id": {"$ne": conflict["id"]}}, {"_id": 0, "id": 1, "incoming": 1}).to_list(200)
        for row in siblings:
            seen = row.get("incoming") or {}
            await db[_fr.SYNC_CONFLICTS].update_one(
                {"id": row["id"], "status": "open", "existing_amended_at": held_version},
                {"$set": {"existing_amended_at": check.get("amended_at"),
                          "differences": _fr.field_differences(
                              check, seen, [k for k in ("status", "notes", "payload") if k in seen])}})

    _EDITED_SINCE_HOLD = "This check was edited after this change was held, so it cannot be applied. Choose Keep Existing."

    async def _held_change_on_check(conflict):
        """True when an Apply already wrote this held change to its check and did not finish."""
        check = await db.horse_daily_check_logs.find_one(
            {"id": conflict.get("existing_id"), "barn_id": conflict["barn_id"]},
            {"_id": 0, "applied_amend_client_write_ids": 1})
        held_id = conflict.get("incoming_client_write_id")
        return bool(held_id and held_id in ((check or {}).get("applied_amend_client_write_ids") or []))

    if held_change_appliers is not None:
        held_change_appliers["daily_check_amend"] = _apply_held_check_change
        held_change_appliers["daily_check_amend_on_record"] = _held_change_on_check

    # =================================================================
    # Phase HorseOps-1D — alert lifecycle endpoints.
    # =================================================================
    # status filter values:
    #   active        → open + acknowledged (default for list view)
    #   open          → only open
    #   acknowledged  → only acknowledged
    #   closed        → only closed
    #   all           → all three
    _ALERT_STATUS_FILTERS = {"open", "acknowledged", "closed", "active", "all"}
    # ≤500 char resolution note cap, staff-only free text.
    _MAX_RES_NOTE = 500

    def _alert_status_q(status_filter: Optional[str]) -> Dict[str, Any]:
        if status_filter in (None, "", "active"):
            return {"status": {"$in": ["open", "acknowledged"]}}
        if status_filter == "all":
            return {}
        return {"status": status_filter}

    @router.get("/horse-ledger/{horse_id}/alerts")
    async def list_alerts(horse_id: str, status: Optional[str] = None,
                          limit: int = 20,
                          notes: bool = False,
                          user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        # FD-28 and the founder's 31 Oct ruling: the owner side reads alerts; staff need an in-barn role.
        reader = await _owner_side_reader(user, horse)
        if status is not None and status not in _ALERT_STATUS_FILTERS:
            raise HTTPException(422, "status filter invalid.")
        q = {"horse_id": horse_id, "barn_id": horse["barn_id"], **_alert_status_q(status)}
        limit = max(1, min(int(limit or 20), 100))
        rows = await db.horse_ledger_alerts.find(q, _OWNER_ALERT_READ_PROJECTION if reader == "owner" else {"_id": 0}) \
            .sort([("severity_rank", -1), ("last_seen_at", -1)]).to_list(limit)
        if reader == "owner_side":  # notes on "Show notes" once released (T4); held otherwise
            # Triggers date from the first check; a resolution note from the close: both must be current.
            rows = _owner_side_rows(rows, _OWNER_SIDE_ALERT_FIELDS, _OWNER_SIDE_ALERT_NOTE_FIELDS, _alert_text, notes,
                                    _alert_written_at)
        return _scrub_strings({"items": rows, **_notes_offer(reader)})

    @router.get("/horse-ledger/{horse_id}/medications-given")
    async def list_medications_given(horse_id: str, days: int = 30, limit: int = 50, user=Depends(get_current_user)):
        """Founder, 8 Nov 2026 (item 10): who gave each dose (name and profile type), the medication, the dose, when,
        and any notes, on the owner's care page. Read from the task path (core.care_dose_list); 404 while
        CARE_OWNER_DOSE_LIST_ENABLED is off. Founder answer 11 (9 Nov 2026 07:56Z): "an active leasee may see
        medication list and the medication given list", so the owner side reads it as the owner does, an active
        lessee included, whatever the lease's terms. A lease that is pending, ended, revoked or past its end reads
        nothing (provider_lessee_reads.is_active_lessee, through _owner_side_reader)."""
        from core import care_dose_list
        if not care_dose_list.enabled():
            raise HTTPException(404, "Not found")
        horse = await _load_horse_or_404(horse_id, user)
        reader = await _owner_side_reader(user, horse)
        if reader is None and not barn_scope.is_barn_staff(user):
            # Another role the check gate admits (vet, staff): the list is the owner's page and the barn's, so they
            # read it only as the horse's owner.
            from core.care_item_instructions import speaks_for_horse   # owner records and guardians too (lead, 9 Nov)
            if not await speaks_for_horse(db, user, horse, horse["barn_id"]):
                raise HTTPException(403, "The medication list is for the horse's owner and the barn's staff.")
            reader = "owner"
        page = await care_dose_list.doses_for_horse(db, horse, staff=reader is None, reader=user, days=days,
                                                    limit=limit)
        return _scrub_strings(page)

    # Founder answer 11 (9 Nov 2026 07:56Z): an active lessee may see the horse's medication list. The lead's ruling:
    # that list and the given list only, whatever the account's role, so a lessee reads this rather than the owner
    # summary. The fields are the medication record's own, as the owner reads them; who entered it stays with the barn.
    _LESSEE_MEDICATION_FIELDS = ("id", "horse_id", "name", "dosage", "route", "frequency", "start_date", "end_date",
                                 "prescribing_vet", "notes", "times")

    @router.get("/horse-ledger/{horse_id}/lessee-medications")
    async def lessee_medications(horse_id: str, user=Depends(get_current_user)):
        """The medication list of a horse the reader leases. Only an active lease reads it (pending, ended, revoked or
        past its end: 404, as for anyone else); the owner and the barn read the list where they already do."""
        horse = await _load_horse_or_404(horse_id, user)
        if not await is_active_lessee(db, user, horse):
            raise HTTPException(404, "Horse not found")
        rows = await db.medications.find(barns_rows(horse), {"_id": 0}).sort("created_at", -1).to_list(200)
        items = [{k: row[k] for k in _LESSEE_MEDICATION_FIELDS if k in row} for row in rows]
        return _scrub_strings({"horse_id": horse["id"], "horse_name": horse.get("name"), "items": items})

    @router.patch("/horse-ledger/{horse_id}/alerts/{alert_id}")
    async def patch_alert(horse_id: str, alert_id: str,
                          body: Dict[str, Any],
                          user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        role = (user.get("role") or "").strip().lower()
        if role == "horse_owner":
            raise HTTPException(403, "Alerts are staff-only.")
        _require_check_creator(user, horse)
        existing = await db.horse_ledger_alerts.find_one(
            {"id": alert_id, "horse_id": horse_id, "barn_id": horse["barn_id"]},
            {"_id": 0},
        )
        if not existing:
            raise HTTPException(404, "Alert not found.")
        if not isinstance(body, dict) or not body:
            raise HTTPException(422, "Empty body.")
        allowed = {"status", "resolution_note", "next_escalation_at"}
        bad = [k for k in body if k not in allowed]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        new_status = body.get("status")
        if new_status is not None and new_status not in _ALERT_STATUSES:
            raise HTTPException(422, "status invalid.")
        if "resolution_note" in body and body["resolution_note"] is not None:
            if not isinstance(body["resolution_note"], str):
                raise HTTPException(422, "resolution_note must be a string.")
            if len(body["resolution_note"]) > _MAX_RES_NOTE:
                raise HTTPException(
                    422, f"resolution_note too long (max {_MAX_RES_NOTE}).")
        # Determine the transition.
        cur = existing.get("status")
        now_iso = datetime.now(timezone.utc).isoformat()
        updates: Dict[str, Any] = {}
        event_type = None
        if new_status == "acknowledged" and cur == "open":
            updates["status"] = "acknowledged"
            updates["acknowledged_at"] = now_iso
            updates["acknowledged_by_user_id"] = user.get("id")
            event_type = "acknowledged"
        elif new_status == "closed" and cur in {"open", "acknowledged"}:
            updates["status"] = "closed"
            updates["closed_at"] = now_iso
            updates["closed_by_user_id"] = user.get("id")
            if "resolution_note" in body:
                updates["resolution_note"] = body["resolution_note"]
            event_type = "closed"
        elif new_status == "open" and cur == "closed":
            # Reopen — only barn management may do this.
            if not barn_scope.is_barn_management(user):
                raise HTTPException(403, "Only a manager may reopen an alert.")
            updates["status"] = "open"
            updates["closed_at"] = None
            updates["closed_by_user_id"] = None
            event_type = "reopened"
        elif new_status is not None:
            raise HTTPException(
                422, f"Invalid transition {cur!r} → {new_status!r}.")
        # Phase 1-D Round-1: `next_escalation_at` is informational only,
        # but it is NOT a silent field. Only admin/barn_manager may set
        # it, and setting it always emits an alert_event + audit row so
        # the change is visible on the alert's history.
        if "next_escalation_at" in body:
            if not barn_scope.is_barn_management(user):
                raise HTTPException(
                    403, "Only a manager may set next_escalation_at.")
            v = body["next_escalation_at"]
            if v is not None and not isinstance(v, str):
                raise HTTPException(422, "next_escalation_at must be ISO string.")
            updates["next_escalation_at"] = v
            # If no status transition happened, mint an `escalation_scheduled`
            # event so the change is auditable.
            if event_type is None:
                event_type = "escalation_scheduled"
        if not updates:
            raise HTTPException(422, "No editable changes.")
        # FF-06-R005, after every permission refusal above: closing an alert is an ending, never refused (lead, 11 Nov 2026).
        if not care_editor_commands.merged_ending("alert_close", "close", body):
            await _refuse_merged(horse, user)
        await care_editor_commands.update_one(db, "horse_ledger_alerts",
            {"id": alert_id}, {"$set": updates},
        )
        if event_type:
            await db.horse_ledger_alert_events.insert_one({
                "id": f"hlae_{uuid.uuid4().hex[:24]}",
                "alert_id": alert_id,
                "horse_id": horse_id, "barn_id": horse["barn_id"],
                "ts": now_iso,
                "event_type": event_type,
                "actor_user_id": user.get("id"),
                "actor_role":    role,
                "source_check_id": None,
                "notes_present": bool(updates.get("resolution_note")),
            })
            # Audit row for the lifecycle transition (field_paths only).
            sensitivity = "operational" if existing.get("alert_type") in {"feed", "water"} else "staff_only"
            await _emit_audit(
                horse_id, horse["barn_id"], user,
                section="alerts", action=event_type,
                field_paths=sorted([k for k in updates.keys()]),
                sensitivity=sensitivity,
            )
        return {"ok": True}

    @router.get("/horse-ledger/{horse_id}/history")
    async def get_history(horse_id: str, limit: int = 50,
                          before: Optional[str] = None,
                          user=Depends(get_current_user)):
        horse = await _load_horse_or_404(horse_id, user)
        await _owner_side_reader(user, horse)  # the history carries no notes for anyone
        limit = max(1, min(int(limit or 50), 200))
        cap = limit * 3  # over-fetch each source so the merged window covers `limit`.
        barn_id = horse["barn_id"]
        # Build the ts filter once.
        ts_q: Dict[str, Any] = {}
        if before:
            ts_q = {"$lt": before}
        # 1. recent daily checks
        check_q: Dict[str, Any] = {"horse_id": horse_id, "barn_id": barn_id}
        if ts_q:
            check_q["checked_at"] = ts_q
        checks = await db.horse_daily_check_logs.find(check_q, _CHECK_READ_PROJECTION) \
            .sort("checked_at", -1).to_list(cap)
        # 2. recent alerts (by last_seen_at)
        alert_q: Dict[str, Any] = {"horse_id": horse_id, "barn_id": barn_id}
        if ts_q:
            alert_q["last_seen_at"] = ts_q
        alerts = await db.horse_ledger_alerts.find(alert_q, {"_id": 0}) \
            .sort("last_seen_at", -1).to_list(cap)
        # 3. recent audit (field_paths only — already that shape)
        audit_q: Dict[str, Any] = {"horse_id": horse_id, "barn_id": barn_id}
        if not barn_scope.is_barn_management(user):   # C72: the "Care Ledger had" note, and its dismissal, are management's
            audit_q["action"] = {"$ne": "ledger_had_dismissed"}
        if ts_q:
            audit_q["ts"] = ts_q
        audits = await db.horse_ledger_audit.find(audit_q, {"_id": 0}) \
            .sort("ts", -1).to_list(cap)
        # 4. completed provider visits (core/care_provider_visits.py; structured facts, and the provider's
        #    words only where the owner approved them for this version, FF-46-R008-F1)
        visit_q: Dict[str, Any] = {"horse_id": horse_id, "barn_id": barn_id, "retracted": {"$ne": True}}
        if ts_q:
            visit_q["completed_at"] = ts_q
        visits = await db.horse_provider_visit_entries.find(visit_q, {"_id": 0}) \
            .sort("completed_at", -1).to_list(cap)
        from core.care_provider_visits import public_facts as _visit_facts, shared_words as _visit_words
        from core.horse_documents import owner_side_people as _owner_people
        from core.provider_dormancy import deciders as _deciders
        # FD11: whoever decides for the horse now (its owners, a record's people and adult account holder, a minor's
        # guardians and the minor they act for), so only a release by someone who no longer does reads as a previous owner's
        _current_owners: set = set()
        if any(v.get("approved_words") for v in visits):   # worked out only when a visit has released words
            _decide = await _deciders(db, horse)
            _current_owners = await _owner_people(db, horse) | set(_decide) | {v for v in _decide.values() if v}
        # Merge + sort desc by ts (per-entry timestamp field varies).
        def _ts(entry, key):
            return entry.get(key) or ""
        merged = []
        for c in checks:
            merged.append({"entry_type": "daily_check", "ts": _ts(c, "checked_at"),
                           "id": c["id"], "check_type": c.get("check_type"),
                           "status": c.get("status"),
                           "checked_by_user_id": c.get("checked_by_user_id")})
        for a in alerts:
            merged.append({"entry_type": "alert", "ts": _ts(a, "last_seen_at"),
                           "id": a["id"], "alert_type": a.get("alert_type"),
                           "severity": a.get("severity"),
                           "status": a.get("status"),
                           "occurrence_count": a.get("occurrence_count")})
        for au in audits:
            merged.append({"entry_type": "audit", "ts": _ts(au, "ts"),
                           "section": au.get("section"),
                           "action": au.get("action"),
                           "field_paths": au.get("field_paths") or [],
                           "actor_user_id": au.get("actor_user_id")})
        from core import provider_visits as _pv   # 14a: who made the visit and their practice, switch on
        named = _pv.attribution_enabled()
        for v in visits:
            merged.append({"entry_type": "provider_visit", "ts": _ts(v, "completed_at"), "id": v["id"],
                           "visit_id": v.get("visit_id"), **_visit_facts(v),
                           "provider_name": v.get("provider_name"),
                           **({"attribution": _pv.attribution(v)} if named else {}),
                           # only what an owner approved for this version; one approved by a previous owner says so
                           "shared_words": _visit_words(v, current_owner_ids=_current_owners)})
        merged.sort(key=lambda e: e["ts"], reverse=True)
        items = merged[:limit]
        # Stripe-scrub the merged response.
        return _scrub_strings({"items": items})

    # =================================================================
    # Phase HorseOps-1E — owner-facing filtered care ledger +
    # service-request flow.
    # =================================================================
    # Reuses the existing `service_requests` collection with
    # `source="owner_care_ledger"` as the discriminator so the existing
    # operational `/service-requests` routes (routes/operations.py) stay
    # byte-identical.
    _OWNER_REQUEST_TYPES = {"question", "care_follow_up",
                            "appointment_request", "other"}
    _OWNER_CONTACT       = {"app", "email", "phone"}
    _OWNER_MSG_MAX       = 1000
    _STAFF_NOTE_MAX      = care_editor_commands.STAFF_NOTE_MAX
    _OWNER_RATE_WINDOW_S = 3600
    _OWNER_RATE_CAP      = 5
    _NOT_A_LESSON        = {"care", "hauling", "show_prep"}
    _OWNER_STATUS        = {"new", "in_progress", "resolved"}
    _OWNER_VALID_TRANS = care_editor_commands.OWNER_REQUEST_TRANSITIONS   # resolved → in_progress reopens

    def _rider_owner(user, horse) -> bool:
        """A rider who owns this horse stands as its owner; riding or leasing it doesn't make them one."""
        return (user.get("role") or "").strip().lower() == "rider" and fd08.is_owner_of(user, horse)

    async def _is_horse_guardian_for(user, horse) -> bool:
        """A verified guardian of a minor who owns the horse, through a guardian link that stands
        (core.care_item_instructions.guardian_of_minor_owner). Being named on the horse record
        (guardian_user_id / guardian_user_ids) is not enough (founder B7-5; lead, 1 Nov 2026)."""
        from core import care_item_instructions as cii  # read when used: harnesses stub core modules
        return await cii.guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "")

    async def _request_owner_ids(user, horse) -> List[str]:
        """Whose owner requests this reader sees: every owner's on the horse (founder C97), and a guardian's filed for a
        minor owner. A lessee, who stands by the lease, sees their own."""
        from core.horse_documents import owner_user_ids
        owners = owner_user_ids(horse)
        behind = await fd08.people_behind(db, owners)   # requests sit under the person, not the owner record that names them
        people = {*owners, *behind, *await fd08.owner_guardians(db, sorted({*owners, *behind}), horse.get("barn_id"))}
        role = (user.get("role") or "").strip().lower()
        if role not in {"horse_owner", "parent", "rider"} or (
                role == "rider" and not await owns_in_own_right(db, user, horse) and not await _rider_guardian(user, horse)):
            return sorted(people)   # the staff preview
        if is_removed_custodian(user, horse):
            return [user["id"]]   # FD-27: a removed guardian keeps what they wrote and reads nobody else's
        if user.get("id") in people:
            return sorted(people)
        return [user["id"]] if await is_active_lessee(db, user, horse) else sorted({*people, user["id"]})

    async def _is_known_guardian_for(user, horse) -> bool:
        """A guardian of a known minor owner. Someone of unknown age may be an adult, who answers for their own horse."""
        from core import care_item_instructions as cii  # read when used: harnesses stub core modules
        return await cii.guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "", known_only=True)

    async def _rider_guardian(user, horse) -> bool:
        """A rider who is a known minor owner's guardian: leasing or riding the horse is not enough."""
        return (user.get("role") or "").strip().lower() == "rider" and await _is_known_guardian_for(user, horse)

    async def _reads_as_owner(user, horse) -> bool:
        """Founder 14d: the owner, or a guardian acting for a minor owner. A lessee, staff or a payer is not."""
        from core import authorship   # one rule with the care lists (core/authorship.reads_as_owner)
        return await authorship.reads_as_owner(db, user, horse)

    async def _can_use_owner_request_contract(user, horse) -> bool:
        role = (user.get("role") or "").strip().lower()
        # FD-08: an active lessee may use the owner request contract. FF-07-R004:
        # the lease decides, so an expired one stops at its end, not at the expiry pass.
        if role in {"horse_owner", "parent", "rider"} and await is_active_lessee(db, user, horse):
            return True
        # FF-07-R001: named on the horse or on an owner record it names, whatever the account's role. Never a payer (B7-5).
        if role in {"horse_owner", "parent", "rider"} and await owns_in_own_right(db, user, horse):
            return True
        if role == "parent":
            return await _is_horse_guardian_for(user, horse)
        # Founder C104: guardianship is the link, not the role: a parent who also owns a horse holds horse_owner.
        return role in {"horse_owner", "rider"} and await _is_known_guardian_for(user, horse)

    def _owner_safe_horse_projection(horse: Dict[str, Any]) -> Dict[str, Any]:
        data = horse.get("data") if isinstance(horse.get("data"), dict) else {}
        return _scrub_strings({
            **({"merged": True} if horse.get("lifecycle_state") == "merged" else {}),
            "id": horse.get("id"),
            "name": horse.get("name") or data.get("name"),
            "barn_id": horse.get("barn_id"),
            "stall_location": horse.get("stall_location") or data.get("stall_location"),
            "breed": horse.get("breed") or data.get("breed"),
            "color": horse.get("color") or data.get("color"),
            "discipline": horse.get("discipline") or data.get("discipline"),
        })

    def _owner_safe_horse_clauses(user: Dict[str, Any], leased_ids: List[str],
                                  guarded_ids: List[str]) -> List[Dict[str, Any]]:
        uid = user.get("id")
        if not uid:
            return []
        return [
            {"owner_id": uid},
            {"primary_owner_id": uid},
            {"secondary_owner_ids": uid},
            {"owner_user_id": uid},
            {"owner_user_ids": uid},
            # A minor owner's verified guardian, through a link that still stands; never the horse record's own
            # guardian fields alone (founder B7-5; lead, 1 Nov 2026).
            {"id": {"$in": guarded_ids}},
            {"rider_user_id": uid},
            {"rider_user_ids": uid},
            # FD-08: an active leasee grant (core/leasee_grants.py) reads like
            # ownership on the owner-safe surfaces; the owner keeps oversight.
            # FF-07-R004: matched through the lease, so an expired one drops out.
            fd08.lessee_ids_clause(leased_ids),
        ]

    async def _list_owner_safe_horses(user, include_merged: bool = False) -> Dict[str, Any]:
        role = (user.get("role") or "").strip().lower()
        if role not in {"horse_owner", "parent", "rider"}:
            raise HTTPException(403, "Owner-safe horse list is owner/guardian/rider only.")
        from core import care_item_instructions as cii
        # A guardian's wards' horses, as the owner request contract admits them.
        guarded = await cii.guardian_horse_ids(db, user, resolve_barn_id(user), known_only=role != "parent")
        on_record = await fd08.owner_record_clauses(db, user.get("id"))
        clauses = [*_owner_safe_horse_clauses(user, await fd08.leased_horse_ids(db, user), guarded), *on_record]
        if not clauses:
            return {"items": []}
        rows = await db.horses.find(
            {
                "barn_id": resolve_barn_id(user),
                "$or": clauses,
                **({} if include_merged else NOT_MERGED),
            },
            {"_id": 0},
        ).sort("name", 1).to_list(200)
        # owned: whose horse it is, as this list also holds a rider's and a lessee's horses (the rider's menu reads it).
        # guarded: a ward's that a guardian opens from the Owner Portal, as the documents read it (founder C104).
        wards = {row.get("id") for row in rows if row.get("id") in guarded and not is_removed_custodian(user, row)
                 and await cii.guardian_of_minor_owner(db, user, row, row.get("barn_id") or "", known_only=True)}
        return {"items": [{**_owner_safe_horse_projection(row), **({"guarded": True} if row.get("id") in wards else {}),
                           **({"owned": True} if await owns_in_own_right(db, user, row) else {})}
                          for row in rows]}

    async def _load_horse_for_owner_or_404(horse_id, user):
        """Owner endpoints leak NO existence — non-owners and cross-
        barn calls always 404."""
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Not found.")
        # The staff owner-preview is a horse read too. It cannot restore
        # access that the owner ended through the FD-27 custodian removal.
        if is_removed_custodian(user, horse):
            raise HTTPException(404, "Not found.")
        role = (user.get("role") or "").strip().lower()
        if role in {"horse_owner", "parent"} or (role == "rider" and await owns_in_own_right(db, user, horse)) \
                or await _rider_guardian(user, horse):
            if horse.get("barn_id") != user.get("barn_id"):
                raise HTTPException(404, "Not found.")
            if not await _can_use_owner_request_contract(user, horse):
                raise HTTPException(404, "Not found.")
            return horse
        # Staff preview: must be in the same barn AND be admin/manager.
        if role in {"admin", "barn_manager"}:
            if horse.get("barn_id") != user.get("barn_id"):
                raise HTTPException(404, "Not found.")
            return horse
        # Other staff roles cannot preview the owner surface in 1-E.
        raise HTTPException(404, "Not found.")

    @router.get("/owner/horses")
    async def owner_horses(user=Depends(get_current_user)):
        return await _list_owner_safe_horses(user)

    @router.get("/owner-portal/horses")
    async def owner_portal_horses(include_merged: bool = False, user=Depends(get_current_user)):
        # include_merged: the portal reads open requests on a merged profile until its records move (FF-06-R005).
        return await _list_owner_safe_horses(user, include_merged)

    @router.get("/owner-portal/wards-waiting-on-an-age")
    async def wards_waiting_on_an_age(user=Depends(get_current_user)):
        """Why a guardian's list is short."""
        from core import care_item_instructions as cii
        return {"items": await cii.wards_waiting_on_an_age(db, user, resolve_barn_id(user))}

    def _owner_request_projection(row: Dict[str, Any]) -> Dict[str, Any]:
        """The owner's own request row, whole. FD-2026-09-09-28: the owner
        sees every item about their horse, the manager's note on the
        owner's request included (it was withheld as ``staff_note`` before
        10 Sep 2026)."""
        return dict(row or {})

    def _shared_request_projection(row: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
        """A request as an owner-side reader sees it. Co-owners see each other's (founder C97); the manager's note
        stays with the person it answered until the founder says it is shared."""
        shown = _owner_request_projection(row)
        if shown.get("owner_user_id") != user.get("id"):
            shown.pop("staff_note", None)
        return shown

    def _owner_visible_work_filter(horse: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "barn_id": horse["barn_id"],
            **extra,
            "$or": [
                {"owner_visible": True},
                {"visibility": {"$in": ["owner_visible", "shared_with_owner"]}},
            ],
        }

    def _safe_lesson_summary(row: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": row.get("id"),
            "horse_id": row.get("horse_id"),
            "horse_name": row.get("horse_name") or horse.get("name"),
            "trainer_id": row.get("trainer_id") or row.get("trainer_user_id"),
            "trainer_name": row.get("trainer_name"),
            "start_time": row.get("start_time"),
            "duration_min": row.get("duration_min"),
            "focus": row.get("focus"),
            "completed": bool(row.get("completed")),
        }

    def _safe_training_summary(row: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Any]:
        return owner_training_summary(row, horse)

    def _safe_plan_summary(row: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Any]:
        data = row.get("data") or {}
        return {
            "id": row.get("id"),
            "horse_id": data.get("horse_id"),
            "horse_name": data.get("horse_name") or horse.get("name"),
            "trainer_id": data.get("trainer_user_id") or data.get("trainer_id"),
            "trainer_name": data.get("trainer_name"),
            "goal": data.get("goal"),
            "status": data.get("status") or "planned",
            "updated_at": row.get("updated_at"),
        }

    @router.get("/horse-ledger/{horse_id}/owner-summary")
    async def owner_summary(horse_id: str, user=Depends(get_current_user)):
        horse = await _load_horse_for_owner_or_404(horse_id, user)
        # FD-2026-09-09-28: the owner sees everything about their horse, so
        # the summary carries the full care profile and the full health
        # sections, not the owner-safe projection.
        care_sections = await build_owner_full_care_summary(db, horse)
        from routes.care import without_author   # FF-06-R008: another barn's authors stay with that barn
        here = barns_rows(horse)   # what the horse's current barn holds, as on the staff ledger
        keep = horse.get("barn_id")
        meds = await db.medications.find(here, {"_id": 0}).to_list(200)
        med_logs = await _medication_logs(user, horse)
        vet_records = await db.vet_records.find(here, {"_id": 0}).sort("date", -1).to_list(20)
        injuries = await db.injuries.find({**here, "status": {"$ne": "resolved"}}, {"_id": 0}).to_list(50)
        # 14d: the owner reads who recorded each entry, including at a barn the horse has left. Only the owner side: a
        # manager's preview of this page is the current barn's staff, and a lessee isn't the owner.
        from core import authorship
        if authorship.historical_attribution_on() and await _reads_as_owner(user, horse):
            meds = await authorship.with_attribution(db, "medications", horse_id, meds, keep_barn=keep)
            vet_records = await authorship.with_attribution(db, "vet_records", horse_id, vet_records, keep_barn=keep)
            injuries = await authorship.with_attribution(db, "injuries", horse_id, injuries, keep_barn=keep)
        else:
            meds, vet_records, injuries = (without_author(rows, keep_barn=keep) for rows in (meds, vet_records, injuries))
        # FF-06-R008-A: the current entry with its label and history; a row on the wrong horse reads as removed.
        from core import clinical_corrections
        owner_side = {horse_id} if await _reads_as_owner(user, horse) else set()
        vet_records, injuries = (clinical_corrections.for_the_owner_side(
            rows, owner_side=owner_side, names=authorship.historical_attribution_on()) for rows in (vet_records, injuries))
        wellness = await db.wellness.find(here, {"_id": 0}).sort("created_at", -1).to_list(10)
        visible_sections = {
            "identity": _build_identity(horse, False),
            **care_sections,
            "health": _build_health(meds, med_logs, vet_records, injuries, wellness, horse.get("allergies"), False),
        }
        # Compute owner-safe care_status (strict precedence: alerts > requests > all_clear).
        # The active-alert lookup returns only "is there any?" — zero
        # detail crosses the boundary.
        role = (user.get("role") or "").strip().lower()
        request_owners = await _request_owner_ids(user, horse)
        care_status = "all_clear"
        active_alert = await db.horse_ledger_alerts.find_one(
            {"horse_id": horse_id, "barn_id": horse["barn_id"],
             "status": {"$in": ["open", "acknowledged"]}},
            {"_id": 0, "id": 1},
        )
        if active_alert:
            care_status = "barn_reviewing"
        elif request_owners:
            open_req = await db.service_requests.find_one(
                {"horse_id": horse_id, "barn_id": horse["barn_id"],
                 "source": "owner_care_ledger",
                 "owner_user_id": {"$in": request_owners},
                 "status": {"$in": ["new", "in_progress"]}},
                {"_id": 0, "id": 1},
            )
            if open_req:
                care_status = "follow_up_available"
        # FF-11-R006 (founder, 31 Oct 2026 15:21Z): care_state says only what is open and when care was last
        # recorded; it never concludes anything from what is missing. care_status stays beside it, unchanged,
        # for older clients.
        def _instant(value):
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else None
            except (TypeError, ValueError):
                return None
        async def _newest(coll, query, field, keep=None):
            # The newest few rows, so one malformed or excluded row falls back to the next.
            rows = await coll.find(query, {"_id": 0, field: 1}).sort(field, -1).limit(5).to_list(5)
            return next((r.get(field) for r in rows if _instant(r.get(field)) and (keep is None or keep(r))), None)
        completed = await db.task_events.find(
            {"tenant_id": "default", "barn_id": horse["barn_id"], "subject_horse_ids": horse_id,
             "event_type": "task.completed"}, {"_id": 0}).sort("occurred_at", -1).limit(5).to_list(5)
        ids = [(r.get("payload_snapshot") or {}).get("completion_id") for r in completed]
        # task_id leads, so the (task_id, client_completion_id) index serves this rather than a scan.
        voided = {c.get("id") for c in await db.task_completions.find(
            {"task_id": {"$in": [r.get("task_id") for r in completed if r.get("task_id")]},
             "id": {"$in": [i for i in ids if i]}, "voided": True}, {"_id": 0, "id": 1}).to_list(5)} if any(ids) else set()
        latest = [v for v in (
            next((r.get("occurred_at") for r in completed if _instant(r.get("occurred_at"))
                  and (r.get("payload_snapshot") or {}).get("completion_id") not in voided), None),
            await _newest(db.horse_daily_check_logs, {"barn_id": horse["barn_id"], "horse_id": horse_id}, "checked_at"),
            await _newest(db.horse_provider_visit_entries, {"barn_id": horse["barn_id"], "horse_id": horse_id,
                                                            "retracted": {"$ne": True}}, "completed_at"),
        ) if v]
        care_state = {
            "state": {"barn_reviewing": "alerts_open", "follow_up_available": "owner_request_open"}.get(
                care_status, "nothing_open"),
            "last_recorded_at": max(latest, key=_instant) if latest else None,
        }
        # Calm summary cards — server-side derived labels only.
        def _card(key, label, struct):
            # FD-28: nothing is hidden from the owner; an empty section
            # means nothing has been recorded yet.
            if not _has_recorded_summary_value(struct):
                return {"key": key, "label": label, "status": "not_recorded",
                        "message": "Nothing recorded yet."}
            return {"key": key, "label": label, "status": "up_to_date",
                    "message": "Details recorded."}
        cards = [
            _card("identity",        "Identity",         visible_sections["identity"]),
            _card("feeding",         "Feeding",          visible_sections["feeding"]),
            _card("hay_access",      "Hay & access",     visible_sections["hay_access"]),
            _card("stall_bedding",   "Stall & bedding",  visible_sections["stall_bedding"]),
            _card("turnout",         "Turnout",          visible_sections["turnout"]),
            _card("handling_behavior", "Handling & behavior", visible_sections["handling_behavior"]),
            _card("riding_training", "Riding & training", visible_sections["riding_training"]),
            _card("equipment",       "Equipment",        visible_sections["equipment"]),
            _card("health",          "Health",           visible_sections["health"]),
        ]
        # The recent requests of everyone who stands as owner (founder C97), a lessee's own, or the staff preview's.
        recent_requests: List[Dict[str, Any]] = []
        if request_owners:
            rows = await db.service_requests.find(
                {"horse_id": horse_id, "barn_id": horse["barn_id"],
                 "source": "owner_care_ledger", "owner_user_id": {"$in": request_owners}},
                {"_id": 0},
            ).sort("created_at", -1).to_list(10)
            preview = role in {"admin", "barn_manager"}
            recent_requests = [_owner_request_projection(r) if preview else _shared_request_projection(r, user) for r in rows]
        owner_lessons = await db.lessons.find(
            _owner_visible_work_filter(horse, {"horse_id": horse_id}),
            {"_id": 0},
        ).sort("start_time", 1).to_list(6)
        owner_training = await db.training.find(
            {"barn_id": horse["barn_id"], "horse_id": horse_id,
             # Mongo also matches arrays containing True. Only a scalar share counts toward the six sessions.
             "owner_visible": {"$in": [True], "$not": {"$type": "array"}}},
            {"_id": 0},
        ).sort("date", -1).to_list(6)
        owner_plans = await db.training_plans.find(
            _owner_visible_work_filter(horse, {"data.horse_id": horse_id}),
            {"_id": 0},
        ).sort("updated_at", -1).to_list(6)
        payload = {
            "horse_id":             horse_id,
            "generated_at":         datetime.now(timezone.utc).isoformat(),
            "owner_visibility":     "full",
            "owner_visibility_decision": "FD-2026-09-09-28",
            "listing":              (horse.get("listing") or {}).get("state") or "not_listed",
            "care_status":          care_status,
            "care_state":           care_state,
            "summary_cards":        cards,
            "visible_sections":     visible_sections,
            "recent_owner_updates": [],  # reserved for a future phase
            "training_summary": {
                "upcoming_lessons": [_safe_lesson_summary(r, horse) for r in owner_lessons if not r.get("completed")],
                "recent_training":  [_safe_training_summary(r, horse) for r in owner_training],
                "active_plans":     [_safe_plan_summary(r, horse) for r in owner_plans],
            },
            "recent_owner_requests":recent_requests,
            # Founder C103: the screen hides an owner's writes from a minor; a minor leasing the horse keeps theirs.
            "owner_writes_closed": await fd08.owner_writes_closed(db, user, horse),
            # Starting a transfer is narrower: someone on an owner record can ask the barn, and can't start one.
            "transfer_closed": not await fd08.may_write_as_owner(db, user, horse),
            "request_options": {
                "request_type":      sorted(_OWNER_REQUEST_TYPES),
                "preferred_contact": sorted(_OWNER_CONTACT),
                "message_max":       _OWNER_MSG_MAX,
            },
        }
        # _scrub_strings handles Stripe-shape redaction on every string.
        return _scrub_strings(payload)

    def _owner_request_receipt_key(horse_id, user, request_id):
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,128}", request_id):
            raise HTTPException(422, "A valid owner request id is required.")
        scope = [resolve_barn_id(user), user["id"], horse_id, request_id]
        return hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()

    async def _owner_request_actor(horse_id, user):
        if (user.get("role") or "").strip().lower() not in {"horse_owner", "parent", "rider"}:
            raise HTTPException(403, "Owner/guardian-only.")
        horse = await _load_horse_for_owner_or_404(horse_id, user)   # a rider only for a horse they own
        if is_removed_custodian(user, horse):
            raise HTTPException(404, "Not found.")
        return horse

    async def _refuse_a_minor_owner(user, horse):
        if await fd08.owner_writes_closed(db, user, horse):
            raise HTTPException(403, fd08.MINOR_OWNER_MESSAGE)

    def _owner_request_ack(row, *, replayed=False):
        # The existing command creates a service request, not a delivery job.
        return {"ok": True, "id": row["id"], "request_created": True, "receipt_replayed": replayed,
                "notification": {"status": "not_emitted", "reason": "owner_request_saved_only"}}

    @router.get("/horse-ledger/{horse_id}/owner-service-requests/create-receipts/{request_id}")
    async def owner_request_receipt(horse_id: str, request_id: str, user=Depends(get_current_user)):
        horse = await _owner_request_actor(horse_id, user)
        key = _owner_request_receipt_key(horse_id, user, request_id)
        row = await db.service_requests.find_one({"_id": key, "horse_id": horse_id, "barn_id": horse["barn_id"], "owner_user_id": user["id"], "source": "owner_care_ledger"}, {"_id": 0, "create_request_hash": 0})
        if not row:
            # No row is not proof a previous in-flight request cannot finish.
            return {"state": "unknown", "request_id": request_id, "request_created": None}
        return _scrub_strings({"state": "complete", "request": _owner_request_projection(row), **_owner_request_ack(row, replayed=True)})

    @router.post("/horse-ledger/{horse_id}/owner-service-requests")
    async def create_owner_request(horse_id: str, body: Dict[str, Any],
                                   user=Depends(get_current_user)):
        horse = await _owner_request_actor(horse_id, user)
        await _refuse_a_minor_owner(user, horse)
        if not isinstance(body, dict):
            raise HTTPException(422, "Body must be an object.")
        allowed = {"request_type", "message", "preferred_contact", "request_id", "service_type"}
        bad = [k for k in body if k not in allowed]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        rt = body.get("request_type")
        if rt not in _OWNER_REQUEST_TYPES:
            raise HTTPException(422, "request_type invalid.")
        service_type = body.get("service_type")
        if service_type is not None and (rt != "appointment_request" or service_type not in {"lesson", *_NOT_A_LESSON}):
            raise HTTPException(422, "service_type invalid.")
        # An appointment that doesn't say what it's for may be a lesson, so it's refused as one: a minor lessee's care
        # request stays theirs (it says so), and a client that sends no marker doesn't get a lesson through.
        if rt == "appointment_request" and service_type not in _NOT_A_LESSON:
            from core import lesson_booking_requests
            await lesson_booking_requests.refuse_a_minor(db, user)
        # FF-06-R005, after the minor refusals, in the order the owner portal's editor preflight keeps.
        await _refuse_merged(horse, user)
        pc = body.get("preferred_contact")
        if pc is not None and pc not in _OWNER_CONTACT:
            raise HTTPException(422, "preferred_contact invalid.")
        msg = body.get("message")
        if not isinstance(msg, str) or not msg.strip():
            raise HTTPException(422, "message is required.")
        if len(msg) > _OWNER_MSG_MAX:
            raise HTTPException(422, f"message too long (max {_OWNER_MSG_MAX}).")
        request_id = body.get("request_id")
        receipt_key = _owner_request_receipt_key(horse_id, user, request_id) if request_id is not None else None
        payload_hash = hashlib.sha256(json.dumps({key: value for key, value in body.items() if key != "request_id"}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        receipt_scope = {"_id": receipt_key, "horse_id": horse_id, "barn_id": horse["barn_id"], "owner_user_id": user["id"], "source": "owner_care_ledger"}
        def existing_receipt(row):
            if not row or row.get("create_request_hash") != payload_hash:
                raise HTTPException(409, "This owner request id belongs to different input.")
            return _owner_request_ack(row, replayed=True)
        if receipt_key:
            previous = await db.service_requests.find_one(receipt_scope)
            if previous:
                return existing_receipt(previous)
        # Rate-limit: 5 per (owner, horse) per rolling 1h.
        cutoff = datetime.now(timezone.utc).timestamp() - _OWNER_RATE_WINDOW_S
        cutoff_iso = datetime.fromtimestamp(cutoff, tz=timezone.utc).isoformat()
        recent = await db.service_requests.count_documents({
            "source": "owner_care_ledger",
            "owner_user_id": user["id"], "horse_id": horse_id, "barn_id": horse["barn_id"],
            "created_at": {"$gte": cutoff_iso},
        })
        if recent >= _OWNER_RATE_CAP:
            raise HTTPException(429, "Too many requests. Please try again later.")
        now_iso = datetime.now(timezone.utc).isoformat()
        rid = f"osr_{receipt_key[:32]}" if receipt_key else f"osr_{uuid.uuid4().hex[:24]}"
        doc = {
            "id": rid,
            "source": "owner_care_ledger",
            "horse_id": horse_id, "barn_id": horse["barn_id"],
            "owner_user_id": user["id"],
            "request_type": rt,
            **({"service_type": service_type} if service_type else {}),
            "message": msg,
            "preferred_contact": pc or "app",
            "status": "new",
            "created_at": now_iso, "updated_at": now_iso,
            "resolved_at": None, "resolved_by_user_id": None,
            "staff_note": None,
        }
        if receipt_key:
            doc.update(_id=receipt_key, create_request_hash=payload_hash, request_id=request_id)
        await _owner_request_actor(horse_id, user)  # current relationship before insert
        try:
            await db.service_requests.insert_one(doc)
        except DuplicateKeyError:
            if not receipt_key:
                raise
            return existing_receipt(await db.service_requests.find_one(receipt_scope))
        return _owner_request_ack(doc)

    @router.get("/horse-ledger/{horse_id}/owner-service-requests")
    async def list_owner_requests(horse_id: str, user=Depends(get_current_user)):
        # Owners and guardians see every owner's; manager/admin sees all
        # owner-care requests on the horse. Other staff → 404 (founder lock #6 —
        # no assigned-staff visibility in 1-E).
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Not found.")
        role = (user.get("role") or "").strip().lower()
        if horse.get("barn_id") != user.get("barn_id"):
            raise HTTPException(404, "Not found.")
        q: Dict[str, Any] = {
            "horse_id": horse_id, "barn_id": horse["barn_id"],
            "source": "owner_care_ledger",
        }
        owner_response = False
        if role in {"horse_owner", "parent"} or (role == "rider" and await owns_in_own_right(db, user, horse)) \
                or await _rider_guardian(user, horse):
            if not await _can_use_owner_request_contract(user, horse):
                raise HTTPException(404, "Not found.")
            q["owner_user_id"] = {"$in": await _request_owner_ids(user, horse)}
            owner_response = True
        elif role in {"admin", "barn_manager"}:
            # FD-27 (#1772's review): the barn's view of the owners' requests on a horse is a read of that horse, which
            # a manager its owner removed no longer has, as the summary, the pulse and GET /service-requests leave
            # them out. The owner side above keeps its own requests, fenced as it already is.
            if is_removed_custodian(user, horse):
                raise HTTPException(404, "Not found.")
        else:
            raise HTTPException(404, "Not found.")
        rows = await db.service_requests.find(q, {"_id": 0}) \
            .sort("created_at", -1).to_list(50)
        if owner_response:
            rows = [_shared_request_projection(r, user) for r in rows]
        return _scrub_strings({"items": rows})

    @router.patch("/horse-ledger/{horse_id}/owner-service-requests/{rid}")
    async def patch_owner_request(horse_id: str, rid: str,
                                  body: Dict[str, Any],
                                  user=Depends(get_current_user)):
        role = (user.get("role") or "").strip().lower()
        if role not in {"admin", "barn_manager"}:
            raise HTTPException(403, "Manager-only.")
        # New decisions require current horse authority. Retained authored
        # history does not let a removed custodian change an owner's request.
        horse = await _load_horse_for_owner_or_404(horse_id, user)
        existing = await db.service_requests.find_one(
            {"id": rid, "horse_id": horse_id, "barn_id": horse["barn_id"],
             "source": "owner_care_ledger"}, {"_id": 0},
        )
        # FF-06-R005: a merged profile takes one decision, an open request resolved (lead, 12 Nov 2026: with the move
        # switch off a merge leaves it here, and nowhere else could decide it). Everything else, a request it doesn't
        # hold included, is refused as merged: never a silent success.
        if not care_editor_commands.merged_ending("owner_status", "update", body if isinstance(body, dict) else {},
                                                  (existing or {}).get("status")):
            await _refuse_merged(horse, user)
        if not existing:
            raise HTTPException(404, "Not found.")
        if not isinstance(body, dict) or not body:
            raise HTTPException(422, "Empty body.")
        allowed = {"status", "staff_note"}
        bad = [k for k in body if k not in allowed]
        if bad:
            raise HTTPException(422, f"Field not editable: {bad[0]!r}")
        new_status = body.get("status")
        # A list or an object can't be looked up in a set: refused as invalid, never a 500.
        if new_status is not None and (not isinstance(new_status, str) or new_status not in _OWNER_STATUS):
            raise HTTPException(422, "status invalid.")
        if "staff_note" in body and body["staff_note"] is not None:
            sn = body["staff_note"]
            if not isinstance(sn, str):
                raise HTTPException(422, "staff_note must be string.")
            if len(sn) > _STAFF_NOTE_MAX:
                raise HTTPException(422, f"staff_note too long (max {_STAFF_NOTE_MAX}).")
        updates: Dict[str, Any] = {}
        if new_status is not None and new_status != existing.get("status"):
            if (existing.get("status"), new_status) not in _OWNER_VALID_TRANS:
                raise HTTPException(
                    422,
                    f"Invalid transition {existing.get('status')!r} → {new_status!r}.",
                )
            updates["status"] = new_status
            if new_status == "resolved":
                updates["resolved_at"] = datetime.now(timezone.utc).isoformat()
                updates["resolved_by_user_id"] = user.get("id")
            elif existing.get("status") == "resolved":
                # Reopening clears resolved bookkeeping.
                updates["resolved_at"] = None
                updates["resolved_by_user_id"] = None
        if "staff_note" in body:
            updates["staff_note"] = body["staff_note"]
        if not updates:
            raise HTTPException(422, "No editable changes.")
        updates["updated_at"] = datetime.now(timezone.utc).isoformat()
        if horse.get("lifecycle_state") == "merged":
            # Only an open request resolves here: two decisions at once can't make the second a note on a resolved one.
            r = await care_editor_commands.update_one(db, "service_requests", {"id": rid, "status": existing.get("status")},
                                                      {"$set": updates})
            if not r.matched_count:
                raise HTTPException(409, "This request changed while you were deciding it. Reload it and try again.")
        else:
            await care_editor_commands.update_one(db, "service_requests", {"id": rid}, {"$set": updates})
        return {"ok": True}

    # Registered raw editors invoke the same domain validation and writes.
    from core import care_editor_commands as editors
    for name in ("plan_change", "profile", "equipment", "provider", "assignment", "visibility", "visibility_template", "alert_close", "owner_status"):
        editors.register_source(router, db, get_current_user, name)
    async def validate_profile_editor(body, user, context):
        _validate_care_profile_body(body.get("sections") if context["adapter"] == "care_editor_plan_change" else body)
        if context["adapter"] == "care_editor_plan_change" and not body.get("effective_date"):
            # The effective date (#1888, r4841719280), on the saved editor: with none given, the day this command was
            # checked, read once here before it is claimed and carried into the save it runs (the same body), so the
            # copy checked below, the copy published and the change saved name one day even if the save passes midnight.
            body["effective_date"] = datetime.now(timezone.utc).isoformat()[:10]
        if context["adapter"] == "care_editor_plan_change" and not str(body.get("reason") or "").strip(): raise HTTPException(422, "A reason is required.")
        if context["adapter"] == "care_editor_profile" and set(body) != {context["record_id"]}: raise HTTPException(422, "This draft belongs to a different care section.")
        # FF-08-R002: a plan editor's draft is checked here, before its command is claimed, so a refusal is a
        # rejection the editor can show and release rather than a claimed command left pending.
        horse = await db.horses.find_one({"id": context.get("subject_id")}, {"_id": 0})
        if horse and context["adapter"] == "care_editor_plan_change" and body.get("notify_owner") \
                and not await _plan_editor(user, horse):
            await _check_owner_copy(horse, body)   # FF-11-R005: refused before the command is claimed
        # The same write the handler makes: the schedule split out first (it is the horse record's), the rest checked.
        from core import care_ledger_turnout  # C72: refused before its command is claimed
        plan_change = context["adapter"] == "care_editor_plan_change"
        draft, taken = care_ledger_turnout.split_horse_fields((body.get("sections") if plan_change else body) or {})
        plan_only = bool(horse) and await _plan_editor(user, horse)
        if horse and care_ledger_turnout.enabled():
            from core import care_instruction_reviews as cir
            existing = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0}) or {}
            changes = care_ledger_turnout.horse_changes(horse, taken, plan_only)
            sets = _field_sets(draft, existing) if plan_change else draft
            await care_ledger_turnout.gate_save(db, user, horse, existing, cir.profile_after(existing, sets), changes)
        if horse and plan_only:
            if plan_change and body.get("notify_owner"):
                raise HTTPException(403, {"code": "plan_fields_only",
                                          "message": "Ask a barn manager to tell the owner about this change."})
            from core import care_plan_authority
            existing = await db.horse_care_profiles.find_one({"horse_id": horse["id"]}, {"_id": 0}) or {}
            if draft:
                care_plan_authority.plan_write(draft, existing)
        if horse and plan_change and body.get("notify_owner"):
            # FF-11-R005, FF11-1: a horse whose last change of hands is dated after now has owners who were not its
            # owners at this save's publication time. The save refuses it after its own checks; refused here first, a
            # change of hands already recorded is a rejection rather than a claimed command left pending.
            from core import owner_update_publication as publication
            if publication.changed_hands_after(horse, datetime.now(timezone.utc).isoformat()):
                raise HTTPException(409, "The horse's last change of hands is dated after now. Check who owns it before "
                                         "telling the owner.")
    async def validate_policy_editor(body, user, context):
        _validate_policy_sections(body.get("sections"))
    def _plan_change_ack(change):
        """The saved editor's acknowledgment: the change, and whether the owner was told (#1888, carried: a saved change
        can rightly have no owner update). For a save that published an owner update (#1888, the lead's review of
        93696836, items 3 and 5): told only when it was published to someone, and who can read it now, as the save or
        its recovery read them (``_told_outcome``)."""
        linked = change.get("owner_update_id")
        told = change.get("owner_told")
        ack = {"id": change["id"], "owner_told": told if isinstance(told, bool) else bool(linked),
               **({"owner_update_id": linked} if linked else {})}
        if isinstance(change.get("owner_readers"), list):
            ack["owner_readers"] = [{"id": person["id"], "name": person["name"]} for person in change["owner_readers"]]
        return ack

    async def _claimed_change(row):
        """The horse and the change a claimed save made (found by its command, or for an older completed claim by the
        change its result names), each of the claim's own barn; (horse, None) or (None, None) when there is none."""
        horse = await db.horses.find_one({"id": (row.get("context") or {}).get("subject_id"),
                                          "barn_id": row.get("barn_id")}, {"_id": 0})
        if not horse:
            return None, None
        scope = {"horse_id": horse["id"], "barn_id": horse["barn_id"]}
        change = await db.care_plan_changes.find_one({**scope, "editor_command_id": row["_id"]}, {"_id": 0})
        named = (row.get("result") or {}).get("id") if isinstance(row.get("result"), dict) else None
        if change is None and row.get("state") == "completed" and isinstance(named, str) and named:
            change = await db.care_plan_changes.find_one({**scope, "id": named}, {"_id": 0})
        return horse, change

    async def _published_for(horse, change):
        return await db.owner_updates.find_one(
            {"horse_id": horse["id"], "barn_id": horse["barn_id"], "publication.care_plan_change_id": change["id"]},
            {"_id": 0})

    async def reconcile_plan_change(user, context, row):
        """#1888: a claimed save left pending, by a refusal or an answer lost after the claim, completes from what it
        durably did, never by running again, and reading only (the receipt read writes nothing; the identical command
        repairs first, ``repair_plan_change``). The change it saved (found by its command) completes it: as told when
        the update it published is found (the publication, whether or not its link on the change was recorded), as not
        told when telling was refused, and, for a save that did not ask to tell the owner, only once every step after its
        history row is recorded (item 1). Nothing found, or a change without that proof, proves nothing: it stays
        pending; so does one whose recorded steps show its material-change review was not recorded."""
        horse, change = await _claimed_change(row)
        if not change or (change.get(FOLLOWED_UP) or {}).get("instruction_review_recorded") is False:
            return None
        if change.get("notify_owner"):
            update = await _published_for(horse, change)
            if update:
                change = {**change, "owner_update_id": update["id"], **await _told_outcome(update)}
            elif not change.get(OWNER_UPDATE_REFUSED):
                return None
        elif not change.get(FOLLOWED_UP):
            return None
        return {"state": "completed", "result": _plan_change_ack(change)}

    async def repair_plan_change(user, row):
        """#1888 item 2: the identical saved-editor command, sent again by someone recovery_authorize lets recover it,
        finishes what a save that told the owner may have left undone: the change's link to the update it published
        (only where none is recorded) and the update's one email event, keyed by the update (``_finish_told``, strict:
        an event that still cannot be queued is answered 503). Never a second change or publication; nothing for a save
        that did not tell the owner, or whose publication is not found."""
        horse, change = await _claimed_change(row)
        if not change or not change.get("notify_owner"):
            return
        update = await _published_for(horse, change)
        if update:
            await _finish_told(horse, change, update, user, strict=True)

    async def _legacy_tells(row) -> Optional[bool]:
        """A claim stored before the operation was recorded on it (#1888 item 3): True when its stored result or the
        change it made shows it told the owner (or asked to), False only when that change is found and shows it did
        not (no ask, no update linked or published for it), and None when nothing durable classifies it."""
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        if result.get("owner_told") or result.get("owner_update_id"):
            return True
        horse, change = await _claimed_change(row)
        if not change:
            return None
        if change.get("notify_owner") or change.get("owner_update_id") or await _published_for(horse, change):
            return True
        return False

    async def authorize_plan_change_recovery(db_, user, row, *, reading=False):
        """Replay authority (#1888): recovering a saved editor command, by its receipt read or the identical command sent
        again, is authorized as its original operation, stored on its claim: one that tells the owner only for someone
        who may tell the owner now, read as the commit reads them (so a former manager who now holds only turnout-plan
        authority is refused plan_fields_only, as a new command telling the owner is); one that does not, by the
        editor's own check alone, as before. A claim stored before the operation was recorded on it is read from what
        it durably shows (``_legacy_tells``); one nothing classifies may have told the owner, so it too is recovered
        only by someone who may tell the owner now (item 3), its receipt withheld from anyone else."""
        tells = (row.get("operation") or {}).get("tells_owner")
        if tells is None:
            tells = await _legacy_tells(row)
        if tells is not False:
            from core import owner_update_publication as publication
            # The receipt read (``reading``) reads the authority alone and holds no row: it writes nothing.
            await publication.confirm_publisher(db, user, (row.get("context") or {}).get("subject_id"),
                                                may=publication.may_tell_the_owner, hold=not reading)

    editors.bind(router, db, get_current_user, "plan_change", "save", create_care_plan_change, arguments={"horse_id": "subject_id"}, validator=validate_profile_editor,
                 project_result=_plan_change_ack, reconcile=reconcile_plan_change,
                 claim_record=lambda parsed, user, context: {"tells_owner": bool((parsed or {}).get("notify_owner"))},
                 recovery_authorize=authorize_plan_change_recovery, repair=repair_plan_change)
    editors.bind(router, db, get_current_user, "profile", "save", patch_care_profile, arguments={"horse_id": "subject_id"}, validator=validate_profile_editor)
    editors.bind(router, db, get_current_user, "equipment", "create", add_equipment, arguments={"horse_id": "subject_id"})
    editors.bind(router, db, get_current_user, "equipment", "update", patch_equipment, arguments={"horse_id": "subject_id", "equipment_id": "record_id"})
    editors.bind(router, db, get_current_user, "provider", "create", add_provider, arguments={"horse_id": "subject_id"})
    editors.bind(router, db, get_current_user, "assignment", "create", add_assignment, arguments={"horse_id": "subject_id"})
    editors.bind(router, db, get_current_user, "assignment", "update", patch_assignment, arguments={"horse_id": "subject_id", "assignment_id": "record_id"})
    editors.bind(router, db, get_current_user, "visibility", "save", put_visibility_policy, arguments={"horse_id": "subject_id"}, validator=validate_policy_editor)
    editors.bind(router, db, get_current_user, "visibility_template", "save", put_owner_visibility_template, validator=validate_policy_editor)
    editors.bind(router, db, get_current_user, "visibility_template", "apply", apply_owner_visibility_template, project_result=lambda row: {"ok": row["ok"], "applied_count": row["applied_count"]})
    editors.bind(router, db, get_current_user, "alert_close", "close", patch_alert, arguments={"horse_id": "subject_id", "alert_id": "record_id"})
    editors.bind(router, db, get_current_user, "owner_status", "update", patch_owner_request, arguments={"horse_id": "subject_id", "rid": lambda body, ctx: body.get("request_id")}, body_transform=lambda body, ctx: {k: body[k] for k in ("status", "staff_note") if k in body})   # a note sent with the status is kept, as the route keeps it

    from core.service_editor_commands import register_owner as register_owner_portal_editor
    register_owner_portal_editor(router,db,get_current_user,create_owner_request,owner_request_receipt)
    return router
