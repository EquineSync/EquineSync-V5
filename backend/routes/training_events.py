"""Training events, templates and entries (FF-17-R001/R002/R005). See core/training_events.py.

Every route except ``capabilities`` answers 404 unless ``TRAINING_FEATURES``
names ``events``, so an environment without the switch shows nothing new.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import training_events as te


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-events"])

    def _on() -> None:
        if not training_features.enabled(training_features.EVENTS):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="training_event",
                           resource_id=resource_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/training-events/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = training_features.enabled(training_features.EVENTS)
        return te.capabilities(on, results=training_features.enabled(training_features.RESULTS),
                               acts_for=await te.riders_acted_for(db, user) if on else None)

    @router.get("/training-event-templates")
    async def list_templates(user=Depends(get_current_user)):
        _on()
        return {"items": await te.list_templates(db, user)}

    @router.post("/training-event-templates")
    async def create_template(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        template = await te.create_template(db, user, body)
        await _audit("training_event_template.created", user, request, template["id"], {"version": template["version"]})
        return template

    @router.patch("/training-event-templates/{template_id}")
    async def update_template(template_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        template = await te.update_template(db, user, template_id, body)
        await _audit("training_event_template.updated", user, request, template_id, {"version": template["version"]})
        return template

    @router.post("/training-events/{event_id}/template")
    async def template_from_event(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        template = await te.template_from_event(db, user, event_id, body)
        await _audit("training_event_template.copied", user, request, template["id"], {"source_event_id": event_id})
        return template

    @router.get("/training-events")
    async def list_events(user=Depends(get_current_user)):
        _on()
        return {"items": await te.list_events(db, user)}

    @router.post("/training-events")
    async def create_event(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.create_event(db, user, body)
        await _audit("training_event.created", user, request, event["id"], {"origin": event.get("origin")})
        return event

    @router.post("/training-events/interest")
    async def season_interest(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await te.season_interest(db, user, body)
        await _audit("training_event.season_interest", user, request, str(body.get("rider_id")),
                     {"outcomes": [r["outcome"] for r in result["results"]]})
        return result

    @router.get("/training-events/{event_id}")
    async def get_event(event_id: str, user=Depends(get_current_user)):
        _on()
        return await te.get_event(db, user, event_id)

    @router.patch("/training-events/{event_id}")
    async def update_event(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.update_event(db, user, event_id, body)
        await _audit("training_event.updated", user, request, event_id, {"version": event["version"]})
        return event

    @router.post("/training-events/{event_id}/status")
    async def set_status(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.set_event_status(db, user, event_id, body)
        await _audit("training_event.status", user, request, event_id, {"status": event["status"], "version": event["version"]})
        return event

    @router.post("/training-events/{event_id}/entries")
    async def create_entry(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.create_entry(db, user, event_id, body)
        await _audit("training_event.entry_created", user, request, event_id, {"intent": body.get("intent")})
        return event

    @router.post("/training-events/{event_id}/entry-requests")
    async def request_entry(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.request_entry(db, user, event_id, body)
        await _audit("training_event.entry_requested", user, request, event_id, {"division_id": body.get("division_id")})
        return event

    @router.post("/training-events/{event_id}/entries/{entry_id}/guardian-review")
    async def guardian_review(event_id: str, entry_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.guardian_review(db, user, event_id, entry_id, body)
        await _audit("training_event.entry_guardian_review", user, request, event_id,
                     {"entry_id": entry_id, "decision": body.get("decision")})
        return event

    @router.get("/training-events/{event_id}/withdrawal-preview")
    async def withdrawal_preview(event_id: str, entry_id: Optional[str] = None, user=Depends(get_current_user)):
        _on()
        return await te.withdrawal_preview(db, user, event_id, entry_id)

    @router.post("/training-events/{event_id}/cancel")
    async def cancel_with_withdrawals(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.cancel_with_withdrawals(db, user, event_id, body)
        await _audit("training_event.cancelled_with_withdrawals", user, request, event_id,
                     {"version": event["version"], "withdrawn_count": len(event["withdrawn"]),
                      "withdrawn_entry_ids": [row["entry_id"] for row in event["withdrawn"]]})
        return event

    @router.get("/training-events/{event_id}/documents")
    async def documents(event_id: str, user=Depends(get_current_user)):
        _on()
        return await te.documents_view(db, user, event_id)

    @router.post("/training-events/{event_id}/entries/{entry_id}/documents/{requirement_key}/accept")
    async def accept_document(event_id: str, entry_id: str, requirement_key: str, request: Request,
                              body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await te.accept_document(db, user, event_id, entry_id, requirement_key, body)
        await _audit("training_event.document_accepted", user, request, event_id,
                     {"entry_id": entry_id, "requirement": requirement_key, "document_id": body.get("document_id")})
        return result

    @router.post("/training-events/{event_id}/entries/{entry_id}/admit")
    async def admit(event_id: str, entry_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.admit_entry(db, user, event_id, entry_id, body)
        await _audit("training_event.entry_admitted", user, request, event_id, {"entry_id": entry_id})
        return event

    @router.post("/training-events/{event_id}/entries/{entry_id}/withdraw")
    async def withdraw(event_id: str, entry_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.withdraw_entry(db, user, event_id, entry_id, body)
        await _audit("training_event.entry_withdrawn", user, request, event_id, {"entry_id": entry_id})
        return event

    @router.post("/training-events/{event_id}/entries/{entry_id}/confirmation")
    async def confirmation(event_id: str, entry_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        event = await te.record_confirmation(db, user, event_id, entry_id, body)
        await _audit("training_event.entry_confirmation", user, request, event_id,
                     {"entry_id": entry_id, "state": body.get("state")})
        return event

    # FF-17-R003: source-grounded ride times.
    from core import training_event_ride_times as ride_times

    @router.post("/training-events/{event_id}/ride-time-imports")
    async def create_ride_time_import(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await ride_times.create_import(db, user, event_id, body)
        await _audit("training_event.ride_times_imported", user, request, event_id,
                     {"import_id": view["id"], "source_version": view["source_version"], "counts": view["counts"]})
        return view

    @router.get("/training-events/{event_id}/ride-time-imports/{import_id}")
    async def get_ride_time_import(event_id: str, import_id: str, user=Depends(get_current_user)):
        _on()
        return await ride_times.import_view(db, user, event_id, import_id)

    @router.post("/training-events/{event_id}/ride-time-imports/{import_id}/apply")
    async def apply_ride_time_import(event_id: str, import_id: str, request: Request, body: Dict[str, Any] = Body(...),
                                     user=Depends(get_current_user)):
        _on()
        view = await ride_times.apply_import(db, user, event_id, import_id, body)
        await _audit("training_event.ride_times_applied", user, request, event_id,
                     {"import_id": import_id, "rows": view["applied_rows"]})
        return view

    return router
