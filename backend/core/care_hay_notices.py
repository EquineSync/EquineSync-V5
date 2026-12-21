"""One notice to the horse's owner side for each hay instruction saved (FF-08-R003): what the hay is now, and was."""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from core import care_instruction_versions as w1


async def tell_owner_side(db, *, barn_id: str, version_id: str, actor: Mapping[str, Any]) -> None:
    """Written after the save, once for each person and version however often it is asked. The save stands without it."""
    from core.care_hay_view import time_text
    from core.feed_schedule import ration_text
    from core.turnout_approvals import _notify, owner_side_recipients

    version = await db.care_instruction_versions.find_one({"id": version_id, "barn_id": barn_id}, {"_id": 0})
    says = w1.version_says(version, (version or {}).get(w1.MARKER))
    horse = await db.horses.find_one({"id": version["horse_id"], "barn_id": barn_id}, {"_id": 0})
    if not horse:
        return
    zone = ZoneInfo(says["zone"])
    first = w1.utc(version["effective_from"]).astimezone(zone)
    last = (w1.utc(version["effective_until"]) - timedelta(microseconds=1)).astimezone(zone)
    meal = (version["source"]["content"].get("meal") or "").strip()
    await _notify(
        db, [p for p in await owner_side_recipients(db, barn_id, horse) if p != actor.get("id")], barn_id=barn_id,
        event_id=version_id, event_type="care.hay_instruction_set", category="care", link=f"/horses/{horse['id']}",
        title="Hay Instruction Set",
        summary=f"{horse.get('name') or 'The horse'}'s {meal + ' ' if meal else ''}hay is {ration_text(says)} at "
                f"{time_text(says['local_time'])}, {first:%B} {first.day} to {last:%B} {last.day}. "
                f"Set by {actor.get('full_name') or 'barn staff'}. This meal had no hay instruction before.")
