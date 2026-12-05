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
from core.permissions import require_platform_role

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


# N-487-02: the rewrap counters an audit outcome may carry (integers only).
_REWRAP_COUNTERS = ("rewrapped", "held", "already_current", "key_unavailable",
                    "changed_during_rotation", "policy_migration_required", "would_rewrap")


def _rewrap_counts(result: Dict[str, Any]) -> Dict[str, int]:
    counts = (result or {}).get("counts") or {}
    return {k: int(counts[k]) for k in _REWRAP_COUNTERS
            if isinstance(counts.get(k), int) and not isinstance(counts.get(k), bool)}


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
        from core.recovery_disposition import rewrap_batch
        if not body.apply:
            return await rewrap_batch(db, apply=False, limit=body.limit or 500, after=body.after)
        # P01-E2 (D-08a): cryptographic custody, fail-closed on apply: the intent row
        # is acknowledged before any key is rewrapped; the linked outcome carries the
        # content-free counters the batch returns (N-487-02: an explicit allowlist of
        # integers, never plaintext, ciphertext or key material). A dry run has no
        # apply authority and writes nothing, so it leaves no intent. R-487-01: under
        # a durable action identity; a rewrap is a re-derivation (a row already
        # current is counted), but an uncertain batch is held, never re-run
        # automatically (R-487-D06): the key configuration may have changed since.
        limit = body.limit or 500
        result_now: Dict[str, Any] = {}

        async def prepare() -> Dict[str, Any]:
            return {"intent": {"limit": limit, "after": body.after}}

        async def effect(attempt) -> Optional[bool]:
            result_now.update(await rewrap_batch(db, apply=True, limit=limit, after=body.after) or {})
            # N-487-D02: the sanitized receipt a replay answers with: the counters,
            # the truncation flag and the non-secret continuation id; no key material.
            attempt.evidence.update(counts=_rewrap_counts(result_now), truncated=bool(result_now.get("truncated")),
                                    next_after=result_now.get("next_after"))
            return True

        async def receipt(attempt) -> Dict[str, Any]:
            return {"mode": "apply", "counts": attempt.evidence.get("counts") or {},
                    "truncated": bool(attempt.evidence.get("truncated")), "next_after": attempt.evidence.get("next_after")}

        async def complete(attempt) -> Dict[str, Any]:
            attempt.note(counts=attempt.evidence.get("counts") or {}, truncated=bool(attempt.evidence.get("truncated")))
            return dict(result_now)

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
        return {"holds": await retention.list_legal_holds(db, status=status)}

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
