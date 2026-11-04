#!/usr/bin/env python3
"""Read-only count: horses whose owner fields or removed list were left behind by older transfers (lead, 4 Nov 2026).

#1086 makes the FD-27 fence exempt anyone named in the five owner fields, take the new owner off the removed list, and
makes every transfer write all five fields. Rows written before it is deployed stay as they are, and a count run before
then includes rows still being written that way. This script tells the founder how many there are, per barn, so they can
decide whether to repair them. It repairs nothing.

FOUNDER-RUN ONLY, through ``scripts/prod_horse_owner_field_count.sh`` in the shared notes, which reads the read-only
connection from 1Password: never put it on a command line. It is never an app route. It only reads, and it never prints
names, person ids or horse ids: only barn ids and counts.

Per barn:
- ``horses``: horses read;
- ``owner_on_the_list``: someone named in an owner field is also on the removed list. The shared reads exempt them,
  but any direct check of the list that has not moved to the owner rule still refuses them;
- ``owner_fields_disagree``: ``owner_id``, ``primary_owner_id`` and ``owner_user_id``, where set, are not one person.
  A sign of a partial write. It does not prove a seller is left: an owner record in ``owner_id`` with its user in
  ``owner_user_id`` counts here too;
- ``former_owner_still_named``: a finished transfer's previous owner is still in an owner field and is not the current
  ``owner_id``. This may over-count: someone who sold and was later added back as a co-owner counts. It may also miss
  rows: a completed note records ``owner_id`` as the previous owner, which can be an owner record, not the person left
  in another field. ``owner_fields_disagree`` picks those up;
- ``former_owner_on_the_list``: of those, the previous owner is also on the removed list. These are the rows where
  someone the new owner removed passes the fence, so they matter most.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import warnings
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SCALARS = ("owner_id", "primary_owner_id", "owner_user_id")
LISTS = ("secondary_owner_ids", "owner_user_ids")
REMOVED = "removed_custodian_user_ids"
FINISHED_NOTES = {"status": "completed"}           # horse_transfers: the barn's completed note
FINISHED_REQUESTS = {"status": "accepted"}         # horse_transfer_requests: an accepted transfer
COUNTS = ("horses", "owner_on_the_list", "owner_fields_disagree", "former_owner_still_named", "former_owner_on_the_list")


def _ids(value):
    if isinstance(value, (list, tuple, set)):
        return {item for item in value if isinstance(item, str) and item}
    return {value} if isinstance(value, str) and value else set()


def _key(value):
    return value if isinstance(value, str) and value else None


def named_owners(horse):
    """Everyone the five owner fields name. Tolerates a null or malformed field: old rows are why this runs."""
    named = set()
    for field in (*SCALARS, *LISTS):
        named |= _ids(horse.get(field))
    return named


def fields_disagree(horse):
    return len({horse[f] for f in SCALARS if isinstance(horse.get(f), str) and horse.get(f)}) > 1


async def former_owners(db):
    """Each horse's previous owners, from finished transfers of both kinds."""
    out = defaultdict(set)
    async for row in db.horse_transfers.find(FINISHED_NOTES, {"_id": 0, "horse_id": 1, "from_owner_id": 1}):
        if _key(row.get("horse_id")):
            out[row["horse_id"]] |= _ids(row.get("from_owner_id"))
    async for row in db.horse_transfer_requests.find(FINISHED_REQUESTS, {"_id": 0, "horse_id": 1, "from_owner_user_id": 1}):
        if _key(row.get("horse_id")):
            out[row["horse_id"]] |= _ids(row.get("from_owner_user_id"))
    return out


async def count(db):
    former = await former_owners(db)
    projection = {"_id": 0, "id": 1, "barn_id": 1, REMOVED: 1, **{f: 1 for f in (*SCALARS, *LISTS)}}
    out = defaultdict(lambda: defaultdict(int))
    async for horse in db.horses.find({}, projection):
        barn = _key(horse.get("barn_id")) or "unknown"
        named, removed = named_owners(horse), _ids(horse.get(REMOVED))
        left = (former.get(_key(horse.get("id")), set()) & named) - _ids(horse.get("owner_id"))
        out[barn]["horses"] += 1
        out[barn]["owner_on_the_list"] += bool(named & removed)
        out[barn]["owner_fields_disagree"] += fields_disagree(horse)
        out[barn]["former_owner_still_named"] += bool(left)
        out[barn]["former_owner_on_the_list"] += bool(left & removed)
    return {"barns": {barn: {k: counts[k] for k in COUNTS} for barn, counts in sorted(out.items())},
            "totals": {k: sum(c[k] for c in out.values()) for k in COUNTS}}


async def main() -> int:
    from motor.motor_asyncio import AsyncIOMotorClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = None
    try:  # a client parses the URL and can quote part of it: reported by type only
        with warnings.catch_warnings():  # pymongo warns about a bad URL option by quoting its value
            warnings.simplefilter("ignore")
            client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=5000)
        print(json.dumps(await count(client[name]), indent=2, sort_keys=True))
    except Exception as exc:  # never echo a value
        print(f"Count failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
