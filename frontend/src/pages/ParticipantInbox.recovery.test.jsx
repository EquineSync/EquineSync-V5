import React from 'react';
import {webcrypto} from 'crypto';
import {TextEncoder,TextDecoder} from 'util';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {recoveryIndexedDb} from '../testSupport/recoveryIndexedDb.test.fixture';
import {decryptDraft,importDraftKey,ProtectedDraftSession} from '../lib/protectedDraftJournal';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn(),put:jest.fn(),delete:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import ParticipantInbox from './ParticipantInbox';
import {InputRecoveryProvider} from '../context/InputRecoveryContext';
Object.defineProperty(globalThis,'crypto',{value:webcrypto,configurable:true});
globalThis.TextEncoder=TextEncoder;globalThis.TextDecoder=TextDecoder;
const clone=value=>JSON.parse(JSON.stringify(value));
const deferred=()=>{let resolve;const promise=new Promise(done=>{resolve=done;});return{promise,resolve};};
const V='1'.repeat(64),NEXT='2'.repeat(64),KEY=Buffer.alloc(32,17).toString('base64');
const binding={draft_id:'draft',user_id:'owner',barn_id:'barn',adapter:'participant_reply',subject_id:'root',record_id:'root',source_version:V,schema_version:1};
const text='SYNTHETIC sole writer reply';
function server(){
 const state={revision:0,snapshot:null,write_id:null,official:false,privateValue:null,events:[],blockPending:false,privateStarted:deferred(),privateRelease:deferred(),privateFinished:deferred(),rejectPending:null,loseReply:false,denyReceipt:false,rejectMarker:false,replyAllowed:true,branches:new Map(),badBranchAck:false,truncatedBranches:false};
 const response=()=>({data:{draft_id:'draft',binding:clone(binding),revision:state.revision,snapshot:clone(state.snapshot),key_b64:KEY}});
 const dto=()=>({conversation_id:'root',root_message_id:'root',context:{barn_id:'barn',label:'Synthetic facility'},context_version:state.official?NEXT:V,participants:[{name:'Manager',is_self:false},{name:'You',is_self:true}],capabilities:{reply:state.replyAllowed},messages:[{id:'root',author:{name:'Manager',is_self:false},subject:'Synthetic conversation',body:'Original synthetic root',created_at:'2026-10-19T10:00:00Z',attachments:[]},...(state.official?[{id:'reply',parent_message_id:'root',author:{name:'You',is_self:true},subject:'',body:text,created_at:'2026-10-19T10:01:00Z',attachments:[]}]:[])]});
 const receipt=()=>({data:{state:'completed',result:{id:'reply',conversation_id:'root',parent_message_id:'root'},outcome:'stored_in_app',notification:{status:'not_emitted'},external_channels:'not_requested'}});
 api.get.mockImplementation(async path=>{
  if(path==='/messages/inbox')return {data:{state:'loaded',scope:'ordinary_addressed',items:[dto()],next_cursor:null}};
  if(path==='/messages/conversation')return {data:dto()};
  if(path==='/recovery-drafts')return {data:{drafts:state.snapshot?[{draft_id:'draft',subject_id:'root',record_id:'root',source_version:V,...(state.privateValue?._recovery_completed?{completed_reply:true}:{})}]:[],has_more:false}};
  if(path==='/recovery-drafts/draft')return response();
  if(path==='/recovery-drafts/draft/branches')return {data:{items:[...state.branches.values()],truncated:state.truncatedBranches,all_devices_accounted:false}};
  if(path==='/messages/conversation/reply-receipts'){if(!state.official||state.denyReceipt)throw {response:{status:404}};return receipt();}
  throw new Error('Unexpected GET '+path);
 });
 api.post.mockImplementation(async(path,body)=>{
  if(path==='/recovery-drafts/open')return response();
  if(path==='/recovery-drafts/dispositions')return {data:{receipts:[]}};
  if(path.endsWith('/branches')){
   if(body.state==='acknowledged'&&(body.revision!==state.revision||body.write_id!==state.write_id))throw {response:{status:409}};
   state.branches.set(body.device_id+':'+body.branch_id,clone(body));
   if(body.branch_id.includes(':pd:'))state.events.push('dispatch-branch-ack');
   return {data:{recorded:true,branch_id:state.badBranchAck?'wrong-branch':body.branch_id}};
  }
  if(path==='/messages/conversation/replies'){
   state.events.push('domain-commit');state.official=true;
   if(state.blockPending)await state.privateFinished.promise;
   if(state.loseReply)throw new Error('Controlled lost domain result');
   return receipt();
  }
  throw new Error('Unexpected POST '+path);
 });
 api.put.mockImplementation(async(_path,body)=>{
  const value=await decryptDraft(await importDraftKey(KEY),binding,{revision:body.expected_revision+1,...body});
  if(value.pendingCreate && state.blockPending){
   state.events.push('pending-mirror-start');state.privateStarted.resolve();await state.privateRelease.promise;
   if(state.official){state.events.push('controlled-private-409');state.privateFinished.resolve();throw {response:{status:409,data:{detail:{code:'recovery_source_changed'}}}};}
  }
  if(value.pendingCreate && state.rejectPending)throw state.rejectPending==='offline'?new Error('Controlled offline private mirror'):{response:{status:409,data:{detail:{code:'recovery_conflict'}}}};
  if(value._recovery_completed && state.rejectMarker)throw new Error('Controlled marker timeout');
  if(body.expected_revision!==state.revision)throw {response:{status:409,data:{detail:{code:'recovery_conflict'}}}};
  state.revision+=1;state.snapshot={revision:state.revision,nonce_b64:body.nonce_b64,ciphertext_b64:body.ciphertext_b64};state.write_id=body.write_id;state.privateValue=value;
  state.events.push(value.pendingCreate?'pending-mirror-ack':value._recovery_completed?'completion-marker-ack':'form-mirror-ack');
  if(value.pendingCreate)state.privateFinished.resolve();
  return {data:{revision:state.revision}};
 });
 return state;
}
function tree(root='root'){return <MemoryRouter initialEntries={['/messaging?conversation='+root]}><InputRecoveryProvider><ParticipantInbox/></InputRecoveryProvider></MemoryRouter>;}
beforeEach(()=>{jest.clearAllMocks();localStorage.clear();mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};Object.defineProperty(globalThis,'indexedDB',{value:recoveryIndexedDb(),configurable:true});});
async function savedReload(state){
 const view=render(tree());const input=await screen.findByRole('textbox',{name:'Your reply'});await waitFor(()=>expect(input).toBeEnabled());
 fireEvent.change(input,{target:{value:text}});await waitFor(()=>expect(state.privateValue?.form?.body).toBe(text));await screen.findByText('Private draft saved to your account');
 view.unmount();await act(async()=>{await new Promise(done=>setTimeout(done,10));});
 const reopened=render(tree());expect(await screen.findByDisplayValue(text)).toBeInTheDocument();await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled());return reopened;
}
test('sole writer account save, reload and own send cannot create a false separate-input conflict',async()=>{
 const state=server();await savedReload(state);state.blockPending=true;
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));await state.privateStarted.promise;
 await act(async()=>state.privateRelease.resolve());
 await screen.findByText(text,{selector:'p'});
 await waitFor(()=>expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(1));
 await waitFor(()=>expect(screen.queryByText('Private draft conflict') || screen.queryByRole('button',{name:'Start another reply'})).toBeTruthy());
 console.info('CONTROLLED RECOVERY ORDER',JSON.stringify(state.events));
 expect(screen.queryByText('Private draft conflict')).not.toBeInTheDocument();
 expect(screen.queryByText(/This saved reply needs current conversation review/)).not.toBeInTheDocument();
 expect(state.privateValue).toEqual({_recovery_completed:true});
 expect(state.events.indexOf('pending-mirror-ack')).toBeLessThan(state.events.indexOf('domain-commit'));
 expect(api.delete).not.toHaveBeenCalled();
});

