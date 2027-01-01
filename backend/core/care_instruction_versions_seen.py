"""FF-09-R003 / C3: a recorded task outcome keeps the instruction versions in force when it was written.

Care and Safety review (24 Dec 2026, Q5): store the instruction head version read at write time for every horse the
task is linked to, plus the W1 hay version for a feed task a versioned instruction manages, as
``instruction_versions_seen`` on the completion record. The server reads them as it writes the record. They are
compared with nothing and are never a reason to refuse: a version that moved since the worker last looked is
recorded as it is now. The request is unchanged, so a copy of the app that sends nothing new writes as before.

Shape (additive on ``task_completions``)::

    {"read_at": "<ISO time>",
     "horses": {"<horse id>": <version> | None, ...},          # None: no recorded change in its current stay here
     "hay": {"binding_id": "<id>", "version_id": "<id>" | None}}  # only for a feed task a W1 instruction manages

A linked horse not found in this barn reads None. A W1 instruction whose records are missing or unreadable reads
``version_id: None``: nothing is guessed for it (core/feed_schedule.versioned_instructions leaves it out).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

from core import care_instruction_reviews
from core.helpers import iso, now_utc

FIELD = "instruction_versions_seen"


async def _hay(db, task: Dict[str, Any], barn_id: str, now: datetime) -> Optional[Dict[str, Any]]:
    template_id = task.get("template_id")
    if task.get("category") != "feed" or not isinstance(template_id, str) or not template_id:
        return None
    from core import feed_schedule
    template = await db.task_templates.find_one(
        {"tenant_id": feed_schedule.DEFAULT_TENANT_ID, "barn_id": barn_id, "id": template_id},
        {"_id": 0, "id": 1, "care_instruction_binding_id": 1, "materialized_until": 1})
    binding = (template or {}).get("care_instruction_binding_id")
    if not isinstance(binding, str) or not binding:
        return None
    versioned = await feed_schedule.versioned_instructions(db, barn_id=barn_id, links=[template], now=now)
    shown = (versioned.get(binding) or {}).get("shown") or {}
    return {"binding_id": binding, "version_id": shown.get("version_id")}


async def read(db, task: Dict[str, Any], barn_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The instruction versions in force for ``task`` now, as stored on its completion record."""
    now = now or now_utc()
    ids = [h for h in dict.fromkeys(task.get("linked_horse_ids") or []) if isinstance(h, str) and h]
    found = {}
    if ids:
        rows = await db.horses.find({"id": {"$in": ids}, "barn_id": barn_id},
                                    {"_id": 0, "id": 1, "barn_id": 1, "moved_at": 1}).to_list(None)
        found = {row["id"]: row for row in rows}
    horses = {}
    for horse_id in ids:
        horse = found.get(horse_id)
        horses[horse_id] = await care_instruction_reviews.current_version(db, horse) if horse else None
    seen: Dict[str, Any] = {"read_at": iso(now), "horses": horses}
    hay = await _hay(db, task, barn_id, now)
    if hay:
        seen["hay"] = hay
    return seen
