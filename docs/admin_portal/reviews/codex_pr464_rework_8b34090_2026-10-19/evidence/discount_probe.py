"""Independent offline controls for PR464; no source/provider/database writes.

Run with the project Python and -B. Imports the actual candidate modules.
The prior approved helper is AST-loaded for a bounded differential matrix.
"""
import ast
import copy
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Tuple

SOURCE = Path('/tmp/equinesync-pr464-8b34090/source')
PRIOR = Path('/tmp/equinesync-pr461-9c7a108/source')
HANDLER = Path('backend/routes/subscriptions_webhook_handlers.py')
sys.dont_write_bytecode = True
sys.path.insert(0, str(SOURCE / 'backend'))
os.environ['MONGO_URL'] = 'mongodb://127.0.0.1:27017/test'
os.environ['DB_NAME'] = 'equinesync_test_discount_review'
network_attempts = []
def offline_only(event, args):
    if event in ('socket.connect', 'socket.connect_ex', 'socket.getaddrinfo', 'socket.sendto'):
        network_attempts.append(event)
        raise RuntimeError('Offline review prohibits network activity')
sys.addaudithook(offline_only)
from routes import subscriptions_webhook_handlers as producer
from core import recurring_revenue as rr

NOW = datetime(2026, 10, 19, 12, tzinfo=timezone.utc)
TS = NOW.timestamp()
ABSENT = object()
def coupon(pct=20, **extra):
    return {'id': 'co_review', 'object': 'coupon', 'duration': 'forever',
            'percent_off': pct, 'amount_off': None, **extra}
def discount(c, legacy=False, **extra):
    return {'id': 'di_review', 'object': 'discount', 'end': None,
            **({'coupon': c} if legacy else {'source': {'type': 'coupon', 'coupon': c}}), **extra}
def subscription(sub=None, item=None, customer=None, legacy_sub=False):
    obj = {'id': 'sub_review', 'livemode': True,
           'items': {'data': [{'id': 'si_review', 'quantity': 1, 'discounts': [] if item is None else item,
                              'price': {'unit_amount': 10000, 'currency': 'usd', 'product': 'prod_this'}}]}}
    if legacy_sub:
        obj['discount'] = sub
    elif sub is not ABSENT:
        obj['discounts'] = [] if sub is None else sub
    if customer is not ABSENT:
        obj['customer'] = {'id': 'cus_review', 'discount': None} if customer is None else customer
    return obj
def cust(ref, modern=False):
    return {'id': 'cus_review', **({'discounts': [] if ref is None else [ref]} if modern else {'discount': ref})}
def valuation(fields, now=NOW):
    return rr.classify_subscription({'id': 'sub_review', 'status': 'active', 'amount_cents': 10000,
                                    'billing_cycle': 'monthly', **fields},
                                   population={'state': 'included', 'basis': 'classified', 'kind': 'customer'}, now=now)

cases = {}
def check(name, obj, cents, basis, net):
    before = copy.deepcopy(obj)
    out = producer._recurring_money_fields(obj, now_ts=TS)
    v = valuation(out)
    assert obj == before, (name, 'input mutation')
    assert out['recurring_discount_cents'] == cents, (name, out)
    assert out['recurring_discount_basis'] == basis, (name, out)
    assert v['monthly_equivalent_cents'] == net, (name, v)
    if cents is None:
        assert out['recurring_discount_end'] is None, (name, out)
        assert v['basis'] == 'unknown' and v['unknown_reasons'] == ['discount_unknown'], (name, v)
    cases[name] = {'projection': out, 'valuation': v}
    return out

for legacy_coupon in (False, True):
    shape = 'legacy_flat_coupon' if legacy_coupon else 'modern_source_coupon'
    d10 = discount(coupon(10), legacy_coupon)
    d20 = discount(coupon(20), legacy_coupon)
    other = discount(coupon(30, applies_to={'products': ['prod_other']}), legacy_coupon)
    for modern_customer in (False, True):
        prefix = shape + ('__customer_list' if modern_customer else '__customer_single')
        c20 = cust(d20, modern_customer)
        check(prefix + '__original_other_product_sub', subscription([other], customer=c20), 0, 'none', 10000)
        check(prefix + '__sub_wins', subscription([d10], customer=c20), 1000, 'coupon:forever:subscription', 9000)
        check(prefix + '__customer_inherited', subscription(customer=c20), 2000, 'coupon:forever:customer', 8000)
        check(prefix + '__item_customer_unknown', subscription(item=[d10], customer=c20), None,
              'unknown:item_and_customer_unresolved', None)
        check(prefix + '__item_observed_empty_customer', subscription(item=[d10], customer=cust(None, modern_customer)),
              1000, 'coupon:forever:item', 9000)
        check(prefix + '__legacy_sub_other_product', subscription(other, customer=c20, legacy_sub=True), 0, 'none', 10000)
        check(prefix + '__legacy_sub_empty_item_customer', subscription(item=[d10], customer=c20, legacy_sub=True), None,
              'unknown:item_and_customer_unresolved', None)
    for label, customer in [('id', 'cus_review'), ('missing_key', {'id': 'cus_review'}), ('absent', ABSENT)]:
        check(shape + '__item_customer_unobserved_' + label, subscription(item=[d10], customer=customer), None,
              'unknown:customer_discounts_unobserved', None)
        check(shape + '__sub_customer_unobserved_' + label, subscription([d10], customer=customer), 1000,
              'coupon:forever:subscription', 9000)
    check(shape + '__item_coupon_id', subscription(item=[discount('co_unexpanded', legacy_coupon)]), None,
          'unknown:item_coupon_unexpanded', None)
    check(shape + '__customer_coupon_id', subscription(customer=cust(discount('co_unexpanded', legacy_coupon))), None,
          'unknown:customer_coupon_unexpanded', None)
    check(shape + '__sub_coupon_id_blocks_customer', subscription([discount('co_unexpanded', legacy_coupon)], customer=cust(d20)),
          None, 'unknown:subscription_coupon_unexpanded', None)
    check(shape + '__sub_item_stack_unknown', subscription([d20], item=[d10], customer='cus_review'), None,
          'unknown:stacked_scopes', None)
    check(shape + '__item_once', subscription(item=[discount(coupon(10, duration='once'), legacy_coupon)]), 0, 'none', 10000)
    check(shape + '__item_ended', subscription(item=[discount(coupon(10, duration='repeating'), legacy_coupon, end=TS - 1)]),
          0, 'none', 10000)
    check(shape + '__item_ends_now', subscription(item=[discount(coupon(10, duration='repeating'), legacy_coupon, end=TS)]),
          0, 'none', 10000)
    fields = check(shape + '__item_future_end', subscription(item=[discount(coupon(10, duration='repeating'), legacy_coupon, end=TS+60)]),
                   1000, 'coupon:repeating:item', 9000)
    after = valuation(fields, NOW + timedelta(seconds=61))
    assert after['monthly_equivalent_cents'] == 10000
    cases[shape + '__item_future_end']['valuation_after_end'] = after
    check(shape + '__sub_ended_still_blocks_customer', subscription([discount(coupon(10, duration='repeating'), legacy_coupon, end=TS-1)], customer=cust(d20)),
          0, 'none', 10000)
    check(shape + '__item_ended_plus_customer_unknown', subscription(item=[discount(coupon(10, duration='repeating'), legacy_coupon, end=TS-1)], customer=cust(d20)),
          None, 'unknown:item_and_customer_unresolved', None)

