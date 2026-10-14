"""Offline PR408 c654f05 verifier probes; no network or repository writes.
Uses actual verifier plus AST-extracted builder fakes (no pytest/conftest import).
All rows/tokens are synthetic. The revised builder cursor supports complete async iteration.
"""
import ast, asyncio, contextlib, hashlib, importlib.util, io, json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List
ROOT=Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
SCRIPTS=ROOT/'backend/scripts'
sys.path.insert(0,str(SCRIPTS))
import apg_staging_operator_verify as v
ns=dict(v=v, asyncio=asyncio, hashlib=hashlib, json=json, datetime=datetime, timedelta=timedelta, timezone=timezone, Any=Any, Dict=Dict, List=List)
parsed=ast.parse((ROOT/'backend/tests/test_apg_staging_operator_verify.py').read_text())
needed={'UID','EMAIL','PASSWORD','RENDER_KEY','URI','RUN','MARKER'}
funcs={'_sha','_iso','_match','_Cursor','_Coll','_row','FakeDB','_R','FakeHTTP','_service','_env','run','_check'}
body=[]
for node in parsed.body:
    if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id in needed for t in node.targets): body.append(node)
    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and node.name in funcs: body.append(node)
exec(compile(ast.Module(body=body,type_ignores=[]),'<builder fakes>','exec'),ns)
FakeDB,FakeHTTP,row,iso=map(ns.get,['FakeDB','FakeHTTP','_row','_iso'])
RUN,MARKER=ns['RUN'],ns['MARKER']

def invoke(db,http,argv=None):
    out,err=io.StringIO(),io.StringIO()
    with contextlib.redirect_stdout(out),contextlib.redirect_stderr(err): r=ns['run'](db,http,argv=argv)
    summary=json.loads(out.getvalue())
    return dict(exit_code=r['code'],summary=summary,http_calls=http.calls,
                rows=[{k:x.get(k) for k in ('token_hash','user_id','user_agent','revoked')} for x in db.refresh_tokens.rows],stderr=err.getvalue())

def compact(r):
    active=[x for x in r['rows'] if x['revoked'] is not True]
    return {'exit_code':r['exit_code'],'summary':r['summary'],'http_calls':r['http_calls'],
            'actual_active_count':len(active),'actual_active_rows_tail':active[-3:]}

out={}
db=FakeDB(other_tokens=1); http=FakeHTTP(db); out['control']=compact(invoke(db,http))
db=FakeDB(); http=FakeHTTP(db,issue=False); db.refresh_tokens.rows.append(row(ns['_sha'](http.refresh),ua='Mozilla/5.0')); out['preexisting_returned_token']=compact(invoke(db,http))
db=FakeDB(); http=FakeHTTP(db,issue=False); db.refresh_tokens.rows.append(row(ns['_sha'](http.refresh),user='offline-other-user',ua=MARKER,created=iso())); out['wrong_owner_returned_token']=compact(invoke(db,http))
db=FakeDB(other_tokens=1)
async def offset(path,headers):
    if path.endswith('/me'):
        db.refresh_tokens.rows[0]['revoked']=True
        db.refresh_tokens.rows.append(row('concurrent-new',ua='Mozilla/5.0',created=iso()))
http=FakeHTTP(db,on_probe=offset); out['count_offset_now_detected']=compact(invoke(db,http))
db=FakeDB(); http=FakeHTTP(db,issue=False,lose_response=True); out['lost_response_no_row_yet']=compact(invoke(db,http))
# Same lost-response test as builder's test_lost_response_with_no_attributable_row, then advertised recovery.
db=FakeDB()
def stray(): db.refresh_tokens.rows.append(row('no-marker-row',ua='',created=iso()))
http=FakeHTTP(db,issue=False,lose_response=True,on_login=stray)
out['lost_response_missing_marker']=compact(invoke(db,http))
out['recovery_after_missing_marker']=compact(invoke(db,FakeHTTP(db),['--recover-run',RUN]))
db=FakeDB(other_tokens=1000)
async def concurrent(path,headers):
    if path.endswith('/me'): db.refresh_tokens.rows.append(row('concurrent-after-baseline',ua='Mozilla/5.0',created=iso()))
http=FakeHTTP(db,on_probe=concurrent)
out['complete_cursor_1000_baseline_plus_concurrent']=compact(invoke(db,http))
# Recovery's exact marker + expected-user scope preserves ordinary/foreign/other-run sessions.
db=FakeDB(other_tokens=1); db.refresh_tokens.rows += [row('owned',ua=MARKER),row('foreign',user='offline-other-user',ua=MARKER),row('other-run',ua=v.marker_for('f'*32))]
out['recovery_scope_control']=compact(invoke(db,FakeHTTP(db),['--recover-run',RUN]))
# Exact boundary and overflow probes.
db=FakeDB(other_tokens=1000); out['exactly_1000_baseline']=compact(invoke(db,FakeHTTP(db)))
db=FakeDB(other_tokens=1001); out['1001_baseline_refused_before_login']=compact(invoke(db,FakeHTTP(db)))
db=FakeDB(other_tokens=1)
for i in range(1001): db.refresh_tokens.rows.append(row(f'marked-{i}',ua=MARKER,created=iso()))
out['1001_marked_recovery_refused_without_partial_mutations']=compact(invoke(db,FakeHTTP(db),['--recover-run',RUN]))
assert out['exactly_1000_baseline']['exit_code']==0
assert out['exactly_1000_baseline']['actual_active_count']==1000
assert out['1001_baseline_refused_before_login']['exit_code']==1
assert out['1001_baseline_refused_before_login']['http_calls']==[]
assert out['1001_baseline_refused_before_login']['actual_active_count']==1001
r=out['complete_cursor_1000_baseline_plus_concurrent']
assert r['exit_code']==1 and r['summary']['passed'] is False
assert {'phase':'after','type':'InventoryOverflow'} in r['summary']['diagnostics']
assert r['actual_active_count']==1001
assert 'POST /api/auth/logout' in r['http_calls']
assert r['summary']['session']['state']=='confirmed'
assert out['1001_marked_recovery_refused_without_partial_mutations']['exit_code']==1
assert out['1001_marked_recovery_refused_without_partial_mutations']['actual_active_count']==1002
assert out['recovery_scope_control']['actual_active_count']==3
assert out['preexisting_returned_token']['actual_active_count']==1
assert out['wrong_owner_returned_token']['actual_active_count']==1
path=Path(__file__).with_suffix('.json'); path.write_text(json.dumps(out,indent=2)+'\n')
print(json.dumps({k:{'exit_code':r['exit_code'],'passed':r['summary'].get('passed'),'state':r['summary'].get('session',{}).get('state'),'outcome':r['summary'].get('outcome'),'after':r['summary'].get('after'),'has_recovery':'recovery' in r['summary'],'actual_active_count':r['actual_active_count']} for k,r in out.items()},indent=2))