test.each(['conflict','offline'])('a known pre-send private %s failure holds before any reply POST and preserves input',async failure=>{
 const state=server();await savedReload(state);state.rejectPending=failure;
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 expect(await screen.findByText(/Reply preparation needs review/)).toBeInTheDocument();
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(0);
 expect(state.official).toBe(false);expect(screen.getByRole('textbox',{name:'Your reply'})).toHaveValue(text);
 expect(api.delete).not.toHaveBeenCalled();
});
test('a real separate offline writer remains recoverable and prevents this send without archiving or deletion',async()=>{
 const state=server();await savedReload(state);
 const sibling=new ProtectedDraftSession({api:{...api,put:async()=>{throw new Error('Offline sibling');}}});
 await sibling.open({adapter:'participant_reply',subject_id:'root',record_id:'root',source_version:V},'owner','barn');
 await sibling.write({form:{body:'SEPARATE offline private input',attachment_ids:[]},pendingCreate:null});await sibling.mirror();
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await screen.findByText(/Reply preparation needs review/);
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(0);
 const copies=await sibling.readConflicts();expect(copies.some(copy=>copy.value.form?.body==='SEPARATE offline private input')).toBe(true);
 expect([...globalThis.indexedDB.records.values()].some(record=>record.conflict_archive)).toBe(false);
 expect(api.delete).not.toHaveBeenCalled();await sibling.seal();
});
test('a committed reply with lost response is checked by original receipt after reload without another send',async()=>{
 const state=server();let view=await savedReload(state);state.loseReply=true;
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));await screen.findByText(/Your reply was not confirmed/);
 const request=api.post.mock.calls.find(([path])=>path==='/messages/conversation/replies')[1].request_id;
 view.unmount();await act(async()=>{await new Promise(done=>setTimeout(done,10));});view=render(tree());
 fireEvent.click(await screen.findByRole('button',{name:'Check original reply'}));
 await screen.findByRole('button',{name:'Start another reply'});
 expect(api.get).toHaveBeenCalledWith('/messages/conversation/reply-receipts',expect.objectContaining({params:{conversation_id:'root',request_id:request}}));
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(1);
 expect(state.privateValue).toEqual({_recovery_completed:true});expect(api.delete).not.toHaveBeenCalled();
});
test('an unconfirmed original receipt remains pending and cannot start another reply',async()=>{
 const state=server();await savedReload(state);state.loseReply=true;state.denyReceipt=true;
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));await screen.findByText(/Your reply was not confirmed/);
 const check=await screen.findByRole('button',{name:'Check original reply'});await waitFor(()=>expect(check).toBeEnabled());fireEvent.click(check);
 await screen.findByText(/original reply is not confirmed yet/);
 expect(screen.queryByRole('button',{name:'Start another reply'})).not.toBeInTheDocument();
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(1);expect(api.delete).not.toHaveBeenCalled();
});
test.each(['actor','facility','conversation','read-refresh','reply-authority'])('a %s change while account acknowledgment waits cancels the old send',async kind=>{
 const state=server();const view=await savedReload(state);state.blockPending=true;
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));await state.privateStarted.promise;
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(0);
 if(kind==='conversation'){view.unmount();render(tree('other-root'));}
 else if(kind==='actor'||kind==='facility'){mockActor={...mockActor,...(kind==='actor'?{id:'other-owner'}:{barn_id:'other-barn'})};view.rerender(tree());}
 else{if(kind==='reply-authority')state.replyAllowed=false;fireEvent(window,new Event('focus'));await screen.findByRole('heading',{name:'Synthetic conversation'});}
 await act(async()=>state.privateRelease.resolve());await act(async()=>{await new Promise(done=>setTimeout(done,30));});
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(0);expect(state.official).toBe(false);
 expect(api.delete).not.toHaveBeenCalled();
});

