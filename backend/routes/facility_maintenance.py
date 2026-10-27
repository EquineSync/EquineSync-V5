"""Facility maintenance (FF-20). See core/facility_maintenance.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``maintenance``, so an environment without the switch shows nothing new.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, facility_features
from core import facility_maintenance as fm


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["facility-maintenance"])
    root = "/facility-maintenance"

    def _on() -> bool:
        return facility_features.enabled(facility_features.MAINTENANCE)

    def _require_on() -> None:
        if not _on():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_type: str, resource_id: str,
                     metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type=resource_type,
                           resource_id=resource_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return fm.capabilities(_on(), user)

    @router.get(f"{root}/targets")
    async def targets(user=Depends(get_current_user)):
        _require_on()
        return await fm.targets(db, user)

    @router.get(f"{root}/people")
    async def people(user=Depends(get_current_user)):
        _require_on()
        return await fm.people(db, user)

    @router.get(f"{root}/issues")
    async def list_issues(scope: str = "open", user=Depends(get_current_user)):
        _require_on()
        return await fm.list_issues(db, user, scope=scope)

    @router.post(f"{root}/issues")
    async def report_issue(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        result = await fm.report_issue(db, user, body)
        if not result["replayed"]:
            await _audit("facility_maintenance.reported", user, request, "facility_maintenance_issue",
                         result["receipt"]["issue_id"], {"target_kind": result["issue"]["target"]["kind"],
                                                        "potential_hazard": result["issue"]["potential_hazard"]})
        return result

    @router.get(f"{root}/issues/{{issue_id}}")
    async def get_issue(issue_id: str, user=Depends(get_current_user)):
        _require_on()
        return await fm.get_issue(db, user, issue_id)

    @router.post(f"{root}/issues/{{issue_id}}/actions")
    async def act(issue_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        result = await fm.act(db, user, issue_id, body)
        if not result["replayed"]:
            await _audit("facility_maintenance." + str(body.get("action")), user, request, "facility_maintenance_issue",
                         issue_id, {"status": result["issue"]["status"], "version": result["issue"]["version"]})
        return result

    @router.post(f"{root}/issues/{{issue_id}}/notices/{{notice_id}}/retry")
    async def retry_notice(issue_id: str, notice_id: str, request: Request, user=Depends(get_current_user)):
        _require_on()
        result = await fm.retry_notice(db, user, issue_id, notice_id)
        if not result["replayed"]:
            await _audit("facility_maintenance.notice_retried", user, request, "facility_maintenance_issue",
                         issue_id, {"notice_id": notice_id})
        return result

    @router.get(f"{root}/contacts")
    async def facility_contacts(user=Depends(get_current_user)):
        """FF-18-R007: who a utility failure reaches (named, or the default owner, then a manager)."""
        _require_on()
        if not fm.utility_enabled() or not fm.is_worker(user):
            raise HTTPException(404, "Not found")
        from core.tenancy import resolve_barn_id
        return await fm.facility_contacts(db, resolve_barn_id(user))

    @router.put(f"{root}/contacts")
    async def set_facility_contacts(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        if not fm.utility_enabled():
            raise HTTPException(404, "Not found")
        contacts = await fm.set_facility_contacts(db, user, body)
        from core.tenancy import resolve_barn_id
        await _audit("facility_maintenance.contacts_set", user, request, "facility_contacts", resolve_barn_id(user),
                     {"version": contacts["version"], "primary": (contacts.get("primary") or {}).get("user_id"),
                      "backup": (contacts.get("backup") or {}).get("user_id")})
        return contacts

    @router.get(f"{root}/teams")
    async def list_teams(user=Depends(get_current_user)):
        _require_on()
        return await fm.list_teams(db, user)

    @router.post(f"{root}/teams")
    async def create_team(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        team = await fm.create_team(db, user, body)
        if not team["replayed"]:
            await _audit("facility_maintenance.team_created", user, request, "facility_maintenance_team", team["id"], {})
        return team

    @router.patch(f"{root}/teams/{{team_id}}")
    async def update_team(team_id: str, request: Request, body: Dict[str, Any] = Body(...),
                          user=Depends(get_current_user)):
        _require_on()
        team = await fm.update_team(db, user, team_id, body)
        await _audit("facility_maintenance.team_updated", user, request, "facility_maintenance_team", team_id,
                     {"version": team["version"], "archived": team["archived"]})
        return team

    @router.put(f"{root}/responsibilities")
    async def set_responsibility(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        rule = await fm.set_responsibility(db, user, body)
        await _audit("facility_maintenance.responsibility_set", user, request, "facility_maintenance_responsibility",
                     f"{rule['target_kind']}:{rule['target_id']}", {"team_id": rule["team_id"]})
        return rule

    @router.get(f"{root}/visits")
    async def list_visits(user=Depends(get_current_user)):
        _require_on()
        return await fm.list_visits(db, user)

    @router.post(f"{root}/visits")
    async def create_visit(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        visit = await fm.create_visit(db, user, body)
        if not visit["replayed"]:
            await _audit("facility_maintenance.visit_created", user, request, "facility_maintenance_visit", visit["id"],
                         {"issue_count": len(visit["issue_ids"])})
        return visit

    @router.post(f"{root}/visits/{{visit_id}}/complete")
    async def complete_visit(visit_id: str, request: Request, body: Dict[str, Any] = Body(...),
                             user=Depends(get_current_user)):
        _require_on()
        result = await fm.complete_visit(db, user, visit_id, body)
        if not result["replayed"]:
            await _audit("facility_maintenance.visit_" + result["visit"]["status"], user, request,
                         "facility_maintenance_visit", visit_id, {"still_open": len(result["still_open"])})
        return result

    return router
