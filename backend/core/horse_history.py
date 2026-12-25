"""core/horse_history.py — identity, passport and lifecycle events in a horse's Activity & History (FF-06-R003).

Founder C82 (4 Nov 2026): these events join the horse's history. They are stored apart from task events
(``horse_lifecycle_events``, and ``horse_life_facts`` behind ``lifecycle_facts``), so they are shaped here into timeline
items. Every title is built here from structured facts, never from typed text. Barn staff also get the reason as a
note; the owner side gets the title alone, and a merge never names the other horse.

A life fact is placed on the date it asserts when that is a whole day (``asserted_at``, the midday of that barn day, so
it stays on that day); a year or a month is said in its title and the fact sits at the time it was recorded.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any, Dict, List, Optional

CATEGORY = "identity"
ROW_LIMIT = 500
LIFE_TITLES = {"birth": "Birth recorded", "retirement": "Retirement recorded", "return_to_work": "Return to work recorded",
               "disappearance": "Disappearance recorded", "found": "Found again", "death": "Death recorded"}


def _item(row_id: Any, event_type: str, when: Any, title: str, horse_id: str, *, note: Optional[str] = None,
          actor: Optional[str] = None, staff: bool = False, asserted_at: Optional[str] = None,
          asserted_date: Optional[str] = None, people: bool = False) -> Dict[str, Any]:
    snapshot: Dict[str, Any] = {"title": title}
    if staff and note:
        snapshot["notes"] = note
    item = {"id": f"identity-{row_id}", "event_type": event_type, "category": CATEGORY, "occurred_at": when,
            "subject_horse_ids": [horse_id], "payload_snapshot": snapshot}
    if staff or people:   # people: the recorder is named for a reader who reads names (core/history_people)
        item["actor_user_id"] = actor
    if asserted_at:
        item["asserted_at"] = asserted_at
        item["asserted_date"] = asserted_date   # a day with no clock time: the screen says the day, never an hour
    return item


def _fields(updates: Any) -> str:
    names = sorted(str(k).replace("_", " ") for k in (updates or {}))
    return ", ".join(names)


def _changed_by(payload: Dict[str, Any]) -> str:
    """Founder C83: who changed it is part of the record, and the barn acting for no owner on file says so."""
    source = payload.get("source")
    if source not in ("identity_edit", "identity_request"):
        return "Identity corrected"
    who = "Changed by the barn, no owner on file" if payload.get("acting") == "management_for_no_owner" else "Changed by the owner"
    return f"{who}, at the barn's request" if source == "identity_request" else who


def _lifecycle_item(row: Dict[str, Any], horse_id: str, staff: bool, passport_reader: bool,
                    people: bool = False) -> Optional[Dict[str, Any]]:
    kind, payload = row.get("event_type"), row.get("payload") or {}
    if kind == "horse.correction_applied":
        fields = _fields(payload.get("updates"))
        title = f"{_changed_by(payload)}: {fields}" if fields else _changed_by(payload)
    elif kind == "horse.correction_recorded":
        title = "Identity note recorded"
    elif kind == "horse.identity_request_declined":
        fields = ", ".join(sorted(str(f).replace("_", " ") for f in payload.get("fields") or []))
        title = f"A requested change was declined: {fields}" if fields else "A requested change was declined"
    elif kind == "horse.identity_request_withdrawn":   # FF-06-R007: the person who asked took it back
        fields = ", ".join(sorted(str(f).replace("_", " ") for f in payload.get("fields") or []))
        title = f"A requested change was withdrawn: {fields}" if fields else "A requested change was withdrawn"
    elif kind == "horse.passport_recorded":
        title = "Passport recorded"
    elif kind == "horse.merge_applied":
        title = "A duplicate profile was merged into this horse" + (", and its owner came across" if payload.get("owner_copied") else "")
    elif kind == "horse.merge_records_moved":
        left, ended = payload.get("left") or 0, payload.get("ended") or 0
        title = f"Records moved from the merged profile: {payload.get('moved') or 0}" + (f", {left} left for someone to sort out" if left else "")
        if ended:   # 21k: exact doubles of work the kept horse already had ended on the merged side
            title += f", {ended} ended as a duplicate of work this horse already had"
    elif kind == "horse.transfer_completed":
        title = "Ownership transferred"
    else:
        return None
    note = payload.get("reason") if kind != "horse.passport_recorded" else None
    if payload.get("source") in ("identity_edit", "identity_request") and not passport_reader:
        note = None   # this note is part of the passport (founder C83), which a trainer or a groom does not read
    return _item(row.get("id"), kind, row.get("created_at"), title, horse_id, note=note if isinstance(note, str) else None,
                 actor=row.get("actor_user_id"), staff=staff, people=people)


def _life_item(fact: Dict[str, Any], horse_id: str, zone, staff: bool, people: bool = False) -> Dict[str, Any]:
    title = LIFE_TITLES.get(fact.get("event"), "Life event recorded")
    asserted, asserted_at = str(fact.get("asserted_date") or ""), None
    try:
        day = date.fromisoformat(asserted)
    except ValueError:
        if asserted:
            title = f"{title} ({asserted})"   # a year or a month: said, never placed on a guessed day
    else:
        asserted_at = datetime.combine(day, time(12), zone).astimezone(timezone.utc).isoformat()
    if fact.get("source") == "reported":
        title = f"{title}, reported"
    if fact.get("superseded_by"):
        title = f"{title} (later corrected)"
    return _item(fact.get("id"), f"life_fact.{fact.get('event')}", fact.get("recorded_at"), title, horse_id,
                 note=fact.get("correction_reason") or fact.get("note"), actor=fact.get("recorded_by_user_id"), staff=staff,
                 asserted_at=asserted_at, asserted_date=asserted if asserted_at else None, people=people)


async def events(db, *, horse_id: str, barn_id: str, zone, staff: bool, passport_reader: bool = False,
                 people: bool = False) -> List[Dict[str, Any]]:
    """This horse's identity, passport and lifecycle events as timeline items: lifecycle rows of this barn, and the
    horse's life facts. ``staff`` adds the reason and the recorder; the caller has already decided the reader may see
    the horse's history, and that the horse is in this barn. ``people`` keeps the recorder's account on each item for a
    reader who reads names (FF-06-R003); the caller names it and takes the account off again."""
    from core import hlc_features, horse_life_facts as life
    rows = await db.horse_lifecycle_events.find({"horse_id": horse_id, "barn_id": barn_id}, {"_id": 0}).sort("created_at", -1).to_list(ROW_LIMIT)
    items = [i for i in (_lifecycle_item(r, horse_id, staff, passport_reader, people) for r in rows) if i]
    if hlc_features.enabled(life.FEATURE):
        # A life fact follows the horse to a new barn, as the life-fact page and the passport read it.
        facts = await db[life.COLLECTION].find({"horse_id": horse_id}, {"_id": 0}).sort("recorded_at", -1).to_list(ROW_LIMIT)
        items.extend(_life_item(f, horse_id, zone, staff, people) for f in facts)
    return items
