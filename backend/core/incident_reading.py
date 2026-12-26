"""What someone who isn't barn staff reads of an incident (FF-41-R003 PR 1, #1700 7904421907; lead 8019504214).

Built from lists of allowed fields, so a field added to the incident row later stays the staff's until it is added
here. Staff read the whole row.

- The owner side and a rider of the horse (``barn_scope.own_horse_ids``) read what kind, how serious, when, where,
  what happened, what was done, whether it is resolved, and a medication error's facts as recorded.
- Someone whose only link is having reported it reads what they reported and whether it is resolved: not the
  follow-up, the resolution or the type facts, since that is another family's care. "Where" is a loose horse's
  last-seen place; an incident has no other place yet (FF-41-R001 PR 2 adds one, and adds it here).

Nobody but staff reads escalation steps and notes, evidence, emergency contacts or any person's name.
"""
from __future__ import annotations

from typing import Any, Collection, Dict, Optional

REPORTED = ("id", "horse_id", "horse_name", "type", "title", "description", "severity", "occurred_at")
DONE = ("follow_up", "resolution", "resolved_at")
MEDICATION_FACTS = ("medication_name", "dose_given", "dose_expected", "route")
# The lists the production incident screen (IncidentDetail.jsx) reads. Each is kept, empty, so an older copy of the app
# never breaks on a missing one: it reads emergency_contacts.length with no guard (#1700 8031586656). Nothing private.
OLDER_APP_LISTS = ("escalations", "evidence", "emergency_contacts", "escalation_levels", "safety_stops")


def _facts(row: Dict[str, Any], kind: str, keys) -> Optional[Dict[str, Any]]:
    facts = row.get(kind) if row.get("type") == kind else None
    if not isinstance(facts, dict):
        return None
    return {key: facts[key] for key in keys if facts.get(key) not in (None, "")}


def view(row: Dict[str, Any], *, owner_side: bool) -> Dict[str, Any]:
    """The incident as this reader reads it: the owner side's view, or the view of someone who only reported it."""
    out = {key: row.get(key) for key in REPORTED}
    if owner_side:
        out.update({key: row.get(key) for key in DONE})
        out["status"] = row.get("status")
        out["loose_horse"] = _facts(row, "loose_horse", ("last_seen_location", "containment"))
        out["medication_error"] = _facts(row, "medication_error", MEDICATION_FACTS)
    else:
        out["status"] = "resolved" if row.get("status") == "resolved" else "open"  # not how it was handled
        out["loose_horse"] = _facts(row, "loose_horse", ("last_seen_location",))
        out["medication_error"] = None
    out.update({key: [] for key in OLDER_APP_LISTS})
    return out


def view_for(row: Dict[str, Any], own_horse_ids: Collection[str]) -> Dict[str, Any]:
    """The owner side's view when the incident names one of the reader's own horses; otherwise the reporter's."""
    return view(row, owner_side=bool(row.get("horse_id")) and row["horse_id"] in own_horse_ids)
