"""Phase 15.D — Manual trigger endpoint for the subscription email dispatcher.

Lives at a NEW route file to keep Phase 15.A `routes/subscriptions.py` and
Phase 15.B `routes/subscriptions_webhook_handlers.py` untouched.

    POST /api/admin/subscriptions/email-pass

Gated by a platform role, and also by the narrowest existing admin capability
(`admin:access` → ``{"admin"}``) while ``IDENTITY_FEATURES=platform_role_matrix``
is off (FF-42-R001 H1). Returns the same stats dict as the scheduler loop.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from core import audit
from core import platform_authority, privileged_session
from core.audit_route import AuditedRoute, remember_user
from core.permissions import require_platform_role
from mailer import send as send_email, render as render_email
from services.subscription_email_dispatcher import run_subscription_email_pass


def build_router(*, db, get_current_user):
    # P01-E (D-08, F-06-4): 403s leave an awaited permission.denied row.
    get_current_user = remember_user(get_current_user)
    # FF-42-R001 H1: the barn-role gate stands in front of this route only while
    # IDENTITY_FEATURES=platform_role_matrix is off.
    router = APIRouter(
        dependencies=[Depends(platform_authority.barn_role_double_gate(get_current_user))],
        route_class=AuditedRoute,
    )

    @router.post("/admin/subscriptions/email-pass")
    async def manual_email_pass(request: Request, user=Depends(get_current_user)):
        # admin:access → {"admin"} is the narrowest existing admin gate per
        # core/permissions.py CAPABILITIES (only while the switch is off).
        require_platform_role(user, *platform_authority.roles(  # audit X3: platform-wide email pass; FF-42-R001 H1
            "POST /api/admin/subscriptions/email-pass", ("super_admin", "platform_admin", "billing_admin")))
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        mailer_handle = {"send": send_email, "render": render_email}
        # P01-E (D-08, F-06-1): messaging. Intent acknowledged before any mail is
        # sent; the outcome row carries the pass stats and is linked by action_id.
        async with audit.required_action(
            action="admin.subscriptions.email_pass", user=user, request=request,
            resource_type="subscription", resource_id="email_pass", metadata={"trigger": "operator"},
        ) as act:
            act.external_started()
            stats = await run_subscription_email_pass(db, mailer_handle)
            act.note(stats=stats)
        return {"ok": True, "stats": stats, **act.summary()}

    return router
