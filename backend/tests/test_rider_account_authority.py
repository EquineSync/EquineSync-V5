"""D03 normal-JWT / isolated Mongo coordination; prospective sends remain held."""
import pytest
from motor.motor_asyncio import AsyncIOMotorCollection, AsyncIOMotorCursor
from pymongo.errors import OperationFailure
from test_participant_inbox_reads import seed, headers, BARN
SERIAL='student_contact_authority_revision'
def setup(db,old=None):
    seed(db)
    db.riders.insert_one({'id':'adult-rider','barn_id':BARN,'age':30,'minor_status':'adult','account_user_id':old,'name':'Synthetic adult rider'})
    return db
def put(client,target='owner'):
    return client.put('/api/riders/adult-rider/account',headers=headers('trainer','trainer'),json={'account_user_id':target})
def command(client,request='rider-account-command001',target='owner'):
    source=client.get('/api/editor-sources/rider_financial_identity',headers=headers('trainer','trainer'),params={'subject_id':BARN})
    assert source.status_code==200,source.text
    return {'request_id':request,'base_version':source.json()['source_version'],'context':{'subject_id':BARN,'record_id':None,'source_version':'everyday-editor:v1'},'data':{'target_id':'adult-rider','payload':{'account_user_id':target}}}
def post(client,body):
    return client.post('/api/editor-commands/rider_financial_identity/account',headers=headers('trainer','trainer'),json=body)
@pytest.mark.parametrize('alias',[False,True])
def test_canonical_raw_and_registered_writer_fence_existing_principals(client,isolated_app_database,alias):
    db=setup(isolated_app_database,'peer')
    response=post(client,command(client)) if alias else put(client)
    assert response.status_code==200,response.text
    assert db.riders.find_one({'id':'adult-rider'})['account_user_id']=='owner'
    for uid in ['owner','peer','trainer']:assert db.users.find_one({'id':uid}).get(SERIAL,0)==1
    assert db.barns.find_one({'id':BARN}).get(SERIAL,0)==1
    assert db.messages.count_documents({})==3 and db.message_send_commands.count_documents({})==0
    if alias:
        proof=db.riders.find_one({'id':'adult-rider'})['editor_proofs']
        assert len(proof)==1 and proof[0]['request_id']=='rider-account-command001'
@pytest.mark.parametrize('old_state',['disabled','deleted','missing'])
def test_unlink_does_not_require_a_live_old_account(client,isolated_app_database,old_state):
    db=setup(isolated_app_database,'peer')
    if old_state=='missing':db.users.delete_one({'id':'peer'})
    else:db.users.update_one({'id':'peer'},{'$set':{'disabled':True} if old_state=='disabled' else {'account_status':'deleted'}})
    response=put(client,None)
    assert response.status_code==200 and db.riders.find_one({'id':'adult-rider'})['account_user_id'] is None,response.text
    if old_state!='missing':assert db.users.find_one({'id':'peer'}).get(SERIAL,0)==1
@pytest.mark.parametrize('change',['new_disabled','new_minor','actor_revoked','facility_inactive'])
def test_authority_change_after_snapshot_read_retries_without_link(client,isolated_app_database,monkeypatch,change):
    db=setup(isolated_app_database)
    original_find=AsyncIOMotorCollection.find_one;original_list=AsyncIOMotorCursor.to_list
    fired=[];wanted='owner' if change.startswith('new_') else 'trainer'
    def intervene(name,rows):
        if fired or name!='users' or not any(r.get('id')==wanted for r in rows if r):return
        fired.append(True)
        if change=='new_disabled':db.users.update_one({'id':'owner'},{'$set':{'disabled':True}})
        elif change=='new_minor':db.users.update_one({'id':'owner'},{'$set':{'minor_status':'under_13'}})
        elif change=='actor_revoked':db.account_memberships.update_one({'user_id':'trainer'},{'$set':{'membership_status':'revoked'}})
        else:db.barns.update_one({'id':BARN},{'$set':{'status':'inactive'}})
    async def find(collection,*args,**kwargs):
        result=await original_find(collection,*args,**kwargs)
        import inspect
        names={f.function for f in inspect.stack()}
        if 'set_rider_account' in names or 'set_account' in names:intervene(collection.name,[result])
        return result
    async def listed(cursor,*args,**kwargs):
        result=await original_list(cursor,*args,**kwargs)
        import inspect
        if 'set_account' in {f.function for f in inspect.stack()}:intervene(cursor.collection.name,result)
        return result
    monkeypatch.setattr(AsyncIOMotorCollection,'find_one',find);monkeypatch.setattr(AsyncIOMotorCursor,'to_list',listed)
    response=put(client)
    assert fired,'interleaving must execute'
    assert response.status_code in {403,404,409},response.text
    assert db.riders.find_one({'id':'adult-rider'})['account_user_id'] is None
    assert db.users.find_one({'id':'owner'}).get(SERIAL,0)==0
