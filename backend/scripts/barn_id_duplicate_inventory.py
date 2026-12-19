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

It also lists the indexes on ``barns.id``, and any index named ``id_1`` (``id_indexes``), with their keys and options,
and says whether startup's build passes over them (``startup_builds``), as MongoDB 7.0 answers it. Startup's index is
unique ``id_1`` on ``id``: not sparse, no partial filter, and the collection's default collation
(``collection_collation``, none unless ``barns`` was made by hand). The build fails beside that same index under another
name, whatever other options that one has, a TTL included (MongoDB error 85), and beside an ``id_1`` that is anything
else: not unique, sparse, partial (an empty filter included), another collation, another option, or another key (85,
86). It passes with none, with the plain unique ``id_1`` a save makes (the barn clock's, ``cas_fields``, a care
editor's), and beside other indexes on ``id`` under other names (not unique, or unique but sparse, partial or with
another collation). When it fails, readiness answers 503 and those saves answer 500 until the index is dropped by hand.

    MONGO_URL=... DB_NAME=... python backend/scripts/barn_id_duplicate_inventory.py > barn_id_duplicates.json
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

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
    id_indexes = [{"name": name, "key": _key(index), "unique": bool(index.get("unique")),
                   "sparse": bool(index.get("sparse")), "partialFilterExpression": index.get("partialFilterExpression"),
                   "collation": index.get("collation"),
                   "other_options": sorted(set(index) - _COMPARED - _IGNORED)}
                  for name, index in sorted((await db.barns.index_information()).items())
                  if name == "id_1" or _key(index) == [["id", 1]]]
    # Startup's index takes the collection's default collation, if it has one (none unless barns was made by hand).
    collection_collation = (await db.barns.options()).get("collation")
    return {"duplicate_ids": len(barns), "rows_sharing_an_id": sum(len(b["rows"]) for b in barns), "barns": barns,
            "id_indexes": id_indexes, "collection_collation": collection_collation,
            "startup_builds": not any(_blocks_startup(index, collection_collation) for index in id_indexes)}


# The options these entries name, and those MongoDB leaves out of its comparison. Any other (a TTL, say) makes an
# ``id_1`` another index than startup's, which MongoDB refuses to build over; under another name it changes nothing
# (_blocks_startup).
_COMPARED = {"key", "unique", "sparse", "partialFilterExpression", "collation"}
_IGNORED = {"v", "ns", "name", "hidden", "background"}


def _key(index: Dict[str, Any]) -> List[List[Any]]:
    return [[field, _direction(direction)] for field, direction in index.get("key", [])]


def _direction(direction: Any) -> Any:
    """A key's direction by value (1, 1.0 and a stored Decimal128 1 are the same); "hashed" or "text" as written."""
    if isinstance(direction, str):
        return direction
    try:
        value = float(str(direction))
    except ValueError:
        return str(direction)
    return int(value) if value.is_integer() else value


def _blocks_startup(index: Dict[str, Any], collection_collation: Optional[Dict[str, Any]] = None) -> bool:
    """Whether MongoDB refuses startup's index (core/tenancy.ensure_barn_id_index: unique ``id_1`` on ``id``) beside
    this one, as measured on MongoDB 7.0. A false "no" is the answer this report must never give: the release would
    deploy into a readiness 503.

    What identifies an index is its key, unique, sparse, whether it has a partial filter (an empty one, ``{}``, is a
    filter all the same: 86) and its collation. Startup's index has the collection's default collation, or none (the
    simple collation, which MongoDB stores as none). Under another name, an index those make startup's own is refused
    beside it (85), whatever other options it has (a TTL, hidden); any other index on ``id`` (not unique, or unique
    but sparse, partial or with another collation) stays beside it. The name ``id_1`` is refused unless it is
    startup's index exactly, with no other option but ``hidden`` (85, 86), as the plain unique ``id_1`` a save makes
    is."""
    identifies_as_startups = (index["key"] == [["id", 1]] and index["unique"] and not index["sparse"]
                              and index["partialFilterExpression"] is None
                              and _same_collation(index["collation"], collection_collation))
    if index["name"] == "id_1":
        return not (identifies_as_startups and not index["other_options"])
    return identifies_as_startups


def _same_collation(index_collation: Any, collection_collation: Any) -> bool:
    """Both as MongoDB lists them (every field filled in), or both none."""
    if index_collation is None or collection_collation is None:
        return index_collation is None and collection_collation is None
    return dict(index_collation) == dict(collection_collation)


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
