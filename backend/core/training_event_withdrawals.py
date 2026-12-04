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

from typing import Any, Dict, List, Optional

from fastapi import HTTPException

DOWNSTREAM = {
    "transport": "not_recorded_in_equinesync",
    "shared_costs": "not_recorded_in_equinesync",
    "event_duties": "not_recorded_in_equinesync",
    "refunds": "never_automatic",
    "notices": "not_sent",
}
SCHEDULE_FIELDS = ("start_date", "end_date", "location")


async def scoped_preview(db, user, event, entries, names, *, entry_id=None, session=None):
    from core import training_shared_allocations as allocations
    from core.training_events import _digest

    result = preview(event, entries, names, entry_id=entry_id)
    if allocations.available(user):
        await allocations.current_trainer(db, user, session)
        if entry_id is None:
            saved = await allocations.summaries(db, event, session=session)
        else:
            entry = next(e for e in entries if e["id"] == entry_id)
            saved, amounts = await allocations.entry_impact(db, event, entry, session)
            if amounts:
                result["shared_allocation_approved_cents"] = amounts
        if saved:
            result["downstream"]["shared_costs"] = "approved_allocations"
            result["shared_allocations"] = [
                {"allocation_id": row["id"], "version": row["version"], "label": row["label"]} for row in saved
            ]
            result["preview_version"] = _digest([result["preview_version"], result["shared_allocations"]])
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


def preview(event: Dict[str, Any], entries: List[Dict[str, Any]], names: Dict[str, Dict[str, str]],
            *, entry_id: Optional[str] = None) -> Dict[str, Any]:
    """Pure: the impact of cancelling the event, or of withdrawing one entry."""
    from core import training_events as te
    active = [e for e in entries if e.get("active")]
    affected = [e for e in active if entry_id is None or e["id"] == entry_id]
    if entry_id is not None and not affected:
        raise HTTPException(404, "Entry not found")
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
    freed: Dict[str, int] = {}
    for entry in affected:
        if entry["state"] == te.ENTERED:
            freed[entry["division_id"]] = freed.get(entry["division_id"], 0) + 1
    waiting = []
    if entry_id is not None:
        for division_id, count in freed.items():
            queue = [e for e in active if e["division_id"] == division_id and e["state"] == te.WAITLISTED and e["id"] != entry_id]
            others = [e for e in active if e["division_id"] == division_id and e["id"] != entry_id
                      and e["state"] in (te.INTERESTED, te.REQUESTED, te.AWAITING_TRAINER)]
            waiting.append({"division": (divisions.get(division_id) or {}).get("name"), "places_freed": count,
                            "waiting": len(queue), "other_requests": len(others), "admitted_automatically": 0})
    from core.training_events import _digest
    # The version covers everything the preview shows, including who is
    # waiting, so any change to the event's active entries makes it stale.
    version = _digest([event["id"], event.get("version"), event.get("status"), entry_id,
                       sorted((e["id"], e.get("version"), e["state"]) for e in active)])
    return {
        "scope": "entry" if entry_id else "event",
        "preview_version": version,
        "event_version": event.get("version"),
        "affected": rows,
        "counts": {state: sum(1 for r in rows if r["state"] == state) for state in sorted({r["state"] for r in rows})},
        "show_office_to_contact": sum(1 for r in rows if r["show_office_confirmed"]),
        "families": len({e["rider_id"] for e in affected}),
        "places_freed": sum(freed.values()),
        "waitlist": waiting,
        "downstream": dict(DOWNSTREAM),
    }
