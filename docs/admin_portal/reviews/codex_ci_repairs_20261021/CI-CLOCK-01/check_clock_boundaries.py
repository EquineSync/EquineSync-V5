"""Read-only, stdlib-only diagnosis; never imports the app or its test module.

Execute unchanged AST-selected test and production bodies against memory fakes.
No repository product/test file is edited. A clock adapter is in this harness only.
"""
from __future__ import annotations
import ast
import builtins
import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import sys
import traceback
from types import ModuleType, SimpleNamespace

ROOT = Path(__file__).resolve().parent
TEST = 'test_pr_rs_resync_resolves_the_pinned_shape_with_the_declared_expansions'
NOW = datetime(2026, 10, 19, 12, tzinfo=timezone.utc)
END = NOW.timestamp() + 86400
COUNTS = {'services_started': 0, 'provider_calls': 0, 'persistent_database_operations': 0,
          'application_imports': 0, 'blocked_attempts': 0}

def audit(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn')) or event in ('os.system', 'pty.spawn'):
        COUNTS['blocked_attempts'] += 1
        raise RuntimeError('Isolated diagnosis forbids ' + event)
sys.addaudithook(audit)

def drain(coro):
    try:
        yielded = coro.send(None)
    except StopIteration as done:
        return done.value
    finally:
        coro.close()
    raise AssertionError('A fake unexpectedly yielded external work: ' + repr(yielded))

class Coll:
    def __init__(self):
        self.rows = []
    async def find_one(self, query, projection=None):
        return next((copy.deepcopy(r) for r in self.rows if all(r.get(k) == v for k, v in query.items())), None)
    async def update_one(self, query, update, upsert=False):
        assert not upsert and set(update) == {'$set'}, 'Unexpected path beyond existing-row fixture'
        matches = [r for r in self.rows if all(r.get(k) == v for k, v in query.items())]
        assert len(matches) == 1
        matches[0].update(copy.deepcopy(update['$set']))

class MemoryDB:
    made = []
    def __init__(self):
        self.subscriptions = Coll()
        self.made.append(self)

class Patch:
    def __init__(self): self.undo_stack = []
    def setattr(self, obj, key, value):
        self.undo_stack.append((obj, key, getattr(obj, key)))
        setattr(obj, key, value)
    def undo(self):
        for obj, key, old in reversed(self.undo_stack): setattr(obj, key, old)

def refuse(*args, **kwargs):
    raise AssertionError('Unexpected external or out-of-scope collaborator')

def extract(path, env, names):
    tree = ast.parse(path.read_text())
    chosen = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in names: chosen.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id in names for t in targets): chosen.append(node)
    found = {n.name for n in chosen if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    found |= {t.id for n in chosen if isinstance(n, (ast.Assign, ast.AnnAssign))
              for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) if isinstance(t, ast.Name)}
    assert names <= found, names - found
    module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)] + chosen, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(path), 'exec'), env)
    return [{'name': getattr(n, 'name', ast.unparse(n).split('=')[0].strip()), 'line': n.lineno, 'end_line': n.end_lineno} for n in chosen]

def build(revision, wall_ts):
    source = ROOT / 'source' / revision
    clock = SimpleNamespace(time=lambda: wall_ts)
    real_import = builtins.__import__
    def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'time': return clock
        if name in ('decimal', '__future__'): return real_import(name, globals, locals, fromlist, level)
        COUNTS['blocked_attempts'] += 1
        raise ImportError('Isolated diagnosis disallows import ' + name)
    safe_builtins = dict(vars(builtins), __import__=safe_import)
    common = {'__builtins__': safe_builtins, 'datetime': datetime, 'timezone': timezone,
              'timedelta': timedelta, 'Decimal': Decimal, 'ROUND_HALF_UP': ROUND_HALF_UP}
    producer = ModuleType('isolated_producer_' + revision)
    producer.__dict__.update(common, stripe_client=refuse, sync_account_subscription_by_id=refuse,
                             sync_dunning_state=refuse)
    pnames = {'_now', '_now_iso', '_period_bounds', '_cancel_state', '_ts_to_iso', '_ref_id',
              '_coupon_of', '_discount_refs', '_recurring_money_fields', '_resolve_subscription_local',
              '_TransientStripeError', '_MetadataMissing', '_safe_stripe_retrieve',
              'SUBSCRIPTION_RETRIEVE_EXPAND', '_retrieve_stripe_subscription', '_h_subscription_updated',
              'resync_subscription_from_stripe'}
    pdefs = extract(source / 'subscriptions_webhook_handlers.py', producer.__dict__, pnames)
    # No errors are expected; fail closed if an unexpected exception path is entered.
    producer.stripe = SimpleNamespace(error=SimpleNamespace(StripeError=type('FixtureStripeError', (Exception,), {})))
    producer.HTTPException = type('UnexpectedHTTPException', (Exception,), {})
    producer.logger = SimpleNamespace(warning=refuse)
    producer._now = lambda: datetime.fromtimestamp(wall_ts, timezone.utc)
    rr = ModuleType('isolated_rr_' + revision)
    rr.__dict__.update(common)
    # Immutable period dimensions only; no plan/catalog provisioning execution.
    extract(ROOT / 'source/candidate/billing_provisioning.py', rr.__dict__,
            {'BILLING_CYCLES', 'CYCLE_PRICE_FIELD', 'CYCLE_MONTHS', 'CATALOG_CURRENCY'})
    rnames = {'COUNTED_BUCKETS', 'EXCLUDED_TRIALING', 'EXCLUDED_CANCELLED',
              'half_up', '_is_cents', '_live_mode', '_discount_expired', '_value', 'classify_subscription'}
    rdefs = extract(source / 'recurring_revenue.py', rr.__dict__, rnames)
    env = dict(common, producer=producer, rr=rr, copy=copy, _RichDB=MemoryDB,
               asyncio=SimpleNamespace(run=drain))
    tnames = {'NOW', 'NOW_TS', '_ABSENT', '_coupon', '_disc', '_obj', '_quiet_sync', '_local_row',
              '_FakeStripe', 'EXPANDED_CUSTOMER', TEST, '_fields',
              'test_pr_5_repeating_amount_off_until_it_ends_records_the_end',
              'test_pr_7_unexpanded_references_are_unknown'}
    tdefs = extract(source / 'test_recurring_revenue_p01f.py', env, tnames)
    return producer, rr, env, {'producer': pdefs, 'consumer': rdefs, 'test': tdefs}

