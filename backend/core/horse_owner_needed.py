"""core/horse_owner_needed.py — horses that still need an owner (founder C66, option b, 3 Nov 2026).

A horse may be imported with no owner; it is then "owner needed" and stays on management's to-do until an owner is
set. Read from the records (any owner field set clears it), through the same fenced horse read every other barn
read uses, so a removed custodian never sees a horse here either.
"""
from __future__ import annotations

from typing import Any, Dict, List

from core.horse_scope import horse_read_filter

# A horse no longer in the barn's care is not an owner to-do: the turnout plans' tests (archived, merged into
# another profile) plus a recorded death and an archived or inactive status. Retired horses still need an owner.
STILL_HERE_FIELDS = ("archived_at", "lifecycle_state", "life_status", "status")


def horse_still_here(horse: Dict[str, Any]) -> bool:
    return not horse.get("archived_at") and horse.get("lifecycle_state") != "merged" \
        and horse.get("life_status") != "deceased" and (horse.get("status") or "active") not in ("archived", "inactive")


async def owner_needed(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    projection = {"_id": 0, "id": 1, "name": 1, **{f: 1 for f in STILL_HERE_FIELDS},
                  **{f: 1 for f in OWNER_FIELDS + OWNER_LIST_FIELDS}}
    rows = await db.horses.find(horse_read_filter(user), projection).to_list(2000)
    found = [{"horse_id": h.get("id"), "name": h.get("name"), "reason": "No owner is set for this horse."}
             for h in rows if h.get("id") and horse_still_here(h)
             and not any(h.get(f) for f in OWNER_FIELDS) and not any(h.get(f) for f in OWNER_LIST_FIELDS)]
    return sorted(found, key=lambda h: str(h.get("name") or "").lower())
