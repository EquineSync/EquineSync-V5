"""Receipts around the explicitly registered Quick Add domain routes.

The existing FastAPI dependency graph and route body validation execute before
this guard calls the original domain handler. No URL/method is accepted from a
client and no alternate route bypasses endpoint dependencies. Claims contain
only a fingerprint and safe result identifiers. An unknown effect is held.
"""
from contextvars import ContextVar
from functools import wraps
import re
from fastapi import Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pymongo.errors import DuplicateKeyError
from core.editor_commands import version, identity, receipt_view, default_projection, validate_projection
from core import input_recovery

COLLECTION='quick_add_command_receipts'
CURRENT_REQUEST=ContextVar('quick_add_request',default=None)
DIRECT={
 '/owners':'quick_add_owner','/riders':'quick_add_rider','/horses':'quick_add_horse',
 '/incidents':'quick_add_incident','/inventory':'quick_add_inventory','/lessons':'quick_add_lesson',
 '/training':'quick_add_training','/document-signatures/templates':'quick_add_document_template',
 '/document-signatures/requests':'quick_add_document_request',
}

# These handlers have exactly one official record insert and no subsequent
# domain effects. The Mongo primary key atomically binds that record to its
# claimed command without storing form contents in the receipt.
SINGLE_RECORDS={'quick_add_owner':'owners','quick_add_rider':'riders','quick_add_horse':'horses','quick_add_inventory':'inventory','quick_add_lesson':'lessons'}
async def insert_record(db,collection,document):
    request=CURRENT_REQUEST.get()
    claim=request.scope.get('quick_add_key') if request else None
    if claim and SINGLE_RECORDS.get(claim['adapter'])==collection:
        document['_id']='quickadd:'+claim['_id']
        request.scope['quick_add_insert_started']=True
    return await db[collection].insert_one(document)

async def recover_record(db,row):
    collection=SINGLE_RECORDS.get(row['adapter'])
    if row['state']=='pending' and collection:
        record=await db[collection].find_one({'_id':'quickadd:'+row['_id'],'barn_id':row['barn_id']},{'id':1})
        if record and record.get('id'):
            await db[COLLECTION].update_one({'_id':row['_id'],'state':'pending'},{'$set':{'state':'completed','result':{'id':record['id']},'reconciled_from_domain_proof':True}})
            return await db[COLLECTION].find_one({'_id':row['_id']})
    return row

def adapter_for(path,module=None):
    if path in DIRECT:return DIRECT[path]
    if path=='/feature-modules/{module_key}/records' and module in input_recovery.QUICK_MODULES:
        return 'quick_add_'+module.replace('-','_')
    return None


def install(app, *, db, get_current_user, prefix=''):
    installed=[]
    for route in list(app.routes):
        if not isinstance(route,APIRoute) or 'POST' not in route.methods:continue
        path=route.path[len(prefix):] if route.path.startswith(prefix) else route.path
        if path not in DIRECT and path!='/feature-modules/{module_key}/records':continue
        if getattr(route,'quick_add_receipts',False):continue
        original=route.dependant.call
        def endpoint_guard(original,path):
            @wraps(original)
            async def execute(**kwargs):
                request=CURRENT_REQUEST.get()
                request_id=request.headers.get('X-Editor-Request-ID') if request else None
                adapter=adapter_for(path,kwargs.get('module_key'))
                if not request_id or not adapter:return await original(**kwargs)
                if not re.fullmatch(r'[A-Za-z0-9_-]{6,128}',request_id):raise HTTPException(422,'Invalid action reference.')
                user=kwargs.get('user')
                if not isinstance(user,dict) or not user.get('id'):raise HTTPException(403,'Current author required.')
                await input_recovery.authorize(db,user,{'adapter':adapter})
                key=identity(user,adapter,'create',request_id)
                fingerprint=version(await request.json())
                prior=await db[COLLECTION].find_one(key)
                if prior: request.scope['quick_add_claimed']=True
                if prior:
                    prior=await recover_record(db,prior)
                    if prior['fingerprint']!=fingerprint:raise HTTPException(409,{'code':'quick_add_mismatch','message':'This reference belongs to different input.'})
                    if prior['state']!='completed':raise HTTPException(409,{'code':'quick_add_pending','message':'Check the original action receipt before trying again.'})
                    return JSONResponse(prior['result'])
                row={**key,'fingerprint':fingerprint,'state':'pending'}
                try:await db[COLLECTION].insert_one(dict(row))
                except DuplicateKeyError:
                    request.scope['quick_add_claimed']=True
                    raise HTTPException(409,{'code':'quick_add_pending','message':'This action is already in progress. Check its receipt.'})
                request.scope['quick_add_claimed']=True
                request.scope['quick_add_key']=key
                result=await original(**kwargs)
                safe=validate_projection(default_projection(result))
                written=await db[COLLECTION].update_one({'_id':key['_id'],'state':'pending'},{'$set':{'state':'completed','result':safe}})
                if written.matched_count!=1:raise HTTPException(409,{'code':'quick_add_pending','message':'The outcome needs a verified receipt.'})
                return result
            return execute
        route.dependant.call=endpoint_guard(original,path)
        old_app=route.app
        def request_guard(next_app):
            async def run(scope,receive,send):
                token=CURRENT_REQUEST.set(Request(scope,receive))
                # Share the parsed body's bytes: FastAPI creates another Request
                # instance, so the wrapper must buffer and replay the body once.
                body=await CURRENT_REQUEST.get().body()
                delivered=False
                async def replay():
                    nonlocal delivered
                    if not delivered:delivered=True;return {'type':'http.request','body':body,'more_body':False}
                    return await receive()
                try:await next_app(scope,replay,send)
                except (HTTPException,RequestValidationError) as error:
                    if CURRENT_REQUEST.get().headers.get('X-Editor-Request-ID') and not scope.get('quick_add_claimed'):
                        detail=error.detail if isinstance(error,HTTPException) else 'Review the required fields.'
                        message=detail if isinstance(detail,str) else 'Review the current requirements.'
                        raise HTTPException(error.status_code if isinstance(error,HTTPException) else 422,{'code':'quick_add_rejected','message':message}) from error
                    raise
                finally:CURRENT_REQUEST.reset(token)
            return run
        route.app=request_guard(old_app);route.quick_add_receipts=True;installed.append(path)

    async def receipt(adapter:str,request_id:str,response:Response,user=Depends(get_current_user)):
        allowed=set(DIRECT.values())|set(input_recovery.QUICK_MODULE_ADAPTERS)
        if adapter not in allowed:raise HTTPException(404,'Unknown action.')
        await input_recovery.authorize(db,user,{'adapter':adapter})
        response.headers['Cache-Control']='no-store'
        row=await db[COLLECTION].find_one(identity(user,adapter,'create',request_id))
        if not row:raise HTTPException(404,{'code':'quick_add_unknown','message':'No receipt is available. Keep this action held.'})
        return receipt_view(await recover_record(db,row))
    app.add_api_route(prefix+'/quick-add-receipts/{adapter}/{request_id}',receipt,methods=['GET'])
    return installed
