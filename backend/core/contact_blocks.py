"""FF-28-R008 PR 1: an adult may block another member's conversational messages to them in a barn. Dormant.

Behind ``COMMS_FEATURES=contact_blocks``. PREP STUB (local only): the interface the tests are written against; the
behaviour is not built yet. See scratchpad r008_design.md for the rulings and the facts each check reads."""
from __future__ import annotations

from typing import Optional

from core import comms_features

GATE = "contact_blocks"


def enabled() -> bool:
    return comms_features.enabled(GATE)


async def record_block(db, *, barn_id: str, blocker_user_id: str, blocked_user_id: str,
                       at: Optional[str] = None) -> str:
    raise NotImplementedError("FF-28-R008 PR 1: not built yet (prep)")


async def unblockable(db, *, barn_id: str, sender_id: str, recipient_id: str) -> bool:
    raise NotImplementedError("FF-28-R008 PR 1: not built yet (prep)")


async def contact_allowed(db, *, barn_id: str, sender_id: str, recipient_id: str) -> bool:
    raise NotImplementedError("FF-28-R008 PR 1: not built yet (prep)")
