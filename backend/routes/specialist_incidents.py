"""Specialist incident reports (FF-41-R005). See core/specialist_incidents.py.

Mounted only when ``CARE_SPECIALIST_INCIDENTS_ENABLED`` is true. Staff with
incident evidence rights record observations and performed moves; incident
leads (``incident:resolve``) enter qualified instructions, plan moves and
record the regulatory handoff.
"""
# No ``from __future__ import annotations``: the bound endpoints below take
# their body model from a closure, which FastAPI must see as a real class.
from fastapi import APIRouter, Depends, HTTPException, Request

from core import audit
from core import specialist_incidents as si
from core.permissions import require as require_capability
from core.horse_scope import fenced_horse_ids
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["specialist-incidents"])

    def _allow(user, capability):
        if is_provider_user(user):
            raise HTTPException(403, "Specialist incident reports are the barn's")
        require_capability(user, capability)

    async def _readable_incident(user, incident_id, fenced):
        """FD-27, as the incident routes read it: never an incident about a horse whose owner removed the person."""
        query = {"id": incident_id, "barn_id": resolve_barn_id(user), **({"horse_id": {"$nin": fenced}} if fenced else {})}
        return await db.incidents.find_one(query, {"_id": 0, "id": 1})

    async def _report(user, rid):
        report = await db[si.COLLECTION].find_one({"_id": rid, "barn_id": resolve_barn_id(user)})
        if report is None:
            raise HTTPException(404, "Specialist report not found")
        # FD-27, by id too. Every horse a report covers is one of its affected horses (instructions and moves are
        # refused for any other), so a fenced one there, or a fenced incident, is the same 404.
        fenced = await fenced_horse_ids(db, user)
        if fenced and (set(report.get("affected_horse_ids") or []) & set(fenced)
                       or not await _readable_incident(user, report.get("incident_id"), fenced)):
            raise HTTPException(404, "Specialist report not found")
        return report

    async def _audit(request, user, action, result):
        if not result["replayed"]:
            row = result["report"]
            await audit.record(action=action, user=user, barn_id=row["barn_id"], request=request,
                               resource_type="specialist_incident_report", resource_id=row["id"],
                               metadata={"incident_id": row["incident_id"], "kind": row["kind"],
                                         "version": row["version"]}, _db=db)
        return result

    @router.post("/specialist-incidents")
    async def create(body: si.ReportIn, request: Request, user=Depends(get_current_user)):
        _allow(user, "incident:evidence")
        barn_id = resolve_barn_id(user)
        fenced = await fenced_horse_ids(db, user)
        incident = await _readable_incident(user, body.incident_id, fenced)
        if incident is None:
            raise HTTPException(404, "Incident not found")
        if set(body.affected_horse_ids) & set(fenced):  # FD-27: as a horse not in this barn, replay included
            raise HTTPException(404, "An affected horse was not found in this barn")
        result = await si.create_report(db, user=user, barn_id=barn_id, incident=incident, body=body)
        return await _audit(request, user, "incident.specialist_report.created", result)

    @router.get("/specialist-incidents/{report_id}")
    async def read(report_id: str, user=Depends(get_current_user)):
        _allow(user, "incident:evidence")
        return si.project(await _report(user, report_id))

    @router.get("/incidents/{incident_id}/specialist-reports")
    async def list_for_incident(incident_id: str, user=Depends(get_current_user)):
        _allow(user, "incident:evidence")
        fenced = await fenced_horse_ids(db, user)  # FD-27: nothing on a fenced incident, or naming a fenced horse
        if fenced and not await _readable_incident(user, incident_id, fenced):
            return []
        rows = await db[si.COLLECTION].find(
            {"barn_id": resolve_barn_id(user), "incident_id": incident_id,
             **({"affected_horse_ids": {"$nin": fenced}} if fenced else {})}).sort("created_at", 1).to_list(50)
        return [si.project(row) for row in rows]

    def _bind(path, model, capability, handler, action):
        async def endpoint(report_id: str, body: model, request: Request, user=Depends(get_current_user)):
            _allow(user, capability)
            result = await handler(db, user=user, report=await _report(user, report_id), body=body)
            return await _audit(request, user, action, result)
        endpoint.__name__ = "specialist_" + path.replace("-", "_")
        router.add_api_route("/specialist-incidents/{report_id}/" + path, endpoint, methods=["POST"])

    _bind("observations", si.ObservationIn, "incident:evidence", si.add_observation,
          "incident.specialist_report.observation")
    _bind("performed-moves", si.PerformedMoveIn, "incident:evidence", si.record_move,
          "incident.specialist_report.move_recorded")
    _bind("instructions", si.InstructionIn, "incident:resolve", si.add_instruction,
          "incident.specialist_report.instruction")
    _bind("planned-moves", si.PlannedMoveIn, "incident:resolve", si.plan_move,
          "incident.specialist_report.move_planned")
    _bind("handoff", si.HandoffIn, "incident:resolve", si.set_handoff,
          "incident.specialist_report.handoff")
    return router