@pytest.mark.parametrize('change_source',[False,True])
def test_registered_retry_preserves_exact_review_and_one_effect(client,isolated_app_database,monkeypatch,change_source):
    db=setup(isolated_app_database);body=command(client)
    original=AsyncIOMotorCollection.update_one;hits=[]
    async def interleave(collection,*args,**kwargs):
        if collection.name=='riders' and not hits:
            hits.append(True)
            if change_source:db.riders.update_one({'id':'adult-rider'},{'$set':{'name':'Changed since review'}})
            raise OperationFailure('Synthetic transient write conflict',112,details={'errorLabels':['TransientTransactionError']})
        return await original(collection,*args,**kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',interleave)
    response=post(client,body)
    assert hits
    if change_source:
        assert response.status_code==409,response.text
        assert db.riders.find_one({'id':'adult-rider'})['account_user_id'] is None
        assert db.users.find_one({'id':'owner'}).get(SERIAL,0)==0
    else:
        assert response.status_code==200,response.text
        rider=db.riders.find_one({'id':'adult-rider'})
        assert rider['account_user_id']=='owner' and len(rider['editor_proofs'])==1
        assert db.users.find_one({'id':'owner'}).get(SERIAL,0)==1
        repeated=post(client,body)
        assert repeated.status_code==200,repeated.text
        assert db.users.find_one({'id':'owner'}).get(SERIAL,0)==1

@pytest.mark.parametrize('alias',[False,True])
def test_prospective_negative_association_snapshot_cannot_commit_after_canonical_link(client,isolated_app_database,alias):
    """Technical competing DB-fence probe, NOT a product send admission proof."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    db=setup(isolated_app_database)
    body=command(client) if alias else None
    with db.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern('snapshot'),write_concern=WriteConcern('majority'))
        principal=db.users.find_one({'id':'owner'},session=session)
        assert db.riders.count_documents({'account_user_id':'owner'},session=session)==0
        response=post(client,body) if alias else put(client)
        assert response.status_code==200,response.text
        with pytest.raises(OperationFailure) as error:
            db.users.update_one({'_id':principal['_id']},{'$inc':{SERIAL:1}},session=session)
        assert error.value.has_error_label('TransientTransactionError')
        session.abort_transaction()
    assert db.riders.count_documents({'account_user_id':'owner'})==1
    assert db.messages.count_documents({})==3 and db.message_send_commands.count_documents({})==0


def test_transaction_unavailable_is_hold_without_sequential_write(client,isolated_app_database,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    db=setup(isolated_app_database)
    async def unavailable(*args,**kwargs):raise OperationFailure('Synthetic topology does not support transactions',20)
    monkeypatch.setattr(AsyncIOMotorClient,'start_session',unavailable)
    response=put(client)
    assert response.status_code==503 and response.json()['detail']['code']=='rider_account_outcome_unknown',response.text
    assert db.riders.find_one({'id':'adult-rider'})['account_user_id'] is None
    assert db.users.find_one({'id':'owner'}).get(SERIAL,0)==0


def test_registered_lost_commit_result_recovers_domain_proof_without_repeating_effect(client,isolated_app_database,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import AutoReconnect
    db=setup(isolated_app_database);body=command(client,'rider-account-lost-result001')
    original=AsyncIOMotorClientSession.with_transaction;fired=[]
    async def lost(session,*args,**kwargs):
        result=await original(session,*args,**kwargs)
        fired.append(True)
        raise AutoReconnect('Synthetic result lost AFTER committed transaction')
    monkeypatch.setattr(AsyncIOMotorClientSession,'with_transaction',lost)
    response=post(client,body)
    assert fired and response.status_code==503,response.text
    assert response.json()['detail']['code']=='rider_account_outcome_unknown'
    assert db.riders.find_one({'id':'adult-rider'})['account_user_id']=='owner'
    monkeypatch.setattr(AsyncIOMotorClientSession,'with_transaction',original)
    receipt=client.get('/api/editor-commands/rider_financial_identity/account/rider-account-lost-result001',headers=headers('trainer','trainer'))
    assert receipt.status_code==200 and receipt.json()['state']=='completed',receipt.text
    repeated=post(client,body)
    assert repeated.status_code==200,repeated.text
    assert db.users.find_one({'id':'owner'}).get(SERIAL,0)==1
    assert len(db.riders.find_one({'id':'adult-rider'})['editor_proofs'])==1


def test_exact_rider_cas_denial_rolls_back_all_principal_fences(client,isolated_app_database,monkeypatch):
    from pymongo.results import UpdateResult
    db=setup(isolated_app_database,'peer');original=AsyncIOMotorCollection.update_one
    async def stale(collection,*args,**kwargs):
        if collection.name=='riders':return UpdateResult({'n':0,'nModified':0,'ok':1},True)
        return await original(collection,*args,**kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection,'update_one',stale)
    response=put(client)
    assert response.status_code==409,response.text
    assert db.riders.find_one({'id':'adult-rider'})['account_user_id']=='peer'
    for uid in ['owner','peer','trainer']:assert db.users.find_one({'id':uid}).get(SERIAL,0)==0
    assert db.barns.find_one({'id':BARN}).get(SERIAL,0)==0
