"""Exact current-user role editors; real Mongo concurrency and crash recovery."""
import asyncio
import importlib
import os
import uuid

import pytest
from fastapi import HTTPException, Response
from motor.motor_asyncio import AsyncIOMotorClient

from core import recovery_profiles as rp
from test_input_recovery import _require_local_test_mongo

CONFIGS = [
    ('staff', 'staff_intake', 'groom', '/profile'),
    ('manager', 'manager_intake', 'barn_manager', '/profile'),
    ('trainer', 'trainer_intake', 'trainer', '/profile'),
    ('barn_owner', 'barn_owner_intake', 'barn_owner', '/profile'),
    ('owner', 'owner_intake', 'horse_owner', '/profile'),
    ('rider', 'rider_profile', 'rider', '/profile'),
    ('guardian', 'guardian_intake', 'parent', '/minor-rider-profile'),
]


def user(role):
    return {'id': 'profile-author', 'role': role, 'barn_id': 'profile-barn', 'full_name': 'Synthetic Author'}


def endpoints(db, config):
    _, module, role, path = config
    module = importlib.import_module('routes.' + module)
    router = module.build_router(db=db, get_current_user=lambda: user(role))
    save = next(route.endpoint for route in router.routes if route.name == 'save_profile_command')
    receipt = next(route.endpoint for route in router.routes if route.name == 'read_profile_receipt')
    get = next(route.endpoint for route in router.routes if route.path.endswith(path) and 'GET' in route.methods)
    return save, receipt, get


def run_db(test):
    uri = os.environ['MONGO_URL']; _require_local_test_mongo(uri)
    async def run():
        client = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = 'es_role_profile_recovery_' + uuid.uuid4().hex
        try:
            await test(client[name])
        finally:
            await client.drop_database(name); client.close()
    asyncio.run(run())


def command(config, request='profile-save-1', version='new', value='Synthetic profile'):
    field = 'minor_display_name' if config[0] == 'guardian' else 'preferred_name'
    return rp.ProfileCommand(request_id=request, base_version=version, profile={field: value})


@pytest.mark.parametrize('config', CONFIGS)
def test_recovery_schema_matches_each_actual_profile_model_and_exact_role(config):
    kind, module, role, _ = config
    source = importlib.import_module('routes.' + module)
    model = next(value for key, value in vars(source).items() if key.endswith('Patch') and isinstance(value, type))
    adapter = 'role_profile_' + kind
    assert rp.FORM_FIELDS[adapter] == set(model.model_fields)
    assert 'consent_status' not in rp.FORM_FIELDS[adapter]
    context = {'adapter': adapter, 'subject_id': 'profile-author', 'record_id': None, 'source_version': rp.SOURCE_VERSION}
    rp.authorize(user(role), context)
    with pytest.raises(HTTPException): rp.authorize(user('super_admin'), context)
    with pytest.raises(HTTPException): rp.authorize(user(role), {**context, 'subject_id': 'other'})
    with pytest.raises(HTTPException): rp.authorize(user(role), {**context, 'source_version': 'stale-contract'})
    with pytest.raises(HTTPException): rp.validate_payload(adapter, {'pendingSave': {'request_id': 'r', 'approved': True}})