check('item_discount_id_empty_customer', subscription(item=['di_unknown']), None, 'unknown:item_discount_unexpanded', None)
check('item_discount_id_customer_discount', subscription(item=['di_unknown'], customer=cust(discount(coupon(20)))),
      None, 'unknown:item_and_customer_unresolved', None)
check('item_customer_discount_id', subscription(item=[discount(coupon(10))], customer=cust('di_unknown')),
      None, 'unknown:item_and_customer_unresolved', None)
check('sub_discount_id_blocks_customer', subscription(['di_unknown'], customer=cust(discount(coupon(20)))),
      None, 'unknown:subscription_discount_unexpanded', None)

# A differential grid must change only the newly narrowed item/customer boundary.
ns = {'Any': Any, 'Optional': Optional, 'Tuple': Tuple, 'datetime': datetime, 'timezone': timezone}
prior_tree = ast.parse((PRIOR / HANDLER).read_text())
names = {'_coupon_of', '_discount_refs', '_recurring_money_fields', '_ts_to_iso'}
nodes = [n for n in prior_tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
assert {n.name for n in nodes} == names
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(PRIOR / HANDLER), 'exec'), ns)
grid_count = 0
changed = []
for legacy in (False, True):
    d10, d20 = discount(coupon(10), legacy), discount(coupon(20), legacy)
    other = discount(coupon(10, applies_to={'products': ['prod_other']}), legacy)
    ended = discount(coupon(10, duration='repeating'), legacy, end=TS-1)
    unexpanded = discount('co_unknown', legacy)
    for si, sub in enumerate([None, ABSENT, [d10], [other], ['di_unknown'], [ended]]):
        for ii, item in enumerate([None, [d10], [other], ['di_unknown'], [unexpanded], [ended], [d10, d20]]):
            for ci, customer in enumerate([None, ABSENT, 'cus_review', {'id': 'cus_review'}, cust(d20), cust('di_unknown'), cust(None, True)]):
                obj = subscription(sub, item, customer)
                old = ns['_recurring_money_fields'](obj, now_ts=TS)
                new = producer._recurring_money_fields(obj, now_ts=TS)
                grid_count += 1
                if old != new:
                    sr, ss = producer._discount_refs(obj, 'discounts', 'discount')
                    ir, _ = producer._discount_refs(obj['items']['data'][0], 'discounts', None)
                    cr, cs = producer._discount_refs(obj.get('customer'), 'discounts', 'discount')
                    assert ss == 'observed' and not sr and ir and (cs == 'unobserved' or cr), (obj, old, new)
                    wanted = 'unknown:customer_discounts_unobserved' if cs == 'unobserved' else 'unknown:item_and_customer_unresolved'
                    assert new['recurring_discount_cents'] is None and new['recurring_discount_basis'] == wanted
                    assert new['recurring_discount_end'] is None
                    changed.append({'grid_id': [legacy, si, ii, ci], 'before': old, 'after': new})
assert not network_attempts
print(json.dumps({'head': '8b340900acf3f64c087393edf41cb282207ceffd', 'base': '5bccfb62364ec4c9e3d41bde605de7b0a491707a',
                  'source': str(SOURCE), 'handler_sha256': hashlib.sha256((SOURCE / HANDLER).read_bytes()).hexdigest(),
                  'case_count': len(cases), 'cases': cases, 'differential': {'input_count': grid_count,
                      'changed_count': len(changed), 'changes': changed, 'unexpected_changes': 0,
                      'prior_source': str(PRIOR), 'prior_head': '9c7a108ccfdf061668b7fa902d51ffb5c876c36c'},
                  'network_attempts': network_attempts, 'database_calls': 0,
                  'limits': ['Synthetic pure helper inputs; no observed Stripe response or invoice.',
                             'No database, staging, deployment, backfill or provider mutation.',
                             'Current candidate modules imported; prior helper AST-loaded for differential grid.',
                             'Does not validate arbitrary stacking or broaden current provider expansion coverage.']}, indent=2))
