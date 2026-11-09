"""Founder 14d (9 Nov 2026): who recorded a clinical entry, as they were when they recorded it.

A new medication, vet record or injury stores the author's id and name (FF-06-R008), their role, and the organisation
they recorded it for (the barn's name at the time). A provider's row uses the same shape with its practice as the
organisation (``org_name``). They are written whether or not the switch is on, so an entry made while it is off keeps
its history. The role and organisation are read by the owner side only, with the switch on: every other read that
returns these rows whole strips them (``without_snapshot``; routes/care.py ``without_author`` and the list and create
routes).

When a horse moves or is sold, the copy its new barn receives carries no author (``horse_moves.CARRIED_FIELDS``):
that barn's staff never read who at the old barn recorded it. The author goes instead to ``AUTHORS``, keyed by the
record the copy began as, and only the owner's read looks there (``historical_attribution``, off by default).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional

from core import hlc_features

AUTHOR_FIELDS = ("created_by_user_id", "created_by_name", "created_by_role", "created_by_org")
SNAPSHOT_FIELDS = ("created_by_role", "created_by_org")   # new with 14d: only the owner side reads them, switch on
AUTHORS = "clinical_record_authors"
FEATURE = hlc_features.HISTORICAL_ATTRIBUTION
log = logging.getLogger(__name__)


def historical_attribution_on() -> bool:
    return hlc_features.enabled(FEATURE)


async def author_snapshot(db, user: Dict[str, Any], *, barn_id: Optional[str] = None,
                          org_name: Optional[str] = None) -> Dict[str, Any]:
    """The author fields for a new clinical row, read from the signed-in account and, for the organisation, the barn's
    name now. ``org_name`` names it directly (a provider's practice). New rows only: older rows keep what they have."""
    org = org_name
    if org is None and barn_id:
        try:
            barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "name": 1})
            org = (barn or {}).get("name") or None
        except Exception:  # noqa: BLE001 - the barn's name is a label: it never stops a clinical record being written
            log.warning("author_snapshot: barn name unread for %s; the row records no organisation", barn_id, exc_info=True)
    return {"created_by_user_id": user.get("id"), "created_by_name": user.get("full_name") or None,
            "created_by_role": user.get("role") or None, "created_by_org": org}


def strip_snapshot(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k not in SNAPSHOT_FIELDS}


def without_snapshot(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rows as they read before 14d: every whole-row read except the owner side's, switch on."""
    return [strip_snapshot(row) for row in rows]


def has_author(row: Dict[str, Any]) -> bool:
    return bool(row.get("created_by_user_id") or row.get("created_by_name"))


async def keep_for_the_owner(db, collection: str, horse_id: str, origin_id: str, row: Dict[str, Any], *,
                             now: str) -> None:
    """A move or sale copies ``row`` to another barn without its author; keep the author here for the owner.
    Once per original record: a horse that leaves and comes back keeps the first one."""
    if not origin_id or not has_author(row):
        return
    await db[AUTHORS].update_one(
        {"collection": collection, "origin_id": origin_id, "horse_id": horse_id},
        {"$setOnInsert": {"collection": collection, "origin_id": origin_id, "horse_id": horse_id,
                          **{k: row.get(k) for k in AUTHOR_FIELDS}, "recorded_at": row.get("created_at"),
                          "kept_at": now}},
        upsert=True)


def _attribution(source: Dict[str, Any], recorded_at: Optional[str]) -> Optional[Dict[str, Any]]:
    if not has_author(source):
        return None
    return {"name": source.get("created_by_name") or None, "role": source.get("created_by_role") or None,
            "org": source.get("created_by_org") or None, "recorded_at": recorded_at}


async def with_attribution(db, collection: str, horse_id: str, rows: Iterable[Dict[str, Any]], *,
                           keep_barn: Optional[str]) -> List[Dict[str, Any]]:
    """The owner's rows, each with ``attribution`` (or None when no author was recorded). A row ``keep_barn`` (the
    horse's current barn) recorded reads its own fields; a carried copy reads the author kept for the record it began
    as; any other row reads none. The raw author fields leave the row, the id included: the owner reads a name, a role,
    an organisation and a date."""
    rows = list(rows)
    origins = sorted({r["carried_origin_id"] for r in rows if r.get("carried_origin_id")})
    kept: Dict[str, Dict[str, Any]] = {}
    if origins:
        async for k in db[AUTHORS].find({"collection": collection, "horse_id": horse_id, "origin_id": {"$in": origins}},
                                        {"_id": 0}):
            kept[k["origin_id"]] = k
    out = []
    for row in rows:
        origin = row.get("carried_origin_id")
        if origin:
            source = kept.get(origin) or {}
            attribution = _attribution(source, source.get("recorded_at") or row.get("created_at"))
        elif keep_barn and row.get("barn_id") == keep_barn:
            attribution = _attribution(row, row.get("created_at"))
        else:
            attribution = None
        out.append({**{k: v for k, v in row.items() if k not in AUTHOR_FIELDS}, "attribution": attribution})
    return out
