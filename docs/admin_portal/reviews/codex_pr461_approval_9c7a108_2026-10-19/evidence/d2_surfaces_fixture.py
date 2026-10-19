import json
import sys
sys.path.insert(0, '/tmp/equinesync-pr461-9c7a108/source/backend')
from core.recurring_revenue import classify_subscription, derive_population, summarise
workspace={'id':'only-workspace','population':'customer'}
base={'id':'s1','account_id':'only-workspace','status':'active','billing_cycle':'monthly','amount_cents':12345,'currency':'eur','recurring_discount_cents':0,'provider_livemode':True}
def summary(subs):
    return summarise([classify_subscription(s, population=derive_population(s, workspace)) for s in subs])
cases={
 'eur_past_due_resolved':summary([dict(base,status='past_due')]),
 'eur_unknown_discount':summary([dict(base,recurring_discount_cents=None)]),
 'currency_missing':summary([dict(base,currency=None)]),
 'eur_explicit_zero':summary([dict(base,amount_cents=0)]),
 'one_workspace_two_subscriptions':summary([base,dict(base,id='s2',status='past_due')])
}
conditional_sub = dict(base, status='past_due')
cases['eur_conditional_past_due'] = summarise([classify_subscription(conditional_sub, population=derive_population(conditional_sub, {'id':'only-workspace'}))])
print(json.dumps(cases,indent=2))
