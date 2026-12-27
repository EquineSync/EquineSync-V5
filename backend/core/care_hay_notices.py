"""What follows each hay instruction saved, changed or ended (FF-08-R003), each once: the horse's staff are asked to
review it (FF-08-R005, core/care_instruction_reviews), and its owner side is told who did it and when, and what the hay
was and is now.

A save records the notice it owes (``OWED``, keyed by the save's own receipt, since an end saves no version) inside its
transaction (``care_instruction_versions.owed_notice``, admitted by Identity's A1 policy), so a save whose answer was
lost still owes it; the sender's check then writes it. A notice that could not be written stays owed and is tried again
on the sender's next check and whenever barn management or a trainer opens the horse's instructions. Nothing says the
owner side was told until every notice is written, and nothing says it was read. The notice is not an approval: the
instruction is in force whether or not it is written.

The staff's review rides on the same row (``review``: "owed", "written", or "not_asked" when it asks nobody) and is
finished apart from the notice: one that fails neither holds the other back nor repeats it. It goes first, since an
urgent change keeps its workers from recording a feeding as done only once it is recorded; and the missed-care sweep
tries it again too (``ask_again``).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

from core import care_instruction_versions as w1

_log = logging.getLogger(__name__)
OWED = w1.OWED_NOTICES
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
    """Each person's notice, once (its id is the save's and the person's), through the one in-app notice writer, so a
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


def _terms(version: Mapping[str, Any], hay_type: Optional[str] = None) -> str:
    from core.care_hay_view import time_text
    from core.feed_schedule import ration_text

    says = w1.version_says(version, version.get(w1.MARKER))
    return f"{ration_text({**says, 'hay_type': hay_type or says['hay_type']})} at {time_text(says['local_time'])}"


def _short(text: str, most: int) -> str:
    return text if len(text) <= most else f"{text[:most - 1].rstrip()}…"


def _day(instant, zone) -> str:
    when = w1.utc(instant).astimezone(zone)
    return f"{when:%b} {when.day}"


def _words(row, horse, version, before) -> tuple:
    """(title, summary). ``before`` is the version this save changed or ended; ``version`` is None for an end."""
    zone = ZoneInfo((version or before)["zone"])
    at = row["created_at"]
    actor, name = row.get("actor_name") or "Barn staff", horse.get("name") or "the horse"
    meal = ((version or before)["source"]["content"].get("meal") or "").strip()
    did, title = (("set", "Hay Instruction Set") if before is None else
                  ("changed", "Hay Instruction Changed") if version else ("ended", "Hay Instruction Ended"))
    was = _terms(before) if before else "no hay instruction"
    # What starts later leaves what was there before it until then: it is not said to be so now.
    later = w1.utc(row["effective_from"]) > w1.utc(at)

    def who(most=200):
        whose = f"{_short(name, most)}'s {_short(meal, most) + ' ' if meal else ''}hay{'' if version else ' instruction'}"
        return f"{_short(actor, most)} {did} {whose} on {_day(at, zone)}."

    def now(hay_type=None):
        if not version:
            return f"From {_day(row['effective_from'], zone)}: no hay instruction." if later else "Now: no hay instruction."
        last = w1.stamp(w1.utc(version["effective_until"]) - timedelta(microseconds=1))
        days = f"{_day(version['effective_from'], zone)} to {_day(last, zone)}"
        return f"From {days}: {_terms(version, hay_type)}." if later else f"Now: {_terms(version, hay_type)}, {days}."

    whole = f"{who()} Before: {was}. {now()}"
    if len(whole) <= 200:
        return title, whole
    # A notice is cut at 200 characters, and who, when and what it is now must survive that. What it was goes first,
    # then the end of a long hay type, then the ends of long names; its time and its days are always read.
    hay = w1.version_says(version, version.get(w1.MARKER))["hay_type"].strip() if version else ""
    for most in (200, 30, 20):
        room = 201 - len(f"{who(most)} {now('x')}")
        if room >= max(1, min(len(hay), 20)):   # an end has no hay to shorten, and must still fit whole
            break
    return title, f"{who(most)} {now(_short(hay, max(room, 1)))}"[:200]


async def _ask_staff(db, row: Mapping[str, Any], horse: Optional[Mapping[str, Any]]) -> str:
    """Ask the horse's staff to review this save, once, and keep that it was done. Nobody is asked while reviews are
    off, nor later about a save this found then, unless its change was recorded before they went off; nor about a horse
    that has left this barn since, back again or not. A failure leaves it owed and is logged, never raised: the save
    stands, and its notice is still to write."""
    from core import care_instruction_reviews as reviews

    try:
        ids = [row.get("version_id"), row.get("before_version_id")]   # an end saves no version
        found = {v["id"]: v for v in await db.care_instruction_versions.find(
            {"id": {"$in": [i for i in ids if i]}, "barn_id": row["barn_id"]}, {"_id": 0}).to_list(None)}
        version = next((found[i] for i in ids if i in found), None)
        gone = not horse or bool(horse.get("moved_at")) and w1.utc(horse["moved_at"]) > w1.utc(row["created_at"])
        asks = reviews.enabled() and not gone
        if asks:
            # Its own dots would read as a path's (section.field).
            meal = (((version or {}).get("source") or {}).get("content", {}).get("meal") or "").replace(".", "").strip()
            await reviews.record_once(
                db, horse=horse, actor={"id": row["actor_id"], "full_name": row.get("actor_name")},
                source="hay_instruction", source_id=row["_id"], paths=[f"hay.{meal}" if meal else "hay"],
                reason=row.get("reason"), urgent=row["urgent"])
        done = "written" if asks else "not_asked"
        await db[OWED].update_one({"_id": row["_id"], "review": "owed"}, {"$set": {"review": done}})
        return done
    except Exception:
        _log.exception("The staff review of hay save %s could not be written", row["_id"])
        return "owed"