def original_case(revision, wall, pin_projection=False):
    wall_ts = datetime.fromisoformat(wall).timestamp()
    producer, rr, env, definitions = build(revision, wall_ts)
    patch = Patch()
    if pin_projection:
        original = producer._recurring_money_fields
        def fixed_fields(obj, *, now_ts=env['NOW_TS']):
            return original(obj, now_ts=now_ts)
        patch.setattr(producer, '_recurring_money_fields', fixed_fields)
    try:
        env[TEST](patch)
        status, line = 'pass', None
    except AssertionError as error:
        frames = traceback.extract_tb(error.__traceback__)
        line = next((f.lineno for f in reversed(frames) if f.name == TEST), None)
        if pin_projection or line != 895:
            raise
        status = 'reproduced_assertion_failure'
    finally:
        patch.undo()
    row = MemoryDB.made[-1].subscriptions.rows[0]
    return {'revision': revision, 'wall_clock': wall, 'projection_clock': 'NOW_TS test seam' if pin_projection else 'simulated wall fallback',
            'result': status, 'assertion_line': line,
            'final_discount_cents': row.get('recurring_discount_cents'),
            'final_basis': row.get('recurring_discount_basis'),
            'all_original_assertions_completed': status == 'pass'}, definitions

def expiry_control(revision, offset):
    producer, rr, env, _ = build(revision, END + offset)
    patch = Patch()
    env['_quiet_sync'](patch)
    db = MemoryDB(); env['_local_row'](db, amount=10000)
    disc = env['_disc'](env['_coupon'](duration='repeating', duration_in_months=6,
                                    percent_off=None, amount_off=2000, currency='usd'), end=int(END))
    fake = env['_FakeStripe'](env['_obj'](id='sub_test_h', discounts=[disc],
                                        customer=dict(env['EXPANDED_CUSTOMER']), unit_amount=10000))
    patch.setattr(producer, 'stripe_client', lambda: fake)
    try:
        drain(producer.resync_subscription_from_stripe(db, 'sub_test_h'))
        row = db.subscriptions.rows[0]
        expected = 2000 if offset < 0 else 0
        assert row['recurring_discount_cents'] == expected
        assert fake.calls == [('sub_test_h', {'expand': list(producer.SUBSCRIPTION_RETRIEVE_EXPAND)})]
        return {'revision': revision, 'seconds_from_expiry': offset, 'expected_discount': expected,
                'actual_discount': row['recurring_discount_cents'], 'basis': row['recurring_discount_basis'], 'result': 'pass'}
    finally: patch.undo()


results, definitions, boundaries, explicit = [], {}, [], []
for revision in ("base", "candidate"):
    for wall in ("2026-10-19T12:00:00+00:00", "2026-10-21T06:00:00+00:00", "2035-01-01T00:00:00+00:00"):
        result, definitions[revision] = original_case(revision, wall)
        result["projection_clock"] = "candidate source-local NOW_TS seam" if revision == "candidate" else "simulated fallback"
        assert result["result"] == ("reproduced_assertion_failure" if revision == "base" and wall != "2026-10-19T12:00:00+00:00" else "pass")
        results.append(result)
    for offset in (-1, 0, 1):
        boundaries.append(expiry_control(revision, offset))
producer, rr, env, _ = build("candidate", datetime(2035,1,1,tzinfo=timezone.utc).timestamp())
patch = Patch()
try:
    env[TEST](patch)
    wrapper = producer._recurring_money_fields
    for offset in (-1, 0, 1):
        obj=env["_obj"](discounts=[env["_disc"](env["_coupon"](duration="repeating",duration_in_months=6,percent_off=None,amount_off=2000,currency="usd"),end=int(END))],customer=dict(env["EXPANDED_CUSTOMER"]),unit_amount=10000)
        actual=wrapper(obj,now_ts=END+offset)["recurring_discount_cents"]
        expected=2000 if offset < 0 else 0
        assert actual == expected
        explicit.append({"seconds_from_expiry":offset,"actual":actual,"expected":expected,"result":"pass"})
finally:
    patch.undo()
report={"base":"65b550e8affae2f99d3e55cdf04797b611efa783","method":"AST-selected actual test and production function bodies, synthetic collaborators; candidate uses its own source-local wrapper", "wall_clock_cases":results,"unwrapped_producer_boundaries":boundaries,"candidate_explicit_timestamp_controls":explicit,"effects":COUNTS,"limitations":["Not a full pytest/application/CI rerun","Only function-local imported time is substituted in isolated namespace, never global time","No database/provider/lifespan execution; existing-row MemoryDB and synchronous coroutine drain"]}
assert COUNTS["blocked_attempts"] == 0
(ROOT/"clock_boundary_results.json").write_text(json.dumps(report,indent=2)+"\n")
print(json.dumps(report,indent=2))
