"""Who may change a horse's hay instruction, and how (FF-08-R003). The one place this is decided.

- A trainer saves directly, and the horse's owner side is told. This holds whatever the owner's standing care
  authority says, unlike turnout, where a trainer asks.
- Barn management (admin, barn owner, barn manager) saves directly with the owner side's standing care authority, and
  the owner side is told; without it the change is a request the owner side approves. Until requests exist that path
  is refused with ``REQUEST_REFUSAL``.
- Nobody else changes one.

The authority is core/turnout_approvals' own reader, in the caller's transaction when one is given.
"""
from typing import Any, Dict

from fastapi import HTTPException

DIRECT, REQUEST = "direct", "request"
REQUEST_REFUSAL = ("This horse's owners haven't given the barn standing permission to change its care, so this "
                   "change needs their approval first.")


async def path_for(db, user: Dict[str, Any], barn_id: str, horse: Dict[str, Any], *, session=None) -> str:
    from core import barn_scope, turnout_approvals

    role = barn_scope.role_of(user)
    if role == "trainer":
        return DIRECT
    if role in barn_scope.BARN_MANAGEMENT_ROLES:
        granted = await turnout_approvals.has_authority(db, barn_id, horse["id"], session=session)
        return DIRECT if granted else REQUEST
    raise HTTPException(403, "Barn management or a trainer changes a horse's hay instruction")
