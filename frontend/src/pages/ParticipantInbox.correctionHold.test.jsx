// FF-28-R011: a correction never holds a reply when nothing is held, and never loses one that is. These run the real hook,
// the real session and the real journal, because the words at risk can exist only on the device.
import React from 'react';
import {webcrypto} from 'crypto';
import {TextEncoder,TextDecoder} from 'util';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {recoveryIndexedDb} from '../testSupport/recoveryIndexedDb.test.fixture';
import {decryptDraft,importDraftKey} from '../lib/protectedDraftJournal';
import {sealRecovery} from '../lib/recoveryLifecycle';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn(),put:jest.fn(),delete:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import ParticipantInbox from './ParticipantInbox';
jest.setTimeout(60000);
import {InputRecoveryProvider} from '../context/InputRecoveryContext';
Object.defineProperty(globalThis,'crypto',{value:webcrypto,configurable:true});
globalThis.TextEncoder=TextEncoder;globalThis.TextDecoder=TextDecoder;
const clone=v=>JSON.parse(JSON.stringify(v));
const V='1'.repeat(64),V2='2'.repeat(64),KEY=Buffer.alloc(32,17).toString('base64');
const conflict=()=>({response:{status:409,data:{detail:'A reply is unavailable'}}});
function server(){
 const S={deletes:[],version:V,rows:new Map(),replies:[],opens:[],puts:[],branches:[],offlinePut:false,raceOpen:false,messages:[{id:'root',author:{name:'Trainer',is_self:false},subject:'Plan',body:'Original wording',created_at:'2026-10-19T01:00:00Z',state:'stored',attachments:[]}]};
 const binding=row=>({draft_id:row.id,user_id:'owner',barn_id:'barn',adapter:'participant_reply',subject_id:'root',record_id:row.record,source_version:row.v,schema_version:1});
 const response=row=>({data:{draft_id:row.id,binding:binding(row),revision:row.revision,snapshot:clone(row.snapshot),snapshot_write_id:row.write_id,key_b64:KEY}});
 const dto=()=>({conversation_id:'root',root_message_id:'root',context:{barn_id:'barn',label:'Cedar'},context_version:S.version,participants:[{name:'Trainer',is_self:false},{name:'Owner',is_self:true}],messages:clone(S.messages),capabilities:{reply:!S.noReply,acknowledge:false,download_attachments:false}});
 S.open=(v,record)=>{const id='d-'+v.slice(0,6)+'-'+record;let row=S.rows.get(id);if(!row){row={id,v,record,revision:0,snapshot:null,write_id:null,branches:0};S.rows.set(id,row);}return row;};
 const rowOf=path=>S.rows.get(path.split('/')[2]);
 api.get.mockImplementation(async(path,config)=>{
  if(path==='/messages/inbox')return {data:{state:'loaded',scope:'ordinary_addressed',items:[dto()],next_cursor:null}};
  if(path==='/messages/conversation')return {data:dto()};
  if(path==='/recovery-drafts'){const rows=[...S.rows.values()];const checks=config?.params?.device_check===true;if(S.pages)return S.pages.shift();
   return {data:{...(S.discard&&checks?{stuck_drafts:rows.filter(r=>!r.completed&&r.v!==S.version).map(r=>({draft_id:r.id,revision:r.revision,on_server:Boolean(r.snapshot||r.revision)})),other_hold:Boolean(S.otherHold)}:{}),drafts:rows.filter(r=>r.v===S.version||r.completed).map(r=>({draft_id:r.id,subject_id:'root',record_id:r.record,source_version:r.v,...(r.completed?{completed_reply:true}:{})})),has_more:false,next_after:null,
     held_drafts:rows.some(r=>!r.completed&&r.v!==S.version&&(!checks||r.snapshot||r.revision)),unconfirmed_draft_ids:checks?rows.filter(r=>!r.completed&&r.v!==S.version&&!r.snapshot&&!r.revision).map(r=>r.id):[]}};}
  if(/\/branches$/.test(path))return {data:{items:clone(S.branches),truncated:false,all_devices_accounted:false}};
  if(path.startsWith('/recovery-drafts/')){const row=rowOf(path);if(row.v!==S.version&&!row.completed)throw conflict();return response(row);}
  if(path==='/messages/conversation/reply-receipts')throw {response:{status:404}};
  throw new Error('Unexpected GET '+path);
 });
 api.post.mockImplementation(async(path,body)=>{
  if(path==='/recovery-drafts/open'){S.opens.push(body.source_version);if(S.rows.get('d-'+body.source_version.slice(0,6)+'-'+body.record_id)?.completed)return response(S.open(body.source_version,body.record_id));
   if(S.raceOpen){S.raceOpen=false;S.version=V2;throw conflict();}
   if(body.source_version!==S.version)throw conflict();return response(S.open(body.source_version,body.record_id));}
  if(path==='/recovery-drafts/dispositions')return {data:{receipts:[]}};
  if(path.endsWith('/branches')){const row=rowOf(path);if(row.v!==S.version&&!row.completed)throw conflict();S.branches.push(clone(body));return {data:{recorded:true,branch_id:body.branch_id}};}
  if(path==='/messages/conversation/replies'){if(body.expected_context_version!==S.version)throw conflict();S.replies.push(clone(body));S.rows.get('d-'+body.expected_context_version.slice(0,6)+'-'+body.parent_message_id).completed=true;S.version='3'.repeat(64);S.messages.push({id:'reply',parent_message_id:body.parent_message_id,author:{name:'Owner',is_self:true},subject:'Plan',body:body.body,created_at:'2026-10-19T03:00:00Z',state:'stored',attachments:[]});return {data:{state:'completed',result:{id:'reply',conversation_id:'root',parent_message_id:body.parent_message_id},outcome:'stored_in_app',notification:{status:'not_emitted'},external_channels:'not_requested'}};}
  throw new Error('Unexpected POST '+path);
 });
 api.put.mockImplementation(async(path,body)=>{
  S.puts.push(path);if(S.offlinePut)throw new Error('offline');
  const row=rowOf(path);if(row.v!==S.version&&!row.completed)throw conflict();
  if(body.expected_revision!==row.revision)throw {response:{status:409,data:{detail:{code:'recovery_conflict'}}}};
  row.revision+=1;row.snapshot={revision:row.revision,nonce_b64:body.nonce_b64,ciphertext_b64:body.ciphertext_b64};row.write_id=body.write_id;return {data:{revision:row.revision}};
 });
 api.delete.mockImplementation(async(path,config)=>{
  S.deletes.push(path);if(S.refuseDiscard&&S.deletes.length>(S.refuseAfter||0))throw S.refuseDiscard;
  const row=rowOf(path);if(config.params.expected_revision!==row.revision)throw {response:{status:409,data:{detail:{code:'recovery_conflict'}}}};
  S.rows.delete(row.id);return {data:{draft_id:row.id,discarded:true}};
 });
 return S;
}
function tree(extra=null){return <MemoryRouter initialEntries={['/messaging?conversation=root']}><InputRecoveryProvider>{extra}<ParticipantInbox/></InputRecoveryProvider></MemoryRouter>;}
const box=()=>screen.findByRole('textbox',{name:'Your reply'},{timeout:15000});
const read=async()=>{await act(async()=>{window.dispatchEvent(new Event('focus'));await new Promise(r=>setTimeout(r,20));});};
const WAIT={timeout:15000};
const opened=async()=>{const input=await box();await waitFor(()=>expect(input).toBeEnabled(),WAIT);return input;};
beforeEach(()=>{jest.clearAllMocks();localStorage.clear();globalThis.IS_REACT_ACT_ENVIRONMENT=true;Object.defineProperty(globalThis,'indexedDB',{value:recoveryIndexedDb(),configurable:true});});



