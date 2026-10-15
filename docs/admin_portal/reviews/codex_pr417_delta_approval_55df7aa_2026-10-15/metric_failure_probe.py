"""Exact-function AST probe: no app imports, DB client, network or repo edits."""
import ast,asyncio,datetime,json,logging,sys,types,hashlib
from pathlib import Path
repo=Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
base=repo/'backend/routes/admin_portal'
logger=logging.getLogger('probe');logger.disabled=True
class FailCollection:
 async def count_documents(self,query):raise RuntimeError('synthetic read failure')
 def aggregate(self,pipeline):
  async def failed():
   raise RuntimeError('synthetic deferred aggregate failure')
   yield
  return failed()
class ZeroCollection:
 async def count_documents(self,query):return 0
 def aggregate(self,pipeline):
  async def empty():
   if False:yield
  return empty()
class DB:
 def __init__(self,fail):self.coll=FailCollection() if fail else ZeroCollection()
 def __getattr__(self,key):return self.coll
async def audit_noop(**kwargs):pass
obs={};exec(compile((base/'_observations.py').read_text(),str(base/'_observations.py'),'exec'),obs)
def load_functions(file,topnames,innernames=(),extra=None):
 tree=ast.parse((base/file).read_text());nodes=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)]
 for node in tree.body:
  if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in topnames: nodes.append(node)
  if isinstance(node,(ast.Assign,ast.AnnAssign)):
   targets=node.targets if isinstance(node,ast.Assign) else [node.target]
   if any(isinstance(t,ast.Name) and t.id in topnames for t in targets):nodes.append(node)
  if isinstance(node,ast.FunctionDef) and node.name=='register':
   for child in node.body:
    if isinstance(child,(ast.FunctionDef,ast.AsyncFunctionDef)) and child.name in innernames:
     child.decorator_list=[];nodes.append(child)
 module=ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[]))
 scope={'asyncio':asyncio,'datetime':datetime.datetime,'timedelta':datetime.timedelta,'timezone':datetime.timezone,'logger':logger,'MetricSet':obs['MetricSet'],'Depends':lambda x:None,'Query':lambda *a,**k:k.get('default'),'get_current_user':None,'require_platform_role':lambda u:None,'platform_role':lambda u:u['platform_role'],'audit':types.SimpleNamespace(record=audit_noop),'HTTPException':Exception}
 scope.update(extra or {});exec(compile(module,file,'exec'),scope);return scope
# Actual REPLAY_STATUSES constants, evaluated without importing their production module.
wh=ast.parse((repo/'backend/routes/subscriptions_webhook_handlers.py').read_text());constants=[]
for n in wh.body:
 if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and (t.id.startswith('STATUS_') or t.id=='REPLAY_STATUSES') for t in n.targets):constants.append(n)
cs={};exec(compile(ast.Module(body=constants,type_ignores=[]),'webhook_constants','exec'),cs)
stub=types.ModuleType('routes.subscriptions_webhook_handlers');stub.REPLAY_STATUSES=cs['REPLAY_STATUSES'];sys.modules[stub.__name__]=stub
clock=[100.0]
kpi=load_functions('dashboard.py',{'_seven_days_ago_iso','_MRR_STATUSES','_KPI_NAMES','_compute_kpis'}, {'portal_subscription_health','portal_kpis'}, {'_KPI_CACHE':{'ts':0.0,'data':None},'_KPI_CACHE_TTL_S':30,'_KPI_LOCK':asyncio.Lock(),'time':types.SimpleNamespace(monotonic=lambda:clock[0])})
reports=load_functions('reports.py',{'REPORTS_READ_ROLES','REPORTS_CSV_ROLES','REPORTS_WINDOWS','_require_reports_read','_require_reports_csv','_window_days'}, {'_metrics','reports_usage','reports_subscriptions','reports_facilities'})
user={'id':'synthetic-platform','platform_role':'platform_admin'}
async def main():
 result={'head':'55df7aaae07fbadb73a48d8cccdeb724f1c26cf9','scope':'Exact source functions compiled in isolation; actual MetricSet; fake collections reproduce async count failures and deferred aggregate errors. No real app import, DB or network.','cases':[]}
 for fail in (True,False):
  db=DB(fail);kpi['db']=db;reports['db']=db
  for name,fn in [('kpis',lambda:kpi['_compute_kpis'](db)),('usage',lambda:reports['reports_usage'](None,'30d',user)),('subscriptions',lambda:reports['reports_subscriptions'](None,'30d',user)),('facilities',lambda:reports['reports_facilities'](None,'30d',user))]:
   body=await fn();case={'surface':name,'all_reads_fail':fail,'body':body};result['cases'].append(case)
   assert body['_coverage']['observed']==(0 if fail else body['_coverage']['expected'])
   assert body['_partial'] is fail
   assert body['_data_through'] is None if fail else body['_data_through']==body['_generated_at'] and body['_data_through']
  body=await kpi['portal_subscription_health'](None,user)
  result['cases'].append({'surface':'subscription-health','all_reads_fail':fail,'body':body})
  assert all(v is None if fail else v==0 for section in ('status_counts','provider_counts','webhook_health') for v in body[section].values())
  assert body['_coverage']=={'observed':0 if fail else 12,'expected':12}
  assert body['_partial'] is fail
  assert body['_data_through'] is None if fail else bool(body['_data_through'])
 # Existing complete cache, hit, expired failed refresh, then recovered refresh.
 kpi['db']=DB(False)
 first=await kpi['portal_kpis'](None,user)
 clock[0]+=1
 kpi['db']=DB(True)
 hit=await kpi['portal_kpis'](None,user)
 assert hit is first and hit['_data_through']==first['_data_through']
 clock[0]+=31
 failed=await kpi['portal_kpis'](None,user)
 assert failed['_partial'] and kpi['_KPI_CACHE']['data'] is first
 kpi['db']=DB(False)
 recovered=await kpi['portal_kpis'](None,user)
 assert not recovered['_partial'] and recovered is not first and kpi['_KPI_CACHE']['data'] is recovered
 result['cache_probe']={'cache_hit_preserves_original_timestamp':True,'expired_complete_cache_does_not_hide_failed_refresh':True,'partial_refresh_does_not_replace_complete_cache':True,'next_successful_read_recomputes_and_replaces_expired_cache':True}
 Path(__file__).with_suffix('.json').write_text(json.dumps(result,indent=2)+'\n')
 print(json.dumps({'cases':len(result['cases']),'all_fail_has_no_valid_data_through':all(c['body']['_data_through'] is None for c in result['cases'] if c['all_reads_fail']),'zero_results_are_valid_observations':True,'cache_checks':result['cache_probe']},indent=2))
asyncio.run(main())
