"""One barn collection (F-25-3): copy the setup wizard's facility profile from
``barn`` onto the matching ``barns`` row, once.

For the profile fields the wizard's collection was the source of truth, so a
non-empty value there is written to ``barns`` (a different value already in
``barns`` is replaced, and reported). Every other field in the old record only
fills a gap. Nothing is deleted: ``barn`` stays in place. Idempotent: a barn
whose ``barns`` row is already marked ``profile_in_barns`` is skipped.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List

from core.tenancy import BARN_PROFILE_FIELDS, BARN_PROFILE_FLAG, _has_value


def plan_for(legacy: Dict[str, Any], platform: Dict[str, Any] | None) -> Dict[str, Any]:
    platform = platform or {}
    copies: Dict[str, Any] = {}
    replaces: List[str] = []
    for key, value in legacy.items():
        if key in ("_id", "id"):
            continue
        if key in BARN_PROFILE_FIELDS:
            if not _has_value(value):
                continue
            if platform.get(key) != value:
                if _has_value(platform.get(key)):
                    replaces.append(key)
                copies[key] = value
        elif key not in platform or not _has_value(platform.get(key)):
            if _has_value(value):
                copies[key] = value
    return {"barn_id": legacy.get("id"), "creates_row": not platform, "copies": copies, "replaces": sorted(replaces)}


async def unify(db, *, apply: bool, now: datetime | None = None) -> Dict[str, Any]:
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    legacy_rows = await db.barn.find({}, {"_id": 0}).to_list(length=10000)
    report: Dict[str, Any] = {"apply": apply, "barns": [], "skipped_already_unified": 0, "platform_only_marked": 0}
    seen = set()
    for legacy in legacy_rows:
        barn_id = legacy.get("id")
        if not barn_id:
            continue
        seen.add(barn_id)
        platform = await db.barns.find_one({"id": barn_id}, {"_id": 0})
        if platform and platform.get(BARN_PROFILE_FLAG):
            report["skipped_already_unified"] += 1
            continue
        item = plan_for(legacy, platform)
        report["barns"].append({"barn_id": barn_id, "creates_row": item["creates_row"],
                                "fields_copied": sorted(item["copies"]), "fields_replaced": item["replaces"]})
        if apply:
            await db.barns.update_one(
                {"id": barn_id},
                {"$set": {**item["copies"], "id": barn_id, BARN_PROFILE_FLAG: True, "barn_unified_at": stamp}},
                upsert=True,
            )
            await db.audit_log.insert_one({
                "ts": stamp, "action": "admin.barn.collections_unified", "actor_email": "(cli)", "actor_role": "(cli)",
                "resource_type": "barn", "resource_id": barn_id, "barn_id": barn_id, "outcome": "success",
                "metadata": {"fields_copied": sorted(item["copies"]), "fields_replaced": item["replaces"],
                             "created_row": item["creates_row"], "script": "scripts/unify_barn_collections.py"},
            })
    # A barn that only ever had a ``barns`` row has nothing to copy; marking it
    # saves the fallback lookup on every read.
    platform_rows = await db.barns.find({}, {"_id": 0, "id": 1, BARN_PROFILE_FLAG: 1}).to_list(length=10000)
    for row in platform_rows:
        if row.get("id") in seen or row.get(BARN_PROFILE_FLAG):
            continue
        report["platform_only_marked"] += 1
        if apply:
            await db.barns.update_one({"id": row["id"]}, {"$set": {BARN_PROFILE_FLAG: True, "barn_unified_at": stamp}})
    return report