test('an empty box moves to the corrected version once, and the reply goes out on it',async()=>{
 const S=server();render(tree());await opened();
 S.version=V2;S.messages.push({id:'m2',parent_message_id:'root',author:{name:'Trainer',is_self:false},subject:'Plan',body:'Second',created_at:'2026-10-19T02:00:00Z',state:'stored',attachments:[]});
 await read();await waitFor(()=>expect(S.opens).toEqual([V,V2]),WAIT);
 await opened();await read();await read();expect(S.opens).toEqual([V,V2]);
 const again=await opened();fireEvent.change(again,{target:{value:'Words on the new version'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(1),WAIT);
 expect(S.replies[0].expected_context_version).toBe(V2);expect(S.replies[0].parent_message_id).toBe('m2');
});

test('reopening after a correction with nothing typed gives a working box and no warning',async()=>{
 const S=server();const view=render(tree());await opened();
 S.version=V2;view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 render(tree());await opened();
 expect(screen.queryAllByRole('alert')).toEqual([]);expect(S.opens).toEqual([V,V2]);
});

test('words typed after a correction the page had not read stay held on reopen, not silently lost',async()=>{
 const S=server();const view=render(tree());const input=await opened();
 S.version=V2;
 fireEvent.change(input,{target:{value:'Private words typed after the correction'}});
 await screen.findByText('Private draft conflict',{},WAIT);
 const row=[...S.rows.values()][0];expect(row.revision).toBe(0);expect(row.snapshot).toBe(null);
 const local=[...globalThis.indexedDB.records.values()].filter(r=>r.draft_id===row.id);expect(local).toHaveLength(1);
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 render(tree());
 expect((await screen.findByRole('alert',{},WAIT)).textContent).toMatch(/A new reply is held/);
 expect(S.opens).toEqual([V]);
 expect(screen.queryByRole('textbox',{name:'Your reply'})).toBeNull();
});

test('if this device cannot say what it holds, the reply stays held',async()=>{
 const S=server();const view=render(tree());await opened();
 S.version=V2;view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 Object.defineProperty(globalThis,'indexedDB',{value:undefined,configurable:true});
 render(tree());
 expect((await screen.findByRole('alert',{},WAIT)).textContent).toMatch(/A new reply is held/);
});

test('an open page moves too when another device already opened the current version',async()=>{
 const S=server();render(tree());await opened();
 S.version=V2;S.open(V2,'root');
 await read();await waitFor(()=>expect(S.opens).toEqual([V,V2]),WAIT);await opened();
});

test('after an earlier reply, an empty box still moves: reply, start another, a correction lands',async()=>{
 const S=server();render(tree());const input=await opened();
 fireEvent.change(input,{target:{value:'First reply'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 await screen.findByText('Private draft saved to your account',{},WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(1),WAIT);
 fireEvent.click(await screen.findByRole('button',{name:'Start another reply'},WAIT));
 const second=await opened();expect(second).toHaveValue('');
 S.version='4'.repeat(64);S.messages[0].body='Corrected wording';
 await read();await opened();
 expect(screen.queryByText(/needs current conversation review/)).toBeNull();
});

test('words in the box when a correction arrives stay on the version they were written against',async()=>{
 const S=server();render(tree());const input=await opened();
 fireEvent.change(input,{target:{value:'Saved words'}});
 await screen.findByText('Private draft saved to your account',{},WAIT);
 S.version=V2;await read();
 expect(S.opens).toEqual([V]);
 expect(await box()).toHaveValue('Saved words');
});

test('a stale record on an earlier page of saved replies still counts',async()=>{
 const S=server();const view=render(tree());const input=await opened();
 S.version=V2;
 fireEvent.change(input,{target:{value:'Private words typed after the correction'}});
 await screen.findByText('Private draft conflict',{},WAIT);
 const row=[...S.rows.values()][0];
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 S.pages=[{data:{drafts:[],has_more:true,next_after:'page-2',held_drafts:false,unconfirmed_draft_ids:[row.id]}},{data:{drafts:[],has_more:false,next_after:null,held_drafts:false,unconfirmed_draft_ids:[]}}];
 render(tree());
 expect((await screen.findByRole('alert',{},WAIT)).textContent).toMatch(/A new reply is held/);
});

test('the page asks to check its own device, so the server will trust it to',async()=>{
 const S=server();render(tree());await opened();
 const reads=api.get.mock.calls.filter(([path])=>path==='/recovery-drafts');
 expect(reads.length).toBeGreaterThan(0);
 expect(reads.every(([,config])=>config.params.device_check===true)).toBe(true);
});

// Founder, 4 Nov 2026: a saved reply its author can't open any more.
const hold=async(S)=>{
 S.discard=true;const view=render(tree());const input=await opened();
 S.version=V2;
 fireEvent.change(input,{target:{value:'Words nobody can open'}});
 await screen.findByText('Private draft conflict',{},WAIT);
 return {view,row:[...S.rows.values()][0]};
};
const stuck=async(S)=>{
 const {view,row}=await hold(S);
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 render(tree());
 await screen.findByRole('button',{name:'Discard this copy'},WAIT);
 return row;
};
const onDevice=row=>[...globalThis.indexedDB.records.values()].filter(r=>r.draft_id===row.id);
const ask=()=>fireEvent.click(screen.getByRole('button',{name:'Discard this copy'}));
const confirm=()=>fireEvent.click(screen.getByRole('button',{name:'Yes, discard this copy'}));

test('a stuck saved reply is discarded on the server and a new reply opens, with the device copy left alone',async()=>{
 const S=server();const row=await stuck(S);
 ask();
 expect(S.deletes).toEqual([]);
 confirm();
 const input=await opened();
 expect(input).toHaveValue('');
 expect(S.deletes).toHaveLength(1);
 expect(onDevice(row)).toHaveLength(1);        // a discard never erases what the server didn't acknowledge
 expect(screen.queryByText(/A new reply is held/)).toBeNull();
});

test('with the words still on an open page it says to copy them, and the box then starts fresh',async()=>{
 const S=server();await hold(S);
 await read();
 await screen.findByRole('button',{name:'Discard this copy'},WAIT);
 ask();
 expect(screen.getByText(/Copy anything you want to keep/)).toBeInTheDocument();
 const held=screen.getByRole('textbox',{name:'Your reply'});
 expect(held).toHaveValue('Words nobody can open');expect(held).not.toBeDisabled();expect(held).toHaveAttribute('readonly');
 confirm();
 await waitFor(()=>expect(S.opens).toEqual([V,V2]),WAIT);
 const input=await opened();
 expect(input).toHaveValue('');
 expect(screen.queryByText(/has not been sent or moved/)).toBeNull();
});

test('asking first deletes nothing, and keeping it changes nothing',async()=>{
 const S=server();const row=await stuck(S);
 ask();
 fireEvent.click(screen.getByRole('button',{name:'Keep it'}));
 expect(S.deletes).toEqual([]);
 expect(screen.getByRole('button',{name:'Discard this copy'})).toBeInTheDocument();
});

test('a send not yet confirmed stays held, and says so after the page reads again',async()=>{
 const S=server();await stuck(S);
 S.refuseDiscard={response:{status:409,data:{detail:{code:'recovery_submission_unresolved'}}}};
 ask();confirm();
 expect(await screen.findByText(/hasn't been confirmed/,{},WAIT)).toBeInTheDocument();
 expect(screen.queryByRole('textbox',{name:'Your reply'})).toBeNull();
});

test('a lost answer never claims nothing happened, and can be tried again',async()=>{
 const S=server();await stuck(S);
 S.refuseDiscard=new Error('Network Error');
 ask();confirm();
 expect(await screen.findByText(/couldn't confirm that it was discarded/,{},WAIT)).toBeInTheDocument();
 expect(await screen.findByRole('button',{name:'Discard this copy'},WAIT)).toBeEnabled();
});

test('a copy that changed meanwhile says so, and offers the current one',async()=>{
 const S=server();const row=await stuck(S);
 row.revision+=1;
 ask();confirm();
 expect(await screen.findByText(/This saved reply changed/,{},WAIT)).toBeInTheDocument();
 // A copy that changed is a new question: nothing carries the earlier yes over to it.
 expect(await screen.findByRole('button',{name:'Discard this copy'},WAIT)).toBeEnabled();
 expect(screen.queryByRole('button',{name:'Yes, discard this copy'})).toBeNull();
 ask();confirm();
 await opened();
 expect(S.deletes).toHaveLength(2);
});

test('an answer that does not confirm the discard is not taken as one',async()=>{
 const S=server();await stuck(S);
 api.delete.mockResolvedValueOnce({data:{discarded:true,draft_id:'another'}});
 ask();confirm();
 expect(await screen.findByText(/couldn't confirm that it was discarded/,{},WAIT)).toBeInTheDocument();
});

test('a 404 is a refusal, not proof it has gone',async()=>{
 const S=server();await stuck(S);
 S.refuseDiscard={response:{status:404,data:{detail:{code:'recovery_not_found'}}}};
 ask();confirm();
 expect(await screen.findByText(/It couldn't be discarded/,{},WAIT)).toBeInTheDocument();
 expect(screen.queryByRole('textbox',{name:'Your reply'})).toBeNull();
});

test('with several copies, a refusal partway says some went',async()=>{
 const S=server();const row=await stuck(S);
 S.rows.set('other',{...row,id:'other',record:'older',revision:1});
 await read();
 const both=await screen.findByRole('button',{name:'Discard these copies'},WAIT);
 S.refuseAfter=1;S.refuseDiscard={response:{status:409,data:{detail:{code:'recovery_submission_unresolved'}}}};
 fireEvent.click(both);fireEvent.click(screen.getByRole('button',{name:'Yes, discard these copies'}));
 expect(await screen.findByText(/Some were discarded/,{},WAIT)).toBeInTheDocument();
});

test('a copy this device knows nothing about is not offered here, whatever else is held',async()=>{
 const S=server();const row=await stuck(S);
 S.rows.set('laptop',{...row,id:'laptop',record:'older',revision:0,snapshot:null});
 await read();
 await screen.findByRole('button',{name:'Discard this copy'},WAIT);
 expect(screen.queryByRole('button',{name:'Discard these copies'})).toBeNull();
 ask();confirm();
 await waitFor(()=>expect(S.deletes).toHaveLength(1),WAIT);
 expect(S.deletes[0]).not.toMatch(/laptop/);
});

test('if this device cannot read its copies, the hold stands and only what the server knows is offered',async()=>{
 const S=server();S.discard=true;const view=render(tree());await opened();
 S.version=V2;view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 Object.defineProperty(globalThis,'indexedDB',{value:undefined,configurable:true});
 render(tree());
 expect((await screen.findByRole('alert',{},WAIT)).textContent).toMatch(/A new reply is held/);
 expect(screen.queryByRole('button',{name:/Discard/})).toBeNull();
});

test('when something else holds the box too, discarding would not free it, so it is not offered',async()=>{
 const S=server();await hold(S);
 S.otherHold=true;
 await read();
 await screen.findByRole('alert',{},WAIT);
 expect(screen.queryByRole('button',{name:/Discard/})).toBeNull();
});

test('someone who has replied before can discard too, and carry on',async()=>{
 const S=server();S.discard=true;render(tree());const input=await opened();
 fireEvent.change(input,{target:{value:'First reply'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 await screen.findByText('Private draft saved to your account',{},WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(1),WAIT);
 fireEvent.click(await screen.findByRole('button',{name:'Start another reply'},WAIT));
 const second=await opened();
 S.version=V2;
 fireEvent.change(second,{target:{value:'Stuck second reply'}});
 await screen.findByText('Private draft conflict',{},WAIT);
 await read();
 await screen.findByRole('button',{name:'Discard this copy'},WAIT);
 ask();
 expect(screen.getByText(/review your saved replies and write a new one/)).toBeInTheDocument();
 confirm();
 await waitFor(()=>expect(S.deletes).toHaveLength(1),WAIT);
 expect(screen.queryByText(/A new reply is held/)).toBeNull();
 fireEvent.click(await screen.findByRole('button',{name:'Start another reply'},WAIT));
 const third=await opened();expect(third).toHaveValue('');
 fireEvent.change(third,{target:{value:'Another reply'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 await screen.findByText('Private draft saved to your account',{},WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(2),WAIT);
});

test('coming back, with an earlier reply bound and nothing in the box, the warning does not point at the box',async()=>{
 const S=server();S.discard=true;const view=render(tree());const input=await opened();
 fireEvent.change(input,{target:{value:'First reply'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 await screen.findByText('Private draft saved to your account',{},WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(1),WAIT);
 fireEvent.click(await screen.findByRole('button',{name:'Start another reply'},WAIT));
 const second=await opened();
 S.version=V2;
 fireEvent.change(second,{target:{value:'Stuck second reply'}});
 await screen.findByText('Private draft conflict',{},WAIT);
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,20));});
 render(tree());
 await screen.findByRole('button',{name:'Discard this copy'},WAIT);
 ask();
 expect(screen.getByText(/It can't be opened here/)).toBeInTheDocument();
 expect(screen.queryByText(/Copy anything you want to keep/)).toBeNull();
});

test('another hold on an earlier page counts too',async()=>{
 const S=server();const {view,row}=await hold(S);
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 const copy={draft_id:row.id,revision:0,on_server:true};
 S.pages=[{data:{drafts:[],has_more:true,next_after:'page-2',held_drafts:true,unconfirmed_draft_ids:[],stuck_drafts:[],other_hold:true}},{data:{drafts:[],has_more:false,next_after:null,held_drafts:true,unconfirmed_draft_ids:[],stuck_drafts:[copy],other_hold:false}}];
 render(tree());
 await screen.findByRole('alert',{},WAIT);
 expect(screen.queryByRole('button',{name:/Discard/})).toBeNull();
});

test('when replies are closed anyway there is nothing to clear the hold for, so it is not offered',async()=>{
 const S=server();await hold(S);
 S.noReply=true;
 await read();
 await screen.findByRole('alert',{},WAIT);
 expect(screen.queryByRole('button',{name:/Discard/})).toBeNull();
});

test('with the server not offering it there is no button, and the hold stands',async()=>{
 const S=server();const view=render(tree());const input=await opened();
 S.version=V2;
 fireEvent.change(input,{target:{value:'Held words'}});
 await screen.findByText('Private draft conflict',{},WAIT);
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,10));});
 render(tree());
 expect((await screen.findByRole('alert',{},WAIT)).textContent).toMatch(/A new reply is held/);
 expect(screen.queryByRole('button',{name:/Discard/})).toBeNull();
});

test('after a reply and a reload, this device can reply again, and the second reply goes out',async()=>{
 const S=server();const view=render(tree());const input=await opened();
 fireEvent.change(input,{target:{value:'First reply'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 await screen.findByText('Private draft saved to your account',{},WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(1),WAIT);
 await screen.findByRole('button',{name:'Start another reply'},WAIT);
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,20));});
 render(tree());
 fireEvent.click(await screen.findByRole('button',{name:'Start another reply'},WAIT));
 const second=await opened();expect(second).toHaveValue('');
 fireEvent.change(second,{target:{value:'Second reply'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 await screen.findByText('Private draft saved to your account',{},WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(2),WAIT);
});

test('and it stays that way however many times the page is reloaded',async()=>{
 const S=server();const view=render(tree());const input=await opened();
 fireEvent.change(input,{target:{value:'First reply'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'Send reply'})).toBeEnabled(),WAIT);
 await screen.findByText('Private draft saved to your account',{},WAIT);
 fireEvent.click(screen.getByRole('button',{name:'Send reply'}));
 await waitFor(()=>expect(S.replies).toHaveLength(1),WAIT);
 await screen.findByRole('button',{name:'Start another reply'},WAIT);
 view.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,20));});
 const again=render(tree());
 await screen.findByRole('button',{name:'Start another reply'},WAIT);
 again.unmount();await act(async()=>{await new Promise(r=>setTimeout(r,20));});
 render(tree());
 await screen.findByRole('button',{name:'Start another reply'},WAIT);
 expect(screen.queryByRole('button',{name:'Review retained copies'})).toBeNull();
});
