"""Offline independent D01 re-review: six persistence sites, SDK, account sync.

Synthetic in-memory collections and a custom local Stripe HTTPClient. No
database/provider network calls; no fixture or customer modifications.
"""
import asyncio
import copy
import json
from pathlib import Path
from d2_id_original_probe import BASE, CID, SID, LocalHTTP, _RichDB, producer, admin_billing, stripe, _ApiVersion

MARKER = "SHOULD_NOT_BECOME_CUSTOMER_ID"

def db_fixture(existing=False):
    db = _RichDB()
    db.barns.rows.append({"id": "barn_synthetic", "name": "Synthetic only", "population": "customer"})
    db.plans.rows.append({"id": "starter_barn", "tier_code": "starter_barn", "monthly_price_cents": 10000,
                         "feature_limits": {"horses": 25}})
    if existing:
        db.subscriptions.rows.append({"id": SID, "stripe_subscription_id": SID,
                                      "stripe_customer_id": CID, "barn_id": "barn_synthetic",
                                      "account_id": "barn_synthetic", "plan_tier_code": "starter_barn",
                                      "status": "active", "billing_cycle": "monthly",
                                      "stripe_price_id": "price_synthetic_review", "amount_cents": 10000})
    return db

def event(obj, kind):
    return {"type": kind, "data": {"object": obj}}

async def detail(db):
    user = {"id": "synthetic_platform", "role": "admin", "platform_role": "platform_admin"}
    async def current_user():
        return user
    router = admin_billing.build_router(db=db, get_current_user=current_user)
    endpoint = next(r.endpoint for r in router.routes if r.path == "/admin/billing/subscriptions/{subscription_id}")
    result = await endpoint(SID, user=user)
    assert "subscription" in result
    assert MARKER not in json.dumps(result)
    return {"completed": True, "keys": sorted(result), "sentinel_absent": True}

async def one_path(path, expanded):
    db = db_fixture(existing=path in {"updated_existing", "invoice_upsert", "invoice_failed"})
    obj = copy.deepcopy(BASE)
    obj["metadata"] = {"barn_id": "barn_synthetic", "billing_cycle": "monthly", "plan_tier_code": "starter_barn"}
    if not expanded:
        obj["customer"] = CID
    transport = LocalHTTP(obj)
    client = stripe.StripeClient("sk_test_synthetic_review_only", http_client=transport)
    original_client, original_dunning = producer.stripe_client, producer.sync_dunning_state
    async def noop(*args, **kwargs):
        return None
    producer.stripe_client = lambda: client
    producer.sync_dunning_state = noop
    try:
        if path in {"updated_existing", "updated_bootstrap"}:
            await producer.resync_subscription_from_stripe(db, SID)
        elif path == "created":
            await producer._h_subscription_created(db, event(obj, "customer.subscription.created"))
        elif path == "checkout":
            session = {"id": "cs_synthetic", "mode": "subscription", "subscription": SID,
                       "customer": obj["customer"], "metadata": obj["metadata"]}
            await producer._h_checkout_session_completed(db, event(session, "checkout.session.completed"))
        else:
            inv = {"id": "in_synthetic", "customer": obj["customer"], "subscription": SID,
                   "amount_due": 10000, "currency": "usd", "status": "open"}
            if path == "invoice_upsert":
                await producer._upsert_subscription_invoice(db, inv, "barn_synthetic")
            else:
                await producer._h_invoice_payment_failed(db, event(inv, "invoice.payment_failed"))
    finally:
        producer.stripe_client, producer.sync_dunning_state = original_client, original_dunning
    target = db.subscription_invoices.rows[0] if path.startswith("invoice") else db.subscriptions.rows[0]
    assert target["stripe_customer_id"] == CID, (path, target)
    assert isinstance(target["stripe_customer_id"], str)
    assert MARKER not in json.dumps(target)
    result = {"path": path, "input": "expanded" if expanded else "string", "persisted_type": "str",
              "persisted_id": target["stripe_customer_id"], "sentinel_absent": True,
              "sdk_requests": transport.seen}
    if not path.startswith("invoice"):
        assert len(db.account_subscriptions.rows) == 1
        assert db.account_subscriptions.rows[0]["stripe_customer_id"] == CID
        assert MARKER not in json.dumps(db.account_subscriptions.rows)
        assert (await db.subscriptions.find_one({"stripe_customer_id": CID}))["id"] == SID
        result.update({"account_sync": "real", "account_customer_id": CID,
                       "string_lookup_found": True, "billing_detail": await detail(db)})
    return result

async def main():
    paths = ["updated_existing", "updated_bootstrap", "created", "checkout", "invoice_upsert", "invoice_failed"]
    cases = [await one_path(path, expanded) for path in paths for expanded in (False, True)]
    helper_cases = []
    for value, expected in [(CID, CID), ({"id": CID, "email": "synthetic@example.invalid"}, CID),
                            ({"id": ""}, None), ({"id": 1}, None), ({"object": "customer"}, None),
                            (None, None), ("", None), ([], None), (2, None)]:
        assert producer._ref_id(value) == expected
        helper_cases.append({"input": value, "result": expected})
    print(json.dumps({"head": "9c7a108ccfdf061668b7fa902d51ffb5c876c36c", "disposition": "R-461-D01 resolved",
                      "stripe_version": stripe.VERSION, "api_version": _ApiVersion.CURRENT,
                      "persist_sites": 6, "cases_passed": len(cases), "cases": cases,
                      "helper_cases": helper_cases, "network_calls": 0,
                      "limits": "In-memory database fake; pinned Stripe SDK local HTTP transport; endpoint body, not live HTTP."}, indent=2))

if __name__ == "__main__":
    asyncio.run(main())
