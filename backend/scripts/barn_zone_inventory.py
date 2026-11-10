#!/usr/bin/env python3
"""Read-only inventory: barns that may be on the New York default, not a zone they chose.

Barn creation stored America/New_York when nobody chose a zone. Family screens now name
the barn's zone, so a wrong default reads as a wrong fact. The founder runs this and
decides what to do; it never writes and tells nobody.

Personal account rows and disabled barns are left out, and ``left_out`` counts them. A
barn with no name stays in: those are the barns that never finished setup. Ids, dates
and counts only, no names or emails:

- ``no_zone_stored``: the barn holds no zone, so it reads as New York by default;
- ``new_york_self_serve``: stored New York on a barn its creator made by signing up;
- ``new_york_provisioned``: stored New York on any other barn. These got the same
  default, so this is not evidence of a choice;
- ``zones``: how many barns are on each other zone.

Each row gives ``created_at`` and two facts, neither proof of a choice: ``clock_card_saved``,
someone saved the barn clock card, which shows the zone; and ``updated_since_created``,
the barn's record changed for any reason, including an admin re-enabling it. A barn created
in a New York browser once the form sends a zone is a real choice but lands here too, so
read ``created_at`` against that release's date.

Run it on production only through the guarded wrapper, scripts/prod_barn_zone_inventory.sh in
the group's shared notes, which reads the read-only connection from 1Password. A connection
string never goes on a command line.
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
CLOCK_SAVE = "notification_barn_clock_command"  # what the barn clock card leaves on the barn when it saves


def summarize(barns: List[Dict[str, Any]], legacy: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pure. A legacy row's zone wins unless the barn's profile moved to ``barns``, as the app reads it."""
    current = {row["id"]: row for row in barns}
    old = {row["id"]: row for row in legacy if not current.get(row["id"], {}).get("profile_in_barns")}
    out: Dict[str, Any] = {"barns": 0, "left_out": {"personal": 0, "disabled": 0}, "no_zone_stored": [], "new_york_self_serve": [],
                           "new_york_provisioned": [], "zones": {}}
    for barn_id in sorted(current.keys() | old.keys()):
        row = {**old.get(barn_id, {}), **current.get(barn_id, {})}
        if barn_id.startswith("acct_owner_") or row.get("account_type") == "individual_owner":
            out["left_out"]["personal"] += 1
            continue
        if str(row.get("status") or "").strip().lower() == "disabled":
            out["left_out"]["disabled"] += 1
            continue
        out["barns"] += 1
        zone = old.get(barn_id, {}).get("timezone") or row.get("timezone")
        where = {"id": barn_id, "created_at": row.get("created_at"), "clock_card_saved": bool(row.get(CLOCK_SAVE)),
                 "updated_since_created": bool(row.get("updated_at"))}
        if not zone:
            out["no_zone_stored"].append(where)
        elif zone != NEW_YORK:
            out["zones"][zone] = out["zones"].get(zone, 0) + 1
        elif row.get("source") == "self_serve_signup":
            out["new_york_self_serve"].append(where)
        else:
            out["new_york_provisioned"].append(where)
    return out


def report(barns: List[Dict[str, Any]], legacy: List[Dict[str, Any]]) -> str:
    """The summary as JSON. A stored date may be a real date, not a string."""
    return json.dumps(summarize(barns, legacy), indent=2, sort_keys=True, default=str)


async def main() -> int:
    from motor.motor_asyncio import AsyncIOMotorClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = AsyncIOMotorClient(url, readPreference="secondaryPreferred")
    db = client[name]
    fields = {"_id": 0, "id": 1, "status": 1, "account_type": 1, "timezone": 1, "source": 1, "profile_in_barns": 1, "created_at": 1, "updated_at": 1, CLOCK_SAVE: 1}
    barns = await db.barns.find({"id": {"$type": "string"}}, fields).to_list(None)
    legacy = await db.barn.find({"id": {"$type": "string"}}, fields).to_list(None)
    client.close()
    print(report(barns, legacy))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
