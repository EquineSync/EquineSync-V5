"""In-process transport tests only: resolver seams are explicit fakes, no DB/JWT proof."""
import asyncio
import httpx
import pytest
from fastapi import FastAPI, HTTPException
from core import participant_inbox as inbox, participant_replies as replies

@pytest.fixture(scope='session')
def app_client():
    # These finite route-shape cases never start the assembled app or a database.
    yield None

ROOTS = ['legacy-root', 'root/with/slashes', '$$ROOT?query#fragment%', 'é🐴' * 30, 'root\x00control']

class Rows:
    async def to_list(self, limit): return [{'id': self.root, 'barn_id': 'barn'}]
class Messages:
    def find(self, query, projection=None):
        rows = Rows(); rows.root = query['id']; return rows
class DB:
    messages = Messages()

async def scenario(monkeypatch, check, denied=False):
    calls=[]
    async def user(): return {'id':'owner','barn_id':'barn','role':'horse_owner'}
    async def context(db, actor):
        calls.append(('context', actor['id']))
        if denied: raise HTTPException(403,'This conversation is unavailable.')
        return {'barn_id':'barn','label':'Selected facility'}
    async def project(db, actor, selected, row):
        calls.append(('detail', row['id'])); return {'conversation_id':row['id']}
    async def send(db, actor, root, payload):
        if denied: raise HTTPException(403,'This conversation is unavailable.')
        calls.append(('send', root,payload));return {'state':'completed','result':{'id':'reply','conversation_id':root}}
    async def receipt(db, actor, root, request):
        if denied: raise HTTPException(403,'This conversation is unavailable.')
        calls.append(('receipt',root,request));return {'state':'unknown','request_id':request}
    monkeypatch.setattr(inbox,'current_context',context);monkeypatch.setattr(inbox,'project',project)
    monkeypatch.setattr(replies,'send',send);monkeypatch.setattr(replies,'get_receipt',receipt)
    app=FastAPI();inbox.register_read_routes(app,DB(),user);replies.register_reply_routes(app,DB(),user)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        await check(client,calls,app)

@pytest.mark.parametrize('root',ROOTS)
def test_query_detail_preserves_exact_opaque_root_through_same_handler(monkeypatch,root):
    async def check(c,calls,app):
        result=await c.get('/messages/conversation',params={'conversation_id':root})
        assert result.status_code==200,result.text
        assert result.json()['conversation_id']==root and ('detail',root) in calls
        old=next(r for r in app.routes if r.path=='/messages/conversations/{conversation_id}')
        new=next(r for r in app.routes if r.path=='/messages/conversation')
        assert old.endpoint is new.endpoint
        assert result.headers['cache-control']=='no-store, private'
    asyncio.run(scenario(monkeypatch,check))

@pytest.mark.parametrize('root',ROOTS)
def test_query_reply_preserves_exact_root_and_typed_input(monkeypatch,root):
    async def check(c,calls,app):
        body={'request_id':'request-0001','parent_message_id':root,'expected_context_version':'a'*64,'body':'Deliberate text','attachment_ids':[]}
        result=await c.post('/messages/conversation/replies',params={'conversation_id':root},json=body)
        assert result.status_code==201,result.text
        assert ('send',root,body) in calls
        old=next(r for r in app.routes if r.path=='/messages/conversations/{conversation_id}/replies')
        new=next(r for r in app.routes if r.path=='/messages/conversation/replies')
        assert old.endpoint is new.endpoint
        assert result.headers['cache-control']=='no-store, private'
    asyncio.run(scenario(monkeypatch,check))

@pytest.mark.parametrize('root',ROOTS)
def test_query_original_receipt_preserves_exact_root_and_request(monkeypatch,root):
    async def check(c,calls,app):
        result=await c.get('/messages/conversation/reply-receipts',params={'conversation_id':root,'request_id':'request-0001'})
        assert result.status_code==200,result.text
        assert ('receipt',root,'request-0001') in calls
        old=next(r for r in app.routes if r.path=='/messages/conversations/{conversation_id}/reply-receipts/{request_id}')
        new=next(r for r in app.routes if r.path=='/messages/conversation/reply-receipts')
        assert old.endpoint is new.endpoint
    asyncio.run(scenario(monkeypatch,check))

def test_legacy_encoded_slash_cannot_reach_existing_single_segment_route(monkeypatch):
    async def check(c,calls,app):
        result=await c.get('/messages/conversations/root%2Fwith%2Fslashes')
        assert result.status_code==404 and not calls
        plain=await c.get('/messages/conversations/legacy-root')
        assert plain.status_code==200 and ('detail','legacy-root') in calls
    asyncio.run(scenario(monkeypatch,check))

@pytest.mark.parametrize('kind',['detail','reply','receipt'])
def test_query_alias_retains_current_denial_and_no_effect(monkeypatch,kind):
    async def check(c,calls,app):
        if kind=='detail':result=await c.get('/messages/conversation',params={'conversation_id':'root/1'})
        elif kind=='receipt':result=await c.get('/messages/conversation/reply-receipts',params={'conversation_id':'root/1','request_id':'request-0001'})
        else:result=await c.post('/messages/conversation/replies',params={'conversation_id':'root/1'},json={'request_id':'request-0001','parent_message_id':'root/1','expected_context_version':'a'*64,'body':'text'})
        assert result.status_code==403 and not any(x[0] in {'detail','send','receipt'} for x in calls)
    asyncio.run(scenario(monkeypatch,check,denied=True))

def test_query_reply_does_not_admit_audience_override(monkeypatch):
    async def check(c,calls,app):
        response=await c.post('/messages/conversation/replies',params={'conversation_id':'root'},json={'request_id':'request-0001','parent_message_id':'root','expected_context_version':'a'*64,'body':'text','to_user_id':'foreign'})
        assert response.status_code==422 and not any(x[0]=='send' for x in calls)
    asyncio.run(scenario(monkeypatch,check))
