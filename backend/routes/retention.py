"""routes/retention.py — platform-admin surface for the retention job and
legal holds (core/retention.py, FD-2026-09-09-20).

Platform-tier authority, the same bar routes/admin_billing_actions.py sets:
this is EquineSync operating its own retention policy, not a barn-scoped
capability.

    GET  /admin/retention/policy               any platform role
    GET  /admin/retention/runs                 any platform role; SA PA AUD with the switch on (*)
    POST /admin/retention/run  {apply: false}  any platform role (dry run); SA PA with the switch on (*)
    POST /admin/retention/run  {apply: true}   super_admin, platform_admin; super_admin with the switch on (*)
    GET  /admin/retention/legal-holds          any platform role; SA PA SUP AUD with the switch on (*)
    POST /admin/retention/legal-holds          super_admin only
    POST /admin/retention/legal-holds/{id}/lift  super_admin only

(*) ``IDENTITY_FEATURES=platform_role_matrix`` (FF-42-R001 H1 and H2): the APG-01
matrix's roles, from ``core/platform_authority.py``.

The register's SLA table says a legal hold is "lifted only by the founder";
``super_admin`` is the founder's platform role, so lifting is that role
alone. A manual apply run is an explicit admin action and does not depend on
``RETENTION_JOB_APPLY``; that flag governs only the background loop.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import admin_action_claims as claims
from core import audit, platform_authority, privileged_session, retention
from core.audit_route import AuditedRoute, remember_user
from core.permissions import has_platform_role, require_platform_role

_APPLY_ROLES = ("super_admin", "platform_admin")
_RUN_KEY = "POST /api/admin/retention/run"
# Placing a legal hold is critical (APG-01 D02/D05 matrix row 67, accepted 18 Oct 2026, R-483-02: "Legal-hold placement
# super-admin only (PA SUP removed)"; the lead's ruling of 15 Nov from the I1 record). Reading holds stays wider.
_HOLD_PLACE_ROLES = ("super_admin",)
_HOLD_LIFT_ROLES = ("super_admin",)


class RunIn(BaseModel):
    apply: bool = False
    limit: Optional[int] = Field(default=None, ge=1, le=5000)


class RecoveryRunIn(RunIn):
    after: Optional[str] = Field(default=None, min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$")


# G7: the only figures a rewrap's audit outcome may carry: integer counters, never a key id, wrapped
# material or a record id.
_REWRAP_COUNTERS = ("rewrapped", "held", "already_current", "key_unavailable",
                    "changed_during_rotation", "policy_migration_required", "would_rewrap")


def _rewrap_counts(result: Dict[str, Any]) -> Dict[str, int]:
    counts = (result or {}).get("counts") or {}
    return {k: counts[k] for k in _REWRAP_COUNTERS if type(counts.get(k)) is int}


class HoldScopeIn(BaseModel):
    collection: Optional[str] = Field(default=None, max_length=120)
    record_id: Optional[str] = Field(default=None, max_length=120)
    user_id: Optional[str] = Field(default=None, max_length=120)
    barn_id: Optional[str] = Field(default=None, max_length=120)


class HoldIn(BaseModel):
    reference: str = Field(min_length=3, max_length=200)
    reason: str = Field(min_length=3, max_length=2000)
    scope: HoldScopeIn


class LiftIn(BaseModel):
    note: Optional[str] = Field(default=None, max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    # P01-E (D-08, F-06-4): 403s leave an awaited permission.denied row.
    get_current_user = remember_user(get_current_user)
    router = APIRouter(prefix="/admin/retention", tags=["admin-retention"], route_class=AuditedRoute)

    @router.get("/policy", response_model=None)
    async def get_policy(user=Depends(get_current_user)) -> Dict[str, Any]:
        require_platform_role(user)
        return retention.policy()

    @router.get("/runs")
    async def list_runs(user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("GET /api/admin/retention/runs"))  # FF-42-R001 H1
        return {"runs": await retention.recent_runs(db)}

    @router.post("/run")
    async def run_now(body: RunIn, request: Request, user=Depends(get_current_user)):
        if body.apply:
            require_platform_role(user, *platform_authority.roles(_RUN_KEY, _APPLY_ROLES, step="apply"))  # FF-42-R001 H2
            privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
            # P01-E (D-08): an apply run purges data. Intent acknowledged first;
            # the outcome row carries the run's summary. Dry runs are unchanged
            # (AC-06-10b, unresolved).
            async with audit.required_action(
                action="admin.retention.run", user=user, request=request,
                resource_type="retention_run", resource_id="apply", metadata={"limit": body.limit},
            ) as act:
                act.external_started()
                result = await retention.run_retention_job(
                    db, apply=True, trigger="admin", actor=user, limit=body.limit,
                )
                act.note(run_id=(result or {}).get("id") if isinstance(result, dict) else None)
            return {**result, **act.summary()} if isinstance(result, dict) else result
        require_platform_role(user, *platform_authority.roles(_RUN_KEY))  # FF-42-R001 H2: the dry run
        return await retention.run_retention_job(
            db, apply=body.apply, trigger="admin", actor=user, limit=body.limit,
        )

    @router.get("/recovery/inventory")
    async def recovery_inventory(limit: int = 500, after: Optional[str] = Query(default=None, min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$"), user=Depends(get_current_user)):
        require_platform_role(user, "super_admin")
        if not 1 <= limit <= 5000:
            raise HTTPException(422, "limit must be between 1 and 5000")
        from core.recovery_disposition import inventory
        return await inventory(db, limit=limit, after=after)

    @router.post("/recovery/rewrap")
    async def recovery_rewrap(body: RecoveryRunIn, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, "super_admin")
        if body.apply:
            privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): an apply run rewraps keys; a dry run does not
        from core.recovery_disposition import KEY_RETIREMENT_REQUIRES, rewrap_batch
        limit = body.limit or 500
        if not body.apply:
            return await rewrap_batch(db, apply=False, limit=limit, after=body.after)

        # G7 (D-08a, cryptographic custody): an apply run under the durable action runner
        # (core/admin_action_claims.py). Its intent is acknowledged before any key is rewrapped, and one
        # Idempotency-Key applies once. No one record proves a batch, so it is a re-derivation: the
        # saved result answers every time, the first included, and a batch stopped after its first write
        # is held, never run again under that key (the keyring may have changed since). Audit rows carry
        # the limit, whether it continues a batch, the counters and the truncation flag: no key id,
        # wrapped material or record id. The continuation id is kept only on the action, for its answer.
        async def prepare() -> Dict[str, Any]:
            from core import input_recovery
            input_recovery.configuration()  # not configured: the same 503 as before, before any intent
            return {"intent": {"limit": limit, "continues_batch": body.after is not None}}

        async def effect(attempt) -> Dict[str, Any]:
            result = await rewrap_batch(db, apply=True, limit=limit, after=body.after, begin=attempt.begin)
            return {"counts": _rewrap_counts(result), "truncated": bool(result.get("truncated")),
                    "next_after": result.get("next_after")}

        async def receipt(attempt) -> Dict[str, Any]:
            saved = attempt.result
            return {"mode": "apply", "counts": dict(saved["counts"]), "truncated": saved["truncated"],
                    "next_after": saved["next_after"], "keys_retired": 0,
                    "key_retirement_requires": KEY_RETIREMENT_REQUIRES}

        async def complete(attempt) -> Dict[str, Any]:
            answer = await receipt(attempt)
            attempt.note(counts=answer["counts"], truncated=answer["truncated"])
            return answer

        return await claims.run(
            db, request=request, user=user, action="admin.retention.recovery.rewrap",
            resource_type="private_input_recovery", resource_id="rewrap_batch",
            payload={"apply": True, "limit": limit, "after": body.after},
            prepare=prepare, effect=effect, complete=complete, receipt=receipt, landed=None)

    @router.get("/legal-holds")
    async def list_holds(status: Optional[str] = None, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("GET /api/admin/retention/legal-holds"))  # FF-42-R001 H1
        if status not in (None, retention.HOLD_ACTIVE, retention.HOLD_LIFTED):
            raise HTTPException(400, "status must be active or lifted")
        answer: Dict[str, Any] = {"holds": await retention.list_legal_holds(db, status=status)}
        if retention.hold_screen_enabled():
            # FF-43-R003 PR 2: what this reader may do on the hold screen, as the two routes below decide it.
            answer["screen"] = {"can_place": has_platform_role(user, *_HOLD_PLACE_ROLES),
                                "can_lift": has_platform_role(user, *_HOLD_LIFT_ROLES)}
        return answer

    @router.post("/legal-holds", status_code=201)
    async def place_hold(body: HoldIn, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *_HOLD_PLACE_ROLES)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        # P01-E (D-08): critical. Intent first; LegalHoldError becomes a 400 inside
        # the block so the outcome row says "refused".
        async with audit.required_action(
            action="admin.retention.legal_hold.place", user=user, request=request,
            resource_type="legal_hold", resource_id=None, metadata={"reference": body.reference},
        ) as act:
            act.effect_started()  # R-420-02: the hold row may be written before an acknowledgement is lost
            try:
                hold = await retention.place_legal_hold(
                    db, reference=body.reference, reason=body.reason,
                    scope=body.scope.model_dump(), placed_by=user,
                )
            except retention.LegalHoldError as exc:
                raise HTTPException(400, str(exc))
            act.note(hold_id=(hold or {}).get("id") if isinstance(hold, dict) else None)
        return {**hold, **act.summary()} if isinstance(hold, dict) else hold

    @router.post("/legal-holds/{hold_id}/lift")
    async def lift_hold(hold_id: str, body: LiftIn, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *_HOLD_LIFT_ROLES)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        async with audit.required_action(
            action="admin.retention.legal_hold.lift", user=user, request=request,
            resource_type="legal_hold", resource_id=hold_id, metadata={},
        ) as act:
            act.effect_started()  # R-420-02: the lift may commit before an acknowledgement is lost
            try:
                lifted = await retention.lift_legal_hold(db, hold_id, lifted_by=user, note=body.note)
            except retention.LegalHoldError as exc:
                status = 404 if "not found" in str(exc).lower() else 409
                raise HTTPException(status, str(exc))
        return {**lifted, **act.summary()} if isinstance(lifted, dict) else lifted

    return router
