#!/usr/bin/env python3
"""Read-only inventory: facility barns whose subscription pointer may have been
set by someone who does not manage the barn (security fix, 27 Oct 2026).

Before the fix, a facility trainer's or free owner's checkout could overwrite
the facility barn's subscription pointer, tier and entitlements, and a paid
personal plan bought by a non-manager attached to the facility barn. The
founder runs this against production before promoting the fix and decides
what to repair; it never writes.

Flags per barn (ids and roles only, no names or emails):

- ``pointer_set_by_non_manager``: the barn's current subscription row was
  bought by a user who may not bill this barn (same rule as
  ``core.billing_workspace.may_bill_barn``);
- ``free_pointer_over_paid``: the barn points at a free row while a paid
  Stripe subscription for the barn is active;
- ``pointer_differs_from_newest_active_stripe``: the barn points somewhere
  other than its newest active Stripe subscription;
- ``non_manager_subscriptions``: active subscription rows on this barn, Stripe
  or App Store / Google Play, bought by users who may not bill it (a personal
  plan attached to the facility);
- ``pointer_empty_with_active_paid``: the barn points at nothing while a paid
  subscription for it is active (the old deactivation could clear a
  facility's pointer when a stray personal plan ended);
- ``stripe_customer_from_non_manager``: the barn's Stripe customer is the one
  a non-manager's subscription was created under, so the manager's checkout
  and portal would reuse that person's customer.

Barns are found both by their own pointer and by any active subscription row
that names them, so a facility whose pointer was cleared is still scanned.

    MONGO_URL=... DB_NAME=... python backend/scripts/billing_pointer_inventory.py > inventory.json
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.billing_workspace import _is_personal_row, may_bill_barn  # noqa: E402

ACTIVE = ["active", "trialing", "past_due"]
FREE_PREFIXES = ("free_", "service_provider_free_")


async def _owner_may_bill(db, owner_id, barn_id, cache) -> Any:
    if not owner_id:
        return None  # unknown buyer (older rows): reported, not judged
    key = (owner_id, barn_id)
    if key not in cache:
        user = await db.users.find_one({"id": owner_id}, {"_id": 0})
        cache[key] = None if not user else await may_bill_barn(db, user, barn_id)
    return cache[key]


def _is_store_row(row: Dict[str, Any]) -> bool:
    return str(row.get("id") or "").startswith("store_")


async def inventory(db) -> Dict[str, Any]:
    cache: Dict[Any, Any] = {}
    findings: List[Dict[str, Any]] = []
    fields = {"_id": 0, "id": 1, "subscription_id": 1, "subscription_tier_code": 1, "billing_scope": 1,
              "account_type": 1, "owner_user_id": 1, "stripe_customer_id": 1}
    barns = {b["id"]: b for b in await db.barns.find(
        {"$or": [{"subscription_id": {"$nin": [None, ""]}}, {"subscription_tier_code": {"$nin": [None, ""]}}]},
        fields).to_list(length=None)}
    active_ids = await db.subscriptions.distinct("barn_id", {"status": {"$in": ACTIVE}})
    for barn_id in active_ids:
        if barn_id and barn_id not in barns:
            row = await db.barns.find_one({"id": barn_id}, fields)
            if row:
                barns[barn_id] = row
    # A facility whose only trace is a Stripe customer some subscription used.
    customers = [c for c in await db.subscriptions.distinct("stripe_customer_id") if c]
    if customers:
        for row in await db.barns.find({"stripe_customer_id": {"$in": customers}}, fields).to_list(length=None):
            barns.setdefault(row["id"], row)
    scanned = 0
    for barn in barns.values():
        if _is_personal_row(barn):
            continue
        scanned += 1
        barn_id = barn["id"]
        pointer = barn.get("subscription_id")
        flags: Dict[str, Any] = {}
        current = await db.subscriptions.find_one({"id": pointer}, {"_id": 0}) if pointer else None
        if current:
            allowed = await _owner_may_bill(db, current.get("owner_user_id"), barn_id, cache)
            if allowed is False:
                flags["pointer_set_by_non_manager"] = {"subscription_id": pointer, "owner_user_id": current.get("owner_user_id"),
                                                       "plan_tier_code": current.get("plan_tier_code")}
        active = await db.subscriptions.find({"barn_id": barn_id, "status": {"$in": ACTIVE}}, {"_id": 0}
                                             ).sort("created_at", -1).to_list(length=None)
        paid = [r for r in active if r.get("stripe_subscription_id") or _is_store_row(r)]
        if paid:
            newest = paid[0]
            if not pointer:
                flags["pointer_empty_with_active_paid"] = {"active_paid_subscription_id": newest.get("id")}
            elif str(pointer).startswith(FREE_PREFIXES):
                flags["free_pointer_over_paid"] = {"pointer": pointer, "active_paid_subscription_id": newest.get("id")}
            elif pointer != newest.get("id"):
                flags["pointer_differs_from_newest_active_stripe"] = {"pointer": pointer, "newest_active": newest.get("id")}
        strays = []
        for row in paid:
            if await _owner_may_bill(db, row.get("owner_user_id"), barn_id, cache) is False:
                strays.append({"subscription_id": row.get("id"), "owner_user_id": row.get("owner_user_id"),
                               "plan_tier_code": row.get("plan_tier_code"), "source": "store" if _is_store_row(row) else "stripe"})
        if strays:
            flags["non_manager_subscriptions"] = strays
        customer = barn.get("stripe_customer_id")
        if customer:
            for row in await db.subscriptions.find({"stripe_customer_id": customer}, {"_id": 0, "id": 1, "owner_user_id": 1}
                                                   ).to_list(length=None):
                if await _owner_may_bill(db, row.get("owner_user_id"), barn_id, cache) is False:
                    flags["stripe_customer_from_non_manager"] = {"subscription_id": row.get("id"),
                                                                 "owner_user_id": row.get("owner_user_id")}
                    break
        if flags:
            findings.append({"barn_id": barn_id, "subscription_tier_code": barn.get("subscription_tier_code"), **flags})
    return {"read_only": True, "facility_barns_scanned": scanned, "barns_flagged": len(findings), "findings": findings}


async def main() -> int:
    from motor.motor_asyncio import AsyncIOMotorClient
    url, name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not url or not name:
        print("Set MONGO_URL and DB_NAME", file=sys.stderr)
        return 2
    client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=5000)
    try:
        print(json.dumps(await inventory(client[name]), indent=2, sort_keys=True))
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
