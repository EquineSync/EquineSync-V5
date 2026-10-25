"""Offline producer and contract probes at PR461 delta2. No provider/db calls."""
import copy
import inspect
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
SOURCE = Path('/tmp/equinesync-pr461-9c7a108/source')
sys.path.insert(0, str(SOURCE / 'backend'))
os.environ.setdefault('MONGO_URL', 'mongodb://127.0.0.1:27017')
os.environ.setdefault('DB_NAME', 'equinesync_test_offline_review')
from routes import subscriptions_webhook_handlers as producer
from core import recurring_revenue as rr
from stripe.params import SubscriptionCreateParams
import stripe
NOW = datetime(2026,10,19,12,tzinfo=timezone.utc)
BASE = {
    'id':'sub_review', 'status':'active','livemode':True,
    'discounts':[],
    'customer':{'id':'cus_review','object':'customer','discount':None},
    'items':{'object':'list','has_more':False,'data':[
        {'id':'si_review','quantity':1,'discounts':[],
         'price':{'id':'price_review','unit_amount':10000,'currency':'usd',
                  'product':'prod_plan','recurring':{'interval':'month','interval_count':1}}}]}
}
def coupon(percent=20, **extras):
    return {'id':'coupon_review','object':'coupon','duration':'forever',
            'percent_off':percent,'amount_off':None,'currency':None, **extras}
def discount(c, legacy=False, **extras):
    return {'id':'di_review','object':'discount','end':None,
            **({'coupon':c} if legacy else {'source':{'type':'coupon','coupon':c}}), **extras}
def value(fields, now=NOW):
    return rr.classify_subscription({'id':'sub_review','status':'active','amount_cents':10000,
                                    'billing_cycle':'monthly', **fields},
                                   population={'state':'included','basis':'classified','kind':'customer'}, now=now)
def case(obj):
    fields=producer._recurring_money_fields(obj, now_ts=NOW.timestamp())
    return {'input':obj,'projection':fields,'valuation':value(fields)}
receipts={}
obj=copy.deepcopy(BASE)
obj['customer']['discount']=discount(coupon(20))
receipts['customer_inheritance_no_attached_discount']=case(obj)
assert receipts['customer_inheritance_no_attached_discount']['projection']['recurring_discount_cents']==2000
obj['discounts']=[discount(coupon(10))]
receipts['subscription_overrides_customer']=case(obj)
assert receipts['subscription_overrides_customer']['projection']['recurring_discount_cents']==1000
obj['discounts']=[discount(coupon(applies_to={'products':['prod_other']}))]
receipts['original_D02_inapplicable_subscription_blocks_customer_fallback']=case(obj)
assert receipts['original_D02_inapplicable_subscription_blocks_customer_fallback']['projection']['recurring_discount_cents']==0
obj['discounts']=[discount(coupon(duration='once'))]
receipts['nonrecurring_subscription_does_not_fallback']=case(obj)
assert receipts['nonrecurring_subscription_does_not_fallback']['projection']['recurring_discount_cents']==0
obj['discounts']=[]
obj['items']['data'][0]['discounts']=[discount(coupon(10))]
receipts['fully_expanded_item_plus_customer']=case(obj)
assert receipts['fully_expanded_item_plus_customer']['projection']['recurring_discount_cents']==1000
assert receipts['fully_expanded_item_plus_customer']['valuation']['monthly_equivalent_cents']==9000
legacy=copy.deepcopy(obj)
legacy['items']['data'][0]['discounts']=[discount(coupon(10),legacy=True)]
receipts['legacy_flat_item_plus_customer']=case(legacy)
assert receipts['legacy_flat_item_plus_customer']['projection']['recurring_discount_cents']==1000
unexpanded=copy.deepcopy(obj)
unexpanded['items']['data'][0]['discounts']=[discount('coupon_review')]
receipts['documented_modern_resync_item_coupon_unexpanded']=case(unexpanded)
assert receipts['documented_modern_resync_item_coupon_unexpanded']['projection']['recurring_discount_cents'] is None
obj['discounts']=[discount(coupon(20))]
receipts['subscription_and_item_stack_stays_unknown']=case(obj)
assert receipts['subscription_and_item_stack_stays_unknown']['projection']['recurring_discount_cents'] is None
obj=copy.deepcopy(BASE)
obj['discounts']=[discount(coupon(duration='repeating'), end=int(NOW.timestamp())+60)]
fields=producer._recurring_money_fields(obj, now_ts=NOW.timestamp())
receipts['expiry_preserved']={'projection':fields,'before':value(fields),'after':value(fields,NOW+timedelta(minutes=2))}
assert receipts['expiry_preserved']['before']['monthly_equivalent_cents']==8000
assert receipts['expiry_preserved']['after']['monthly_equivalent_cents']==10000
receipts['scope']={'sdk_version':stripe.VERSION,'network_calls':0,'database_calls':0,
                  'source':str(SOURCE),'head':'9c7a108ccfdf061668b7fa902d51ffb5c876c36c',
                  'reachability_limit':'Current resync does not expand the nested item coupon; fully expanded and legacy item cases are helper inputs, not observed Stripe responses.',
                  'primary_documentation':['https://docs.stripe.com/api/subscriptions/create',
                                           'https://docs.stripe.com/api/subscription_items/object',
                                           'https://docs.stripe.com/billing/subscriptions/coupons#update-a-subscription']}
print(json.dumps(receipts,indent=2))
