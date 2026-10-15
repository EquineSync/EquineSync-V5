import asyncio
import httpx
import pytest
from core import csv_import_receipts as receipts
from test_onboarding_recovery_commands import run_db, setup_app, actor, body

async def preview(client, text, **extra):
    response = await client.post('/onboarding/csv-preview', json={'kind':'owners','csv_text':text, **extra})
    assert response.status_code == 200, response.text
    return response.json()

async def commit(client, plan, request_id):
    data={'kind':'owners','rows':plan['rows'],'reviewed':True}
    if plan.get('retry_batch_id'): data.update(retry_batch_id=plan['retry_batch_id'], retry_indexes=plan['retry_indexes'])
    response=await client.post('/onboarding/commands/csv-owners', json=body(data, request_id, plan['source_version']))
    assert response.status_code == 200, response.text
    return response.json()['result']

@pytest.mark.requires_mongo
def test_repeated_file_without_email_does_not_duplicate_even_new_command(_require_mongo):
    async def check(db):
        user=actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db,user)),base_url='http://test') as client:
            plan=await preview(client,'full_name,email\nNo Email Owner,\nAnother Owner,')
            first=await commit(client,plan,'first-command')
            second=await commit(client,plan,'second-command')
            assert first['batch_id']==second['batch_id'] and await db.owners.count_documents({})==2
            result=await client.get('/onboarding/csv-results/owners/'+first['batch_id'])
            assert [r['state'] for r in result.json()['rows']]==['created','created']
            assert 'No Email Owner' not in str(await db[receipts.ROWS].find({}).to_list(10))
            user['barn_id']='elsewhere'
            assert (await client.get('/onboarding/csv-results/owners/'+first['batch_id'])).status_code==404
    run_db(check)

@pytest.mark.requires_mongo
def test_lost_row_ack_is_proven_from_domain_marker_without_second_insert(_require_mongo):
    async def check(db):
        calls=[]
        class Rows:
            def __getattr__(self,key):return getattr(db.owners,key)
            async def insert_one(self,doc):
                calls.append(doc)
                await db.owners.insert_one(doc)
                raise RuntimeError('ack lost after write')
        class Wrapped:
            def __getitem__(self,key):return Rows() if key=='owners' else db[key]
            def __getattr__(self,key):return Rows() if key=='owners' else getattr(db,key)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(Wrapped(),actor())),base_url='http://test') as client:
            plan=await preview(client,'full_name,email\nNo Email Owner,\nUntouched,')
            first=await commit(client,plan,'interrupted-command')
            assert first['created']==1 and first['not_started']==1 and first['pending']==0
            again=await commit(client,plan,'another-command')
            assert again['created']==1 and len(calls)==1
            retry=await preview(client,'full_name,email\nDo Not Repeat,\nUntouched,',retry_batch_id=first['batch_id'])
            assert retry['retry_indexes']==[1] and retry['rows'][0]['full_name']=='Untouched'
            last=await commit(client,retry,'retry-untouched')
            assert last['created']==1 and len(calls)==2 and await db.owners.count_documents({})==2
    run_db(check)

@pytest.mark.requires_mongo
def test_unknown_insert_is_held_and_never_eligible_for_retry(_require_mongo):
    async def check(db):
        calls=[]
        class Rows:
            def __getattr__(self,key):return getattr(db.owners,key)
            async def insert_one(self,doc):calls.append(doc);raise RuntimeError('unknown write outcome')
        class Wrapped:
            def __getitem__(self,key):return Rows() if key=='owners' else db[key]
            def __getattr__(self,key):return Rows() if key=='owners' else getattr(db,key)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(Wrapped(),actor())),base_url='http://test') as client:
            plan=await preview(client,'full_name\nUnknown\nUntouched')
            first=await commit(client,plan,'uncertain-command')
            assert first['pending']==1 and first['not_started']==1
            retry=await preview(client,'full_name\nUnknown\nUntouched',retry_batch_id=first['batch_id'])
            assert retry['retry_indexes']==[1]
            tampered={**retry,'retry_indexes':[0]}
            response=await client.post('/onboarding/commands/csv-owners',json=body({'kind':'owners','rows':tampered['rows'],'reviewed':True,'retry_batch_id':first['batch_id'],'retry_indexes':[0]},'illegal-retry',retry['source_version']))
            assert response.status_code==409 and len(calls)==1
    run_db(check)

@pytest.mark.requires_mongo
def test_reload_reconciles_partial_batch_after_lost_command_ack(_require_mongo):
    async def check(db):
        from core import onboarding_commands as commands
        class Rows:
            def __getattr__(self,key):return getattr(db.owners,key)
            async def insert_one(self,doc):
                await db.owners.insert_one(doc)
                raise RuntimeError('lost row acknowledgement')
        class Claims:
            def __getattr__(self,key):return getattr(db[commands.COLLECTION],key)
            async def update_one(self,query,update,*a,**kw):
                if update.get('$set',{}).get('completed_at'): raise RuntimeError('lost command acknowledgement')
                return await db[commands.COLLECTION].update_one(query,update,*a,**kw)
        class Wrapped:
            def __getitem__(self,key):return Rows() if key=='owners' else Claims() if key==commands.COLLECTION else db[key]
            def __getattr__(self,key):return self[key]
        transport=httpx.ASGITransport(app=setup_app(Wrapped(),actor()),raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport,base_url='http://test') as c:
            plan=await preview(c,'full_name\nFirst\nSecond')
            r=await c.post('/onboarding/commands/csv-owners',json=body({'kind':'owners','rows':plan['rows'],'reviewed':True},'lost-partial',plan['source_version']))
            assert r.status_code==500
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=setup_app(db,actor())),base_url='http://test') as c:
            r=await c.get('/onboarding/receipts/csv-owners/lost-partial')
            assert r.status_code==200,r.text
            assert r.json()['state']=='completed'
            result=r.json()['result'];assert result['created']==1 and result['not_started']==1
            plan=await preview(c,'full_name\nFirst unchanged\nSecond corrected',retry_batch_id=result['batch_id'])
            assert plan['retry_indexes']==[1]
            await commit(c,plan,'complete-retry')
            assert await db.owners.count_documents({})==2
    run_db(check)
