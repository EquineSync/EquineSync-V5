"""What a horse's owner shares with fellow barn members (FD-2026-10-02-43 item 7).

The barn's horse list is open to its members, but the full record (who owns
the horse, insurance, health and emergency notes, the care plan) went to every
one of them. The owner now decides. A fellow member always sees enough to know
the horse (name, breed, colour, photo, stall); each further group is off until
the owner turns it on. Barn staff and the horse's own people (owner, guardian,
rider, lessee) are not "fellow members" and see the whole record.

An allowlist, never a blocklist: a field added to the horse later is private
until it is placed in a group here.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

FIELD = "member_sharing"
ALWAYS_SHARED = frozenset({"id", "barn_id", "name", "barn_name", "breed", "age", "color", "height_hands", "photo_url", "stall", "status", "created_at"})
GROUPS: Dict[str, Dict[str, Any]] = {
    "owner": {"label": "Who owns this horse", "fields": ("owner_id", "primary_owner_id", "secondary_owner_ids", "owner_name")},
    "training": {"label": "Discipline, training goals, trainer and rider", "fields": ("discipline", "training_goals", "trainer_id", "trainer_name", "rider_id", "rider_name")},
    "care": {"label": "Feed plan, turnout group and behaviour notes", "fields": ("feed_plan", "turnout_group", "behavior_flags")},
    "health": {"label": "Allergies, emergency notes and wellness score", "fields": ("allergies", "emergency_notes", "wellness_score")},
    "insurance": {"label": "Insurance details", "fields": ("insurance",)},
}


def settings_for(horse: Dict[str, Any]) -> Dict[str, bool]:
    stored = horse.get(FIELD) if isinstance(horse.get(FIELD), dict) else {}
    return {key: bool(stored.get(key)) for key in GROUPS}


def describe(horse: Dict[str, Any]) -> Dict[str, Any]:
    current = settings_for(horse)
    return {"horse_id": horse.get("id"),
            "groups": [{"key": key, "label": group["label"], "shared": current[key]} for key, group in GROUPS.items()]}


def clean_settings(body: Dict[str, Any]) -> Dict[str, bool]:
    unknown = sorted(k for k in (body or {}) if k not in GROUPS)
    if unknown:
        raise ValueError(f"Unknown sharing group: {unknown[0]}")
    return {key: bool(value) for key, value in (body or {}).items()}


def member_view(horse: Dict[str, Any]) -> Dict[str, Any]:
    """The record as a fellow barn member sees it."""
    current = settings_for(horse)
    allowed = set(ALWAYS_SHARED)
    for key, group in GROUPS.items():
        if current[key]:
            allowed.update(group["fields"])
    out = {k: v for k, v in horse.items() if k in allowed}
    out["member_view"] = True
    return out


def apply(horses: Iterable[Dict[str, Any]], *, full_access: bool, own_ids: Iterable[str]) -> List[Dict[str, Any]]:
    own = set(own_ids or [])
    return [h if full_access or h.get("id") in own else member_view(h) for h in horses]
