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

**Coverage.** charge.dispute.* became handled events on 27 Oct 2026 (#673) and reach this endpoint
only once the Stripe dashboard subscribes it to them. Before that a dispute event either never
reached us (it is not in the log at all) or was logged as ``unknown_event``; both statuses are
counted, and ``log_coverage_starts`` is the earliest dispute event the log holds in any status.
An empty result before that date proves nothing: list disputes from Stripe itself for that span
(Dashboard > Payments > Disputes, or ``stripe disputes list --created[gte]=<unix time>``).

    MONGO_URL=... DB_NAME=... python backend/scripts/dropped_dispute_events.py [--since 2026-09-18] > dropped.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

DROPPED = ("not_subscription_event", "unknown_event")


async def inventory(db, since: str | None) -> dict:
    disputes_any = {"event_type": {"$regex": "^charge\\.dispute\\."}}
    first = await db.billing_events.find(disputes_any, {"_id": 0, "event_created_at": 1}).sort("event_created_at", 1).to_list(1)
    query = {**disputes_any, "processing_status": {"$in": list(DROPPED)}}
    if since:
        query["event_created_at"] = {"$gte": since}
    rows = await db.billing_events.find(query, {"_id": 0, "stripe_event_id": 1, "event_type": 1,
                                                "event_created_at": 1, "object_id": 1}).sort("event_created_at", 1).to_list(None)
    disputes: dict = {}
    for row in rows:
        disputes.setdefault(row.get("object_id") or "unknown", []).append(
            {"event_id": row.get("stripe_event_id"), "type": row.get("event_type"), "at": row.get("event_created_at"),
             "status": row.get("processing_status")})
    return {"dropped_event_count": len(rows), "dispute_count": len(disputes), "since": since,
            "log_coverage_starts": first[0].get("event_created_at") if first else None,
            "before_coverage": "Not in this log: list disputes from Stripe for any span before log_coverage_starts.",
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
