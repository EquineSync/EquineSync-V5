"""Build-Next-3C membership-aware read scoping helpers.

Pilot-only helper for moving selected read routes from `users.barn_id` toward
the BN3A/BN3B account context contract. This module performs no writes.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from starlette.exceptions import HTTPException

from core.account_context import is_facility_context, resolve_active_context
from core.permissions import PLATFORM_ROLES, platform_role


NOT_FOUND = "Resource not found"


def active_read_account(user: Dict[str, Any], account_id: Optional[str] = None) -> Optional[str]:
    """The account a read is served from: the request's active barn, decided once in ``core.auth.get_current_user``
    (home, or the barn ``X-Active-Barn`` named after its membership was checked), under the role decided there.

    A read that names any other account answers the generic 404 a non-member gets (lead, 13 Nov 2026). This path used
    to choose a barn of its own from the person's membership rows, with no role or role-status check, and the request
    then ran there under the person's home role: staff at home holding any row in barn B read B's full records.
    No client sends ``account_id`` on these reads; the switcher sends ``X-Active-Barn``.

    The thirteen reads behind it: routes/horses.py ``GET /horses`` and ``/horses/{id}``; routes/dashboard.py
    ``/dashboard/summary`` and ``/dashboard/barn-board``; routes/pulse.py ``/pulse/today`` and ``GET``/``PUT
    /pulse/visibility-policy`` (through pulse's own reads of this value); task_engine.py ``/task-templates``,
    ``/tasks``, ``/tasks/conflicts``, ``/tasks/today``, ``/horses/{id}/timeline``, ``/staff/{id}/activity`` and
    ``/tasks/analytics/summary``. A spaces-only ``account_id`` reads as none."""
    active = str((user or {}).get("barn_id") or "").strip()
    requested = str(account_id or "").strip()
    if requested and requested != active:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return active or None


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
    # answered 404 to a person reading their own workspace. Naming the active barn is the same as naming none.
    active = active_read_account(user, account_id)
    if active and user.get("home_barn_id"):
        barn_id = user["barn_id"]
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "status": 1})
        if barn and (barn.get("status") or "").strip().lower() == "disabled" and not _privileged(user):
            raise HTTPException(status_code=403, detail="Facility unavailable")
        return barn_id
    if not active:   # no barn decided for this request: no membership row chooses one instead
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    body = await resolve_active_context(db, user, requested_account_id=active)
    context = body.get("active_context")
    if not is_facility_context(context):
        raise HTTPException(status_code=404, detail=NOT_FOUND)

    barn_id = context.get("barn_id") or context.get("account_id")
    if not barn_id:
        raise HTTPException(status_code=404, detail=NOT_FOUND)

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
