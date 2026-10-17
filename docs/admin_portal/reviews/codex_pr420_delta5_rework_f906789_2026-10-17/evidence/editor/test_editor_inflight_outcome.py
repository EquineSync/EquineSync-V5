"""Offline local-Mongo editor receipt probe; no providers, no source edits."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import test_admin_audit_durability_p01e as s
from core import audit
from core.editor_commands import COLLECTION
from test_admin_editor_recovery import app_for, cmd, src
from test_onboarding_recovery_commands import run_db

RESULTS = Path(__file__).with_name('editor_probe_results.jsonl')


def emit(**result):
    text = json.dumps(result, sort_keys=True)
    with RESULTS.open('a') as stream:
        stream.write(text + '\n')
    print(text)


def test_live_editor_receipt_get_permanently_caches_absent_outcome_as_false(monkeypatch):
    temporary_names = []

    async def check(db):
        temporary_names.append(db.name)
        user = {'id':'review-operator','barn_id':'review-barn','role':'horse_owner','platform_role':'super_admin'}
        await db.users.insert_one(dict(user))
        app = await app_for(db,user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://test') as client:
            for initially_unreadable in (False,True):
                target = 'target-initially-unreadable' if initially_unreadable else 'target-readable'
                request_id = 'suspend-' + target
                await db.users.insert_one({'id':target,'barn_id':'review-barn','role':'horse_owner',
                                           'role_status':'active','account_status':'active'})
                paused,release = asyncio.Event(),asyncio.Event()
                class Store:
                    def __init__(self):
                        self.rows=[]
                        self.read_fail=False
                        self.reads=0
                    async def insert_one(self,row):
                        if row['action']=='admin.user.suspend':
                            paused.set()
                            await release.wait()
                        self.rows.append(dict(row))
                        return SimpleNamespace(acknowledged=True)
                    async def find_one(self,query,projection=None):
                        self.reads += 1
                        if self.read_fail:
                            raise RuntimeError('synthetic temporary unreadability')
                        for row in self.rows:
                            if all(s._get_path(row,k)==v for k,v in query.items()):
                                return dict(row)
                        return None
                store=Store()
                monkeypatch.setattr(audit,'db',SimpleNamespace(audit_log=store))
                audit.reset_health_for_tests()
                body=cmd(target,{},await src(client,'admin_user_action_editor',target),key=request_id)
                body['context']['record_id']='suspend'
                route='/editor-commands/admin_user_action_editor/suspend'
                receipt_route=route+'/'+request_id
                pending=asyncio.create_task(client.post(route,json=body))
                try:
                    await asyncio.wait_for(paused.wait(),5)
                    before=await db[COLLECTION].find_one({'request_id':request_id})
                    assert before['state']=='pending'
                    assert (await db.users.find_one({'id':target}))['account_status']=='suspended'
                    store.read_fail=initially_unreadable
                    first_get=await client.get(receipt_route)
                    first_audit=first_get.json()['result']['audit_outcome_recorded']
                    assert first_get.status_code==200
                    if initially_unreadable:
                        assert first_audit is None
                        store.read_fail=False
                        second_get=await client.get(receipt_route)
                        assert second_get.status_code==200 and second_get.json()['result']['audit_outcome_recorded'] is False
                    else:
                        assert first_audit is False
                    during=await db[COLLECTION].find_one({'request_id':request_id})
                    assert during['state']=='completed' and during['result']['audit_outcome_recorded'] is False
                    action_id=during['result']['audit_action_id']
                    assert not [r for r in store.rows if r['action']=='admin.user.suspend']
                finally:
                    release.set()
                original=await pending
                assert original.status_code==200 and original.json()['result']['audit_outcome_recorded'] is False
                outcomes=[r for r in store.rows if r['action']=='admin.user.suspend']
                assert len(outcomes)==1 and outcomes[0]['metadata']['action_id']==action_id
                assert outcomes[0]['outcome']=='success'
                reads=store.reads
                later=await client.get(receipt_route)
                replay=await client.post(route,json=body)
                assert later.status_code==replay.status_code==200
                assert later.json()['result']['audit_outcome_recorded'] is False
                assert replay.json()['result']['audit_outcome_recorded'] is False
                assert store.reads==reads
                after=await db[COLLECTION].find_one({'request_id':request_id})
                assert after['result']['audit_outcome_recorded'] is False
                emit(case='unknown_then_absent' if initially_unreadable else 'absent_while_inflight',
                     statuses={'during_get':first_get.status_code,'original_post':original.status_code,'later_get':later.status_code,'same_id_replay':replay.status_code},
                     first_get_verification=first_audit,stored_verification_during=False,stored_verification_after=False,
                     durable_outcome_count=len(outcomes),durable_outcome='success',same_audit_identity=True,
                     subsequent_audit_reads=store.reads-reads,domain_status=(await db.users.find_one({'id':target}))['account_status'],
                     effect_proof_count=len((await db.users.find_one({'id':target}))['_editor_command_proofs']),
                     provider_network_calls=0,summary_write_failure_injected=False)
    try:
        run_db(check)
    finally:
        from pymongo import MongoClient
        verification=MongoClient(os.environ['MONGO_URL'],serverSelectionTimeoutMS=3000)
        try:
            leftovers=sorted(set(temporary_names)&set(verification.list_database_names()))
        finally:
            verification.close()
        emit(case='local_mongo_cleanup',databases=temporary_names,remaining=leftovers,verified_removed=not leftovers)
        assert leftovers==[]
