"""Synthetic source-level reproduction; no app lifespan, sockets, or .env.
Calls actual seed_data.run_seed with actual core.audit.required_action.
Only core.db and routes.backlog imports are stubbed; BACKLOG_RESET_COLLECTIONS
is irrelevant because audit_log appears explicitly in run_seed's own list.
"""
import asyncio, copy, json, sys, types
from pathlib import Path
SOURCE=Path('/private/tmp/equinesync-pr487-9589afb/source')
sys.path.insert(0, str(SOURCE/'backend'))
sys.modules['core.db']=types.SimpleNamespace(db=None)
sys.modules['routes.backlog']=types.SimpleNamespace(BACKLOG_RESET_COLLECTIONS=[])
from core import audit
from seed_data import run_seed

class Coll:
    def __init__(self, name, events):
        self.name=name; self.events=events; self.rows=[]
    async def insert_one(self, row):
        self.rows.append(copy.deepcopy(row)); self.events.append(['insert',self.name,row.get('action')])
        return types.SimpleNamespace(acknowledged=True)
    async def delete_many(self, filt):
        assert filt=={}
        self.events.append(['delete_all',self.name,len(self.rows)])
        self.rows.clear()
        return types.SimpleNamespace(acknowledged=True)
    async def update_one(self,*args,**kwargs):
        self.events.append(['update',self.name]); return types.SimpleNamespace(acknowledged=True)
class DB:
    def __init__(self): self.cols={}; self.events=[]
    def __getitem__(self,k):
        if k not in self.cols: self.cols[k]=Coll(k,self.events)
        return self.cols[k]
    def __getattr__(self,k): return self[k]
async def main():
    db=DB(); audit.db=db
    user={'id':'synthetic-founder','role':'admin','platform_role':'super_admin','barn_id':'synthetic'}
    async with audit.required_action(action='admin.seed',user=user,resource_type='system',resource_id='seed',metadata={'is_production':False}) as act:
        act.effect_started()
        assert any(r['action']=='admin.seed.intent' for r in db.audit_log.rows)
        result=await run_seed(db)
    out={'summary':{**result,**act.summary()},'retained_actions':[r['action'] for r in db.audit_log.rows], 'audit_store_events':[v for v in db.events if len(v)>1 and v[1]=='audit_log']}
    assert out['summary']['audit_intent_recorded'] is True
    assert 'admin.seed.intent' not in out['retained_actions']
    assert out['retained_actions']==['admin.seed']
    print(json.dumps(out, indent=2))
asyncio.run(main())
