"""routes/pilot_close_scorecard.py — the read-only pilot-close scorecard
(FF-45-R006; founder decisions 27 Oct 2026, A12 = B11). See
core/pilot_close_scorecard.py.

  GET /admin/pilot-close-scorecard   super_admin and platform_admin; privileged session

404 unless ``PROVIDER_FEATURES`` names ``pilot_scorecard``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from core import audit
from core import pilot_close_scorecard as scorecard
from core.permissions import require_platform_role
from routes.admin_portal._helpers import _attach_admin_ref, _scrub_text


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["pilot-close-scorecard"])

    def _enabled() -> None:
        if not scorecard.enabled():
            raise HTTPException(404, "Not found")

    def _safe(ticket):
        """As the support tab shows it: admin_ref, never the raw id; Stripe-shaped ids scrubbed."""
        row = _attach_admin_ref("st", dict(ticket))
        row["subject"] = _scrub_text(row.get("subject"))
        return row

    @router.get("/admin/pilot-close-scorecard", dependencies=[Depends(_enabled)])
    async def read(request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *scorecard.VIEWER_ROLES)
        out = await scorecard.build(db)
        for bucket in ("blocker", "review", "non_blocking"):
            out["findings"][bucket] = [_safe(t) for t in out["findings"][bucket]]
        await audit.record(action="admin.pilot_close_scorecard.read", user=user, request=request,
                           resource_type="pilot_close_scorecard", resource_id="pilot",
                           metadata={"verdict": out["verdict"], **out["findings"]["counts"]})
        return out

    return router
