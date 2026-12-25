"""Withdrawals and a changed event (FF-17-R010), behind ``TRAINING_FEATURES=events``.

Before staff cancel an event or withdraw an entry they see exactly what the
change touches: the affected entries and their states, which of them the show
office has already confirmed (someone must tell the show office), the places
freed and who is waiting, and how many families are affected. A trainer can
also see approved planning splits when shared expense allocation is enabled.
Nothing is refunded, reallocated, rebooked, cancelled elsewhere or sent: notices go separately
through messaging, and money stays with Finance.

The preview carries a version digest of the event and every affected entry.
Cancelling an event with entries names that version, and applies only if it
still matches, in one transaction on the event fence: every active entry is
withdrawn and the event is cancelled, or nothing changes.

A show-office confirmation records the event's dates and place when it was
recorded. If either changes later, the confirmation shows as needing
re-confirmation (``schedule_changed``) instead of silently standing.
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import PyMongoError

DOWNSTREAM = {
    "transport": "not_recorded_in_equinesync",
    "shared_costs": "not_recorded_in_equinesync",
    "event_duties": "not_recorded_in_equinesync",
    "refunds": "never_automatic",
    "notices": "not_sent",
}
SCHEDULE_FIELDS = ("start_date", "end_date", "location")
CANCELLATION_LIMIT = 5000


async def cancellation_entries(db, event, session):
    from core import training_events as te

    scope = {"event_id": event["id"], "barn_id": event["barn_id"], "active": True}
    fields = {"_id": 0, "id": 1, "version": 1, "state": 1, "division_id": 1,
              "rider_id": 1, "horse_id": 1, "confirmation.state": 1}
    cursor = db[te.ENTRIES].find(scope, fields, session=session).limit(CANCELLATION_LIMIT + 1)
    entries = await cursor.to_list(CANCELLATION_LIMIT + 1)
    if len(entries) > CANCELLATION_LIMIT:
        raise te._changed("cancellation_too_large", "This event has more than 5,000 active entries. "
                          "Whole-event cancellation is unavailable.")
    return entries


async def _division_queue(db, event, entry, session):
    """Count all relevant requests and bind their identities and versions without loading their profiles."""
    from core import training_events as te

    query = {"event_id": event["id"], "barn_id": event["barn_id"], "division_id": entry["division_id"],
             "active": True, "state": {"$in": [te.WAITLISTED, te.INTERESTED, te.REQUESTED, te.AWAITING_TRAINER]}}
    cursor = db[te.ENTRIES].find(query, {"_id": 0, "id": 1, "version": 1, "state": 1}, session=session)
    waiting = other_requests = 0
    fingerprint = hashlib.sha256()
    async for row in cursor.sort("id", 1):
        if row["state"] == te.WAITLISTED:
            waiting += 1
        else:
            other_requests += 1
        fingerprint.update(te._digest([row["id"], row.get("version"), row["state"]]).encode("ascii"))
    return waiting, other_requests, fingerprint.hexdigest()


async def scoped_preview(db, user, event, *, entry=None, entries=None, session):
    """Review one selected entry or the complete bounded cancellation roster."""
    from core import training_shared_allocations as allocations
    from core.training_events import ENTERED, _digest, _subject_names, as_now

    entries = await as_now(db, user, event["id"], [entry] if entry is not None else entries)
    names = await _subject_names(db, user, entries, session=session)
    result = _impact(event, entries, names, entry_id=entry["id"] if entry is not None else None)
    if entry is not None and entry["state"] == ENTERED:
        waiting, others, fingerprint = await _division_queue(db, event, entry, session)
        result["waitlist"].append({"division": result["affected"][0]["division"], "places_freed": 1,
                                   "waiting": waiting, "other_requests": others, "admitted_automatically": 0})
        result["preview_version"] = _digest([result["preview_version"], fingerprint])
    if allocations.available(user):
        try:
            await allocations.current_trainer(db, user, session)
        except PyMongoError:
            # Confirmation writes rely on the driver's transaction retry handling.
            if session.in_transaction:
                raise
            raise HTTPException(503, "Withdrawal impact is temporarily unavailable. Please retry.") from None
        if entry is None:
            saved = await allocations.summaries(db, event, session=session)
        else:
            saved, amounts = await allocations.entry_impact(db, event, entry, session)
            if amounts:
                result["shared_allocation_approved_cents"] = amounts
        if saved:
            result["downstream"]["shared_costs"] = "approved_allocations"
            result["shared_allocations"] = [
                {"allocation_id": row["id"], "version": row["version"], "label": row["label"]} for row in saved
            ]
            reviewed = [result["preview_version"], result["shared_allocations"]]
            if entry is not None:
                reviewed.append(amounts)
            result["preview_version"] = _digest(reviewed)
    return result


def schedule_of(event: Dict[str, Any]) -> Dict[str, Any]:
    return {key: event.get(key) for key in SCHEDULE_FIELDS}


def confirmation_current(event: Dict[str, Any], confirmation: Optional[Dict[str, Any]]) -> Optional[bool]:
    """False when the event's dates or place changed after the show office confirmed.

    None means not applicable (no confirmation) or unknown (a confirmation
    recorded before schedules were kept): treat unknown as "re-check".
    """
    if not confirmation or confirmation.get("state") != "confirmed":
        return None
    recorded = confirmation.get("schedule")
    if recorded is None:
        return None
    return recorded == schedule_of(event)


def _impact(event: Dict[str, Any], affected: List[Dict[str, Any]], names: Dict[str, Dict[str, str]],
            *, entry_id: Optional[str]) -> Dict[str, Any]:
    from core import training_events as te
    divisions = {d["id"]: d for d in event.get("divisions") or []}
    rows = []
    for entry in affected:
        confirmation = entry.get("confirmation") or {}
        rows.append({
            "entry_id": entry["id"], "version": entry.get("version"), "state": entry["state"],
            "division": (divisions.get(entry["division_id"]) or {}).get("name"),
            "rider_name": names["riders"].get(entry["rider_id"], "Rider no longer listed"),
            "horse_name": names["horses"].get(entry.get("horse_id")) if entry.get("horse_id") else None,
            "show_office_confirmed": confirmation.get("state") == te.CONFIRMED,
        })
    version = te._digest([event["id"], event.get("version"), event.get("status"), entry_id,
                          sorted((e["id"], e.get("version"), e["state"]) for e in affected)])
    return {
        "scope": "entry" if entry_id else "event",
        "preview_version": version,
        "event_version": event.get("version"),
        "affected": rows,
        "counts": {state: sum(1 for r in rows if r["state"] == state) for state in sorted({r["state"] for r in rows})},
        "show_office_to_contact": sum(1 for r in rows if r["show_office_confirmed"]),
        "families": len({e["rider_id"] for e in affected}),
        "places_freed": sum(e["state"] == te.ENTERED for e in affected),
        "waitlist": [],
        "downstream": dict(DOWNSTREAM),
    }
