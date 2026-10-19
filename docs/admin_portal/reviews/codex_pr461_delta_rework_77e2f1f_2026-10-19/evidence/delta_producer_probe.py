"""Offline exact-head producer regressions; no provider or database requests.

The real pinned Stripe SDK uses a local HTTPClient that returns synthetic JSON.
Database operations use the repository's in-memory fixture. Only the dunning
side effect is replaced; account-subscription synchronization is real code.
"""
import asyncio
import copy
import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

SOURCE = Path('/tmp/equinesync-pr461-77e2f1f/source')
sys.path[:0] = [str(SOURCE / 'backend'), str(SOURCE / 'backend/tests')]
os.environ.setdefault('MONGO_URL', 'mongodb://127.0.0.1:27017/equinesync_test')
os.environ.setdefault('DB_NAME', 'equinesync_test')
from stripe._http_client import HTTPClient
from stripe._api_version import _ApiVersion
import stripe
from routes import subscriptions_webhook_handlers as producer
from routes import admin_billing
from core import recurring_revenue as rr
from test_owner_sees_everything import _RichDB

NOW = datetime(2026, 10, 19, 12, tzinfo=timezone.utc)
SID = 'sub_synthetic_review'
CID = 'cus_synthetic_review'
BASE = {
    'id': SID, 'object': 'subscription', 'status': 'active', 'livemode': True,
    'customer': {'id': CID, 'object': 'customer', 'discount': None,
                 'email': 'synthetic-customer@example.invalid',
                 'metadata': {'synthetic_review_marker': 'SHOULD_NOT_BECOME_CUSTOMER_ID'}},
    'items': {'object': 'list', 'has_more': False, 'data': [{
        'id': 'si_synthetic_review', 'object': 'subscription_item', 'quantity': 1, 'discounts': [],
        'price': {'id': 'price_synthetic_review', 'object': 'price', 'unit_amount': 10000,
                  'currency': 'usd', 'product': 'prod_plan',
                  'recurring': {'interval': 'month', 'interval_count': 1}},
        'current_period_start': 1789804800, 'current_period_end': 1792396800,
    }]},
    'discounts': [],
}

def coupon(cid='coupon_synthetic', **over):
    obj = {'id': cid, 'object': 'coupon', 'duration': 'forever', 'percent_off': 20,
           'amount_off': None, 'currency': None}
    obj.update(over)
    return obj

def disc(coup, did='di_synthetic', **over):
    obj = {'id': did, 'object': 'discount', 'source': {'type': 'coupon', 'coupon': coup},
           'end': None, 'start': 1789804800}
    obj.update(over)
    return obj

class LocalHTTP(HTTPClient):
    name = 'review-local-no-network'
    def __init__(self, body):
        super().__init__()
        self.body = body
        self.seen = []
    def request(self, method, url, headers, post_data=None, **kwargs):
        self.seen.append({'method': method, 'url': url,
                          'stripe_version': headers.get('Stripe-Version'), 'post_data': post_data})
        return json.dumps(self.body), 200, {'Content-Type': 'application/json'}

def valuation(fields, when=NOW):
    row = {'id': SID, 'status': 'active', 'billing_cycle': 'monthly',
           'amount_cents': 10000, **fields}
    return rr.classify_subscription(row, population={'state': 'included', 'basis': 'classified',
                                                    'kind': 'customer'}, now=when)

def project(obj):
    return producer._recurring_money_fields(obj, now_ts=NOW.timestamp())

async def expanded_customer_persistence():
    db = _RichDB()
    db.subscriptions.rows.append({'id': SID, 'stripe_subscription_id': SID, 'stripe_customer_id': CID,
                                  'barn_id': 'barn_synthetic', 'account_id': 'barn_synthetic',
                                  'plan_tier_code': 'starter_barn', 'status': 'active',
                                  'billing_cycle': 'monthly', 'stripe_price_id': 'price_synthetic_review',
                                  'amount_cents': 10000})
    db.barns.rows.append({'id': 'barn_synthetic', 'name': 'Synthetic review only', 'population': 'customer'})
    transport = LocalHTTP(BASE)
    client = stripe.StripeClient('sk_test_synthetic_review_only', http_client=transport)
    original_client = producer.stripe_client
    original_dunning = producer.sync_dunning_state
    async def noop(*args, **kwargs):
        return None
    producer.stripe_client = lambda: client
    producer.sync_dunning_state = noop
    try:
        result = await producer.resync_subscription_from_stripe(db, SID)
    finally:
        producer.stripe_client = original_client
        producer.sync_dunning_state = original_dunning
    row = db.subscriptions.rows[0]
    account = db.account_subscriptions.rows[0]
    lookup = await db.subscriptions.find_one({'stripe_customer_id': CID})
    platform = {'id': 'synthetic_platform', 'role': 'admin', 'platform_role': 'platform_admin'}
    async def current_user():
        return platform
    router = admin_billing.build_router(db=db, get_current_user=current_user)
    detail = next(r.endpoint for r in router.routes if r.path == '/admin/billing/subscriptions/{subscription_id}')
    try:
        value = await detail(SID, user=platform)
        detail_result = {'result': value}
    except Exception as ex:
        detail_result = {'exception_type': type(ex).__name__, 'message': str(ex)}
    return {'request': transport.seen, 'resync_result': result,
            'persisted_stripe_customer_id_type': type(row['stripe_customer_id']).__name__,
            'persisted_stripe_customer_id': row['stripe_customer_id'],
            'account_subscription_customer_id': account['stripe_customer_id'],
            'lookup_by_original_customer_id_found': lookup is not None,
            'real_subscription_detail_endpoint': detail_result, 'network_calls': 0}

def all_receipts():
    out = {'stripe_version': stripe.VERSION, 'api_version': _ApiVersion.CURRENT}
    modern = copy.deepcopy(BASE)
    modern['discounts'] = [disc(coupon())]
    fields = project(modern)
    out['resolved_modern_subscription_coupon_control'] = {'projection': fields, 'valuation': valuation(fields)}

    conflict = copy.deepcopy(BASE)
    conflict['discounts'] = [disc(coupon('coupon_other_product', applies_to={'products': ['prod_other']}), 'di_sub')]
    conflict['customer']['discount'] = disc(coupon('coupon_customer'), 'di_customer')
    fields = project(conflict)
    out['customer_discount_is_not_a_fallback_for_an_inapplicable_subscription_coupon'] = {
        'input': conflict, 'projection': fields, 'valuation': valuation(fields),
        'expected_discount_cents': 0, 'expected_net_cents': 10000,
        'basis': 'Customer discount applies when subscription has no discounts; this subscription has an attached coupon, restricted to another product.'}

    repeating = copy.deepcopy(BASE)
    repeating['discounts'] = [disc(coupon(duration='repeating', duration_in_months=1),
                                    end=int(NOW.timestamp()) + 60)]
    fields = project(repeating)
    out['resolved_expiry_advisory_control'] = {'projection': fields, 'before': valuation(fields),
                                             'after': valuation(fields, NOW + timedelta(minutes=2))}

    unknown_item = copy.deepcopy(BASE)
    unknown_item['items']['data'][0]['discounts'] = [disc('coupon_item', 'di_item')]
    fields = project(unknown_item)
    out['documented_item_coupon_expansion_limit'] = {'projection': fields, 'valuation': valuation(fields)}
    out['expanded_customer_persistence_regression'] = asyncio.run(expanded_customer_persistence())
    return out

if __name__ == '__main__':
    print(json.dumps(all_receipts(), indent=2))
