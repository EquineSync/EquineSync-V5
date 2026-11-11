"""The horse owner's grants to a trainer (C72, slice a). See core/trainer_authority.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES`` names ``trainer_authority``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import trainer_authority as ta
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["trainer-authority"])
    root = "/trainer-authority"

    def _require_on() -> None:
        if not ta.enabled():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, row: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, barn_id=resolve_barn_id(user),
                           resource_type="trainer_horse_grant", resource_id=row["id"], outcome="success", status_code=200,
                           metadata={"horse_id": row["horse_id"], "trainer_user_id": row["trainer_user_id"],
                                     "kind": row["kind"]}, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = ta.enabled()
        from core import turnout_approvals
        requests_on = turnout_approvals.enabled()
        return {"enabled": on, "kinds": [{"kind": k, "label": v} for k, v in ta.KINDS.items()] if on else [],
                "turnout_requests": requests_on,
                # Whether this person may give a new horse a stall or turnout group (the add-horse forms ask).
                "sets_location": (not requests_on)
                or await turnout_approvals.sets_location_directly(db, user, resolve_barn_id(user)),
                # Whether the add-horse form asks this person the standing care authority question (C73).
                "chooses_authority": requests_on
                and await turnout_approvals.chooses_authority_at_creation(db, user, resolve_barn_id(user))}

    @router.get(f"{root}/horses/{{horse_id}}/grants")
    async def list_grants(horse_id: str, user=Depends(get_current_user)):
        _require_on()
        return {"grants": await ta.list_grants(db, resolve_barn_id(user), user, horse_id)}

    @router.post(f"{root}/horses/{{horse_id}}/grants")
    async def grant(horse_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ta.grant(db, resolve_barn_id(user), user, horse_id, body)
        if not row.get("replayed"):
            await _audit("trainer_authority.granted", user, request, row)
        return row

    @router.post(f"{root}/grants/{{grant_id}}/revoke")
    async def revoke(grant_id: str, request: Request, user=Depends(get_current_user)):
        _require_on()
        row = await ta.revoke(db, resolve_barn_id(user), user, grant_id)
        if not row.get("replayed"):
            await _audit("trainer_authority.revoked", user, request, row)
        return row

    # --- C72 slice c: a trainer's clients (G2) ----------------------------------------------------------
    from core import trainer_clients as tc

    async def _audit_link(action: str, user, request: Request, row: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, barn_id=resolve_barn_id(user),
                           resource_type="trainer_client_link", resource_id=row["id"], outcome="success", status_code=200,
                           metadata={"trainer_user_id": row["trainer_user_id"], "client_user_id": row["client_user_id"],
                                     "state": row["state"]}, _db=db)

    @router.get(f"{root}/clients")
    async def my_clients(user=Depends(get_current_user)):
        _require_on()
        return {"links": await tc.list_mine(db, resolve_barn_id(user), user)}

    @router.get(f"{root}/clients/candidates")
    async def client_candidates(user=Depends(get_current_user)):
        _require_on()
        return {"candidates": await tc.candidates(db, resolve_barn_id(user), user)}

    @router.post(f"{root}/clients")
    async def invite_client(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tc.invite(db, resolve_barn_id(user), user, body)
        if not row.get("replayed"):
            await _audit_link("trainer_client.invited", user, request, row)
        return row

    @router.post(f"{root}/clients/{{link_id}}/{{action}}")
    async def answer_client(link_id: str, action: str, request: Request, body: Dict[str, Any] = Body(...),
                            user=Depends(get_current_user)):
        _require_on()
        step = {"accept": tc.accept, "decline": tc.decline, "withdraw": tc.withdraw, "end": tc.end}.get(action)
        if not step:
            raise HTTPException(404, "Not found")
        row = await step(db, resolve_barn_id(user), user, link_id, body)
        await _audit_link(f"trainer_client.{row['state']}", user, request, row)
        return row

    # --- C72 slice b: the owner's standing care authority and turnout requests ---------------------
    from core import turnout_approvals as tap

    def _require_approvals() -> None:
        if not tap.enabled():
            raise HTTPException(404, "Not found")

    async def _audit_ids(action: str, user, request: Request, resource_type: str, resource_id: str, **meta) -> None:
        await audit.record(action=action, user=user, request=request, barn_id=resolve_barn_id(user),
                           resource_type=resource_type, resource_id=resource_id, outcome="success", status_code=200,
                           metadata=meta, _db=db)

    @router.get(f"{root}/horses/{{horse_id}}/facility-care")
    async def facility_care(horse_id: str, user=Depends(get_current_user)):
        _require_approvals()
        return await tap.authority_view(db, resolve_barn_id(user), user, horse_id)

    @router.put(f"{root}/horses/{{horse_id}}/facility-care")
    async def set_facility_care(horse_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_approvals()
        out = await tap.set_authority(db, resolve_barn_id(user), user, horse_id, body)
        await _audit_ids("turnout.facility_authority_set", user, request, "horse", out["horse_id"], granted=out["granted"])
        return out

    @router.get(f"{root}/horses/{{horse_id}}/turnout-requests")
    async def turnout_requests(horse_id: str, user=Depends(get_current_user)):
        _require_approvals()
        return {"requests": await tap.list_for_horse(db, resolve_barn_id(user), user, horse_id)}

    @router.get(f"{root}/horses/{{horse_id}}/turnout")
    async def horse_turnout(horse_id: str, user=Depends(get_current_user)):
        _require_approvals()
        return await tap.horse_panel(db, resolve_barn_id(user), user, horse_id)

    @router.get(f"{root}/turnout-requests")
    async def turnout_inbox(user=Depends(get_current_user)):
        _require_approvals()
        return await tap.inbox(db, resolve_barn_id(user), user)

    @router.post(f"{root}/horses/{{horse_id}}/turnout-requests")
    async def request_turnout(horse_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_approvals()
        out = await tap.create(db, resolve_barn_id(user), user, horse_id, body)
        if not out.get("replayed"):
            await _audit_ids("turnout.request_created", user, request, "turnout_change_request", out["id"],
                             horse_id=out["horse_id"], field=out["field"])
        return out

    @router.post(f"{root}/turnout-requests/{{request_id}}/decide")
    async def decide_turnout(request_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_approvals()
        out = await tap.decide(db, resolve_barn_id(user), user, request_id, body)
        await _audit_ids(f"turnout.request_{out['state']}", user, request, "turnout_change_request", out["id"],
                         horse_id=out["horse_id"], field=out["field"])
        return out

    @router.post(f"{root}/turnout-requests/{{request_id}}/withdraw")
    async def withdraw_turnout(request_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_approvals()
        out = await tap.withdraw(db, resolve_barn_id(user), user, request_id, body)
        await _audit_ids("turnout.request_withdrawn", user, request, "turnout_change_request", out["id"],
                         horse_id=out["horse_id"], field=out["field"])
        return out

    return router
