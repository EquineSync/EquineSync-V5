"""routes/pilot_close_scorecard.py — the read-only pilot-close scorecard
(FF-45-R006; founder decisions 27 Oct 2026, A12 = B11). See
core/pilot_close_scorecard.py.

  GET /admin/pilot-close-scorecard   super_admin and platform_admin; privileged session

404 unless ``PROVIDER_FEATURES`` names ``pilot_scorecard``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from core import pilot_close_scorecard as scorecard
from core.permissions import require_platform_role


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["pilot-close-scorecard"])

    def _enabled() -> None:
        if not scorecard.enabled():
            raise HTTPException(404, "Not found")

    @router.get("/admin/pilot-close-scorecard", dependencies=[Depends(_enabled)])
    async def read(user=Depends(get_current_user)):
        require_platform_role(user, *scorecard.VIEWER_ROLES)
        return await scorecard.build(db)

    return router
