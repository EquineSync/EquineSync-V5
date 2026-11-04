#!/usr/bin/env python3
"""Read-only inventory: barns that may be on the New York default, not a zone they chose.

Barn creation stored America/New_York when nobody chose a zone, and a stored default
cannot be told from a real choice. Family screens now name the barn's zone, so a wrong
default reads as a wrong fact. The founder runs this and decides what to do; it never
writes and tells nobody.

Ids and counts only, no names or emails:

- ``no_zone_stored``: the barn holds no zone, so it reads as New York by default;
- ``new_york_self_serve``: stored New York on a barn its creator made by signing up,
  which is where the default was written for everyone before the form sent a zone;
- ``new_york_other``: stored New York on any other barn;
- ``zones``: how many barns are on each other zone.

    MONGO_URL=... DB_NAME=... python backend/scripts/barn_zone_inventory.py > zones.json
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

NEW_YORK = "America/New_York"


def summarize(barns: List[Dict[str, Any]], legacy: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure. A legacy row's zone wins unless the barn's profile moved to ``barns``, as the app reads it."""
    current = {row["id"]: row for row in barns}
    old = {row["id"]: row for row in legacy if not current.get(row["id"], {}).get("profile_in_barns")}
    out: Dict[str, Any] = {"barns": len(current.keys() | old.keys()), "no_zone_stored": [], "new_york_self_serve": [], "new_york_other": [], "zones": {}}
    for barn_id in sorted(current.keys() | old.keys()):
        row = current.get(barn_id, {})
        zone = old.get(barn_id, {}).get("timezone") or row.get("timezone")
        if not zone:
            out["no_zone_stored"].append(barn_id)
        elif zone != NEW_YORK:
            out["zones"][zone] = out["zones"].get(zone, 0) + 1
        elif row.get("source") == "self_serve_signup":
            out["new_york_self_serve"].append(barn_id)
        else:
            out["new_york_other"].append(barn_id)
    return out


async def main() -> int:
    from motor.motor_asyncio import AsyncIOMotorClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = AsyncIOMotorClient(url, readPreference="secondaryPreferred")
    db = client[name]
    fields = {"_id": 0, "id": 1, "timezone": 1, "source": 1, "profile_in_barns": 1}
    barns = await db.barns.find({"id": {"$type": "string"}}, fields).to_list(None)
    legacy = await db.barn.find({"id": {"$type": "string"}}, fields).to_list(None)
    client.close()
    print(json.dumps(summarize(barns, legacy), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
