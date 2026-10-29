#!/usr/bin/env python3
"""Read-only duplicate check before Care W1 and Identity readiness indexes.

Run against staging BEFORE an operator installs anything. It reports whether
each unique index W1 and Identity need could be built on the current data:

- ``users_id_unique`` (Identity principal readiness): unique, NON-sparse, so
  documents without an ``id`` (or with ``id: null``) collide with each other too;
- the W1 indexes in ``core.care_w1_activation.INDEXES``, each with its partial
  filter, so only the documents the index would actually cover are compared.

It only reads: aggregations, counts and the existing index list. It never
creates an index or writes a document. It prints counts and the colliding key
values (internal ids, never names or contact details) and never prints the
connection string.

    MONGO_URL=... DB_NAME=... python backend/scripts/care_w1_duplicate_check.py

Exit status: 0 when every index could be built, 1 when any would fail, 2 when
the check itself could not run.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

SAMPLE = 20


def _checks() -> List[Dict[str, Any]]:
    from core.account_memberships import principal_identity_index_spec
    from core.care_w1_activation import INDEXES

    users = principal_identity_index_spec()
    checks = [{"collection": "users", "name": users["name"], "keys": [k for k, _ in users["key"]],
               "filter": {}, "nulls_collide": not users.get("sparse", False)}]
    for collection, keys, options in INDEXES:
        checks.append({"collection": collection, "name": options["name"], "keys": [k for k, _ in keys],
                       "filter": options.get("partialFilterExpression") or {}, "nulls_collide": True})
    return checks


async def check_index(db, check: Dict[str, Any]) -> Dict[str, Any]:
    """Would this unique index build? Read-only."""
    # A unique index stores a missing field as null, so both collide alike.
    group_id = {key: {"$ifNull": [f"${key}", None]} for key in check["keys"]}
    pipeline = [{"$match": check["filter"]}] if check["filter"] else []
    pipeline += [{"$group": {"_id": group_id, "count": {"$sum": 1}}},
                 {"$match": {"count": {"$gt": 1}}},
                 {"$sort": {"count": -1}}]
    collisions = await db[check["collection"]].aggregate(pipeline, allowDiskUse=True).to_list(length=None)
    if not check["nulls_collide"]:
        collisions = [c for c in collisions if any(v is not None for v in c["_id"].values())]
    existing = (await db[check["collection"]].index_information()).get(check["name"])
    return {"collection": check["collection"], "index": check["name"], "keys": check["keys"],
            "already_installed": existing is not None,
            "colliding_keys": len(collisions),
            "documents_in_collisions": sum(c["count"] for c in collisions),
            "sample": [{"key": c["_id"], "count": c["count"]} for c in collisions[:SAMPLE]],
            "would_build": not collisions}


async def run(db) -> Dict[str, Any]:
    results = [await check_index(db, check) for check in _checks()]
    return {"database": db.name, "read_only": True, "indexes": results,
            "all_would_build": all(r["would_build"] for r in results)}


def main() -> int:
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME. Nothing was read.", file=sys.stderr)
        return 2
    import motor.motor_asyncio

    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(url, serverSelectionTimeoutMS=10000)
        try:
            return await run(client[name])
        finally:
            client.close()
    try:
        report = asyncio.run(go())
    except Exception as error:  # report the type only; messages can echo the URL
        print(f"The check could not run: {type(error).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, default=str))
    return 0 if report["all_would_build"] else 1


if __name__ == "__main__":
    sys.exit(main())
