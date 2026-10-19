"""Offline exact-head reviewer probes; no database or provider connections."""
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SOURCE = Path('/tmp/equinesync-pr461-9c7a108/source')
sys.path.insert(0, str(SOURCE / 'backend'))
from core import recurring_revenue as rr

NOW = datetime(2026, 10, 19, tzinfo=timezone.utc)
BASE = dict(id='review-only', status='active', amount_cents=9999, currency='usd',
            billing_cycle='monthly', recurring_discount_cents=0, provider_livemode=True,
            account_id='ws', barn_id='ws')
CUSTOMER = dict(id='ws', population='customer')
PLAN = dict(tier_code='plan', monthly_price_cents=4999)

class Cursor:
    def __init__(self, rows):
        self.rows = rows
    def __aiter__(self):
        async def iterate():
            for row in self.rows:
                yield row
        return iterate()
    async def to_list(self, length):
        raise AssertionError('No fixed-length cursor read is allowed in these complete inventories')

class Collection:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []
    def find(self, query, projection):
        self.queries.append(query)
        rows = self.rows
        if query:
            wanted = set(query['id']['$in'])
            rows = [r for r in rows if r.get('id') in wanted]
        projected = [{k:v for k,v in r.items() if projection.get(k)} for r in rows]
        return Cursor(projected)

class DB:
    def __init__(self, subs=(), workspaces=(), plans=()):
        self.subscriptions = Collection(list(subs))
        self.barns = Collection(list(workspaces))
        self.plans = Collection(list(plans))
    @property
    def users(self):
        raise AssertionError('Purchaser classification must not be read')

async def run():
    out = {}
    for name, sub, workspace, expected_state in [
        ('unclassified_business', BASE, {'id':'ws'}, 'unknown'),
        ('missing_business', BASE, None, 'unknown'),
        ('founder_person_customer_business', {**BASE, 'owner_user_id':'founder-person'}, CUSTOMER, 'included'),
        ('customer_row_founder_business', {**BASE, 'population':'customer'}, {'id':'ws','population':'founder'}, 'excluded'),
        ('customer_person_founder_business', {**BASE,'owner_user_id':'customer-person'}, {'id':'ws','population':'founder'}, 'excluded'),
        ('row_customer_without_workspace_classification', {**BASE,'population':'customer'}, {'id':'ws'}, 'unknown'),
        ('customer_business_synthetic_row_conflict', {**BASE,'population':'synthetic','fixture_provenance':'review'}, CUSTOMER, 'unknown'),
    ]:
        summary, rows = await rr.compute_recurring_revenue(DB([sub], [workspace] if workspace else []), now=NOW)
        assert rows[0]['population']['state'] == expected_state, name
        assert rr.headline_cents(summary) == (9999 if expected_state == 'included' else 0), name
        out[name] = dict(population=rows[0]['population'], disposition=rows[0]['disposition'], headline=rr.headline_cents(summary))

    rows = [
        {**BASE, 'id':'active-actual','amount_cents':9000},
        {**BASE, 'id':'pastdue-actual','status':'past_due','amount_cents':5000},
        {**BASE, 'id':'active-estimate','amount_cents':None,'plan_tier_code':'plan'},
        {**BASE, 'id':'unknown-live','amount_cents':3000,'provider_livemode':None},
        {**BASE, 'id':'unknown-amount','amount_cents':None},
    ]
    summary, classified = await rr.compute_recurring_revenue(DB(rows,[dict(id='ws',population='unknown')],[PLAN]), now=NOW)
    assert summary['unknown'] == {'active':4,'past_due':1,'reasons':{'population_classified_unknown':5,'livemode_unknown':1,'plan_missing':1}}
    usd = summary['conditional_value']['usd']
    assert usd['active'] == {'actual_cents':12000,'actual_count':2,'estimated_cents':4999,'estimated_count':1}
    assert usd['past_due'] == {'actual_cents':5000,'actual_count':1,'estimated_cents':0,'estimated_count':0}
    assert summary['currencies'] == {}
    out['independent_unknowns'] = summary

    out['exhaustive_inventories'] = {}
    for n in (100_000, 100_001):
        db = DB([{**BASE,'id':f's{i}'} for i in range(n)], [CUSTOMER])
        summary, classified = await rr.compute_recurring_revenue(db, now=NOW)
        assert len(classified) == n and summary['subscriptions_total'] == n
        assert rr.headline_cents(summary) == n * 9999
        out['exhaustive_inventories'][str(n)] = {'rows':len(classified),'actual_cents':rr.headline_cents(summary)}

    n = 1001
    db = DB([{**BASE,'id':f's{i}','account_id':f'w{i}'} for i in range(n)],
            [dict(id=f'w{i}', population='customer') for i in range(n)],
            [dict(tier_code=f'p{i}',monthly_price_cents=i) for i in range(n)])
    summary, classified = await rr.compute_recurring_revenue(db, now=NOW)
    assert rr.headline_cents(summary) == n * 9999
    assert len(db.barns.queries) == 2 and max(len(q['id']['$in']) for q in db.barns.queries) == 1000
    plans = await rr.load_plans_by_tier(db)
    assert len(plans) == n and plans['p1000']['monthly_price_cents'] == 1000
    out['join_and_catalog_exhaustion'] = {'workspace_count':n, 'workspace_query_sizes':[len(q['id']['$in']) for q in db.barns.queries], 'catalog_count':len(plans)}

    fixture_cents = [9999,12500,12492,12499,7999,9993]
    assert sum(fixture_cents) == 65482
    out['independent_fixture_sum'] = {'cents':fixture_cents,'total':sum(fixture_cents),'half_even_counterexample':sum(fixture_cents)-1}
    return out

if __name__ == '__main__':
    print(json.dumps(asyncio.run(run()), indent=2, sort_keys=True))
