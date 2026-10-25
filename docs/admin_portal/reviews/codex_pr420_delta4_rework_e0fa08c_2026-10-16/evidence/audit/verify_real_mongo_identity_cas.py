import os, sys, json, asyncio, uuid
from copy import deepcopy
from motor.motor_asyncio import AsyncIOMotorClient
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path.insert(0,'/tmp/equinesync-pr420-e0fa08c/source/backend')
from core import operations as ops

async def main():
    client=AsyncIOMotorClient('mongodb://127.0.0.1:27017',serverSelectionTimeoutMS=2500)
    name='codex_pr420_audit_'+uuid.uuid4().hex
    db=client[name]
    try:
        await client.admin.command('ping')
        old={'_id':'audit-cas-probe','action':'admin.billing.credit','state':'uncertain','attempt':1,
             'owner_token':'old-token','lease_version':1,
             'reconcile_audit':{'audit_action_id':'old-audit-id','audit_outcome_recorded':None}}
        await db[ops.COLLECTION].insert_one(deepcopy(old))
        claimed=await ops.claim_reconcile(db,old['_id'])
        assert claimed['lease_version']==2 and claimed['reconcile_audit'] is None
        assert claimed['reconcile_audit_history']==[{**old['reconcile_audit'],'lease_version':1}]
        assert await ops.declare_reconcile_audit(db,old['_id'],claimed['owner_token'],'current-audit-id')
        stale=await db[ops.COLLECTION].update_one(
            {'_id':old['_id'],'lease_version':1,'reconcile_audit.audit_action_id':'old-audit-id',
             'reconcile_audit.audit_outcome_recorded':None},
            {'$set':{'reconcile_audit':{'audit_action_id':'old-audit-id','audit_outcome_recorded':True}}})
        assert stale.matched_count==0
        current=await db[ops.COLLECTION].find_one({'_id':old['_id']})
        assert current['reconcile_audit']=={'audit_action_id':'current-audit-id','audit_outcome_recorded':None}
        exact=await db[ops.COLLECTION].update_one(
            {'_id':old['_id'],'lease_version':2,'reconcile_audit.audit_action_id':'current-audit-id',
             'reconcile_audit.audit_outcome_recorded':None},
            {'$set':{'reconcile_audit':{'audit_action_id':'current-audit-id','audit_outcome_recorded':False}}})
        assert exact.matched_count==1
        wrong_owner=await ops.set_reconcile_audit(db,old['_id'],'old-token',{'audit_action_id':'current-audit-id','audit_outcome_recorded':True})
        wrong_id=await ops.set_reconcile_audit(db,old['_id'],claimed['owner_token'],{'audit_action_id':'old-audit-id','audit_outcome_recorded':True})
        assert wrong_owner is False and wrong_id is False
        row=await db[ops.COLLECTION].find_one({'_id':old['_id']})
        assert row['reconcile_audit']=={'audit_action_id':'current-audit-id','audit_outcome_recorded':False}
        print(json.dumps({'local_server_version':(await client.server_info())['version'],
                          'claim_archives_prior_identity':True,'declare_readback_succeeded':True,
                          'stale_repair_matched':stale.matched_count,'exact_repair_matched':exact.matched_count,
                          'wrong_owner_summary_accepted':wrong_owner,'wrong_action_summary_accepted':wrong_id,
                          'final_summary':row['reconcile_audit'],'history':row['reconcile_audit_history'],
                          'cleanup':'unique temporary database dropped in finally'},indent=2))
    finally:
        await client.drop_database(name)
        client.close()
asyncio.run(main())
