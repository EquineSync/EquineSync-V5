"""Independent D07 failure schedules; synthetic in-memory app, no lifespan/network."""
import json
from pathlib import Path
from bson import ObjectId
from pymongo.errors import AutoReconnect
from pymongo.results import DeleteResult
import pytest
from audit_test_support import fake_audit_store
from test_equinesync_admin_console import _db, _client, SUPER
from core.editor_commands import COLLECTION
import test_owner_sees_everything as fake

OUT=Path('/private/tmp/equinesync-pr487-e56053a/evidence/tests')


def _setup(monkeypatch, name):
    real_matches=fake._matches
    def matches(doc,query):
        for key,value in (query or {}).items():
            if key=='$and':
                if not all(matches(doc,part) for part in value):return False
            elif key=='$expr':
                assert value['$eq'][0]=='$$ROOT'
                if doc != value['$eq'][1]['$literal']:return False
            elif not real_matches(doc,{key:value}):return False
        return True
    monkeypatch.setattr(fake,'_matches',matches)
    store=fake_audit_store(monkeypatch)
    db=_db();oid=ObjectId()
    row={'_id':oid,'id':name,'status':'new','internal_notes':[]}
    db.support_tickets.rows.append(row)
    c=_client(db,SUPER)
    source=c.get('/api/editor-sources/admin_support_editor',params={'subject_id':f'st_{oid}'})
    assert source.status_code==200,source.text
    body={'request_id':name,'base_version':source.json()['source_version'],
          'context':{'subject_id':f'st_{oid}','source_version':'everyday-editor:v1','record_id':'status'},
          'data':{'status':'in_progress'}}
    receipts=db[COLLECTION]
    receipts.rows.append({'_id':'unrelated-other-actor-receipt','state':'pending'})
    deletes=[]
    async def delete_one(query):
        deletes.append(dict(query))
        found=next((r for r in receipts.rows if matches(r,query)),None)
        if found is not None:receipts.rows.remove(found)
        return DeleteResult({'n':int(found is not None),'ok':1},True)
    monkeypatch.setattr(receipts,'delete_one',delete_one,raising=False)
    return c,db,row,store,body,deletes,delete_one


@pytest.mark.parametrize('delete_ack_lost',[False,True])
def test_refused_alias_delete_ack_schedules(monkeypatch,delete_ack_lost):
    name='review-delete-lost' if delete_ack_lost else 'review-delete-ok'
    c,db,row,store,body,deletes,delete_one=_setup(monkeypatch,name)
    audit_insert=store.insert_one
    async def refuse(doc):raise AutoReconnect('synthetic audit outage before effect')
    monkeypatch.setattr(store,'insert_one',refuse)
    if delete_ack_lost:
        async def delete_then_lose_ack(query):
            result=await delete_one(query)
            assert result.deleted_count==1
            raise AutoReconnect('synthetic receipt delete committed but acknowledgement lost')
        monkeypatch.setattr(db[COLLECTION],'delete_one',delete_then_lose_ack)
    path='/api/editor-commands/admin_support_editor/status'
    first=c.post(path,json=body)
    monkeypatch.setattr(store,'insert_one',audit_insert)
    checks=[c.get(f'{path}/{body["request_id"]}') for _ in range(2)]
    facts={'initial_http':first.status_code,'initial_body':first.json(),
           'receipt_checks':[{'http':r.status_code,'body':r.json()} for r in checks],
           'domain_status':row['status'],'delete_queries':deletes,
           'remaining_receipts':db[COLLECTION].rows}
    assert first.status_code==503,first.text
    assert row['status']=='new'
    assert db[COLLECTION].rows==[{'_id':'unrelated-other-actor-receipt','state':'pending'}]
    assert all(r.status_code==404 for r in checks)
    if delete_ack_lost:
        # This raw error leaves useRegisteredEditor.pendingCreate held; its only
        # follow-up is GET, which cannot find a durable no-effect receipt.
        assert first.json()['detail']['code']=='audit_unavailable'
    else:
        assert first.json()['detail']['code']=='editor_command_rejected'
        retry=c.post(path,json=body)
        facts['direct_retry']={'http':retry.status_code,'body':retry.json()}
        assert retry.status_code==200 and retry.json()['state']=='completed',retry.text
        assert row['status']=='in_progress'
    OUT.joinpath(name+'.json').write_text(json.dumps(facts,indent=2,default=str)+'\n')


def test_late_audit_intent_ack_alone_does_not_mean_domain_effect(monkeypatch):
    c,db,row,store,body,deletes,delete_one=_setup(monkeypatch,'review-audit-late')
    audit_insert=store.insert_one; pending=[]
    async def defer_then_raise(doc):
        pending.append(dict(doc))
        raise AutoReconnect('synthetic audit insert outcome uncertain')
    monkeypatch.setattr(store,'insert_one',defer_then_raise)
    path='/api/editor-commands/admin_support_editor/status'
    first=c.post(path,json=body)
    assert first.status_code==503 and first.json()['detail']['code']=='editor_command_rejected'
    assert len(pending)==1 and pending[0]['action'].endswith('.intent')
    store.rows.extend(pending)  # the intent lands after the no-effect rejection
    assert row['status']=='new' and not row.get('_editor_command_proofs')
    assert len(db[COLLECTION].rows)==1  # only unrelated actor's row remains
    OUT.joinpath('review-audit-late.json').write_text(json.dumps({'initial':first.json(),'domain_status':row['status'],
      'late_audit_action':pending[0]['action'],'proof':row.get('_editor_command_proofs'),'unrelated_receipt_preserved':True},indent=2)+'\n')
