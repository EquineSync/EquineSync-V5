"""Receipts around the explicitly registered Quick Add domain routes.

The existing FastAPI dependency graph and route body validation execute before
this guard calls the original domain handler. No URL/method is accepted from a
client and no alternate route bypasses endpoint dependencies. Claims contain
only a fingerprint and safe result identifiers. An unknown effect is held.
A refusal before the claim, or from a step a handler proves writes nothing
(``refusal_writes_nothing``), keeps FastAPI's standard body and adds
``code: quick_add_rejected`` beside ``detail``, so the client can release input.
So does bson refusing a write it can't encode: that write never left this
process, and every later write on these routes reuses values already stored.

A router that declares a Quick Add route is built with
``route_class=QuickAddRoute``. Both guards travel with the route object, so they
hold whether FastAPI copies an included route into its parent (0.136 and
earlier) or includes the router lazily (0.137+). ``install`` raises at startup
unless every path in ``GUARDED_PATHS`` was declared through ``QuickAddRoute``.
"""
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import wraps
import inspect
import re
from fastapi import Depends, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from pymongo.errors import DuplicateKeyError
from core.editor_commands import version, identity, receipt_view, default_projection, validate_projection
from core import input_recovery, refusal_detail

COLLECTION='quick_add_command_receipts'
CURRENT_REQUEST=ContextVar('quick_add_request',default=None)
DIRECT={
 '/owners':'quick_add_owner','/riders':'quick_add_rider','/horses':'quick_add_horse',
 '/incidents':'quick_add_incident','/inventory':'quick_add_inventory','/lessons':'quick_add_lesson',
 '/training':'quick_add_training','/document-signatures/templates':'quick_add_document_template',
 '/document-signatures/requests':'quick_add_document_request',
}
FEATURE_RECORDS='/feature-modules/{module_key}/records'
GUARDED_PATHS=frozenset(DIRECT)|{FEATURE_RECORDS}
# Paths whose POST route this process declared through QuickAddRoute.
DECLARED=set()

# These handlers have one official record insert proving the completed domain
# effect. A linked rider commits its provenance and notices in that same transaction. The Mongo primary key atomically binds that record to its
# claimed command without storing form contents in the receipt.
SINGLE_RECORDS={'quick_add_owner':'owners','quick_add_rider':'riders','quick_add_horse':'horses','quick_add_inventory':'inventory','quick_add_lesson':'lessons'}
async def insert_record(db,collection,document,session=None):
    request=CURRENT_REQUEST.get()
    claim=request.scope.get('quick_add_key') if request else None
    if claim and SINGLE_RECORDS.get(claim['adapter'])==collection:
        document['_id']='quickadd:'+claim['_id']
        request.scope['quick_add_insert_started']=True
    if session is not None:return await db[collection].insert_one(document,session=session)
    return await db[collection].insert_one(document)

@asynccontextmanager
async def refusal_writes_nothing(also=()):
    # Around a step the handler can prove writes nothing when it refuses: a pure check, or a transaction that aborts.
    # Its 4xx is then a clean refusal: the claim is released, so the form is told (REJECTED) and may try again, rather
    # than holding an attempt no receipt will ever complete. Everywhere else an error after the claim stays held, as it
    # may follow an effect; so does a 5xx here, and anything once the record's insert began, except bson's own refusal.
    # ``also`` names exception types the step raises only from a read that failed, before any write (a plan that could
    # not be read): those release the claim too, whatever their status, so "try again in a moment" is true.
    try:yield
    except StarletteHTTPException as refusal:
        request=CURRENT_REQUEST.get()
        clean=400<=refusal.status_code<500 or (bool(also) and isinstance(refusal,tuple(also)))
        if request and clean and not request.scope.get('quick_add_insert_started'):
            await release_claim(request)
        raise


async def release_claim(request):
    claim=request.scope.get('quick_add_key')
    if claim:
        await request.app.state.quick_add_db[COLLECTION].delete_one({'_id':claim['_id'],'state':'pending'})
        request.scope.pop('quick_add_key',None)
        request.scope['quick_add_claimed']=False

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
    if path==FEATURE_RECORDS and module in input_recovery.QUICK_MODULES:
        return 'quick_add_'+module.replace('-','_')
    return None


