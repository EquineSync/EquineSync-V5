"""Explicit repair of a saved local inbox projection, never an access replay.

The batch is persisted only after the authorized domain callback finished its
canonical grant, viewer, removal or report phase. It contains exact inbox rows,
content-free hashes of those final sources and a safe result. No repair derives
new recipients, changes access, repeats an external send or reuses a consent.
"""
from fastapi import Depends, HTTPException, Response
from pymongo.errors import DuplicateKeyError
from core.editor_commands import identity, version

COLLECTION='access_local_notice_plans'
INTERNAL={'access_command_proofs','editor_command_proofs'}


def source_hash(row):
    return version({k:v for k,v in (row or {}).items() if k not in INTERNAL and k!='_id'})


async def save_plan(db,claim,result,notices):
    adapter=claim['adapter'].removeprefix('care_editor_')
    if adapter=='access_report':collection='safeguarding_reports'
    elif adapter=='access_ledger' and 'removal' in claim['action']:collection='custodian_removal_requests'
    elif adapter in {'access_ledger','access_lease'}:collection='horse_access_grants'
    else:raise HTTPException(409,'This access action cannot prepare an inbox repair.')
    anchor=await db[collection].find_one({'id':result['id']})
    if not anchor:raise HTTPException(409,'The completed access record could not be verified.')
    anchors=[{'collection':collection,'id':anchor['id'],'hash':source_hash(anchor)}]
    if anchor.get('horse_id'):
        horse=await db.horses.find_one({'id':anchor['horse_id']})
        if not horse:raise HTTPException(409,'The horse context could not be verified.')
        anchors.append({'collection':'horses','id':horse['id'],'hash':source_hash(horse)})
    plan={**claim,'anchors':anchors,'notices':notices,'result':result}
    try:await db[COLLECTION].insert_one(dict(plan))
    except DuplicateKeyError:
        prior=await db[COLLECTION].find_one({'_id':claim['_id']})
        if prior!=plan:raise HTTPException(409,'This saved notice batch has different input.')
    return plan


async def validate_plan(db,plan):
    from core.recovery_access_editors import authorize
    claim=await db.registered_editor_command_receipts.find_one({'_id':plan['_id'],'actor_id':plan['actor_id'],'barn_id':plan['barn_id']})
    actor=await db.users.find_one({'id':plan['actor_id']})
    if not claim or not actor or actor.get('account_status') in {'suspended','closed','deleted'}:
        raise HTTPException(403,'The original actor no longer has authority to complete these saved notices.')
    # Re-check immediately before each local insert, using live role/relationship
    # state. Cross-collection checks are not a multi-document transaction.
    if actor.get('barn_id')!=plan['barn_id']:
        raise HTTPException(409,'The original actor changed facility. Keep these saved notices held.')
    await authorize(db,actor,claim['context'])
    for anchor in plan['anchors']:
        row=await db[anchor['collection']].find_one({'id':anchor['id']})
        if not row or source_hash(row)!=anchor['hash']:
            raise HTTPException(409,'The access record changed. Keep this saved notice batch held for review.')
    # Protected reports are never disclosed to a former lead, the subject or
    # reporter. The original recipient list cannot be expanded during repair.
    if plan['adapter']=='care_editor_access_report':
        report=await db.safeguarding_reports.find_one({'id':plan['result']['id']})
        from core.safeguarding import LEAD_ROLES
        for notice in plan['notices']:
            user=await db.users.find_one({'id':notice['user_id'],'barn_id':report['barn_id'],'role':{'$in':sorted(LEAD_ROLES)}})
            if not user or user['id'] in {report.get('about_user_id'),report.get('reported_by_user_id')} or user.get('account_status') in {'suspended','closed','deleted'}:
                raise HTTPException(409,'A safeguarding recipient changed. Keep this saved notice batch held for review.')


async def deliver(db,plan):
    from core.access_editor_commands import PROOF_FIELD
    for index,notice in enumerate(plan['notices']):
        await validate_plan(db,plan)
        key='access-notice:'+version([plan['_id'],index])
        row={'_id':key,'id':key,**notice}
        if index==len(plan['notices'])-1:row[PROOF_FIELD]={plan['_id']:{'result':plan['result']}}
        from core import in_app_notices  # C47: the one in-app notice writer (call time); already routed: hlc_notices.notify_grant/notify_final_batch (also safeguarding report notices to leads, never copied to a guardian)
        await in_app_notices.update_one(db, {'_id':key},{'$setOnInsert':row},upsert=True, already_routed=True)


def register(router,db,get_current_user,name,action):
    adapter='care_editor_'+name
    if name not in {'access_lease','access_ledger','access_report'}:return
    if action not in {'create','revoke','extend','terms','request_removal','approve_removal','cancel_removal','undo_removal'}:return
    async def load(user,request_id):
        from core.recovery_access_editors import authorize
        claim=await db.registered_editor_command_receipts.find_one(identity(user,adapter,action,request_id))
        if not claim:raise HTTPException(404,'Saved access action unavailable.')
        await authorize(db,user,claim['context'])
        plan=await db[COLLECTION].find_one({'_id':claim['_id'],'actor_id':user['id'],'barn_id':claim['barn_id']})
        return claim,plan
    async def inspect(request_id:str,response:Response,user=Depends(get_current_user)):
        response.headers['Cache-Control']='no-store'
        claim,plan=await load(user,request_id)
        if claim['state']!='pending' or not plan:return {'available':False}
        await validate_plan(db,plan)
        return {'available':True,'count':len(plan['notices'])}
    async def repair(request_id:str,response:Response,user=Depends(get_current_user)):
        from core.access_editor_commands import reconcile
        response.headers['Cache-Control']='no-store'
        claim,plan=await load(user,request_id)
        if claim['state']=='completed':return {'ok':True,'already_completed':True}
        if not plan:raise HTTPException(409,'No complete saved notice batch exists. Keep this partial action held.')
        # No call to the original grant/revoke/report callback occurs here.
        await deliver(db,plan)
        proof=await reconcile(db,user,claim['context'],claim)
        if not proof:raise HTTPException(409,'The saved notice batch still lacks a final acknowledgement.')
        return {'ok':True,'count':len(plan['notices'])}
    path='/editor-commands/'+adapter+'/'+action+'/{request_id}/local-notices'
    router.add_api_route(path,inspect,methods=['GET'])
    router.add_api_route(path,repair,methods=['POST'])
