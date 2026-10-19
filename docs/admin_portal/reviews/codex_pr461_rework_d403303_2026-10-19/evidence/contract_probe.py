import asyncio
import json
import sys
from pathlib import Path

ROOT = Path('/tmp/equinesync-pr461-d403303/source')
sys.path.insert(0, str(ROOT / 'backend'))
from core import recurring_revenue as rr

BASE = {'id': 'synthetic-review-only', 'status': 'active', 'amount_cents': 9999,
        'currency': 'usd', 'billing_cycle': 'monthly', 'recurring_discount_cents': 0,
        'provider_livemode': True}

def val(sub, owner=None, workspace=None):
    pop = rr.derive_population(sub, owner, workspace)
    row = rr.classify_subscription(sub, {'plan': {'monthly_price_cents': 4999}}, pop)
    return {'population': pop, 'row': row, 'summary': rr.summarise([row])}

cases = {
  'unclassified_and_unmarked': val(BASE),
  'founder_person_real_customer_workspace': val(BASE, {'id':'owner','population':'founder'}, {'id':'workspace','population':'customer'}),
  'customer_subscription_founder_workspace': val({**BASE, 'population':'customer'}, None, {'id':'workspace','population':'founder'}),
  'customer_person_founder_workspace': val(BASE, {'id':'owner','population':'customer'}, {'id':'workspace','population':'founder'}),
}
subs = [
  {**BASE, 'id':'active-actual', 'amount_cents':9000, 'population':'unknown'},
  {**BASE, 'id':'pastdue-actual', 'amount_cents':5000, 'status':'past_due', 'population':'unknown'},
  {**BASE, 'id':'active-estimate', 'amount_cents':None, 'plan_tier_code':'plan', 'population':'unknown'},
  {**BASE, 'id':'live-unconfirmed', 'amount_cents':3000, 'provider_livemode':None, 'population':'unknown'},
  {**BASE, 'id':'amount-unconfirmed', 'amount_cents':None, 'population':'unknown'},
]
rows = [rr.classify_subscription(s, {'plan': {'monthly_price_cents':4999}}, rr.derive_population(s)) for s in subs]
cases['unknown_population_collapses_independent_uncertainties'] = {'rows':rows, 'summary':rr.summarise(rows)}

class Cursor:
    def __init__(self, rows): self.rows = rows
    async def to_list(self, length): return self.rows[:length]
class Collection:
    def __init__(self, rows): self.rows=rows
    def find(self, query, projection): return Cursor(self.rows)
class DB:
    def __init__(self):
        self.subscriptions=Collection([{**BASE, 'id': f'local-review-{i}', 'population':'customer'} for i in range(100001)])

async def cap():
    summary, rows = await rr.compute_recurring_revenue(DB(), plans_by_tier={})
    return {'input_rows':100001,'returned_rows':len(rows),'summary_total':summary['subscriptions_total'],
            'actual_cents':rr.headline_cents(summary),'expected_actual_cents':100001*9999,
            'summary_keys':list(summary)}
cases['subscription_scan_is_silently_capped'] = asyncio.run(cap())
print(json.dumps(cases, indent=2, sort_keys=True))
