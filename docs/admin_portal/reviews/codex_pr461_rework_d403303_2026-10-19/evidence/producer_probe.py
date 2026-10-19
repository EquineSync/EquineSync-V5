"""Offline probes of PR461's producer. No provider/database calls."""
import os, sys, json, copy
from pathlib import Path
SOURCE = Path('/tmp/equinesync-pr461-d403303/source')
sys.path.insert(0,str(SOURCE/'backend'))
os.environ.setdefault('MONGO_URL','mongodb://127.0.0.1:27017/equinesync_test')
os.environ.setdefault('DB_NAME','equinesync_test')
import stripe
from stripe._api_version import _ApiVersion
from stripe._http_client import HTTPClient
from routes import subscriptions_webhook_handlers as producer
from core import recurring_revenue as rr

BASE = {'id':'sub_synthetic_review', 'object':'subscription', 'status':'active', 'livemode':True,
 'items':{'object':'list','data':[{'id':'si_synthetic','object':'subscription_item','quantity':1,
  'discounts':[], 'price':{'id':'price_synthetic','object':'price','unit_amount':10000,'currency':'usd',
                         'product':'prod_plan','recurring':{'interval':'month','interval_count':1}}}]}, 'discounts':[]}
COUPON = {'id':'coupon_synthetic','object':'coupon','duration':'forever','percent_off':20,'amount_off':None,'currency':None}
class LocalHTTP(HTTPClient):
 name = 'review-local-no-network'
 def __init__(self, body):
  super().__init__(); self.body=body; self.seen=[]
 def request(self,method,url,headers,post_data=None,**kwargs):
  self.seen.append({'method':method,'url':url,'stripe_version':headers.get('Stripe-Version'),'post_data':post_data})
  return json.dumps(self.body),200,{'Content-Type':'application/json'}

def value_of(fields):
 return rr.classify_subscription({'id':'sub_synthetic_review','status':'active','billing_cycle':'monthly',
 'amount_cents':10000, **fields}, population={'state':'included','basis':'classified','kind':'customer'})

out={'stripe_version':stripe.VERSION,'sdk_default_api_version':_ApiVersion.CURRENT}
new=copy.deepcopy(BASE)
new['discounts']=[{'id':'di_synthetic','object':'discount','source':{'type':'coupon','coupon':'coupon_synthetic'},'end':None,'start':100}]
transport=LocalHTTP(new)
client=stripe.StripeClient('sk_test_synthetic_review_only', http_client=transport)
original=producer.stripe_client
producer.stripe_client=lambda:client
try:
 loaded=producer._safe_stripe_retrieve(lambda:producer._retrieve_stripe_subscription(BASE['id']))
finally: producer.stripe_client=original
out['real_sdk_local_transport']={'request':transport.seen,'returned_projection':producer._recurring_money_fields(loaded,now_ts=200),'network_calls':0}
new['discounts'][0]['source']['coupon']=copy.deepcopy(COUPON)
out['modern_coupon_even_when_fully_expanded']={'projection':producer._recurring_money_fields(new,now_ts=200),'expected_discount_cents':2000}
old=copy.deepcopy(BASE)
old['discounts']=[{'id':'di_synthetic','object':'discount','coupon':copy.deepcopy(COUPON),'end':None,'start':100}]
out['legacy_shape_positive_control']={'projection':producer._recurring_money_fields(old,now_ts=200),'expected_discount_cents':2000}
item=copy.deepcopy(BASE)
item['items']['data'][0]['discounts']=['di_item_synthetic']
projection=producer._recurring_money_fields(item,now_ts=200)
out['single_item_unexpanded_discount']={'projection':projection,'valuation':value_of(projection),'expected':'unknown until applicable item discount is resolved; not 0/full gross actual'}
restricted=copy.deepcopy(old)
restricted['discounts'][0]['coupon']['applies_to']={'products':['prod_unrelated']}
projection=producer._recurring_money_fields(restricted,now_ts=200)
out['inapplicable_product_coupon']={'projection':projection,'valuation':value_of(projection),'expected_discount_cents':0,'expected_value_cents':10000}
repeating=copy.deepcopy(old)
repeating['discounts'][0]['coupon']['duration']='repeating'
repeating['discounts'][0]['coupon']['duration_in_months']=1
repeating['discounts'][0]['end']=300
before=producer._recurring_money_fields(repeating,now_ts=200)
after=producer._recurring_money_fields(repeating,now_ts=301)
out['expiry_not_preserved']={'persisted_before_expiry':before,'valuation_later_without_new_projection':value_of(before),'fresh_projection_after_expiry':after,'fresh_value':value_of(after),'expected':'read-time expired discount must not remain effective based only on old persisted cents'}
print(json.dumps(out,indent=2))
