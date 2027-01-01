"""routes/provider_care_reminders.py — care schedules and reminders under the
provider's name (FD-2026-09-28-38 item 4). See core/provider_care_reminders.py.

Provider side (gated by the ``care_reminders`` capability):
  GET    /service-provider/care-schedules
  POST   /service-provider/care-schedules            {horse_id, kind, label?, interval_days, last_service_date?, remind_days_before?}
  PATCH  /service-provider/care-schedules/{id}       {label?, interval_days?, last_service_date?, remind_days_before?, active?}
  POST   /service-provider/care-schedules/{id}/serviced   {on?}   the visit happened; next due moves on
  DELETE /service-provider/care-schedules/{id}

Owner side:
  GET    /me/care-reminders                          schedules on the owner's horses
  POST   /me/care-reminders/{id}/mute  |  /unmute

Operator:
  POST   /admin/care-reminders/run                   the daily pass, on demand (platform billing/ops roles)
"""
from __future__ import annotations

import logging
import os
from datetime import date
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core.audit_route import AuditedRoute, remember_user
from core import provider_care_reminders as pcr
from core.minor_communication import resolve_delivery_recipients
from core import platform_authority
from core import privileged_session
from core.logging_config import mark_platform_gated
from core.permissions import has_platform_role
from core.provider_access import is_provider_user, require_provider_horse_access
from core.provider_entitlements import require_provider_capability
from core.provider_kyc import notify_inbox
from mailer import send as mailer_send

logger = logging.getLogger("equinesync.provider_care_reminders")


class ScheduleIn(BaseModel):
    horse_id: str
    kind: Literal["farrier", "vaccine", "dental", "deworming", "bodywork", "other"]
    label: Optional[str] = Field(None, max_length=80)
    interval_days: int = Field(..., ge=pcr.MIN_INTERVAL_DAYS, le=pcr.MAX_INTERVAL_DAYS)
    last_service_date: Optional[str] = None
    remind_days_before: int = Field(pcr.DEFAULT_REMIND_DAYS_BEFORE, ge=0, le=60)


class SchedulePatch(BaseModel):
    label: Optional[str] = Field(None, max_length=80)
    interval_days: Optional[int] = Field(None, ge=pcr.MIN_INTERVAL_DAYS, le=pcr.MAX_INTERVAL_DAYS)
    last_service_date: Optional[str] = None
    remind_days_before: Optional[int] = Field(None, ge=0, le=60)
    active: Optional[bool] = None


class ServicedIn(BaseModel):
    on: Optional[str] = None


def _day(value: Optional[str], field: str) -> Optional[date]:
    if value is None:
        return None
    parsed = pcr.parse_day(value)
    if parsed is None:
        raise HTTPException(422, f"{field} must be a date like 2026-10-14.")
    return parsed