@pytest.mark.requires_mongo
@pytest.mark.parametrize('config', CONFIGS)
def test_all_seven_profiles_save_recover_and_reject_stale_or_foreign_commands(_require_mongo, config):
    async def test(db):
        save, receipt, get = endpoints(db, config); author=user(config[2]); body=command(config)
        assert (await get(author))['recovery_version'] == 'new'
        response=Response(); first=await save(body, response, author)
        assert response.headers['cache-control'] == 'no-store'
        assert first['status'] == 'saved'
        assert first['profile']['recovery_version'] != 'new'
        assert await save(body, Response(), author) == first
        assert await receipt(body.request_id, Response(), author) == first
        assert await db[rp.RECEIPTS].count_documents({}) == 1
        claim=await db[rp.RECEIPTS].find_one({}); assert 'profile' not in claim and 'Synthetic profile' not in str(claim)
        for other in [{**author, 'id':'other'}, {**author, 'barn_id':'other'}, {**author, 'disabled':True}, {**author, 'role':'super_admin'}]:
            with pytest.raises(HTTPException): await receipt(body.request_id, Response(), other)
        for bad in [command(config, request='stale'), command(config, value='changed same request')]:
            with pytest.raises(HTTPException) as exc: await save(bad, Response(), author)
            assert exc.value.status_code == 409
        with pytest.raises(HTTPException) as exc:
            await save(rp.ProfileCommand(request_id='extra', base_version=first['saved_version'], profile={'consent_status':'approved'}), Response(), author)
        assert exc.value.status_code == 422
        if config[0]=='guardian': assert first['profile']['consent_status']=='pending_formal_consent'
        # No onboarding profile grants operational access or creates enrollment.
        assert set(await db.list_collection_names()) <= {rp.SPECS['role_profile_'+config[0]]['collection'],rp.RECEIPTS}
    run_db(test)


@pytest.mark.requires_mongo
@pytest.mark.parametrize('same_request', [True, False])
def test_profile_races_commit_one_version_without_duplicate_record(_require_mongo, same_request):
    async def test(db):
        config=CONFIGS[0];save,receipt,get=endpoints(db,config);author=user('groom')
        results=await asyncio.gather(*(save(command(config,request='same' if same_request else f'command-{i}',value='same' if same_request else str(i)),Response(),author) for i in range(8)),return_exceptions=True)
        assert await db.staff_intake_profiles.count_documents({})==1
        row=await db.staff_intake_profiles.find_one({})
        assert len(row['_recovery_receipts'])==1
        assert any(isinstance(result,dict) and result['status']=='saved' for result in results)
        assert all(isinstance(result,(dict,HTTPException)) for result in results), results
        if same_request: assert (await receipt('same',Response(),author))['status']=='saved'
    run_db(test)


class CollectionProxy:
    def __init__(self, collection, *, replace=None, update=None): self.collection=collection;self.replace=replace;self.update=update
    def __getattr__(self,key): return getattr(self.collection,key)
    async def replace_one(self,*args,**kwargs):
        if self.replace: return await self.replace(self.collection,*args,**kwargs)
        return await self.collection.replace_one(*args,**kwargs)
    async def update_one(self,*args,**kwargs):
        if self.update: return await self.update(self.collection,*args,**kwargs)
        return await self.collection.update_one(*args,**kwargs)


class DbProxy:
    def __init__(self,db,overrides): self.db=db;self.overrides=overrides
    def __getitem__(self,key): return self.overrides.get(key,self.db[key])


@pytest.mark.requires_mongo
def test_profile_write_receipt_survives_acknowledgement_failure(_require_mongo):
    async def test(db):
        config=CONFIGS[0];author=user('groom')
        async def fail_finalize(collection,*args,**kwargs): raise RuntimeError('synthetic acknowledgement outage')
        save,_,_=endpoints(DbProxy(db,{rp.RECEIPTS:CollectionProxy(db[rp.RECEIPTS],update=fail_finalize)}),config)
        with pytest.raises(RuntimeError): await save(command(config),Response(),author)
        assert (await db[rp.RECEIPTS].find_one({}))['status']=='claimed'
        normal_save,receipt,_=endpoints(db,config)
        result=await receipt('profile-save-1',Response(),author)
        assert result['status']=='saved'
        assert await normal_save(command(config),Response(),author)==result
        assert len((await db.staff_intake_profiles.find_one({}))['_recovery_receipts'])==1
    run_db(test)


