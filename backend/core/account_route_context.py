"""Build-Next-3C membership-aware read scoping helpers.

Pilot-only helper for moving selected read routes from `users.barn_id` toward
the BN3A/BN3B account context contract. This module performs no writes.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from starlette.exceptions import HTTPException

from core.account_context import is_facility_context, resolve_active_context
from core.permissions import PLATFORM_ROLES, platform_role


def _privileged(user) -> bool:
    """P01-D (D-03): a platform role reaches a disabled facility only on an ok
    privileged session; otherwise the person is treated as the member they are."""
    from core import privileged_session
    return platform_role(user) in PLATFORM_ROLES and privileged_session.ok(user)


async def resolve_read_facility_barn_id(
    db,
    user: Dict[str, Any],
    *,
    account_id: Optional[str] = None,
) -> str:
    """Resolve the selected facility barn id for BN3C pilot read routes.

    Unauthorized or non-facility selected contexts return a generic 404 for
    product reads so callers cannot probe facility existence.
    """
    # FD-2026-10-05-50: the request's barn is decided once, in
    # `core.auth.get_current_user` (home barn, or the barn named in
    # `X-Active-Barn` after its membership is checked). A read that names no
    # account uses that barn. Before this, these pilot reads resolved a barn
    # from the membership rows on their own, which ignored the switcher and,
    # once a private workspace was mirrored as a personal account (#330),
    # answered 404 to a person reading their own workspace.
    if not account_id and user.get("barn_id") and user.get("home_barn_id"):
        barn_id = user["barn_id"]
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "status": 1})
        if barn and (barn.get("status") or "").strip().lower() == "disabled" and not _privileged(user):
            raise HTTPException(status_code=403, detail="Facility unavailable")
        return barn_id
    body = await resolve_active_context(db, user, requested_account_id=account_id)
    context = body.get("active_context")
    if not is_facility_context(context):
        raise HTTPException(status_code=404, detail="Resource not found")

    barn_id = context.get("barn_id") or context.get("account_id")
    if not barn_id:
        raise HTTPException(status_code=404, detail="Resource not found")

    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "status": 1})
    if barn and (barn.get("status") or "").strip().lower() == "disabled":
        if _privileged(user):
            return barn_id
        raise HTTPException(status_code=403, detail="Facility unavailable")

    return barn_id


async def account_barn_filter(
    db,
    user: Dict[str, Any],
    *,
    account_id: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    q: Dict[str, Any] = {}
    if extra:
        q.update(extra)
    q["barn_id"] = await resolve_read_facility_barn_id(db, user, account_id=account_id)
    return q
