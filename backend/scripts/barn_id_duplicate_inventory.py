#!/usr/bin/env python3
"""Read-only inventory: barns rows that share an id (approved on #1670, 7807512970; the lead on #2101, 7807824714).

From this release, ``barns.id`` is unique. Rows that already share an id fail that index's build at startup, which is
reported as the "barn_ids" block. The new build still goes live (Render's health check is ``/api/health/live``,
render.yaml), but ``/api/health/ready`` answers 503 until the rows are repaired by hand, so the deploy workflow's
readiness gate fails. Run this against the database a release will deploy on, before that release, and repair what it
lists by hand; it never writes.

Rows with no ``id`` count too: the index reads a missing id as null, so two of them share one.

For each shared id it lists every row in ``_id`` order (ObjectIds oldest first; a string ``_id``, such as Connect
onboarding's, sorts before them; a plain ``find_one({"id": ...})`` usually returns the first), with ids, scopes and the
plan pointer only, no names or emails, and how many subscription rows name that id.

It also lists the indexes already on ``barns.id`` (``id_indexes``) with their options, and says whether startup's build
passes over them (``startup_builds``). It passes only with none, or with the plain unique ``id_1`` a save makes (the
barn clock's, ``cas_fields``, a care editor's). A unique one under another name fails it (MongoDB error 85), and so does
an ``id_1`` that is not unique or is sparse, partial or collated (86). Then readiness answers 503 and those saves answer
500 until it is dropped by hand.

    MONGO_URL=... DB_NAME=... python backend/scripts/barn_id_duplicate_inventory.py > barn_id_duplicates.json
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIELDS = ("created_at", "created_by", "owner_user_id", "billing_scope", "account_type", "subscription_id",
          "subscription_tier_code", "stripe_customer_id")


async def inventory(db) -> Dict[str, Any]:
    shared = await db.barns.aggregate([
        {"$group": {"_id": {"$ifNull": ["$id", None]}, "rows": {"$sum": 1}}},
        {"$match": {"rows": {"$gt": 1}}},
        {"$sort": {"_id": 1}},
    ], allowDiskUse=True).to_list(length=None)
    barns: List[Dict[str, Any]] = []
    for group in shared:
        barn_id = group["_id"]
        which = {"id": barn_id} if barn_id is not None else {"$or": [{"id": None}, {"id": {"$exists": False}}]}
        rows = await db.barns.find(which, {**{f: 1 for f in FIELDS}, "_id": 1}).sort("_id", 1).to_list(length=None)
        barns.append({
            "id": barn_id,
            "rows": [{"_id": str(r["_id"]), **{f: r.get(f) for f in FIELDS}} for r in rows],
            "subscriptions_naming_it": (await db.subscriptions.count_documents({"barn_id": barn_id})
                                        if barn_id is not None else None),
        })
    id_indexes = [{"name": name, "unique": bool(index.get("unique")), "sparse": bool(index.get("sparse")),
                   "partialFilterExpression": index.get("partialFilterExpression"), "collation": index.get("collation")}
                  for name, index in sorted((await db.barns.index_information()).items())
                  if list(index.get("key", [])) == [("id", 1)]]
    plain_id_1 = {"name": "id_1", "unique": True, "sparse": False, "partialFilterExpression": None, "collation": None}
    return {"duplicate_ids": len(barns), "rows_sharing_an_id": sum(len(b["rows"]) for b in barns), "barns": barns,
            "id_indexes": id_indexes, "startup_builds": id_indexes in ([], [plain_id_1])}


async def _main() -> None:
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.mongo import mongo_client_kwargs
    url = os.environ["MONGO_URL"]
    client = AsyncIOMotorClient(url, **mongo_client_kwargs(url))   # the app's TLS options (an Atlas URL needs them)
    try:
        report = await inventory(client[os.environ["DB_NAME"]])
    finally:
        client.close()
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(_main())
