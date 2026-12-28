"""routes/onboarding.py — Onboarding wizard, barn setup, CSV import.

Phase-F extraction (Feb 20 2026). Single self-contained module; all
collaborators injected via build_router(). ONBOARDING_STEPS lives here
as the authoritative source — server.py re-imports it for the reports
and invites modules that also need to reference step ids.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError
from pydantic import BaseModel, ConfigDict, EmailStr, FiniteFloat, StrictInt, field_validator

from core.onboarding_import_kinds import (
    DEFERRED_IMPORT_KINDS,
    IMPORT_KINDS,
    STATUS_ERROR,
    STATUS_HOLD,
    import_kind_catalog,
    load_import_context,
    normalize_header,
    normalize_import_kind,
    normalize_row,
    review_rows,
    dry_run_statement,
)
from core.tenancy import barn_filter, resolve_barn_id
from core.tenancy import BARN_PROFILE_FIELDS, find_barn_doc, write_barn_profile
from core import audit, paperwork_renewal
from core import onboarding_commands as commands
from core import csv_import_receipts as csv_receipts
from core.inventory_stock import confirmed_quantity, inventory_view_for
from core.recovery_notifications import require_paperwork_renewal


ONBOARDING_STEPS: List[Dict[str, Any]] = [
    {"id": "barn", "label": "Barn Profile", "required": True},
    {"id": "locations", "label": "Locations", "required": True},
    {"id": "owners", "label": "Owners & Clients", "required": True},
    {"id": "horses", "label": "Horse Profiles", "required": True},
    {"id": "riders", "label": "Riders", "required": False},
    {"id": "feed_templates", "label": "Feed Templates", "required": True},
    {"id": "inventory", "label": "Inventory", "required": False},
    {"id": "operations_setup", "label": "Operations & Sharing", "required": False},
    {"id": "staff", "label": "Team & Staff", "required": False},
    {"id": "schedules", "label": "Recurring Schedules", "required": False},
    {"id": "review", "label": "Review & Launch", "required": True},
]

BN16B_REQUIRED_STEP_IDS = (
    "barn",
    "locations",
    "owners",
    "horses",
    "feed_templates",
    "review",
)
BN16B_OPTIONAL_STEP_IDS = (
    "riders",
    "inventory",
    "operations_setup",
    "staff",
)
BN16B_DEFERRED_STEP_IDS = ("schedules",)
BN16B_COMPLETION_ROLES = {"admin", "barn_owner"}
BN16B_SETUP_ACCESS_ROLES = {"admin", "barn_owner", "barn_manager"}
_STEP_BY_ID = {step["id"]: step for step in ONBOARDING_STEPS}
# FF-05-R001: what a client may say about a step. "complete" is accepted only where saved records show it
# (PROGRESS_DERIVED_STEPS), or for review once every other required step is complete.
PROGRESS_STATUSES = ("pending", "in_progress", "skipped", "complete")
PROGRESS_DERIVED_STEPS = ("barn", "locations", "owners", "horses", "feed_templates", "riders", "inventory", "staff")

# RF3 declared the active and deferred import kinds here; G1 WS-D5 moved the
# declarations to core/onboarding_import_kinds.py and activated the G0 list.
# The names stay: the RF3 proof and its tests pin them.
RF3_ACTIVE_IMPORT_KINDS = IMPORT_KINDS
RF3_DEFERRED_IMPORT_KINDS = DEFERRED_IMPORT_KINDS


class BarnSettings(BaseModel):
    name: Optional[str] = None
    facility_type: Optional[str] = None
    disciplines: Optional[List[str]] = []
    address: Optional[str] = None
    timezone: Optional[str] = None
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    logo_url: Optional[str] = None
    banner_url: Optional[str] = None
    # G1 WS-E (ES-FEAT-TASKS-011): email and SMS notices are held during
    # quiet hours (barn local time) and sent when they end; the inbox and
    # critical tasks are never held.
    quiet_hours_enabled: Optional[bool] = False
    quiet_hours_start: Optional[str] = "21:00"
    quiet_hours_end: Optional[str] = "06:30"
    paperwork_renewal_days: Optional[paperwork_renewal.RenewalDays] = None

    @field_validator("paperwork_renewal_days")
    @classmethod
    def require_renewal_days_when_submitted(cls, value):
        if value is None:
            raise ValueError("Enter a positive whole number of days.")
        return value


class StepAssignmentIn(BaseModel):
    assignee_user_id: str


class LocationIn(BaseModel):
    type: str
    name: str
    capacity: Optional[int] = 1
    notes: Optional[str] = None


class FeedTemplateIn(BaseModel):
    meal: str
    hay_type: Optional[str] = None
    hay_lbs: Optional[FiniteFloat] = None   # FF-05-R002-A: a blank amount is stored as not set, never as 0
    grain_type: Optional[str] = None
    grain_lbs: Optional[FiniteFloat] = None
    supplements: Optional[str] = None
    med_timing: Optional[str] = None
    instructions: Optional[str] = None


FEED_AMOUNT_LABELS = (("hay_lbs", "Hay (lbs)"), ("grain_lbs", "Grain (lbs)"))


def feed_amount_refusal(body: FeedTemplateIn) -> Optional[str]:
    """FF-05-R002-A (words approved 27 Dec, card Q28 A3): an amount, when given, is more than 0. The check is a
    refusal with words, not a model constraint, so an older app that sends 0 shows these words, not a generic one."""
    for key, label in FEED_AMOUNT_LABELS:
        value = getattr(body, key)
        if value is not None and value <= 0:
            return f"{label} must be more than 0. Leave it blank if you don't know the amount yet."
    return None


class FeedAmountsIn(BaseModel):
    """FF-05-R002-A2: the amounts Add Amount fills in on a saved meal; one left out is not changed."""
    model_config = ConfigDict(extra="forbid")
    hay_lbs: Optional[FiniteFloat] = None
    grain_lbs: Optional[FiniteFloat] = None


class FeedAmountsShownIn(BaseModel):
    """G-174: each amount as the Change Amount form showed it, so a meal changed since then is refused."""
    model_config = ConfigDict(extra="forbid")
    hay_lbs: Optional[FiniteFloat] = None
    grain_lbs: Optional[FiniteFloat] = None


class FeedAmountChangeIn(BaseModel):
    """G-174: the amounts Change Amount sets on a saved meal, with each as its form showed it. One left out is not
    changed; one sent blank is refused, as a set amount cannot be cleared (card Q56 decision 3)."""
    model_config = ConfigDict(extra="forbid")
    hay_lbs: Optional[FiniteFloat] = None
    grain_lbs: Optional[FiniteFloat] = None
    shown: FeedAmountsShownIn


def changed_amount_refusal(body: FeedAmountChangeIn) -> Optional[str]:
    """G-174 (words approved 28 Dec, card Q56 E5): a changed amount is a number above 0, never blank."""
    for key, label in FEED_AMOUNT_LABELS:
        value = getattr(body, key)
        if key in body.model_fields_set and (value is None or value <= 0):
            return f"{label} must be more than 0."
    return None


class InventoryIn(BaseModel):
    category: str
    name: str
    unit: str = "lbs"
    quantity: Optional[FiniteFloat] = None

    @field_validator("quantity", mode="before")
    @classmethod
    def preserve_unknown_quantity(cls, value):
        if value is None or isinstance(value, str) and not value.strip():
            return None
        quantity = confirmed_quantity(value)
        if quantity is None:
            raise ValueError("Quantity must be a finite decimal number or left unknown")
        return quantity

    reorder_at: Optional[FiniteFloat] = 0
    vendor: Optional[str] = None
    cost_per_unit: Optional[FiniteFloat] = None  # unknown cost is not a zero cost
    notes: Optional[str] = None


class RecurringScheduleIn(BaseModel):
    type: str
    name: str
    days_of_week: Optional[List[str]] = []
    time: Optional[str] = None
    location_id: Optional[str] = None
    notes: Optional[str] = None


class StaffInviteIn(BaseModel):
    email: EmailStr
    full_name: Optional[str] = None
    role: str
    permissions: Optional[List[str]] = []


class ProgressPatch(BaseModel):
    step_id: Optional[str] = None
    status: Optional[str] = None
    current_step: Optional[str] = None
    data: Optional[Dict[str, Any]] = None


class CsvPreviewBody(BaseModel):
    kind: str
    csv_text: str
    retry_batch_id: Optional[str] = None


class CsvCommitBody(BaseModel):
    kind: str
    rows: List[Dict[str, Any]]
    reviewed: bool = False
    retry_batch_id: Optional[str] = None
    retry_indexes: Optional[List[int]] = None
    selected_indexes: Optional[List[StrictInt]] = None

    @field_validator("selected_indexes")
    @classmethod
    def explicit_selection_is_not_null(cls, value):
        if value is None:
            raise ValueError("Explicit row selection cannot be null.")
        return value


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _deep_merge(base: dict, patch: dict) -> dict:
    """Recursively merge patch into base. dict values are merged, others replaced."""
    out = dict(base or {})
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _parse_csv(text: str) -> List[Dict[str, str]]:
    import csv
    import io
    reader = csv.DictReader(io.StringIO(text.strip()))
    return [{normalize_header(k): (v or "").strip() for k, v in row.items() if k is not None}
            for row in reader]


def build_router(*, db, get_current_user, require_setup_role, roles: List[str],
                  list_collection, clean, new_id) -> APIRouter:
    from core.quick_add_commands import QuickAddRoute  # receipts for its Quick Add create route(s)
    router = APIRouter(tags=["onboarding"], route_class=QuickAddRoute)

    # ---------- Wizard state ----------

    @router.get("/onboarding/steps")
    async def get_steps():
        return {"steps": ONBOARDING_STEPS}

    index_state = {"done": False}

    async def _ensure_progress_index() -> None:
        """FF-05-R001: one progress record per person and barn; made once per process, never a failed read."""
        if index_state["done"]:
            return
        try:
            await db.onboarding_progress.create_index([("user_id", 1), ("barn_id", 1)], unique=True,
                                                      name="onboarding_progress_user_barn")
            index_state["done"] = True
        except OperationFailure:  # existing duplicate rows or another index's options: reads go on, loudly
            index_state["done"] = True
            logging.getLogger(__name__).error("onboarding progress (user_id, barn_id) unique index not created; "
                                              "duplicate progress rows need merging", exc_info=True)
        except (PyMongoError, AttributeError, TypeError):  # a passing failure, or a store with no indexes
            return

    def _progress_key(user) -> Dict[str, Any]:
        """FF-05-R001: one setup progress per person and barn, so setting up a second
        barn never shows or overwrites the first barn's steps."""
        return {"user_id": user["id"], "barn_id": resolve_barn_id(user)}

    async def _ensure_progress(user) -> dict:
        key = _progress_key(user)
        doc = await db.onboarding_progress.find_one(key, {"_id": 0})
        if not doc:
            # Kept from before progress was per barn: a record without a barn is this barn's.
            legacy = await db.onboarding_progress.find_one(
                {"user_id": user["id"], "$or": [{"barn_id": None}, {"barn_id": ""}, {"barn_id": {"$exists": False}}]},
                {"_id": 0, "user_id": 1})
            if legacy:
                try:
                    await db.onboarding_progress.update_one(
                        {"user_id": user["id"], "$or": [{"barn_id": None}, {"barn_id": ""}, {"barn_id": {"$exists": False}}]},
                        {"$set": {"barn_id": key["barn_id"]}})
                except DuplicateKeyError:  # a read alongside this one made the barn's record first
                    pass
                doc = await db.onboarding_progress.find_one(key, {"_id": 0})
        if doc:
            step_ids = [s["id"] for s in ONBOARDING_STEPS]
            existing_steps = doc.get("steps") or {}
            normalized_steps = {sid: existing_steps.get(sid, "pending") for sid in step_ids}
            if normalized_steps != existing_steps:
                current_step = doc.get("current_step")
                if current_step not in step_ids:
                    current_step = ONBOARDING_STEPS[0]["id"]
                await db.onboarding_progress.update_one(
                    key,
                    {"$set": {
                        "steps": normalized_steps,
                        "current_step": current_step,
                        "barn_id": doc.get("barn_id") or resolve_barn_id(user),
                        "updated_at": _iso(_now_utc()),
                    }},
                )
                doc["steps"] = normalized_steps
                doc["current_step"] = current_step
                doc["barn_id"] = doc.get("barn_id") or resolve_barn_id(user)
            return doc
        await _ensure_progress_index()
        fresh = {
            "steps": {s["id"]: "pending" for s in ONBOARDING_STEPS},
            "current_step": ONBOARDING_STEPS[0]["id"],
            "data": {},
            "completed": False,
            "created_at": _iso(_now_utc()),
            "updated_at": _iso(_now_utc()),
        }
        # One record per person and barn even when the page's first reads arrive together.
        try:
            await db.onboarding_progress.update_one(key, {"$setOnInsert": fresh}, upsert=True)
        except DuplicateKeyError:
            pass
        return await db.onboarding_progress.find_one(key, {"_id": 0}) or {**key, **fresh}

    async def _count_barn_docs(collection_name: str, barn_id: str) -> int:
        collection = getattr(db, collection_name)
        query = {"barn_id": barn_id}
        if collection_name == "inventory":
            query["archived_at"] = {"$exists": False}  # archived items are not set up stock
        try:
            return await collection.count_documents(query)
        except AttributeError:
            rows = await collection.find(query, {"_id": 0, "id": 1}).to_list(1000)
            return len(rows)

    def _actor_role(user) -> str:
        return (user.get("role") or "").strip().lower()

    def _require_readiness_view(user) -> None:
        if _actor_role(user) not in BN16B_SETUP_ACCESS_ROLES:
            raise HTTPException(
                status_code=403,
                detail="Setup readiness requires a facility setup role.",
            )

    def _require_completion_role(user) -> None:
        if _actor_role(user) not in BN16B_COMPLETION_ROLES:
            raise HTTPException(
                status_code=403,
                detail="Setup completion requires a facility admin or barn owner role.",
            )

    def _step_label(step_id: str) -> str:
        return (_STEP_BY_ID.get(step_id) or {}).get("label") or step_id

    def _step_payload(step_id: str, *, status: str, required: bool = False,
                      deferred: bool = False, reason: Optional[str] = None) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "id": step_id,
            "label": _step_label(step_id),
            "status": status,
            "required": required,
            "deferred": deferred,
        }
        if reason:
            out["reason"] = reason
        return out

    async def _build_readiness(user) -> Dict[str, Any]:
        progress = await _ensure_progress(user)
        barn_id = resolve_barn_id(user)
        actor_role = _actor_role(user)
        steps = progress.get("steps") or {}

        barn = await find_barn_doc(db, barn_id, {"_id": 0, "id": 1, "name": 1})
        # Invitations that set up the team: the barn's staff roles (never an owner, parent, rider or provider).
        from core.barn_scope import BARN_STAFF_ROLES
        staff_roles = sorted(BARN_STAFF_ROLES)
        counts = {
            "locations": await _count_barn_docs("locations", barn_id),
            "owners": await _count_barn_docs("owners", barn_id),
            "horses": await _count_barn_docs("horses", barn_id),
            "feed_templates": await _count_barn_docs("feed_templates", barn_id),
            "riders": await _count_barn_docs("riders", barn_id),
            "inventory": await _count_barn_docs("inventory", barn_id),
            # FF-05-R001: staff counts people who accepted their invitation; an invitation
            # still waiting is a pending approval, never completion.
            "staff": await db.invites.count_documents({"barn_id": barn_id, "status": "accepted",
                                                       "role": {"$in": staff_roles}}),
        }
        now_iso = _iso(_now_utc())
        pending_invites = [i for i in await db.invites.find(
            {"barn_id": barn_id, "status": "pending", "role": {"$in": staff_roles}},
            {"_id": 0, "id": 1, "email": 1, "role": 1, "created_at": 1, "expires_at": 1}).to_list(100)
            if not i.get("expires_at") or str(i["expires_at"]) > now_iso]   # an expired one waits on nobody
        pending_approvals = [{"kind": "staff_invite", "step_id": "staff", "id": i.get("id"), "email": i.get("email"),
                              "role": i.get("role"), "since": i.get("created_at"),
                              "reason": "Invited; counts once they accept."} for i in pending_invites]
        from core.horse_owner_needed import owner_needed as _owner_needed   # founder C66 (b), fenced read
        owner_needed = await _owner_needed(db, user)

        required_statuses = {
            "barn": "complete" if (barn and (barn.get("name") or "").strip()) else "blocked",
            "locations": "complete" if counts["locations"] > 0 else "blocked",
            "owners": "complete" if counts["owners"] > 0 else "blocked",
            "horses": "complete" if counts["horses"] > 0 else "blocked",
            "feed_templates": "complete" if counts["feed_templates"] > 0 else "blocked",
            "review": "complete" if steps.get("review") == "complete" else "blocked",
        }
        required_reasons = {
            "barn": "Barn profile needs a saved name.",
            "locations": "Add at least one location.",
            "owners": "Add at least one owner or client.",
            "horses": "Add at least one horse profile.",
            "feed_templates": "Add at least one feed template.",
            "review": "Mark Review & Launch complete after checking setup.",
        }

        blockers = []
        required_steps = []
        for step_id in BN16B_REQUIRED_STEP_IDS:
            status = required_statuses[step_id]
            reason = None if status == "complete" else required_reasons[step_id]
            payload = _step_payload(step_id, status=status, required=True, reason=reason)
            required_steps.append(payload)
            if status != "complete":
                blockers.append({
                    "step_id": step_id,
                    "label": _step_label(step_id),
                    "reason": reason,
                    "severity": "blocker",
                })

        optional_steps = []
        optional_reason = "Optional setup item; does not block setup completion."
        for step_id in BN16B_OPTIONAL_STEP_IDS:
            if step_id == "staff":  # FF-05-R001: staff is done when people accepted, whatever was saved before
                status = "complete" if counts["staff"] > 0 else "pending"
            else:
                status = "complete" if (steps.get(step_id) == "complete" or counts.get(step_id, 0) > 0) else "pending"
            optional_steps.append(_step_payload(step_id, status=status, reason=optional_reason))

        deferred_steps = [
            _step_payload(
                step_id,
                status="deferred",
                deferred=True,
                reason="Deferred until recurring schedule materialization is ready.",
            )
            for step_id in BN16B_DEFERRED_STEP_IDS
        ]

        from core import setup_step_assignments as assignments
        if assignments.enabled():   # FF-05-R010: readiness says who has each step
            holders = {row["step_id"]: row["assignee_name"] for row in (await assignments.current(db, barn_id))["assignments"]}
            for step in [*required_steps, *optional_steps]:
                if step["id"] in holders:
                    step["assigned_to"] = holders[step["id"]]
        required_completed = sum(1 for step in required_steps if step["status"] == "complete")
        can_finalize = actor_role in BN16B_COMPLETION_ROLES
        can_view = actor_role in BN16B_SETUP_ACCESS_ROLES
        return {
            "ok": True,
            "phase": "BN16B",
            # FF-05-R004: the checklist says when its counts were read.
            "generated_at": _iso(_now_utc()),
            "barn_id": barn_id,
            "user_id": user["id"],
            "actor_role": actor_role,
            "completion_scope": "barn",
            "can_view": can_view,
            "can_finalize": can_finalize,
            "can_complete": can_finalize and not blockers,
            "required_steps": required_steps,
            "optional_steps": optional_steps,
            "deferred_steps": deferred_steps,
            "blockers": blockers,
            "warnings": [],
            # FF-05-R001: waiting on someone else; shown apart, never counted as a completed step.
            "pending_approvals": pending_approvals,
            # Founder C66 (b): a horse with no owner (as a CSV import may leave it) is a to-do for management until
            # an owner is set. Read from the records, so any way of setting an owner clears it.
            "owner_needed": owner_needed,
            "progress": {
                "required_completed": required_completed,
                "required_total": len(BN16B_REQUIRED_STEP_IDS),
                "required_percent": round(100 * required_completed / len(BN16B_REQUIRED_STEP_IDS)),
            },
        }

    @router.get("/onboarding/progress")
    async def get_progress(user=Depends(get_current_user)):
        doc = await _ensure_progress(user)
        completed = sum(1 for v in doc.get("steps", {}).values() if v == "complete")
        doc["percent"] = round(100 * completed / len(ONBOARDING_STEPS))
        if _actor_role(user) in BN16B_SETUP_ACCESS_ROLES:
            # Founder C66 (b): the dashboard's setup card shows management the horses still without an owner.
            from core.horse_owner_needed import owner_needed as _owner_needed
            doc["owner_needed"] = await _owner_needed(db, user)
        return doc

    async def _derived_complete(user, step_id: str) -> bool:
        """Whether this step is complete from the barn's saved records (never from a client's say-so).
        Review is complete once every other required step is."""
        readiness = await _build_readiness(user)
        if step_id == "review":
            return all(s["status"] == "complete" for s in readiness["required_steps"] if s["id"] != "review")
        if step_id in ("riders", "inventory"):  # from records, not a status saved earlier
            return await _count_barn_docs(step_id, resolve_barn_id(user)) > 0
        steps = {s["id"]: s["status"] for s in readiness["required_steps"] + readiness["optional_steps"]}
        return step_id in PROGRESS_DERIVED_STEPS and steps.get(step_id) == "complete"

    @router.patch("/onboarding/progress")
    async def patch_progress(body: ProgressPatch, user=Depends(get_current_user)):
        # FF-05-R001: setup progress belongs to the barn's setup roles; each field is checked, and
        # "complete" is derived from saved records, not taken from the request.
        _require_readiness_view(user)
        doc = await _ensure_progress(user)
        key = _progress_key(user)
        update: Dict[str, Any] = {"updated_at": _iso(_now_utc())}
        if body.step_id is not None or body.status is not None:
            if body.step_id not in _STEP_BY_ID:
                raise HTTPException(422, "step_id must be one of the setup steps")
            if body.status not in PROGRESS_STATUSES:
                raise HTTPException(422, f"status must be one of {', '.join(PROGRESS_STATUSES)}")
            already = (doc.get("steps") or {}).get(body.step_id) == "complete"  # saving it again changes nothing
            if body.status == "complete" and not already and not await _derived_complete(user, body.step_id):
                raise HTTPException(409, {"code": "step_not_complete", "step_id": body.step_id,
                                          "message": "This step is complete only once its saved records are."})
            update[f"steps.{body.step_id}"] = body.status
        if body.current_step is not None:
            if body.current_step not in _STEP_BY_ID:
                raise HTTPException(422, "current_step must be one of the setup steps")
            update["current_step"] = body.current_step
        if body.data:
            step_now = body.current_step or body.step_id or doc.get("current_step")
            if set(body.data) - {step_now}:
                raise HTTPException(422, "data may carry only the current step's own fields")
            existing = doc.get("data", {}) or {}
            update["data"] = _deep_merge(existing, body.data)
        await db.onboarding_progress.update_one(key, {"$set": update})
        fresh = await db.onboarding_progress.find_one(key, {"_id": 0})
        completed_steps = sum(1 for v in fresh.get("steps", {}).values() if v == "complete")
        fresh["percent"] = round(100 * completed_steps / len(ONBOARDING_STEPS))
        return fresh

    def _assignments_open(user) -> str:
        """FF-05-R010 (founder C86): the barn's setup roles, behind the switch. An assignment adds no authority."""
        from core import setup_step_assignments as assignments
        if not assignments.enabled():
            raise HTTPException(404, "Not found")
        _require_readiness_view(user)
        return resolve_barn_id(user)

    @router.get("/onboarding/assignments")
    async def read_assignments(user=Depends(get_current_user)):
        from core import setup_step_assignments as assignments
        return await assignments.current(db, _assignments_open(user))

    @router.put("/onboarding/assignments/{step_id}")
    async def assign_step(step_id: str, body: StepAssignmentIn, request: Request, user=Depends(get_current_user)):
        from core import setup_step_assignments as assignments
        barn_id = _assignments_open(user)
        now = _iso(_now_utc())
        row = await assignments.assign(db, barn_id=barn_id, step_id=step_id, assignee_id=body.assignee_user_id, user=user, now=now)
        await audit.record(action="setup_step.assigned", user=user, request=request, barn_id=barn_id, resource_type="setup_step",
                           resource_id=step_id, outcome="success", status_code=200, _db=db,
                           metadata={"assignee_user_id": row["assignee_user_id"]})
        if row["assignee_user_id"] != user.get("id"):
            try:
                await assignments.tell_assignee(db, row, label=_step_label(step_id), now=now)
            except Exception:  # noqa: BLE001 - the assignment stands; the page shows it
                logging.getLogger(__name__).exception("setup step notice failed")
        return await assignments.current(db, barn_id)

    @router.delete("/onboarding/assignments/{step_id}")
    async def unassign_step(step_id: str, request: Request, user=Depends(get_current_user)):
        from core import setup_step_assignments as assignments
        barn_id = _assignments_open(user)
        if await assignments.unassign(db, barn_id=barn_id, step_id=step_id):   # nothing to clear is no event
            await audit.record(action="setup_step.unassigned", user=user, request=request, barn_id=barn_id, resource_type="setup_step",
                               resource_id=step_id, outcome="success", status_code=200, _db=db, metadata={})
        return await assignments.current(db, barn_id)

    @router.get("/onboarding/readiness")
    async def get_readiness(user=Depends(get_current_user)):
        _require_readiness_view(user)
        return await _build_readiness(user)

    @router.post("/onboarding/complete")
    async def complete_onboarding(user=Depends(get_current_user)):
        _require_completion_role(user)
        readiness = await _build_readiness(user)
        if readiness["blockers"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Setup is not ready to complete.",
                    "blockers": readiness["blockers"],
                    "progress": readiness["progress"],
                    "completion_scope": readiness["completion_scope"],
                },
            )
        await db.onboarding_progress.update_one(
            _progress_key(user),
            {"$set": {"completed": True, "completed_at": _iso(_now_utc())}},
        )
        return {"ok": True, "readiness": readiness}

    @router.post("/onboarding/reset")
    async def reset_onboarding(user=Depends(get_current_user)):
        _require_readiness_view(user)
        await db.onboarding_progress.update_one(
            _progress_key(user),
            {"$set": {
                "completed": False,
                "completed_at": None,
                "steps": {s["id"]: "pending" for s in ONBOARDING_STEPS},
                "current_step": ONBOARDING_STEPS[0]["id"],
                "updated_at": _iso(_now_utc()),
            }},
            upsert=True,
        )
        return {"ok": True}

    # ---------- Barn settings ----------

    paperwork_renewal.register(router, db, get_current_user)

    _BARN_PROFILE_DEFAULTS = {"name": "", "facility_type": "boarding", "disciplines": [], "address": "",
                              "timezone": "America/New_York", "contact_email": "", "contact_phone": "",
                              "logo_url": "", "banner_url": ""}

    async def _barn_profile(barn_id) -> Dict[str, Any]:
        doc = await find_barn_doc(db, barn_id) or {}
        out = {"id": barn_id, **_BARN_PROFILE_DEFAULTS}
        for field in (*BARN_PROFILE_FIELDS, "updated_at"):
            if field in doc:
                out[field] = doc[field]
        out["timezone_stored"] = bool(doc.get("timezone"))  # the zone above may only be the default, which nobody chose
        renewal_days = await paperwork_renewal.saved_days(db, barn_id)
        out["paperwork_renewal_days"] = renewal_days if renewal_days is not None else paperwork_renewal.DEFAULT_DAYS
        out["paperwork_renewal_stored"] = renewal_days is not None
        out["paperwork_renewal_enabled"] = paperwork_renewal.enabled()
        return out

    @router.get("/barn")
    async def get_barn(user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        # F-25-3: the facility profile only. The barn's one record also carries
        # its plan, Stripe Connect account and fee policy, which this route,
        # open to every barn member, must never return.
        return await _barn_profile(barn_id)

    @router.put("/barn")
    async def update_barn(body: BarnSettings, request: Request, user=Depends(get_current_user)):
        require_setup_role(user)
        barn_id = resolve_barn_id(user)
        if body.paperwork_renewal_days is not None:
            await require_paperwork_renewal(db, user)
            paperwork_renewal.require_enabled()
        if body.model_fields_set == {paperwork_renewal.INTERVAL_FIELD}:
            key = {"id": barn_id}
            snapshot = await db.barns.find_one(key, {paperwork_renewal.INTERVAL_FIELD: 1, paperwork_renewal.REVISION_FIELD: 1})
            paperwork_renewal.require_enabled()
            await commands.cas_fields(db.barns, key, snapshot, paperwork_renewal.renewal_fields(body.paperwork_renewal_days))
        else:
            await _save_barn_profile(body, barn_id)
        await audit.record(
            action="barn.settings.updated", user=user, request=request,
            resource_type="barn", resource_id=barn_id,
            metadata={"updated_fields": sorted(body.model_fields_set)},
        )
        return await _barn_profile(barn_id)

    async def _save_barn_profile(body: BarnSettings, barn_id: str):
        saves_renewal = body.paperwork_renewal_days is not None
        snapshot = None
        key = {"id": barn_id}
        if saves_renewal:
            # A profile save can migrate the legacy row. Read the canonical CAS
            # snapshot first so a concurrent migration or edit cannot be lost.
            snapshot = await db.barns.find_one(key, {
                field: 1 for field in (*BARN_PROFILE_FIELDS, "profile_in_barns", "updated_at",
                                       paperwork_renewal.INTERVAL_FIELD, paperwork_renewal.REVISION_FIELD)
            })
            doc = body.model_dump(exclude_unset=True, exclude={paperwork_renewal.INTERVAL_FIELD})
        else:
            doc = body.model_dump(exclude={"paperwork_renewal_days"})
        current = (await find_barn_doc(db, barn_id) or {}) if saves_renewal or not doc.get("timezone") else {}
        if saves_renewal and not current.get("profile_in_barns"):
            # Moving a legacy profile must carry over values the caller omitted.
            doc = {**{field: current[field] for field in BARN_PROFILE_FIELDS if field in current}, **doc}
        if not doc.get("timezone"):
            # Only a zone someone submitted is written. A stored one stays, carried across only if this save moves a legacy barn.
            doc.pop("timezone", None)
            if current.get("timezone") and not current.get("profile_in_barns"):
                doc["timezone"] = current["timezone"]
        from core.barn_clock import valid_hhmm, valid_timezone
        if doc.get("timezone") and not valid_timezone(doc["timezone"]):
            raise HTTPException(422, "timezone must be an IANA zone such as America/Chicago")
        quiet_changed = {"quiet_hours_enabled", "quiet_hours_start", "quiet_hours_end"} & body.model_fields_set
        quiet = {**current, **doc} if saves_renewal else doc
        if (quiet_changed or not saves_renewal) and quiet.get("quiet_hours_enabled"):
            if not (valid_hhmm(quiet.get("quiet_hours_start")) and valid_hhmm(quiet.get("quiet_hours_end"))):
                raise HTTPException(422, "Quiet hours need start and end as HH:MM")
            if quiet["quiet_hours_start"] == quiet["quiet_hours_end"]:
                raise HTTPException(422, "Quiet hours cannot start and end at the same time")
        doc["updated_at"] = _iso(_now_utc())
        if saves_renewal:
            paperwork_renewal.require_enabled()
            await commands.cas_fields(db.barns, key, snapshot, {
                **doc, **paperwork_renewal.renewal_fields(body.paperwork_renewal_days), "profile_in_barns": True,
            })
        else:
            doc["id"] = barn_id
            await write_barn_profile(db, barn_id, doc)

    # ---------- Locations ----------

    @router.get("/locations")
    async def list_locations(user=Depends(get_current_user)):
        return await list_collection("locations", barn_filter(user))

    @router.post("/locations")
    async def create_location(body: LocationIn, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        doc = body.model_dump()
        doc.update({"id": new_id(), "barn_id": resolve_barn_id(user), "created_at": _iso(_now_utc())})
        await db.locations.insert_one(doc)
        return clean(doc)

    @router.delete("/locations/{loc_id}")
    async def delete_location(loc_id: str, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        await db.locations.delete_one(barn_filter(user, {"id": loc_id}))
        return {"ok": True}

    # ---------- Feed templates ----------

    @router.get("/feed-templates")
    async def list_feed_templates(user=Depends(get_current_user)):
        return await list_collection("feed_templates", barn_filter(user))

    @router.post("/feed-templates")
    async def create_feed_template(body: FeedTemplateIn, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        refusal = feed_amount_refusal(body)
        if refusal:
            raise HTTPException(422, refusal)
        doc = body.model_dump()
        doc.update({"id": new_id(), "barn_id": resolve_barn_id(user), "created_at": _iso(_now_utc())})
        await db.feed_templates.insert_one(doc)
        return clean(doc)

    @router.delete("/feed-templates/{tid}")
    async def delete_feed_template(tid: str, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        from core import feed_schedule as fs
        # Hold before deleting: a meal a care instruction still uses must not
        # vanish underneath it (the retirement below would then refuse).
        await fs.require_meal_retirable(db, barn_id=resolve_barn_id(user), feed_template_id=tid)
        await db.feed_templates.delete_one(barn_filter(user, {"id": tid}))
        # F-35-6: every horse on this meal comes off it.
        retired = await fs.retire_meal(db, barn_id=resolve_barn_id(user), feed_template_id=tid)
        return {"ok": True, "retired_task_templates": retired}

    @router.put("/feed-templates/{tid}/amounts")
    async def add_feed_amounts(tid: str, body: FeedAmountsIn, request: Request, user=Depends(get_current_user)):
        """FF-05-R002-A2 (words approved 27 Dec, card Q29): Add Amount on a meal saved without one."""
        require_setup_role(user)  # as creating or deleting a meal: barn setup is management's
        refusal = feed_amount_refusal(body)
        if refusal:
            raise HTTPException(422, refusal)
        amounts = body.model_dump(exclude_none=True)
        if not amounts:
            raise HTTPException(422, "Review the required setup fields.")
        from core import feed_schedule as fs
        progress: Dict[str, Any] = {}
        finished = False
        try:
            result = await fs.add_meal_amounts(db, barn_id=resolve_barn_id(user), feed_template_id=tid,
                                               amounts=amounts, progress=progress)
            finished = True
        finally:
            # One row for every save that wrote anything, finished or stopped part way; a save again that finds
            # nothing left to do writes none. audit.record never raises, so a refusal is never hidden by it.
            if any(progress.values()):
                await audit.record(action="feed_template.amount_added", user=user, request=request,
                                   resource_type="feed_template", resource_id=tid,
                                   outcome="success" if finished else "failed",
                                   metadata={"fields": sorted(amounts), "amounts": dict(amounts), **progress,
                                             "finished": finished})
        return {**result, "feed_template": clean(result["feed_template"])}

    @router.put("/feed-templates/{tid}/amount-change")
    async def change_feed_amounts(tid: str, body: FeedAmountChangeIn, request: Request,
                                  user=Depends(get_current_user)):
        """G-174 (words approved 28 Dec, card Q56): Change Amount on a meal whose amount is set."""
        require_setup_role(user)  # as Add Amount: barn setup is management's
        refusal = changed_amount_refusal(body)
        if refusal:
            raise HTTPException(422, refusal)
        amounts = body.model_dump(exclude_none=True, exclude={"shown"})
        if not amounts:
            raise HTTPException(422, "Review the required setup fields.")
        from core import feed_schedule as fs
        shown = body.shown.model_dump(exclude_none=True)
        progress: Dict[str, Any] = {}
        finished = False
        try:
            result = await fs.change_meal_amounts(db, barn_id=resolve_barn_id(user), feed_template_id=tid,
                                                  amounts=amounts, shown=shown, actor_id=user.get("id"),
                                                  progress=progress)
            finished = True
        finally:
            # One row for every change that wrote anything, finished or stopped part way, with each old amount and
            # its new one; the meal's own history has the finished ones. audit.record never raises.
            if any(progress.values()):
                await audit.record(action="feed_template.amount_changed", user=user, request=request,
                                   resource_type="feed_template", resource_id=tid,
                                   outcome="success" if finished else "failed",
                                   metadata={"fields": sorted(amounts), "amounts": dict(amounts), **progress,
                                             "finished": finished})
        return {**result, "feed_template": clean(result["feed_template"])}

    # ---------- Inventory ----------

    @router.get("/inventory")
    async def list_inventory(user=Depends(get_current_user)):
        # Archived items keep their record and history but leave the list.
        items = await list_collection("inventory", barn_filter(user, {"archived_at": {"$exists": False}}))
        return [inventory_view_for(user, item) for item in items]

    @router.get("/inventory/capabilities")
    async def inventory_capabilities(user=Depends(get_current_user)):
        from core import facility_features, inventory_counts
        return inventory_counts.capabilities(facility_features.enabled(facility_features.INVENTORY_COUNTS))

    @router.post("/inventory/{iid}/count")
    async def record_inventory_count(iid: str, request: Request, body: Dict[str, Any], user=Depends(get_current_user)):
        from core import facility_features, inventory_counts
        if not facility_features.enabled(facility_features.INVENTORY_COUNTS):
            raise HTTPException(404, "Not found")
        require_setup_role(user)
        result = await inventory_counts.record_count(db, user, iid, body)
        if not result["replayed"]:
            await audit.record(action="inventory.counted", user=user, request=request, resource_type="inventory",
                               resource_id=iid, outcome="success", status_code=200,
                               metadata={"count_version": result["item"].get("count_version")}, _db=db)
        return result

    @router.post("/inventory")
    async def create_inventory(body: InventoryIn, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        doc = body.model_dump()
        doc.update({"id": new_id(), "barn_id": resolve_barn_id(user), "created_at": _iso(_now_utc())})
        from core.quick_add_commands import insert_record as insert_quick_record
        await insert_quick_record(db,"inventory",doc)
        return clean(doc)

    @router.delete("/inventory/{iid}")
    async def delete_inventory(iid: str, request: Request, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        # FF-24-R006: removal archives the item, so its record and history stay.
        now = _iso(_now_utc())
        result = await db.inventory.update_one(barn_filter(user, {"id": iid, "archived_at": {"$exists": False}}),
                                               {"$set": {"archived_at": now, "archived_by": user.get("id"), "updated_at": now}})
        if result.modified_count:
            await audit.record(action="inventory.archived", user=user, request=request, resource_type="inventory",
                               resource_id=iid, outcome="success", status_code=200, metadata={}, _db=db)
        return {"ok": True, "archived": bool(result.modified_count)}

    # ---------- Recurring Schedules ----------

    @router.get("/recurring-schedules")
    async def list_rs(user=Depends(get_current_user)):
        return await list_collection("recurring_schedules", barn_filter(user))

    @router.post("/recurring-schedules")
    async def create_rs(body: RecurringScheduleIn, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        doc = body.model_dump()
        doc.update({"id": new_id(), "barn_id": resolve_barn_id(user), "created_at": _iso(_now_utc())})
        await db.recurring_schedules.insert_one(doc)
        return clean(doc)

    @router.delete("/recurring-schedules/{sid}")
    async def delete_rs(sid: str, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        await db.recurring_schedules.delete_one(barn_filter(user, {"id": sid}))
        return {"ok": True}

    # ---------- Staff Invites (lightweight onboarding-side store) ----------

    @router.get("/staff-invites")
    async def list_invites(user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        return await list_collection("staff_invites", barn_filter(user))

    @router.post("/staff-invites")
    async def create_invite(body: StaffInviteIn, user=Depends(get_current_user)):
        require_setup_role(user)
        if body.role not in roles:
            raise HTTPException(400, "Invalid role")
        # One answer whatever the address: whether it already has an account is never said here (R1(b)). This store
        # sends no mail; the barn's own list is the only duplicate it refuses.
        if await db.staff_invites.find_one(barn_filter(user, {"email": body.email.lower()})):
            raise HTTPException(409, "Already invited")
        doc = body.model_dump()
        doc["email"] = doc["email"].lower()
        doc.update({"id": new_id(), "status": "pending",
                    "barn_id": resolve_barn_id(user),
                    "invited_by": user["full_name"],
                    "created_at": _iso(_now_utc())})
        await db.staff_invites.insert_one(doc)
        return clean(doc)

    @router.delete("/staff-invites/{sid}")
    async def delete_invite(sid: str, user=Depends(get_current_user)):
        require_setup_role(user)  # audit findings 16 and 23: barn setup is management's
        await db.staff_invites.delete_one(barn_filter(user, {"id": sid}))
        return {"ok": True}

    # ---------- CSV import ----------

    def _import_settings() -> Dict[str, Any]:
        from routes.invites import new_token_pair
        import os
        return {
            "roles": roles,
            "new_id": new_id,
            "new_token_hash": lambda: new_token_pair()[1],
            "invite_ttl_days": int(os.environ.get("INVITE_TTL_DAYS", "7")),
        }

    def _import_spec(kind: str):
        spec = RF3_ACTIVE_IMPORT_KINDS.get(kind)
        if spec is None:
            raise HTTPException(400, "Unsupported kind")
        return spec

    @router.get("/onboarding/csv-kinds")
    async def csv_kinds(user=Depends(get_current_user)):
        return {"kinds": import_kind_catalog()}

    @router.post("/onboarding/csv-preview")
    async def csv_preview(body: CsvPreviewBody, user=Depends(get_current_user)):
        kind = normalize_import_kind(body.kind)
        if kind in RF3_DEFERRED_IMPORT_KINDS:
            return {
                "rows": [],
                "duplicates": [],
                "count": 0,
                "kind": kind,
                "import_kind_status": "deferred",
                "review_required": True,
                "commit_allowed": False,
                "deferred_reason": RF3_DEFERRED_IMPORT_KINDS[kind],
            }
        spec = _import_spec(kind)
        if spec.setup_role_required:
            require_setup_role(user)
        # FF-05-R003: the preview reads this barn's records for the review, so it asks the same authority as the commit.
        await commands.require_action(db, user, "csv-" + kind)
        try:
            rows = _parse_csv(body.csv_text)
        except Exception as e:
            raise HTTPException(400, f"Invalid CSV: {e}")
        if not rows:
            return {
                "rows": [],
                "duplicates": [],
                "count": 0,
                "kind": kind,
                "import_kind_status": "active",
                "review_required": True,
                "commit_allowed": False,
                "review_summary": {"ready": 0, "warnings": 0, "holds": 0, "errors": 0},
                "row_reviews": [],
            }
        columns = list(rows[0].keys())  # the file's header, before a retry keeps only some rows
        retry_indexes = None
        source_indexes = list(range(len(rows)))
        if body.retry_batch_id:
            previous = await csv_receipts.completed_view(db, user, kind, body.retry_batch_id, spec.collection)
            if previous.get("cancelled_at"):
                raise HTTPException(409, "That import was cancelled. Start a new import for the rows you still need.")
            if len(rows) != previous["source_count"]:
                raise HTTPException(409, "Keep the original row order and count when correcting an import; only failed or untouched rows will be retried.")
            retry_indexes = [row["index"] for row in previous["rows"] if row["state"] in {"error", "not_started"}]
            rows = [rows[previous["source_indexes"][index]] for index in retry_indexes]
            source_indexes = [previous["source_indexes"][index] for index in retry_indexes]
        # Read-only: the context is lookups and duplicate keys; nothing is written here.
        ctx = await load_import_context(db, user, spec, rows, _import_settings())
        review = review_rows(spec, rows, ctx)
        barn_id = resolve_barn_id(user)
        barn = await find_barn_doc(db, barn_id, {"_id": 0, "id": 1, "name": 1}) or {}
        return {
            "rows": rows,
            "count": len(rows),
            "kind": kind,
            "label": spec.label,
            "columns": list(spec.template),
            "note": spec.note,
            "import_kind_status": "active",
            "review_required": True,
            "source_version": commands.version({"kind": kind, "rows": rows}),
            "retry_batch_id": body.retry_batch_id, "retry_indexes": retry_indexes,
            "source_indexes": source_indexes,
            "dry_run": dry_run_statement(spec, columns, {"id": barn_id, "name": barn.get("name")}),
            **review,
        }

    @router.post("/onboarding/csv-commit")
    async def csv_commit(body: CsvCommitBody, request: Request, user=Depends(get_current_user)):
        kind = normalize_import_kind(body.kind)
        if kind in RF3_DEFERRED_IMPORT_KINDS:
            raise HTTPException(409, {
                "message": "This import type is deferred.",
                "kind": kind,
                "deferred_reason": RF3_DEFERRED_IMPORT_KINDS[kind],
            })
        spec = _import_spec(kind)
        if spec.setup_role_required:
            require_setup_role(user)
        if not body.reviewed:
            raise HTTPException(409, {
                "message": "CSV import must be previewed and reviewed before commit.",
                "kind": kind,
                "review_required": True,
            })
        # Every row is rebuilt against a fresh context, so a record that
        # appeared between preview and commit is skipped as a duplicate, a
        # rider that turns out to be a minor is held, and an error row is
        # never written.
        rows = [normalize_row(r) for r in body.rows]
        ctx = await load_import_context(db, user, spec, rows, _import_settings())
        await commands.require_action(db, user, "csv-" + kind)
        result = await csv_receipts.run(db, user, kind, rows, spec, ctx,
            retry_batch_id=body.retry_batch_id, retry_indexes=body.retry_indexes, selected_indexes=body.selected_indexes)
        created, skipped, held, errors = (result[key] for key in ("created", "skipped", "held", "errors"))
        await audit.record(
            action="onboarding.csv_imported", user=user, request=request,
            resource_type="csv_import", resource_id=kind,
            metadata={"kind": kind, "created": created, "skipped": skipped, "held": held, "errors": errors},
        )
        return {
            "batch_id": result["batch_id"],
            "pending": result["pending"], "not_started": result["not_started"],
            "cancelled": result.get("cancelled", 0), **({"cancelled_at": result["cancelled_at"]} if result.get("cancelled_at") else {}),
            "created": created,
            "skipped": skipped,
            "held": held,
            "errors": errors,
            "reviewed": True,
            "review_required": True,
            "kind": kind,
        }

    @router.get("/onboarding/csv-results/{kind}/{batch_id}")
    async def csv_results(kind: str, batch_id: str, response: Response, user=Depends(get_current_user)):
        kind = normalize_import_kind(kind)
        await commands.require_action(db, user, "csv-" + kind)
        response.headers["Cache-Control"] = "no-store"
        return await csv_receipts.view(db, user, kind, batch_id, _import_spec(kind).collection)

    @router.post("/onboarding/csv-results/{kind}/{batch_id}/cancel")
    async def csv_cancel(kind: str, batch_id: str, request: Request, response: Response, user=Depends(get_current_user)):
        """FF-05-R012: cancel the rest of this import. Untouched rows are never started; saved rows keep receipts."""
        kind = normalize_import_kind(kind)
        spec = _import_spec(kind)
        if spec.setup_role_required:
            require_setup_role(user)
        await commands.require_action(db, user, "csv-" + kind)
        response.headers["Cache-Control"] = "no-store"
        result = await csv_receipts.cancel(db, user, kind, batch_id, spec.collection)
        await audit.record(
            action="onboarding.csv_import_cancelled", user=user, request=request,
            resource_type="csv_import", resource_id=kind,
            metadata={"kind": kind, "cancelled": result.get("cancelled", 0), "created": result.get("created", 0)},
        )
        return result

    @router.get("/onboarding/csv-command-results/{kind}/{request_id}")
    async def csv_command_results(kind: str, request_id: str, response: Response, user=Depends(get_current_user)):
        kind = normalize_import_kind(kind)
        await commands.require_action(db, user, "csv-" + kind)
        claim = await db[commands.COLLECTION].find_one(commands.scope(user, "csv-" + kind, request_id))
        if not claim or not claim.get("csv_batch_id"): raise HTTPException(404, "Import row results are not yet available.")
        response.headers["Cache-Control"] = "no-store"
        result = await csv_receipts.view(db, user, kind, claim["csv_batch_id"], _import_spec(kind).collection)
        if result.get("selected_indexes") != claim.get("csv_selected_indexes"):
            raise HTTPException(409, "This request does not match the existing import selections. Keep its outcome held.")
        return result

    @router.get("/onboarding/csv-template")
    async def csv_template(kind: str):
        kind = normalize_import_kind(kind)
        if kind in RF3_DEFERRED_IMPORT_KINDS:
            raise HTTPException(409, {
                "message": "This import template is deferred.",
                "kind": kind,
                "deferred_reason": RF3_DEFERRED_IMPORT_KINDS[kind],
            })
        spec = RF3_ACTIVE_IMPORT_KINDS.get(kind)
        if spec is None:
            raise HTTPException(400, "Unknown template")
        return {"text": ",".join(spec.template) + "\n", "filename": f"equinesync_{kind}_template.csv",
                "columns": list(spec.template), "note": spec.note}

    # Protected setup saves are separate explicit commands. Legacy endpoints
    # keep their behavior; these commands never retry a partial effect.
    async def barn_snapshot(user):
        barn_id = resolve_barn_id(user)
        current = await db.barns.find_one({"id": barn_id})
        legacy = await db.barn.find_one({"id": barn_id}) if not (current or {}).get("profile_in_barns") else None
        combined = {**(legacy or {}), **(current or {})}
        if legacy:
            for field in BARN_PROFILE_FIELDS:
                if legacy.get(field) not in (None, "", [], {}): combined[field] = legacy[field]
        data = {"id": barn_id, **_BARN_PROFILE_DEFAULTS}
        data.update({field: combined[field] for field in BARN_PROFILE_FIELDS if field in combined})
        data["timezone_stored"] = bool(combined.get("timezone"))  # the form may suggest a zone only when none was ever saved
        return current, data

    async def barn_source(user):
        return (await barn_snapshot(user))[1]

    @router.get("/onboarding/sources/barn")
    async def get_barn_source(response: Response, user=Depends(get_current_user)):
        await commands.require_action(db, user, "barn")
        response.headers["Cache-Control"] = "no-store"
        data = await barn_source(user)
        return {"data": data, "source_version": commands.version(data)}

    async def check_barn(body, user, source_version):
        require_setup_role(user)
        if commands.version(await barn_source(user)) != source_version:
            raise HTTPException(409, "The facility profile changed. Review its current version before saving.")
        from core.barn_clock import valid_timezone
        if body.timezone and not valid_timezone(body.timezone):
            raise HTTPException(422, "timezone must be an IANA zone such as America/Chicago")

    async def save_barn(body, request, user, source_version):
        barn_id = resolve_barn_id(user)
        current, source = await barn_snapshot(user)
        if commands.version(source) != source_version:
            raise HTTPException(409, "The facility profile changed while saving.")
        # Preserve quiet hours, banner and subscription/provider settings. Only
        # fields actually submitted by this editor change.
        fields = {field: source[field] for field in BARN_PROFILE_FIELDS if field in source}
        fields.update(body.model_dump(exclude_unset=True))
        if "timezone" not in body.model_fields_set or not body.timezone:
            # Only a zone someone submitted is written: not a blank, and not the default the source read back. A stored zone
            # stays, and is carried across: this save moves a legacy barn's profile, and its zone with it.
            if source["timezone_stored"]:
                fields["timezone"] = source["timezone"]
            else:
                fields.pop("timezone", None)
        fields.update({"id": barn_id, "profile_in_barns": True, "updated_at": _iso(_now_utc())})
        await commands.cas_fields(db.barns, {"id": barn_id}, current, fields)
        await audit.record(action="barn.settings.updated", user=user, request=request, resource_type="barn", resource_id=barn_id,
                           metadata={"updated_fields": sorted(body.model_fields_set)})
        return {"id": barn_id, "source_version": commands.version(await barn_source(user))}

    commands.register_command(router, db=db, get_current_user=get_current_user, action="barn", model=BarnSettings,
                              execute=save_barn, preflight=check_barn,
                              data_fields={"name", "facility_type", "disciplines", "address", "timezone", "contact_email", "contact_phone", "logo_url"})
    for action, model, callback in (("locations", LocationIn, create_location),
                                    ("inventory", InventoryIn, create_inventory)):
        commands.register_command(router, db=db, get_current_user=get_current_user, action=action, model=model,
                                  execute=commands.legacy_execute(callback))

    async def check_feed_template(body, user, source_version):
        # A preflight replaces the command's own check that a create starts from the empty editor, so it keeps it.
        if source_version != "new":
            raise HTTPException(409, "This create requires the current empty editor.")
        refusal = feed_amount_refusal(body)
        if refusal:   # refused before the command claims a receipt, so the editor keeps the form and can correct it
            raise HTTPException(422, refusal)

    commands.register_command(router, db=db, get_current_user=get_current_user, action="feed_templates",
                              model=FeedTemplateIn, execute=commands.legacy_execute(create_feed_template),
                              preflight=check_feed_template)

    def csv_preflight(expected_kind):
        async def check(body, user, source_version):
            if normalize_import_kind(body.kind) != expected_kind or not body.reviewed:
                raise HTTPException(409, "Preview and review this import before committing.")
            if source_version != commands.version({"kind": expected_kind, "rows": body.rows}):
                raise HTTPException(409, "The reviewed import changed. Preview it again before committing.")
            spec = _import_spec(expected_kind)
            if spec.setup_role_required: require_setup_role(user)
            if body.retry_batch_id and not await csv_receipts.acknowledgement_ready(db, user, expected_kind, body.retry_batch_id):
                raise HTTPException(409, "The original import is still being recorded. Check its receipt before retrying any rows.")
            # Refused before the command claims a receipt, so a cancelled import never leaves a request held.
            if body.retry_batch_id and await csv_receipts.is_cancelled(db, user, expected_kind, body.retry_batch_id):
                raise HTTPException(409, "That import was cancelled. Start a new import for the rows you still need.")
            indexes = csv_receipts.selected_rows(body.rows, body.selected_indexes)
            if indexes is not None:
                batch_id = csv_receipts.batch_identity(user, expected_kind, body.rows, body.retry_batch_id, body.retry_indexes, indexes)
                # An exact existing batch is receipt-only, even if its successful
                # row is now a duplicate or has since been edited by the user.
                existing = await db[csv_receipts.BATCHES].find_one({"_id": batch_id, **csv_receipts.scope(user, expected_kind)})
                if existing:
                    csv_receipts.require_same_selection(existing, indexes)
                else:
                    ctx = await load_import_context(db, user, spec, body.rows, _import_settings())
                    csv_receipts.require_ready_selection(spec, body.rows, ctx, indexes)
        return check

    async def csv_reconcile(row, user):
        kind = row["action"][4:]
        if not await csv_receipts.acknowledgement_ready(db, user, kind, row["csv_batch_id"]):
            return None
        try: result = await csv_receipts.view(db, user, kind, row["csv_batch_id"], _import_spec(kind).collection)
        except HTTPException as error:
            if error.status_code == 404: return None
            raise
        # A concurrent command with another selection can lose this file's
        # batch claim. Its receipt must not acknowledge the winner's effects.
        if result.get("selected_indexes") != row.get("csv_selected_indexes"):
            return None
        # The command outcome is the durable partial batch. Individual pending
        # rows remain ineligible for retry; this never repeats an effect.
        return result

    def csv_claim(body, user):
        indexes = csv_receipts.selected_rows(body.rows, body.selected_indexes)
        return {"csv_batch_id": csv_receipts.batch_identity(user, normalize_import_kind(body.kind), body.rows, body.retry_batch_id, body.retry_indexes, indexes),
                **({"csv_selected_indexes": indexes} if indexes is not None else {})}

    # #1780: a delegate's reach the store couldn't check is raised while csv_commit builds its context, before any row
    # is written, so it releases the claim rather than holding the request (core/lesson_reach.out_of_reach).
    from core.delegation import ReachUnchecked
    for kind in RF3_ACTIVE_IMPORT_KINDS:
        commands.register_command(router, db=db, get_current_user=get_current_user, action="csv-" + kind, model=CsvCommitBody,
                                  execute=commands.legacy_execute(csv_commit, with_request=True), preflight=csv_preflight(kind), reconcile=csv_reconcile, claim_metadata=csv_claim,
                                  refused_before_write=(ReachUnchecked,))

    return router
