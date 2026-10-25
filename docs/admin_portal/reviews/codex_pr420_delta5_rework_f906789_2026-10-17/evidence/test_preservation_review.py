import os
import sys
from pathlib import Path
from types import SimpleNamespace
import asyncio
import json
import pytest

BACKEND=Path('/tmp/equinesync-pr420-f906789/source/backend')
sys.path[:0]=[str(BACKEND),str(BACKEND/'tests')]
os.environ.setdefault('MONGO_URL','mongodb://127.0.0.1:27017/test')
os.environ.setdefault('DB_NAME','equinesync_test')
from core import audit, audit_policy as policy
from test_admin_audit_durability_p01e import _db, _app, _AuditColl, SA

@pytest.fixture
def store(monkeypatch):
    coll=_AuditColl()
    monkeypatch.setattr(audit,'db',SimpleNamespace(audit_log=coll))
    audit.reset_health_for_tests()
    yield coll
    assert audit.current_action_id.get() is None
    audit.reset_health_for_tests()

def test_context_task_isolation_nesting_and_cancellation(store):
    async def run():
        entered=asyncio.Event(); release=asyncio.Event(); seen={}
        async def first():
            assert audit.current_action_id.get() is None
            async with audit.required_action(action='probe.outer',user=SA) as outer:
                seen['outer']=outer.action_id
                assert audit.current_action_id.get()==outer.action_id
                async with audit.required_action(action='probe.inner',user=SA) as inner:
                    seen['inner']=inner.action_id
                    assert audit.current_action_id.get()==inner.action_id
                assert audit.current_action_id.get()==outer.action_id
                entered.set()
                await release.wait()
                assert audit.current_action_id.get()==outer.action_id
            assert audit.current_action_id.get() is None
        async def cancelled():
            await entered.wait()
            assert audit.current_action_id.get() is None
            try:
                async with audit.required_action(action='probe.cancelled',user=SA) as act:
                    seen['cancelled']=act.action_id
                    assert audit.current_action_id.get()==act.action_id
                    act.effect_started()
                    raise asyncio.CancelledError()
            except asyncio.CancelledError:
                assert audit.current_action_id.get() is None
            finally:
                release.set()
        await asyncio.gather(first(),cancelled())
        assert audit.current_action_id.get() is None
        assert len(set(seen.values()))==3
        return seen
    seen=asyncio.run(run())
    outcome=store.by_action('probe.cancelled')[0]
    assert outcome['outcome']=='uncertain'
    assert outcome['metadata']['action_id']==seen['cancelled']
    assert outcome['metadata']['external_started_at']
    print('context_ids_unique=true; nested_restore=true; cancellation_outcome=uncertain')

def test_outcome_readback_present_absent_and_unreadable_are_distinct(store,monkeypatch):
    async def run():
        async with audit.required_action(action='probe.done',user=SA,operation_id='operation-123') as act:
            act.effect_started()
        before=store.calls
        got=await audit.outcome_status(act.action_id)
        assert got=={'audit_action_id':act.action_id,'audit_outcome_recorded':True,'audit_outcome':'success'}
        absent=await audit.outcome_status('not-a-stored-action')
        assert absent=={'audit_action_id':'not-a-stored-action','audit_outcome_recorded':False}
        async def unreadable(*a,**kw): raise RuntimeError('synthetic read failure')
        monkeypatch.setattr(store,'find_one',unreadable)
        unknown=await audit.outcome_status(act.action_id)
        assert unknown=={'audit_action_id':act.action_id,'audit_outcome_recorded':None}
        assert store.calls==before
        intent=store.by_action('probe.done.intent')[0]
        outcome=store.by_action('probe.done')[0]
        assert intent['metadata']['operation_id']==outcome['metadata']['operation_id']=='operation-123'
        print('outcome_readback='+json.dumps({'present':got,'absent':absent,'unreadable':unknown,'extra_writes':store.calls-before},sort_keys=True))
    asyncio.run(run())

def test_alerts_original_payload_is_still_present_but_now_explicitly_unresolved(store):
    class EmptyCursor:
        async def to_list(self,length): return []
    db=_db(); db.audit_log.aggregate=lambda pipeline:EmptyCursor()
    db.users.rows.append({'id':'cust_pending_123','role':'horse_owner','barn_id':'b1','role_status':'pending_review','created_at':'2020-01-01T00:00:00+00:00'})
    store.fail=True
    response=_app(db,SA,with_outside=False).get('/api/admin/portal/alerts')
    assert response.status_code==200
    target=next(x for x in response.json()['items'] if x['key']=='pending_user_approval_stale')
    assert target['drill_in']['admin_ref']=='cust_pending_123'
    assert target['facility_id']=='b1' and target['facility_name']=='Barn One'
    assert policy.classify('GET','/api/admin/portal/alerts')=='unresolved'
    assert ('GET','/api/admin/portal/alerts') not in policy.ROUTINE_READS
    assert store.rows==[] and audit.health()['failures_in_window']==1
    print('alert_customer='+json.dumps(target,sort_keys=True)+'; classification=unresolved; lost_audit_count=1')

def test_inventory_covers_all_editor_routes_and_counts():
    client=_app(_db(),SA,with_outside=False)
    editor={(m,r.path) for r in client.app.routes for m in getattr(r,'methods',[]) if r.path.startswith('/api/editor-') and m not in {'HEAD','OPTIONS'}}
    assert len(editor)==26 and editor<=policy.ALL_CLASSIFIED
    critical=editor&policy.FAIL_CLOSED_ACTIONS
    unresolved=editor&policy.UNRESOLVED
    assert len(critical)==2 and len(unresolved)==24
    counts=[len(policy.FAIL_CLOSED_READS),len(policy.FAIL_CLOSED_ACTIONS),len(policy.ROUTINE_READS),len(policy.UNRESOLVED),len(policy.OUTSIDE_P01E_ROUTERS)]
    assert counts==[4,18,13,77,5]
    assert ('POST','/api/editor-commands/admin_user_action_editor/suspend') in critical
    assert ('POST','/api/editor-commands/admin_facility_status_editor/disable') in critical
    print('editor_routes=26; fail_closed_aliases=2; unresolved_editor=24; counts='+str(counts))


def test_receipt_get_and_replay_strip_nested_free_text(store,monkeypatch):
    from test_admin_audit_durability_p01e import PA,_FakeStripeOps,billing
    provider=_FakeStripeOps()
    monkeypatch.setattr(billing,'stripe_client',lambda key:provider)
    monkeypatch.setattr(billing,'stripe_key_mode',lambda key:'test')
    db=_db();client=_app(db,PA)
    marker='SYNTHETIC-FREE-TEXT-REASON-431'
    body={'operation_id':'receipt-reason-check','amount_cents':1000,'reason':marker}
    created=client.post('/api/admin/billing/subscriptions/sub_x/credit',json=body)
    assert created.status_code==200,created.text
    assert marker not in created.text # This revision scrubs initial receipts as well as stored/replayed receipts.
    receipt=client.get('/api/admin/billing/operations/receipt-reason-check')
    assert receipt.status_code==200,receipt.text
    assert marker not in receipt.text and 'reason' not in receipt.json()['receipt']['action']
    assert marker not in json.dumps(db.admin_operations.rows[0]['receipt'])
    replay=client.post('/api/admin/billing/subscriptions/sub_x/credit',json=body)
    assert replay.status_code==200 and replay.json()['replayed'] is True
    assert marker not in replay.text and len(provider.create_calls)==1
    print('receipt_and_replay_free_text_absent=true; initial_receipt_free_text_absent=true; effects=1')
