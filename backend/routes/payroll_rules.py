"""Per-barn pay rules (FF-22-R003). See core/payroll_rules.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``payroll_rules``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import payroll_rules as pr
from core.permissions import require_permission
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["payroll-rules"])
    root = "/payroll-rules"

    def _require_on() -> None:
        if not pr.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = pr.enabled()
        return {"enabled": on, "can_set": on and pr._role(user) in pr.MANAGERS,
                "unavailable": dict(pr.UNAVAILABLE) if on else {}}

    @router.get(root)
    async def get_rules(user=Depends(get_current_user)):
        _require_on()
        require_permission(user, "staff:read")
        barn_id = resolve_barn_id(user)
        return pr.view(await pr.rules_for(db, barn_id), await pr.barn_today(db, barn_id))

    @router.put(root)
    async def put_rules(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        rules = await pr.set_rules(db, user, resolve_barn_id(user), body)
        await audit.record(action="payroll_rules.changed", user=user, request=request, resource_type="payroll_rules",
                           resource_id=resolve_barn_id(user), outcome="success", status_code=200,
                           metadata={"version": rules["version"], "scheduled": rules["scheduled"][-1:] or None,
                                     **{k: rules[k] for k in pr.RULE_FIELDS}}, _db=db)
        return rules

    @router.post(f"{root}/summary")
    async def summary(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """Read-only: regular and overtime hours per person per workweek (same audience as the payroll export)."""
        _require_on()
        require_permission(user, "staff:read")
        result = await pr.summary(db, user, resolve_barn_id(user), body)
        await audit.record(action="payroll_rules.summary_requested", user=user, request=request, resource_type="payroll_rules",
                           resource_id=resolve_barn_id(user), outcome="success", status_code=200,
                           metadata={**result["period"], "rules_version": result["rules"]["version"],
                                     "staff_user_id": body.get("staff_user_id"),
                                     "weeks": len(result["weeks"])}, _db=db)
        return result

    return router
