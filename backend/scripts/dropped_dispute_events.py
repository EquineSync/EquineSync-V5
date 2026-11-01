#!/usr/bin/env python3
"""Read-only count: chargeback events the platform webhook acknowledged and dropped
(FF-34-R005, slice C1; lead, 1 Nov 2026).

Until slice C1, a ``charge.dispute.*`` event for a charge that did not pay a subscription
(a barn or trainer invoice, a trainer package, a provider invoice) was acknowledged with
``processing_status = not_subscription_event`` and nothing else happened. The founder runs
this against production to learn whether any chargeback was missed since cutover; it never
writes, and prints no connection string, names or emails: only event and dispute ids and dates.

The webhook log keeps the event type, date and the Stripe object id (the dispute id), not the
payment intent, so this script cannot say which of our records a dispute concerns; it lists the
dispute ids to look up in the Stripe dashboard (each one there names its payment).

    MONGO_URL=... DB_NAME=... python backend/scripts/dropped_dispute_events.py [--since 2026-09-18] > dropped.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

DROPPED = "not_subscription_event"


async def inventory(db, since: str | None) -> dict:
    query = {"event_type": {"$regex": "^charge\\.dispute\\."}, "processing_status": DROPPED}
    if since:
        query["event_created_at"] = {"$gte": since}
    rows = await db.billing_events.find(query, {"_id": 0, "stripe_event_id": 1, "event_type": 1,
                                                "event_created_at": 1, "object_id": 1}).sort("event_created_at", 1).to_list(None)
    disputes: dict = {}
    for row in rows:
        disputes.setdefault(row.get("object_id") or "unknown", []).append(
            {"event_id": row.get("stripe_event_id"), "type": row.get("event_type"), "at": row.get("event_created_at")})
    return {"dropped_event_count": len(rows), "dispute_count": len(disputes), "since": since,
            "disputes": [{"dispute_id": key, "events": value} for key, value in sorted(disputes.items())]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", help="only events created on or after this ISO date (e.g. the cutover, 2026-09-18)")
    args = parser.parse_args()
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME (the values are not printed).", file=sys.stderr)
        return 2
    print(json.dumps(asyncio.run(_run(url, name, args.since)), indent=2, sort_keys=True))
    return 0


async def _run(url: str, name: str, since: str | None) -> dict:
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=8000)
    try:
        return await inventory(client[name], since)
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
