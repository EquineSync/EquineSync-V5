"""Offline exact-source integration readers over fake in-memory collections.

No application boot, DB connection, external credentials or network imports.
Only integration dependencies unrelated to health computations are stubbed.
"""
import ast
import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
OUT = Path(__file__).parent
HEAD = '55df7aaae07fbadb73a48d8cccdeb724f1c26cf9'
logging.disable(logging.CRITICAL)

async def noop(**kwargs):
    pass

ns = {'__name__': 'offline_observation_probe'}
obs = ROOT/'backend/routes/admin_portal/_observations.py'
exec(compile(obs.read_text(), str(obs), 'exec'), ns)
path = ROOT/'backend/routes/admin_portal/integrations.py'
tree = ast.parse(path.read_text())
tree.body = [n for n in tree.body if not (isinstance(n, ast.ImportFrom) and
             (n.module or '').startswith(('core', '_observations', 'routes.subscriptions_webhook_handlers')))]
producer_tree=ast.parse((ROOT/'backend/routes/subscriptions_webhook_handlers.py').read_text())
constants=[n for n in producer_tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and (t.id.startswith('STATUS_') or t.id=='REPLAY_STATUSES') for t in n.targets)]
exec(compile(ast.Module(body=constants,type_ignores=[]),'actual_producer_constants','exec'),ns)
exec(compile(tree, str(path), 'exec'), ns)
ns.update(audit=SimpleNamespace(record=noop), platform_role=lambda u: u.get('platform_role'),
          require_platform_role=lambda u: None)
env = {'STRIPE_API_KEY':'synthetic-test-key', 'STRIPE_WEBHOOK_SECRET':'synthetic-secret',
       'RESEND_API_KEY':'synthetic-test-key'}
ns['os'] = SimpleNamespace(environ=env)

class Cursor:
    def __init__(self, rows):
        self.rows = iter(rows)
    def __aiter__(self):
        return self
    async def __anext__(self):
        try:
            return next(self.rows)
        except StopIteration:
            raise StopAsyncIteration

class Collection:
    def __init__(self, rows=(), fails=()):
        self.rows = [dict(r) for r in rows]
        self.fails = set(fails)
        self.queries = []
    def match(self, row, query):
        for field, wanted in query.items():
            value = row.get(field)
            if isinstance(wanted, dict):
                if '$in' in wanted and value not in wanted['$in']:
                    return False
                if '$exists' in wanted and (field in row) != wanted['$exists']:
                    return False
                if '$ne' in wanted and value == wanted['$ne']:
                    return False
            elif value != wanted:
                return False
        return True
    async def find_one(self, query, projection=None, sort=None):
        self.queries.append({'method':'find_one','query':query})
        if 'find_one' in self.fails:
            raise RuntimeError('synthetic read failure')
        rows = [r for r in self.rows if self.match(r, query)]
        for field, direction in reversed(sort or []):
            rows.sort(key=lambda r: str(r.get(field) or ''), reverse=direction < 0)
        if not rows:
            return None
        row = dict(rows[0])
        return {k:v for k,v in row.items() if projection.get(k)} if projection else row
    async def count_documents(self, query):
        self.queries.append({'method':'count_documents','query':query})
        if 'count_documents' in self.fails:
            raise RuntimeError('synthetic read failure')
        return sum(self.match(row,query) for row in self.rows)
    def aggregate(self, pipeline):
        if 'aggregate' in self.fails:
            raise RuntimeError('synthetic read failure')
        rows = sorted(self.rows, key=lambda r: str(r.get('event_created_at') or ''), reverse=True)[:50]
        counts = {}
        for row in rows:
            k = row.get('processing_status')
            counts[k] = counts.get(k,0) + 1
        return Cursor([{'_id':k,'n':v} for k,v in counts.items()])
    async def update_one(self, query, changes):
        for row in self.rows:
            if self.match(row,query):
                row.update(changes.get('$set',{}))
                return

class Router:
    def __init__(self):
        self.routes={}
    def get(self,path):
        def capture(fn):
            self.routes[path]=fn
            return fn
        return capture

async def read(rows, slug, fails=()):
    db = SimpleNamespace(billing_events=Collection(rows,fails), subscriptions=Collection())
    router = Router()
    ns['register'](router, SimpleNamespace(db=db,get_current_user=noop,logger=logging.getLogger('probe')))
    detail = await router.routes['/admin/portal/integrations/{slug}'](
        slug, None, {'id':'synthetic-admin','platform_role':'platform_admin'})
    return detail