test('a failed completion-marker mirror retains the exact known receipt without offering another send',async()=>{
 const state=server();await savedReload(state);state.rejectMarker=true;
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await screen.findByText(text,{selector:'p'});await screen.findByText('Private recovery unavailable');
 expect(state.official).toBe(true);expect(state.privateValue.pendingCreate.request_id).toEqual(expect.any(String));
 expect([...globalThis.indexedDB.records.values()].some(record=>record.completed)).toBe(true);
 expect(screen.queryByRole('button',{name:'Start another reply'})).not.toBeInTheDocument();
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(1);expect(api.delete).not.toHaveBeenCalled();
});

test('a private ACK failure before any reply POST remains truthfully not-sent after reload',async()=>{
 const state=server();const view=await savedReload(state);state.rejectPending='offline';
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));await screen.findByText(/Reply preparation needs review/);
 expect(state.official).toBe(false);expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(0);
 view.unmount();await act(async()=>{await new Promise(done=>setTimeout(done,10));});render(tree());
 await screen.findByDisplayValue(text);
 expect(await screen.findByText(/No dispatch recorded in this verified journal/)).toBeInTheDocument();
 expect(screen.queryByText(/original action needs confirmation/)).not.toBeInTheDocument();
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(0);
});

// The account witness may fail after the atomic local intent already committed.
// Its visible phase must not keep claiming no dispatch was recorded.
test('a malformed dispatch ACK settles as original-outcome review, not a never-dispatched preparation',async()=>{
 const state=server();await savedReload(state);state.badBranchAck=true;
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await screen.findByText(/Reply preparation needs review/);
 expect(api.post.mock.calls.filter(([path])=>path==='/messages/conversation/replies')).toHaveLength(0);
 expect([...globalThis.indexedDB.records.values()].some(record=>record.id.includes(':pd:'))).toBe(true);
 await waitFor(()=>expect(screen.getByRole('button',{name:'Check original reply'})).toBeEnabled());
 expect(screen.queryByText(/No dispatch recorded in this verified journal/)).not.toBeInTheDocument();
 expect(screen.getByText(/original action needs confirmation/)).toBeInTheDocument();
});
