"""Private transition input; fresh decisions are never recovered as consent."""
from fastapi import HTTPException
from core import barn_joining as bj, horse_moves as hm, barn_scope
from core.tenancy import resolve_barn_id

FORMS = {
 'barn_create': {'name','kind'},
 'barn_join': {'query','message'},
 'barn_join_review': {'reason'},
 'horse_move': {'kind','horseId','query','barn','trainerId','note'},
 'horse_move_action': {'verb','reason'},
}

async def authorize(db,user,context):
    name=context['adapter'].removeprefix('care_editor_');subject=context.get('subject_id')
    if context.get('record_id'): raise HTTPException(422,'Use the current transition editor.')
    if name in {'barn_create','barn_join'}:
        if subject!=user['id']: raise HTTPException(403,'This is another account’s transition.')
        # Creation receipts remain available to their original actor after the
        # intended facility change. Raw key release is still facility bound.
        if name=='barn_join' and not bj.in_private_workspace(user): raise HTTPException(403,'This account has already joined a facility.')
    elif name=='barn_join_review':
        barn_scope.require_barn_management(user)
        if not await db.barn_join_requests.find_one({'id':subject,'barn_id':resolve_barn_id(user)}): raise HTTPException(404,'Request unavailable.')
    elif name=='horse_move':
        if subject!=resolve_barn_id(user) or barn_scope.role_of(user) not in {'horse_owner','admin','barn_manager','barn_owner','trainer'}: raise HTTPException(403,'Move editor unavailable in this context.')
    elif name=='horse_move_action':
        row=await db[hm.COLLECTION].find_one({'id':subject},{'_id':0})
        if not row or not hm._is_party(user,row):raise HTTPException(404,'Move unavailable.')
    else: raise HTTPException(422,'Unknown transition editor.')

async def snapshot(db,user,context):
    await authorize(db,user,context)
    name=context['adapter'].removeprefix('care_editor_');subject=context['subject_id']
    rows={}
    if name in {'barn_create','barn_join'}:
        rows['users']=[await db.users.find_one({'id':user['id']},{'_id':0})]
        rows['barn_join_requests']=await db.barn_join_requests.find({'user_id':user['id']},{'_id':0}).sort('id',1).to_list(1001)
    elif name=='barn_join_review':
        row=await db.barn_join_requests.find_one({'id':subject},{'_id':0});rows['barn_join_requests']=[row]
        rows['users']=[await db.users.find_one({'id':row['user_id']},{'_id':0})]
    elif name=='horse_move_action':
        row=await db[hm.COLLECTION].find_one({'id':subject},{'_id':0});rows[hm.COLLECTION]=[row]
        rows['horses']=[await db.horses.find_one({'id':row['horse_id']},{'_id':0})]
    else:
        from core.horse_scope import horse_read_filter
        rows['horses']=await db.horses.find(horse_read_filter(user),{'_id':0}).sort('id',1).to_list(1001)
        moves=await hm.list_for(db,user)
        rows[hm.COLLECTION]=[{k:v for k,v in row.items() if not k.startswith('can_')} for row in moves]
    if any(len(items)>1000 for items in rows.values()):raise HTTPException(409,'Review a smaller transition inventory before acting.')
    return {'role':user.get('role'),'context':context,'_access_rows':{k:[v for v in values if v] for k,values in rows.items()}}