async def main():
    # Use the actual writer's constant and finalizer against fake DB storage.
    producer_path = ROOT/'backend/routes/subscriptions_webhook_handlers.py'
    producer = ast.parse(producer_path.read_text())
    status_node = next(n for n in producer.body if isinstance(n, ast.Assign) and
                       any(isinstance(t,ast.Name) and t.id=='STATUS_OK' for t in n.targets))
    writer = next(n for n in producer.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='_finalize')
    cap_node = next(n for n in producer.body if isinstance(n, ast.Assign) and
                    any(isinstance(t,ast.Name) and t.id=='SUMMARY_MAX_CHARS' for t in n.targets))
    producer_ns = {'Optional':Optional, '_now_iso':lambda:'2026-10-15T10:00:00+00:00',
                   'SUMMARY_MAX_CHARS':ast.literal_eval(cap_node.value)}
    exec(compile(ast.Module(body=[status_node,writer],type_ignores=[]),str(producer_path),'exec'),producer_ns)
    db = SimpleNamespace(billing_events=Collection([{'stripe_event_id':'evt-synthetic',
                        'event_created_at':'2026-10-15T09:00:00+00:00'}]))
    await producer_ns['_finalize'](db,'evt-synthetic',producer_ns['STATUS_OK'],
                                  summary='synthetic successful subscription event',barn_id='synthetic-barn')
    produced = db.billing_events.rows[0]
    cases=[]
    for slug in ('stripe','webhooks'):
        body=await read([produced],slug)
        assert body['status_label']=='healthy'
        assert body['last_successful_event_at']==produced['event_created_at']
        assert body['last_processed_at']==produced['processed_at']
        assert body['observed']['last_valid_observation_at']==produced['processed_at']
        cases.append({'name':'actual_success_schema_'+slug,'produced_row':produced,'response':body})
        empty=await read([],slug)
        assert empty['status_label']=='configured_unobserved'
        cases.append({'name':'empty_ledger_'+slug,'response':empty})
        failing=await read([produced],slug,('count_documents',))
        assert failing['status_label']=='unavailable' and failing['stale_count'] is None
        cases.append({'name':'count_failure_'+slug,'response':failing})
        retry=await read([produced,{'processing_status':'retry_502'}],slug)
        assert retry['status_label']=='attention' and retry['stale_count']==1
        cases.append({'name':'retry_attention_'+slug,'response':retry})
        synthetic_processed = dict(produced, processing_status='processed')
        body=await read([synthetic_processed],slug)
        assert body['status_label']=='configured_unobserved'
        cases.append({'name':'nonproducer_processed_fixture_'+slug,'response':body})
    # Evaluate real startup conditions; never run the startup function or loops.
    lifespan_path=ROOT/'backend/core/lifespan.py'
    lifespan_tree=ast.parse(lifespan_path.read_text())
    startup_conditions=[]
    for node in ast.walk(lifespan_tree):
        if isinstance(node,ast.If):
            flags=[n.value for n in ast.walk(node.test) if isinstance(n,ast.Constant) and
                   isinstance(n.value,str) and n.value.startswith('DISABLE_')]
            for flag in flags:
                startup_conditions.append((flag,node))
    for value, disabled_flags in [('false',False),('true',True)]:
        env['SCHEDULER_ENABLED']=value
        for flag,_ in startup_conditions:
            if disabled_flags:
                env[flag]='true'
            else:
                env.pop(flag,None)
        conditions={flag:bool(eval(compile(ast.Expression(node.test),str(lifespan_path),'eval'),{'os':ns['os']}))
                    for flag,node in startup_conditions}
        body=await read([],'jobs')
        cases.append({'name':'scheduler_flag_'+value,'actual_loop_startup_conditions':conditions,'response':body})
    result={'head':HEAD,'network':'none','database':'in-memory fake only','cases':cases}
    (OUT/'integration_probes.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({'cases':len(cases),'actual_success_status':produced['processing_status'],
                      'actual_success_labels':{c['name']:c['response']['status_label'] for c in cases if c['name'].startswith('actual_success')},
                      'output':str(OUT/'integration_probes.json')}))

asyncio.run(main())
