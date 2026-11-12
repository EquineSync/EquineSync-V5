"""A person's setup progress for one barn (FF-05-R001).

Setup progress is kept per person and barn, so setting up a second barn never shows or overwrites the first
barn's steps. A record written before that, with no barn on it, still answers for the barn being read.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

_NO_BARN = [{"barn_id": None}, {"barn_id": ""}, {"barn_id": {"$exists": False}}]


async def find_progress(db, user_id: Optional[str], barn_id: Optional[str],
                        projection: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    if not user_id:
        return None
    projection = projection or {"_id": 0}
    if barn_id:
        found = await db.onboarding_progress.find_one({"user_id": user_id, "barn_id": barn_id}, projection)
        if found:
            return found
    return await db.onboarding_progress.find_one({"user_id": user_id, "$or": _NO_BARN}, projection)
