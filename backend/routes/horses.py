"""routes/horses.py — core horse-profile CRUD.

Extracted from routes/care.py (Phase 3C). Horse-profile create/read/update/list
only. Behavior is identical to the previous care.py handlers (pure lift-and-shift;
no new validation or permission logic).

Intentional exception: ``GET /api/horses/{horse_id}/timeline`` remains in
``task_engine.py`` because it is a task-event projection/aggregation, not
horse-profile CRUD.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.account_route_context import account_barn_filter
from core import limited_trial
from core.permissions import require, require_capability
from core.provider_access import grant_horse_filter, is_provider_user, provider_grants, redact_for_grants
from core.horse_scope import account_horse_read_filter, horse_read_filter
from core.tenancy import barn_filter, stamp_barn


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


class HorseIn(BaseModel):
    name: str
    barn_name: Optional[str] = None
    breed: Optional[str] = None
    age: Optional[int] = None
    color: Optional[str] = None
    height_hands: Optional[float] = None
    discipline: Optional[str] = None
    owner_id: Optional[str] = None
    rider_id: Optional[str] = None
    trainer_id: Optional[str] = None
    stall: Optional[str] = None
    photo_url: Optional[str] = None
    allergies: Optional[List[str]] = []
    emergency_notes: Optional[str] = None
    insurance: Optional[str] = None
    wellness_score: Optional[int] = 85
    status: Optional[str] = "active"
    training_goals: Optional[str] = None
    feed_plan: Optional[str] = None
    turnout_group: Optional[str] = None
    behavior_flags: Optional[List[str]] = []


class HorsePassportIn(BaseModel):
    passport_number: Optional[str] = None
    registry_name: Optional[str] = None
    microchip_number: Optional[str] = None
    issued_by: Optional[str] = None
    document_url: Optional[str] = None
    notes: Optional[str] = None


class HorseCorrectionIn(BaseModel):
    reason: str
    updates: Dict[str, Any] = Field(default_factory=dict)
    evidence_url: Optional[str] = None


class HorseMergeIn(BaseModel):
    source_horse_id: str
    reason: str


class HorseTransferIn(BaseModel):
    to_owner_id: str
    reason: str
    effective_date: Optional[str] = None
    transfer_status: Optional[str] = "pending"


_HORSE_MANAGER_ROLES = frozenset({"admin", "barn_owner", "barn_manager"})
_HORSE_EDIT_FIELDS = frozenset({
    "name", "barn_name", "breed", "age", "color", "height_hands", "discipline", "stall", "photo_url",
    "allergies", "emergency_notes", "insurance", "training_goals", "feed_plan", "turnout_group", "behavior_flags",
})
_HORSE_MANAGER_FIELDS = frozenset({"trainer_id", "rider_id", "status", "wellness_score"})


def build_router(*, db, get_current_user, list_collection, clean, new_id, require_active_facility=None) -> APIRouter:
    router = APIRouter(tags=["horses"])
    enforce_active_facility = require_active_facility or get_current_user

    async def _managed_horse(horse_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        require(user, "barn:manage")
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    async def _record_lifecycle_event(user: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
        event.update({
            "id": new_id(),
            "barn_id": user.get("barn_id") or "primary",
            "actor_user_id": user.get("id"),
            "created_at": _iso(_now_utc()),
        })
        await db.horse_lifecycle_events.insert_one(event)
        return event

    @router.get("/horses")
    async def list_horses(account_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            grants = await provider_grants(db, user)
            rows = await list_collection("horses", grant_horse_filter(grants))
            return [redact_for_grants(h, grants) for h in rows]  # FD-27 identity redactions
        # BN3C pilot: read scope can use selected account context; writes remain legacy-scoped.
        return await list_collection("horses", await account_horse_read_filter(db, user, account_id=account_id))

    @router.post("/horses")
    async def create_horse(body: HorseIn, user=Depends(get_current_user), _active=Depends(enforce_active_facility)):
        # FD-02 limited-trial enforcement: one horse while the window is open,
        # no owner writes after it closes until a plan is active.
        await limited_trial.require_horse_capacity(db, user)
        doc = body.model_dump()
        if limited_trial.is_limited_trial_account(user) and not doc.get("owner_id"):
            doc["owner_id"] = user["id"]  # the trial account is the owner it counts against
        doc.update({"id": new_id(), "created_at": _iso(_now_utc())})
        # Phase 4B-1: stamp the caller's barn at write time.
        stamp_barn(user, doc)
        await db.horses.insert_one(doc)
        return clean(doc)

    @router.get("/horses/{horse_id}")
    async def get_horse(horse_id: str, account_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            grants = await provider_grants(db, user)
            h = await db.horses.find_one(grant_horse_filter(grants, horse_id), {"_id": 0})
            if not h:
                raise HTTPException(404, "Horse not found")
            return redact_for_grants(h, grants)  # FD-27 identity redactions
        # BN3C pilot: scope read by id + selected facility account; cross-account ids 404.
        h = await db.horses.find_one(await account_horse_read_filter(db, user, account_id=account_id, extra={"id": horse_id}), {"_id": 0})
        if not h:
            raise HTTPException(404, "Horse not found")
        return h

    @router.patch("/horses/{horse_id}")
    async def update_horse(horse_id: str, body: Dict[str, Any], user=Depends(get_current_user), _active=Depends(enforce_active_facility)):
        limited_trial.require_write_allowed(user)
        scope = horse_read_filter(user, {"id": horse_id})
        existing = await db.horses.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Horse not found")
        # Audit finding 1 (2 Oct 2026): this took a free-form body from any barn
        # member and wrote any field, owner_id included, so anyone could make
        # themselves a horse's owner. Now: the barn's managers, a trainer, or the
        # horse's own owner; a named set of descriptive fields; assignments for
        # managers only; ownership only through the transfer flow.
        role = user.get("role")
        is_manager = role in _HORSE_MANAGER_ROLES
        if not (is_manager or role == "trainer" or user.get("id") in (existing.get("owner_id"), existing.get("primary_owner_id"))):
            raise HTTPException(403, "Only barn management, a trainer or the horse's owner can edit this horse")
        allowed = _HORSE_EDIT_FIELDS | (_HORSE_MANAGER_FIELDS if is_manager else frozenset())
        # Phase 4B-1 behaviour kept: barn_id and id are dropped silently, never written.
        updates = {k: v for k, v in body.items() if k not in ("barn_id", "id")}
        refused = sorted(k for k in updates if k not in allowed)
        if refused:
            raise HTTPException(422, f"These fields cannot be changed here: {', '.join(refused)}")
        if updates:
            await db.horses.update_one(scope, {"$set": updates})
        return await db.horses.find_one(scope, {"_id": 0})

    @router.post(
        "/horses/{horse_id}/passport",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def upsert_horse_passport(
        horse_id: str,
        body: HorsePassportIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        await _managed_horse(horse_id, user)
        now = _iso(_now_utc())
        passport = {
            **body.model_dump(),
            "horse_id": horse_id,
            "barn_id": user.get("barn_id") or "primary",
            "updated_at": now,
            "updated_by_user_id": user.get("id"),
            "lifecycle_state": "passport_recorded",
        }
        await db.horse_passports.update_one(
            barn_filter(user, {"horse_id": horse_id}),
            {"$set": passport, "$setOnInsert": {"id": new_id(), "created_at": now}},
            upsert=True,
        )
        await _record_lifecycle_event(user, {
            "horse_id": horse_id,
            "event_type": "horse.passport_recorded",
            "payload": passport,
        })
        return await db.horse_passports.find_one(barn_filter(user, {"horse_id": horse_id}), {"_id": 0})

    @router.post(
        "/horses/{horse_id}/corrections",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def create_horse_correction(
        horse_id: str,
        body: HorseCorrectionIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        horse = await _managed_horse(horse_id, user)
        blocked = {"id", "barn_id", "_id"}
        updates = {key: value for key, value in (body.updates or {}).items() if key not in blocked}
        if not (body.reason or "").strip():
            raise HTTPException(422, "A reason is required for a correction")
        correction = {
            "id": new_id(),
            "horse_id": horse_id,
            "barn_id": user.get("barn_id") or "primary",
            "reason": body.reason,
            "updates": updates,
            # G1 A13 (V5F-029, founder 20 Sep): the prior value stays in the
            # horse's history; a correction never erases what was recorded.
            "previous": {key: horse.get(key) for key in updates},
            "created_by_name": user.get("full_name"),
            "evidence_url": body.evidence_url,
            "status": "applied" if updates else "recorded",
            "created_at": _iso(_now_utc()),
            "created_by_user_id": user.get("id"),
        }
        await db.horse_corrections.insert_one(correction)
        if updates:
            await db.horses.update_one(horse_read_filter(user, {"id": horse_id}), {"$set": {**updates, "updated_at": correction["created_at"]}})
        await _record_lifecycle_event(user, {
            "horse_id": horse_id,
            "event_type": "horse.correction_applied" if updates else "horse.correction_recorded",
            "payload": correction,
        })
        return clean(correction)

    @router.post(
        "/horses/{horse_id}/merge",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def merge_horse(
        horse_id: str,
        body: HorseMergeIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        target = await _managed_horse(horse_id, user)
        if body.source_horse_id == horse_id:
            raise HTTPException(422, "Source and target horses must be different")
        if not (body.reason or "").strip():
            raise HTTPException(422, "A reason is required to reconcile duplicates")
        if target.get("lifecycle_state") == "merged":
            raise HTTPException(409, "This profile was itself merged into another horse")
        source = await db.horses.find_one(horse_read_filter(user, {"id": body.source_horse_id}), {"_id": 0})
        if not source:
            raise HTTPException(404, "Source horse not found")
        if source.get("lifecycle_state") == "merged":
            raise HTTPException(409, "That horse was already merged")
        now = _iso(_now_utc())
        merge = {
            "id": new_id(),
            "barn_id": user.get("barn_id") or "primary",
            "target_horse_id": target["id"],
            "source_horse_id": source["id"],
            "target_horse_name": target.get("name"),
            "source_horse_name": source.get("name"),
            "reason": body.reason,
            "created_by_name": user.get("full_name"),
            "status": "applied",
            "created_at": now,
            "created_by_user_id": user.get("id"),
        }
        await db.horse_merges.insert_one(merge)
        await db.horses.update_one(
            horse_read_filter(user, {"id": source["id"]}),
            {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": target["id"], "updated_at": now}},
        )
        await _record_lifecycle_event(user, {
            "horse_id": target["id"],
            "event_type": "horse.merge_applied",
            "payload": merge,
        })
        return clean(merge)

    IDENTITY_FIELDS = ("name", "breed", "color", "age", "height_hands", "microchip_number", "tattoo_number", "registry_numbers", "date_of_birth", "sex")

    @router.get(
        "/horses/{horse_id}/identity",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def read_horse_identity(horse_id: str, user=Depends(get_current_user)):
        """G1 A13 (V5F-028/029/030): the passport, the identity fields, the
        reasoned corrections with their prior values, the merges, and the
        duplicate candidates (same name or same microchip in the barn).
        The writes existed since Gate 6; nothing read them back."""
        horse = await _managed_horse(horse_id, user)
        scope = barn_filter(user)
        passport = await db.horse_passports.find_one(barn_filter(user, {"horse_id": horse_id}), {"_id": 0})
        corrections = await db.horse_corrections.find(barn_filter(user, {"horse_id": horse_id}), {"_id": 0}).sort("created_at", -1).to_list(200)
        merged_from = await db.horse_merges.find(barn_filter(user, {"target_horse_id": horse_id}), {"_id": 0}).sort("created_at", -1).to_list(200)
        merged_into = await db.horse_merges.find_one(barn_filter(user, {"source_horse_id": horse_id}), {"_id": 0})
        candidates = []
        if horse.get("lifecycle_state") != "merged":
            name = (horse.get("name") or "").strip().lower()
            chip = (horse.get("microchip_number") or "").strip()
            others = await db.horses.find(horse_read_filter(user, {"id": {"$ne": horse_id}}), {"_id": 0, "id": 1, "name": 1, "breed": 1, "color": 1, "microchip_number": 1, "lifecycle_state": 1, "created_at": 1}).to_list(2000)
            for other in others:
                if other.get("lifecycle_state") == "merged":
                    continue
                same_name = name and (other.get("name") or "").strip().lower() == name
                same_chip = chip and (other.get("microchip_number") or "").strip() == chip
                if same_name or same_chip:
                    candidates.append({**other, "match": "microchip" if same_chip else "name"})
        return {
            "horse": {"id": horse["id"], **{k: horse.get(k) for k in IDENTITY_FIELDS},
                      "lifecycle_state": horse.get("lifecycle_state"), "merged_into_horse_id": horse.get("merged_into_horse_id")},
            "identity_fields": list(IDENTITY_FIELDS),
            "passport": passport,
            "corrections": corrections,
            "merged_from": merged_from,
            "merged_into": merged_into,
            "duplicate_candidates": candidates,
            "barn_id": scope.get("barn_id"),
        }

    @router.post(
        "/horses/{horse_id}/transfer",
        dependencies=[Depends(require_capability("barn:manage", get_current_user))],
    )
    async def create_horse_transfer(
        horse_id: str,
        body: HorseTransferIn,
        user=Depends(get_current_user),
        _active=Depends(enforce_active_facility),
    ):
        await _managed_horse(horse_id, user)
        status = (body.transfer_status or "pending").strip().lower()
        if status not in {"pending", "approved", "completed"}:
            raise HTTPException(422, "Unsupported transfer status")
        now = _iso(_now_utc())
        transfer = {
            "id": new_id(),
            "horse_id": horse_id,
            "barn_id": user.get("barn_id") or "primary",
            "from_owner_id": (await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0, "owner_id": 1}) or {}).get("owner_id"),
            "to_owner_id": body.to_owner_id,
            "reason": body.reason,
            "effective_date": body.effective_date,
            "status": status,
            "created_at": now,
            "created_by_user_id": user.get("id"),
        }
        await db.horse_transfers.insert_one(transfer)
        horse_updates = {"transfer_state": status, "pending_owner_id": body.to_owner_id, "updated_at": now}
        if status == "completed":
            horse_updates.update({"owner_id": body.to_owner_id, "pending_owner_id": None})
        await db.horses.update_one(horse_read_filter(user, {"id": horse_id}), {"$set": horse_updates})
        await _record_lifecycle_event(user, {
            "horse_id": horse_id,
            "event_type": f"horse.transfer_{status}",
            "payload": transfer,
        })
        return clean(transfer)

    return router
