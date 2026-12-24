"""The horse's owner side is told of each hay instruction saved, once (FF-08-R003): what the hay is now and was, who
set it and when.

A save first records the notice it owes (``OWED``, keyed by the new version), then writes it. A notice that could not
be written stays owed and is tried again on the sender's next check of the save and whenever barn management or a
trainer opens the horse's instructions. Nothing says the owner side was told until every notice is written, and
nothing says it was read. The notice is not an approval: the instruction is in force whether or not it is written.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

from core import care_instruction_versions as w1

OWED = "care_hay_owner_notices"
EVENT_TYPE = "care.hay_instruction_set"
STAFF_ROLES = {"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"}   # who opens /horses/:id


async def readers(db, barn_id: str, horse: Mapping[str, Any], actor_id: Optional[str]) -> List[str]:
    """The horse's owner side as its notices reach it (a minor's guardians instead of the minor), each of whom still
    speaks for the horse (core.care_item_instructions.speaks_for_horse); never the person who set it."""
    from core.care_item_instructions import speaks_for_horse
    from core.turnout_approvals import owner_side_recipients

    out = []
    for uid in await owner_side_recipients(db, barn_id, dict(horse)):
        if uid != actor_id and await speaks_for_horse(db, {"id": uid}, dict(horse), barn_id):
            out.append(uid)
    return out


async def _by_page(db, people: List[str], horse_id: str) -> Dict[str, List[str]]:
    """Each reader's link: the horse's Feed tab for someone who opens the horse pages, else their own horse page."""
    roles = {u["id"]: u.get("role") for u in await db.users.find(
        {"id": {"$in": people}}, {"_id": 0, "id": 1, "role": 1}).to_list(None)} if people else {}
    pages: Dict[str, List[str]] = {}
    for uid in people:
        page = f"/horses/{horse_id}?tab=feed" if roles.get(uid) in STAFF_ROLES else f"/owner/horses/{horse_id}"
        pages.setdefault(page, []).append(uid)
    return pages


async def owe(db, *, barn_id: str, version_id: str, horse_id: str, actor: Mapping[str, Any]) -> None:
    """Record the notice this save owes, once however often it is asked."""
    from pymongo.errors import DuplicateKeyError

    if await db[OWED].find_one({"_id": version_id}, {"_id": 1}):
        return
    try:   # two checks at once: the key lets one in
        await db[OWED].insert_one({"_id": version_id, "id": version_id, "barn_id": barn_id, "horse_id": horse_id,
                                   "actor_id": actor.get("id"), "actor_name": actor.get("full_name"), "state": "owed",
                                   "tries": 0, "created_at": w1.stamp(datetime.now(timezone.utc))})
    except DuplicateKeyError:
        pass


def _summary(horse, version, says, actor_name, at) -> str:
    from core.care_hay_view import time_text
    from core.feed_schedule import ration_text

    zone = ZoneInfo(says["zone"])
    first = w1.utc(version["effective_from"]).astimezone(zone)
    last = (w1.utc(version["effective_until"]) - timedelta(microseconds=1)).astimezone(zone)
    when = w1.utc(at).astimezone(zone)
    meal = (version["source"]["content"].get("meal") or "").strip()
    return (f"{horse.get('name') or 'The horse'}'s {meal + ' ' if meal else ''}hay: before, no hay instruction. Now "
            f"{ration_text(says)} at {time_text(says['local_time'])}, {first:%b} {first.day} to {last:%b} {last.day}. "
            f"Set by {actor_name or 'barn staff'} on {when:%b} {when.day}.")


async def settle(db, *, barn_id: str, version_id: str) -> Optional[Dict[str, Any]]:
    """Write what this version still owes. Returns the owed row as it now stands, or None when it owes nothing."""
    from core.turnout_approvals import _notify

    row = await db[OWED].find_one({"_id": version_id, "barn_id": barn_id})
    if not row or row.get("state") == "written":
        return row
    version = await db.care_instruction_versions.find_one({"id": version_id, "barn_id": barn_id}, {"_id": 0})
    says = w1.version_says(version, (version or {}).get(w1.MARKER))
    horse = await db.horses.find_one({"id": row["horse_id"], "barn_id": barn_id}, {"_id": 0})
    people = await readers(db, barn_id, horse, row.get("actor_id")) if horse else []
    summary = _summary(horse or {}, version, says, row.get("actor_name"), version.get("created_at") or row["created_at"])
    written = set(row.get("told") or [])
    for link, group in (await _by_page(db, [p for p in people if p not in written], row["horse_id"])).items():
        written.update(await _notify(db, group, barn_id=barn_id, event_id=version_id, event_type=EVENT_TYPE,
                                     category="care", link=link, title="Hay Instruction Set", summary=summary))
    done = set(people) <= written
    update = {"told": sorted(written & set(people)), "state": "written" if done else "owed",
              **({"written_at": w1.stamp(datetime.now(timezone.utc))} if done else {})}
    await db[OWED].update_one({"_id": version_id}, {"$set": update, "$inc": {"tries": 1}})
    return {**row, **update}


async def settle_for_horse(db, *, barn_id: str, horse_id: str) -> None:
    """Try again what this horse's saves still owe. A failure leaves them owed."""
    for row in await db[OWED].find({"barn_id": barn_id, "horse_id": horse_id, "state": "owed"},
                                   {"_id": 0, "id": 1}).to_list(50):
        try:
            await settle(db, barn_id=barn_id, version_id=row["id"])
        except Exception:   # owed, and tried again at the next read
            pass


async def told(db, *, barn_id: str, version_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Per version: whether its owner-side notice is written ("told"), still owed ("owed"), or not kept (absent: a
    version saved before notices were kept). How many were told, never whether they read it."""
    rows = await db[OWED].find({"barn_id": barn_id, "id": {"$in": version_ids}},
                               {"_id": 0, "id": 1, "state": 1, "told": 1, "written_at": 1}).to_list(None) if version_ids else []
    return {r["id"]: {"state": "told" if r.get("state") == "written" else "owed", "people": len(r.get("told") or []),
                      "at": r.get("written_at")} for r in rows}
