"""The horse's owner side is told of each hay instruction saved, once (FF-08-R003): who set it and when, and what the
hay was and is now.

A save records the notice it owes (``OWED``, keyed by the new version) inside its own transaction
(core/care_instruction_versions.stage_hay_assignment, admitted by Identity's A1 policy), so a save whose answer was lost
still owes it; the sender's check then writes it. A save from before that change has its record made by that check. A notice that could not be written stays owed and is tried again
on the sender's next check and whenever barn management or a trainer opens the horse's instructions. Nothing says the
owner side was told until every notice is written, and nothing says it was read. The notice is not an approval: the
instruction is in force whether or not it is written.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

from core import care_instruction_versions as w1

_log = logging.getLogger(__name__)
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


async def _by_page(db, people: List[str], horse: Mapping[str, Any]) -> Dict[tuple, List[str]]:
    """Each reader's (link, label): the horse's Feed tab for someone who works at the barn, else the owner's own horse
    page, whose label names the horse and promises no feed view (it shows none yet)."""
    roles = {u["id"]: u.get("role") for u in await db.users.find(
        {"id": {"$in": people}}, {"_id": 0, "id": 1, "role": 1}).to_list(None)} if people else {}
    pages: Dict[tuple, List[str]] = {}
    for uid in people:
        page = ((f"/horses/{horse['id']}?tab=feed", "Open Feed") if roles.get(uid) in STAFF_ROLES
                else (f"/owner/horses/{horse['id']}", f"Open {horse.get('name') or 'Horse'}"[:40]))
        pages.setdefault(page, []).append(uid)
    return pages


async def _notify(db, user_ids: List[str], *, barn_id: str, event_id: str, title: str, summary: str, link: str,
                  link_label: str) -> List[str]:
    """Each person's notice, once (its id is the version's and the person's), through the one in-app notice writer, so a
    minor's guardians get it as any notice. Returns those whose notice is written; a failure is left owed, not
    raised."""
    from core import in_app_notices

    written: List[str] = []
    stamp = w1.stamp(datetime.now(timezone.utc))
    for uid in user_ids:
        nid = f"{EVENT_TYPE}:{event_id}:{uid}"
        try:
            result = await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": {
                "id": nid, "user_id": uid, "event_id": event_id, "event_type": EVENT_TYPE, "category": "care",
                "barn_id": barn_id, "title": title, "summary": summary[:200], "link": link, "link_label": link_label,
                "occurred_at": stamp, "read_at": None, "created_at": stamp}}, upsert=True)
            if in_app_notices.outcome(result) != in_app_notices.HELD:   # a notice that reached nobody isn't told
                written.append(uid)
        except Exception:
            pass
    return written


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
    # Who and when first: the notice is cut at 200 characters, and those must survive it.
    return (f"{actor_name or 'Barn staff'} set {horse.get('name') or 'the horse'}'s {meal + ' ' if meal else ''}hay on "
            f"{when:%b} {when.day}. Before: no hay instruction. Now: {ration_text(says)} at "
            f"{time_text(says['local_time'])}, {first:%b} {first.day} to {last:%b} {last.day}.")[:200]


async def settle(db, *, barn_id: str, version_id: str) -> Optional[Dict[str, Any]]:
    """Write what this version still owes. Returns the owed row as it now stands, or None when it owes nothing."""
    row = await db[OWED].find_one({"_id": version_id, "barn_id": barn_id})
    if not row or row.get("state") == "written":
        return row
    version = await db.care_instruction_versions.find_one({"id": version_id, "barn_id": barn_id}, {"_id": 0})
    says = w1.version_says(version, (version or {}).get(w1.MARKER))
    horse = await db.horses.find_one({"id": row["horse_id"], "barn_id": barn_id}, {"_id": 0})
    people = await readers(db, barn_id, horse, row.get("actor_id")) if horse else []
    summary = _summary(horse or {}, version, says, row.get("actor_name"),
                       version.get("created_at") or row["created_at"])
    written = set(row.get("told") or [])
    for (link, label), group in (await _by_page(db, [p for p in people if p not in written], horse or {})).items():
        written.update(await _notify(db, group, barn_id=barn_id, event_id=version_id, link=link, link_label=label,
                                     title="Hay Instruction Set", summary=summary))
    return {**row, **await _record(db, version_id, people=people, written=written)}


async def _record(db, version_id: str, *, people: List[str], written: set) -> Dict[str, Any]:
    """What this try found. Never written back into owed: a try that read the row before another finished it leaves
    the finished one as it is."""
    done = set(people) <= written
    update = {"told": sorted(written & set(people)), "state": "written" if done else "owed",
              **({"written_at": w1.stamp(datetime.now(timezone.utc))} if done else {})}
    await db[OWED].update_one({"_id": version_id, "state": {"$ne": "written"}}, {"$set": update, "$inc": {"tries": 1}})
    return update


async def settle_for_horse(db, *, barn_id: str, horse_id: str) -> None:
    """Try again what this horse's saves still owe. A failure leaves them owed, and is logged: a merge waits on it."""
    for row in await db[OWED].find({"barn_id": barn_id, "horse_id": horse_id, "state": "owed"},
                                   {"_id": 0, "id": 1}).to_list(None):
        try:
            settled = await settle(db, barn_id=barn_id, version_id=row["id"])
        except Exception:   # owed, and tried again at the next read
            _log.exception("Hay owner notice %s could not be written", row["id"])
            continue
        if (settled or {}).get("state") == "owed":
            _log.warning("Hay owner notice %s is still owed after %s tries", row["id"], settled.get("tries"))


async def told(db, *, barn_id: str, version_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Per version: whether its owner-side notice is written ("told"), still owed ("owed"), or not kept (absent: a
    version saved before notices were kept). How many were told, never whether they read it."""
    rows = await db[OWED].find({"barn_id": barn_id, "id": {"$in": version_ids}},
                               {"_id": 0, "id": 1, "state": 1, "told": 1, "written_at": 1}).to_list(None)
    if not version_ids:
        rows = []
    return {r["id"]: {"state": "told" if r.get("state") == "written" else "owed", "people": len(r.get("told") or []),
                      "at": r.get("written_at")} for r in rows}