def build_router(*, db, get_current_user) -> APIRouter:
    # P01-E (D-08, F-06-4): 403s leave an awaited permission.denied row.
    get_current_user = remember_user(get_current_user)
    router = APIRouter(tags=["provider-care-reminders"], route_class=AuditedRoute)

    async def _gate(user, request: Request, resource_id: Optional[str] = None):
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        await require_provider_capability(db, user, pcr.CAPABILITY, request=request,
                                          resource_type="provider_care_schedule", resource_id=resource_id)

    async def _deliver(schedule: Dict[str, Any], stage: str, text: Dict[str, str]) -> None:
        """Inbox row for each owner, then email through the minor-safety
        chokepoint under the provider's name."""
        now = pcr.now_utc()
        owner_ids = list(schedule.get("owner_user_ids") or [])
        if not owner_ids:
            horse = await db.horses.find_one({"id": schedule.get("horse_id")}, {"_id": 0})
            owner_ids = pcr.owner_user_ids(horse or {})
        for owner_id in owner_ids:
            await notify_inbox(
                db, owner_id, event_type=f"care_reminder.{stage}", category="care_reminders",
                title=text["title"], summary=text["summary"], resource_id=schedule["id"], now=now,
            )
        if not owner_ids:
            return
        try:
            provider = await db.users.find_one({"id": schedule.get("provider_user_id")}, {"_id": 0, "id": 1, "barn_id": 1, "role": 1, "email": 1}) or {}
            resolved = await resolve_delivery_recipients(
                db, channel="email", recipient_user_ids=owner_ids,
                source={"kind": "care_reminder", "id": schedule["id"]}, template=None, actor_user=provider or None,
            )
            base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
            for d in resolved.get("deliveries") or []:
                owner = await db.users.find_one({"id": d.get("user_id")}, {"_id": 0, "full_name": 1}) or {}
                sent = await mailer_send(
                    d["address"], text["title"], template="provider_care_reminder",
                    variables={"provider_name": schedule.get("provider_name") or "Your provider", "title": text["title"],
                               "summary": text["summary"], "owner_name": owner.get("full_name") or "there",
                               "portal_url": f"{base_url}/owner-portal"},
                )
                if isinstance(sent, dict) and sent.get("status") == "error":
                    # FF-29-R007 (lead, Q7): a template that fails to render is answered, no longer raised, so each
                    # mail that did not go is logged here, a provider refusal included. Ids only: no address, no name.
                    logger.warning("care reminder mail failed schedule=%s recipient=%s reason=%s",
                                   schedule.get("id"), d.get("user_id"), sent.get("reason") or "send_failed")
        except Exception:  # the inbox row is the record; mail never blocks the pass
            logger.exception("care reminder mail failed schedule=%s", schedule.get("id"))

    # ---------------- provider side ----------------

    @router.get("/service-provider/care-schedules")
    async def list_schedules(request: Request, user=Depends(get_current_user)):
        await _gate(user, request)
        rows = await db[pcr.COLLECTION].find({"provider_user_id": user["id"]}, {"_id": 0}).sort([("next_due_date", 1)]).to_list(length=500)
        return rows

    @router.post("/service-provider/care-schedules")
    async def create_schedule(body: ScheduleIn, request: Request, user=Depends(get_current_user)):
        await _gate(user, request)
        horse = await require_provider_horse_access(db, user, body.horse_id)
        last_service = _day(body.last_service_date, "last_service_date")
        dup = await db[pcr.COLLECTION].find_one({"provider_user_id": user["id"], "horse_id": body.horse_id, "kind": body.kind, "active": True}, {"_id": 0, "id": 1})
        if dup:
            raise HTTPException(409, f"You already keep a {pcr.KIND_LABEL[body.kind]} schedule for this horse.")
        row = pcr.new_schedule(provider=user, horse=horse, kind=body.kind, label=body.label, interval_days=body.interval_days,
                               last_service_date=last_service,
                               remind_days_before=body.remind_days_before, now=pcr.now_utc())
        from core.provider_editor_commands import stamp
        stamp(row)
        await db[pcr.COLLECTION].insert_one(dict(row))
        await audit.record(action="provider_care_schedule.created", user=user, request=request,
                           resource_type="provider_care_schedule", resource_id=row["id"],
                           metadata={"horse_id": body.horse_id, "kind": body.kind, "interval_days": body.interval_days, "next_due_date": row["next_due_date"]})
        return row

    async def _own_schedule(user, schedule_id: str) -> Dict[str, Any]:
        row = await db[pcr.COLLECTION].find_one({"id": schedule_id, "provider_user_id": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Schedule not found")
        return row

    @router.patch("/service-provider/care-schedules/{schedule_id}")
    async def patch_schedule(schedule_id: str, body: SchedulePatch, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, schedule_id)
        row = await _own_schedule(user, schedule_id)
        updates: Dict[str, Any] = {}
        if body.label is not None:
            updates["label"] = body.label.strip()[:80] or row["label"]
        if body.interval_days is not None:
            updates["interval_days"] = body.interval_days
        if body.last_service_date is not None:
            updates["last_service_date"] = _day(body.last_service_date, "last_service_date").isoformat()
        if body.active is not None:
            updates["active"] = body.active
        if body.remind_days_before is not None:
            updates["remind_days_before"] = body.remind_days_before
        last = pcr.parse_day(updates.get("last_service_date", row.get("last_service_date")))
        interval = updates.get("interval_days", row["interval_days"])
        nd = pcr.compute_next_due(last, interval)
        updates["next_due_date"] = nd.isoformat() if nd else None
        updates["updated_at"] = pcr.iso(pcr.now_utc())
        await db[pcr.COLLECTION].update_one({"id": schedule_id}, {"$set": updates})
        await audit.record(action="provider_care_schedule.updated", user=user, request=request,
                           resource_type="provider_care_schedule", resource_id=schedule_id, metadata={k: v for k, v in updates.items() if k != "updated_at"})
        return {**row, **updates}

    @router.post("/service-provider/care-schedules/{schedule_id}/serviced")
    async def schedule_serviced(schedule_id: str, body: ServicedIn, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, schedule_id)
        row = await _own_schedule(user, schedule_id)
        on = _day(body.on, "on") or pcr.now_utc().date()
        updates = pcr.mark_serviced(row, on)
        updates["updated_at"] = pcr.iso(pcr.now_utc())
        await db[pcr.COLLECTION].update_one({"id": schedule_id}, {"$set": updates})
        await audit.record(action="provider_care_schedule.serviced", user=user, request=request,
                           resource_type="provider_care_schedule", resource_id=schedule_id, metadata={"on": on.isoformat(), "next_due_date": updates["next_due_date"]})
        return {**row, **updates}

    @router.delete("/service-provider/care-schedules/{schedule_id}")
    async def delete_schedule(schedule_id: str, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, schedule_id)
        await _own_schedule(user, schedule_id)
        ts = pcr.iso(pcr.now_utc())
        await db[pcr.COLLECTION].update_one({"id": schedule_id}, {"$set": {"active": False, "deleted_at": ts, "updated_at": ts}})
        await audit.record(action="provider_care_schedule.deleted", user=user, request=request,
                           resource_type="provider_care_schedule", resource_id=schedule_id)
        return {"ok": True}

    # ---------------- owner side ----------------

    @router.get("/me/care-reminders")
    async def my_reminders(user=Depends(get_current_user)):
        rows = await db[pcr.COLLECTION].find({"owner_user_ids": user["id"], "active": True}, {"_id": 0}).sort([("next_due_date", 1)]).to_list(length=200)
        return {"schedules": [{k: v for k, v in r.items() if k != "reminders_sent"} for r in rows]}

    async def _owner_schedule(user, schedule_id: str) -> Dict[str, Any]:
        row = await db[pcr.COLLECTION].find_one({"id": schedule_id, "owner_user_ids": user["id"]}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Reminder not found")
        return row

    @router.post("/me/care-reminders/{schedule_id}/mute")
    async def mute(schedule_id: str, request: Request, user=Depends(get_current_user)):
        await _owner_schedule(user, schedule_id)
        await db[pcr.COLLECTION].update_one({"id": schedule_id}, {"$set": {"muted_by_owner": True, "updated_at": pcr.iso(pcr.now_utc())}})
        await audit.record(action="provider_care_schedule.muted", user=user, request=request, resource_type="provider_care_schedule", resource_id=schedule_id)
        return {"ok": True, "muted_by_owner": True}

    @router.post("/me/care-reminders/{schedule_id}/unmute")
    async def unmute(schedule_id: str, request: Request, user=Depends(get_current_user)):
        await _owner_schedule(user, schedule_id)
        await db[pcr.COLLECTION].update_one({"id": schedule_id}, {"$set": {"muted_by_owner": False, "updated_at": pcr.iso(pcr.now_utc())}})
        await audit.record(action="provider_care_schedule.unmuted", user=user, request=request, resource_type="provider_care_schedule", resource_id=schedule_id)
        return {"ok": True, "muted_by_owner": False}

    # ---------------- operator ----------------

    @router.post("/admin/care-reminders/run")
    async def run_now(request: Request, user=Depends(get_current_user)):
        # FF-42-R001 H3: today's set while IDENTITY_FEATURES=platform_role_matrix is off (ops_admin is no platform
        # role and never matches); SA PA while it is on.
        if not has_platform_role(user, *platform_authority.roles(
                "POST /api/admin/care-reminders/run", ("super_admin", "platform_admin", "billing_admin", "ops_admin"))):
            raise HTTPException(403, "Platform authority required.")
        mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
        privileged_session.enforce_step_up(user)  # P01-D (D-03): messaging action, step-up
        privileged_session.touch_activity(user)
        # P01-E (D-08): messaging. Intent before the pass; outcome carries the counts.
        async with audit.required_action(
            action="admin.care_reminders.run", user=user, request=request,
            resource_type="provider_care_schedule", resource_id="pass", metadata={},
        ) as act:
            act.external_started()
            result = await pcr.run_reminder_pass(db, deliver=_deliver)
            act.note(**(result if isinstance(result, dict) else {}))
        return {**result, **act.summary()}

    router.deliver = _deliver  # for the lifespan loop
    from core.provider_editor_commands import register_create
    register_create(router,db,get_current_user,"provider_reminder_editor",ScheduleIn,create_schedule)
    return router


async def run_daily_pass(db) -> Dict[str, int]:
    """Entry point for the lifespan loop: builds a throwaway router to reuse
    its delivery closure, then runs the pass."""
    r = build_router(db=db, get_current_user=lambda: None)
    return await pcr.run_reminder_pass(db, deliver=r.deliver)