def _endpoint_guard(original,path):
    if not inspect.iscoroutinefunction(original):raise TypeError('Quick Add endpoint must be async: '+path)
    @wraps(original)
    async def execute(**kwargs):
        request=CURRENT_REQUEST.get()
        if request is None:raise RuntimeError('Quick Add endpoint ran outside its QuickAddRoute: '+path)
        request_id=request.headers.get('X-Editor-Request-ID')
        adapter=adapter_for(path,kwargs.get('module_key'))
        if not request_id or not adapter:
            request.scope['quick_add_unguarded']=True
            return await original(**kwargs)
        db=getattr(request.app.state,'quick_add_db',None)
        if db is None:raise RuntimeError('Quick Add receipts are not installed on this app.')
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
    # The endpoint modules use `from __future__ import annotations`. FastAPI 0.136
    # unwraps @wraps; older versions resolved those strings against this module's
    # globals and read `body` as a query parameter. Carry the evaluated signature
    # so the guard does not depend on the framework version.
    execute.__signature__=inspect.signature(original,eval_str=True)
    execute.quick_add_path=path
    return execute


class QuickAddRoute(APIRoute):
    """Route class for a router that declares a Quick Add domain route.

    The existing dependency graph and body validation run before the endpoint
    guard, which wraps the declared endpoint. The request guard wraps this
    route's handler. Other routes on the same router behave like APIRoute.
    """
    def __init__(self,path,endpoint,**kwargs):
        # An included copy (FastAPI 0.136 and earlier) arrives already guarded.
        if path in GUARDED_PATHS and 'POST' in {m.upper() for m in kwargs.get('methods') or ()} and not hasattr(endpoint,'quick_add_path'):
            endpoint=_endpoint_guard(endpoint,path);DECLARED.add(path)
        super().__init__(path,endpoint,**kwargs)

    def get_route_handler(self):
        handler=super().get_route_handler()
        if not hasattr(self.endpoint,'quick_add_path'):return handler
        async def run(request):
            # FastAPI reads the body through this same Request, so the guard's
            # request.json() reuses the cached bytes. Dependency, body and
            # guard refusals raise inside this handler, before Starlette turns
            # them into responses.
            token=CURRENT_REQUEST.set(request)
            try:return await handler(request)
            except (StarletteHTTPException,RequestValidationError) as error:
                if not refused_before_claim(request):raise
                return rejected(error)
            except OverflowError as error:
                # bson refused the write while encoding it, so nothing reached the server and the attempt can be released.
                if not refusal_detail.too_large_to_store(error):raise
                await release_claim(request)
                if not refused_before_claim(request):raise
                refusal_detail.note_too_large()
                return rejected(HTTPException(422,refusal_detail.TOO_LARGE))
            finally:CURRENT_REQUEST.reset(token)
        return run


REJECTED='quick_add_rejected'
def refused_before_claim(request):
    # True only for a Quick Add attempt that holds no receipt: refused before the
    # claim, or by a step proven to write nothing (refusal_writes_nothing), so the
    # client may release its held input.
    scope=request.scope
    return bool(request.headers.get('X-Editor-Request-ID')) and not scope.get('quick_add_claimed') and not scope.get('quick_add_unguarded')

def rejected(error):
    # FastAPI's standard status, headers and detail, plus the marker beside them.
    if isinstance(error,RequestValidationError):
        return JSONResponse({'detail':refusal_detail.detail(error.errors()),'code':REJECTED},status_code=422)
    return JSONResponse({'detail':error.detail,'code':REJECTED},status_code=error.status_code,headers=getattr(error,'headers',None))


def install(app, *, db, get_current_user, prefix='', expected=GUARDED_PATHS):
    # Fail closed: a Quick Add route declared without QuickAddRoute would run
    # with no receipt guard, so startup stops instead.
    missing=sorted(set(expected)-DECLARED)
    if missing:raise RuntimeError('Quick Add routes not declared through QuickAddRoute: '+', '.join(missing))
    app.state.quick_add_db=db

    async def receipt(adapter:str,request_id:str,response:Response,user=Depends(get_current_user)):
        allowed=set(DIRECT.values())|set(input_recovery.QUICK_MODULE_ADAPTERS)
        if adapter not in allowed:raise HTTPException(404,'Unknown action.')
        await input_recovery.authorize(db,user,{'adapter':adapter})
        response.headers['Cache-Control']='no-store'
        row=await db[COLLECTION].find_one(identity(user,adapter,'create',request_id))
        if not row:raise HTTPException(404,{'code':'quick_add_unknown','message':'No receipt is available. Keep this action held.'})
        return receipt_view(await recover_record(db,row))
    app.add_api_route(prefix+'/quick-add-receipts/{adapter}/{request_id}',receipt,methods=['GET'])
    return sorted(expected)