@pytest.mark.requires_mongo
def test_unknown_claim_does_not_repeat_write_and_legacy_race_is_not_overwritten(_require_mongo):
    async def test(db):
        config=CONFIGS[0];author=user('groom');save,receipt,get=endpoints(db,config)
        first=await save(command(config),Response(),author)
        async def legacy_write(collection,*args,**kwargs):
            await collection.update_one({'user_id':author['id']},{'$set':{'notes':'Later legacy note'}})
            return await collection.replace_one(*args,**kwargs)
        racing,_,_=endpoints(DbProxy(db,{'staff_intake_profiles':CollectionProxy(db.staff_intake_profiles,replace=legacy_write)}),config)
        with pytest.raises(HTTPException) as exc: await racing(command(config,request='racing',version=first['saved_version'],value='overwrite'),Response(),author)
        assert exc.value.detail['code']=='profile_source_changed'
        assert (await get(author))['notes']=='Later legacy note'
        version=(await get(author))['recovery_version']
        calls=[]
        async def interrupted(collection,*args,**kwargs): calls.append(True);raise RuntimeError('synthetic stop before write')
        interrupted_save,_,_=endpoints(DbProxy(db,{'staff_intake_profiles':CollectionProxy(db.staff_intake_profiles,replace=interrupted)}),config)
        body=command(config,request='interrupted',version=version)
        with pytest.raises(RuntimeError): await interrupted_save(body,Response(),author)
        with pytest.raises(HTTPException) as exc: await receipt('interrupted',Response(),author)
        assert exc.value.detail['code']=='profile_receipt_pending'
        with pytest.raises(HTTPException): await interrupted_save(body,Response(),author)
        assert len(calls)==1
        assert (await get(author))['recovery_version']==version
    run_db(test)

@pytest.mark.parametrize('config', CONFIGS)
def test_registered_encrypted_profile_roundtrip_and_revocation(config, monkeypatch):
    import json
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from core import input_recovery as recovery
    from test_input_recovery import client, open_draft, encrypted, put
    monkeypatch.setenv('APP_ENV','test')
    monkeypatch.setenv('INPUT_RECOVERY_ENABLED','true')
    monkeypatch.setenv('INPUT_RECOVERY_ACTIVE_KEY_ID','profile-test')
    monkeypatch.setenv('INPUT_RECOVERY_KEYRING_JSON',json.dumps({'profile-test':recovery.b64(bytes(range(32)))}))
    monkeypatch.setenv('INPUT_RECOVERY_RETENTION_POLICY_ID','test-only-not-production-authority')
    c,db,author=client(user=user(config[2])); adapter='role_profile_'+config[0]
    opened=open_draft(c,adapter,subject_id=author['id'],source_version=rp.SOURCE_VERSION)
    field='minor_display_name' if config[0]=='guardian' else 'preferred_name'
    payload={'form':{field:'PRIVATE RAW PROFILE'},'baseVersion':'older-source','pendingSave':{'request_id':'lost-save'}}
    assert put(c,opened,encrypted(opened,payload)).status_code==200
    reopened=open_draft(c,adapter,subject_id=author['id'],source_version=rp.SOURCE_VERSION)
    snapshot=reopened['snapshot']
    plaintext=AESGCM(recovery.unb64(reopened['key_b64'])).decrypt(recovery.unb64(snapshot['nonce_b64']),recovery.unb64(snapshot['ciphertext_b64']),recovery.canonical({**reopened['binding'],'revision':1}))
    assert json.loads(plaintext)==payload
    assert 'PRIVATE RAW PROFILE' not in str(db.private_input_recovery.rows)
    assert set(db)=={recovery.COLLECTION}
    assert c.delete('/api/recovery-drafts/'+opened['draft_id'],params={'expected_revision':1}).status_code==409
    author['role']='super_admin'
    assert c.get('/api/recovery-drafts/'+opened['draft_id']).status_code==403
    author['role']=config[2];author['barn_id']='other'
    assert c.get('/api/recovery-drafts/'+opened['draft_id']).status_code==404