async def _ask_in_order(db, row: Mapping[str, Any], horse: Optional[Mapping[str, Any]]) -> str:
    """Ask about this horse's earlier saves whose review is still owed, then about this one, and say how this one's
    stands: what staff are asked about last is the horse's current version. An earlier one that fails again never holds
    this one back, which may be urgent."""
    owed = await db[OWED].find({"barn_id": row["barn_id"], "horse_id": row["horse_id"], "review": "owed",
                                "created_at": {"$lt": row["created_at"]}}).sort("created_at", 1).to_list(None)
    for earlier in owed:
        await _ask_staff(db, earlier, horse)
    return await _ask_staff(db, row, horse)


async def ask_again(db, *, barn_id: Optional[str] = None) -> None:
    """Ask the staff about each save whose review is still owed, the earliest first. Until then an urgent one keeps
    nobody from recording a feeding as done, so the missed-care sweep does this too, and not only the next read."""
    query = {"review": "owed", **({"barn_id": barn_id} if barn_id is not None else {})}
    for row in await db[OWED].find(query).sort("created_at", 1).to_list(None):
        horse = await db.horses.find_one({"id": row["horse_id"], "barn_id": row["barn_id"]}, {"_id": 0})
        await _ask_staff(db, row, horse)


async def settle(db, *, barn_id: str, receipt_id: str) -> Optional[Dict[str, Any]]:
    """Do what this save still owes. Returns the owed row as it now stands, or None when there is none."""
    row = await db[OWED].find_one({"_id": receipt_id, "barn_id": barn_id})
    if not row or row.get("state") == "written" and row.get("review") != "owed":
        return row
    ids = [row.get("version_id"), row.get("before_version_id")]
    version, before = [await db.care_instruction_versions.find_one({"id": i, "barn_id": barn_id}, {"_id": 0}) if i
                       else None for i in ids]
    horse = await db.horses.find_one({"id": row["horse_id"], "barn_id": barn_id}, {"_id": 0})
    if row.get("review") == "owed":
        row["review"] = await _ask_in_order(db, row, horse)
    if row.get("state") == "written":
        return row
    if any(i and not found for i, found in zip(ids, (version, before))) or not (version or before):
        w1._hold("unreadable_version")   # never a notice that says less than what was saved
    people = await readers(db, barn_id, horse, row.get("actor_id")) if horse else []
    title, summary = _words(row, horse or {}, version, before)
    written = set(row.get("told") or [])
    for (link, label), group in (await _by_page(db, [p for p in people if p not in written], horse or {})).items():
        written.update(await _notify(db, group, barn_id=barn_id, event_id=receipt_id, link=link, link_label=label,
                                     title=title, summary=summary))
    return {**row, **await _record(db, receipt_id, people=people, written=written)}


async def _record(db, receipt_id: str, *, people: List[str], written: set) -> Dict[str, Any]:
    """What this try found. Never written back into owed: a try that read the row before another finished it leaves
    the finished one as it is."""
    done = set(people) <= written
    update = {"told": sorted(written & set(people)), "state": "written" if done else "owed",
              **({"written_at": w1.stamp(datetime.now(timezone.utc))} if done else {})}
    await db[OWED].update_one({"_id": receipt_id, "state": {"$ne": "written"}}, {"$set": update, "$inc": {"tries": 1}})
    return update


async def settle_for_horse(db, *, barn_id: str, horse_id: str) -> None:
    """Try again what this horse's saves still owe, the earliest first, so staff are asked about them in that order. A
    failure leaves them owed, and is logged: a merge waits on both."""
    for row in await db[OWED].find({"barn_id": barn_id, "horse_id": horse_id,
                                    "$or": [{"state": "owed"}, {"review": "owed"}]},
                                   {"_id": 0, "id": 1, "created_at": 1}).sort("created_at", 1).to_list(None):
        try:
            settled = await settle(db, barn_id=barn_id, receipt_id=row["id"])
        except Exception:   # owed, and tried again at the next read
            _log.exception("Hay owner notice %s could not be written", row["id"])
            continue
        if (settled or {}).get("state") == "owed":
            _log.warning("Hay owner notice %s is still owed after %s tries", row["id"], settled.get("tries"))


async def told(db, *, barn_id: str, version_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Per version: whether its owner-side notice is written ("told"), still owed ("owed"), or not kept (absent). How
    many were told, never whether they read it. An end's notice names no version, so it is not in here."""
    rows = await db[OWED].find({"barn_id": barn_id, "version_id": {"$in": version_ids}},
                               {"_id": 0, "version_id": 1, "state": 1, "told": 1, "written_at": 1}).to_list(None)
    if not version_ids:
        rows = []
    return {r["version_id"]: {"state": "told" if r.get("state") == "written" else "owed",
                              "people": len(r.get("told") or []), "at": r.get("written_at")} for r in rows}
