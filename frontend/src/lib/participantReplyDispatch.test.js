import {webcrypto} from 'crypto';
import {TextEncoder,TextDecoder} from 'util';
import {ProtectedDraftSession,encryptDraft} from './protectedDraftJournal';
import {createParticipantPreparation,inspectParticipantPreparation,admitParticipantDispatch} from './participantReplyDispatch';
import {recoveryIndexedDb} from '../testSupport/recoveryIndexedDb.test.fixture';
Object.defineProperty(globalThis,'crypto',{value:webcrypto,configurable:true});globalThis.TextEncoder=TextEncoder;globalThis.TextDecoder=TextDecoder;
const copy=v=>JSON.parse(JSON.stringify(v));
const descriptor={adapter:'participant_reply',subject_id:'root',record_id:'root',source_version:'a'.repeat(64)};
const binding={...descriptor,draft_id:'11111111-1111-4111-8111-111111111111',schema_version:1,user_id:'owner',barn_id:'barn'};
const KEY=Buffer.alloc(32,18).toString('base64');
const value=()=>({form:{body:'Frozen synthetic payload',attachment_ids:[]},pendingCreate:{request_id:'22222222-2222-4222-8222-222222222222',state:'prepared'}});
function fixture(){
 const state={revision:0,snapshot:null,write_id:null,branches:new Map(),badAck:false,truncated:false,posts:0,lostAck:false,foreignInventory:false,truncateAfterAck:false,onDispatchAck:null};
 const response=()=>({data:{binding:copy(binding),draft_id:binding.draft_id,key_b64:KEY,revision:state.revision,snapshot:copy(state.snapshot)}});
 const api={post:jest.fn(async(path,body)=>{
  if(path==='/recovery-drafts/open')return response();
  if(path==='/recovery-drafts/dispositions')return {data:{receipts:[]}};
  if(path.endsWith('/branches')){
   if(body.state==='acknowledged'&&(body.revision!==state.revision||body.write_id!==state.write_id))throw {response:{status:409}};
   state.branches.set(body.device_id+':'+body.branch_id,copy(body));if(body.branch_id.includes(':pd:')){state.onDispatchAck?.();if(state.lostAck)throw new Error('Lost branch ACK');}return {data:{recorded:true,branch_id:state.badAck?'wrong':body.branch_id}};
  }
  if(path==='/messages/conversation/replies'){state.posts+=1;return {data:{}};}
  throw new Error(path);
 }),get:jest.fn(async path=>path.endsWith('/branches')?{data:{items:[...state.branches.values()].map(row=>state.foreignInventory&&row.branch_id.includes(':pd:')?{...row,device_id:'foreign-device'}:row),truncated:state.truncated||(state.truncateAfterAck&&[...state.branches.values()].some(row=>row.branch_id.includes(':pd:'))),all_devices_accounted:false}}:response()),put:jest.fn(async(path,body)=>{
  if(body.expected_revision!==state.revision)throw {response:{status:409}};
  state.revision+=1;state.write_id=body.write_id;state.snapshot={revision:state.revision,nonce_b64:body.nonce_b64,ciphertext_b64:body.ciphertext_b64};return {data:{revision:state.revision}};
 })};
 const session=new ProtectedDraftSession({api});return {api,state,session};
}
async function prepare(f){await f.session.open(descriptor,'owner','barn');await f.session.write(value());await createParticipantPreparation(f.session,value());await f.session.synchronize();}
async function send(f,session=f.session){if(await admitParticipantDispatch(session,value(),()=>true))await f.api.post('/messages/conversation/replies',{request_id:value().pendingCreate.request_id});}
beforeEach(()=>{localStorage.clear();Object.defineProperty(globalThis,'indexedDB',{value:recoveryIndexedDb(),configurable:true});});
test('two tabs atomically compete for one original dispatch permit, never two POSTs or a new request',async()=>{
 const f=fixture();await prepare(f);const other=new ProtectedDraftSession({api:f.api});await other.open(descriptor,'owner','barn');
 const outcomes=await Promise.allSettled([send(f),send(f,other)]);
 expect(outcomes.filter(r=>r.status==='fulfilled')).toHaveLength(1);expect(f.state.posts).toBe(1);
 expect([...f.state.branches.values()].filter(row=>row.branch_id.includes(':pd:'))).toHaveLength(1);
 expect([...globalThis.indexedDB.records.values()].filter(r=>r.control_for_draft_id)).toHaveLength(3);
 await f.session.seal();await other.seal();
});
test.each(['ack','truncated'])('invalid strict server %s never grants a dispatch POST',async kind=>{
 const f=fixture();await prepare(f);if(kind==='ack')f.state.badAck=true;else f.state.truncated=true;
 await expect(send(f)).rejects.toThrow();expect(f.state.posts).toBe(0);await f.session.seal();
});
test('remote-only/new journal restore cannot infer not-sent or continue from missing local controls',async()=>{
 const f=fixture();await prepare(f);await f.session.seal();Object.defineProperty(globalThis,'indexedDB',{value:recoveryIndexedDb(),configurable:true});
 const remote=new ProtectedDraftSession({api:f.api});await remote.open(descriptor,'owner','barn');
 await expect(inspectParticipantPreparation(remote,value())).rejects.toThrow();await expect(send(f,remote)).rejects.toThrow();expect(f.state.posts).toBe(0);await remote.seal();
});
test('a selectively missing dispatch leaves its head inconsistent and never means not-sent',async()=>{
 const f=fixture();await prepare(f);await admitParticipantDispatch(f.session,value(),()=>true);
 const record=[...globalThis.indexedDB.records.values()].find(r=>r.id.includes(':pd:'));globalThis.indexedDB.records.delete(record.id);
 await expect(inspectParticipantPreparation(f.session,value())).rejects.toThrow();expect(f.state.posts).toBe(0);await f.session.seal();
});
test('server-positive dispatch survives local head rollback or dispatch deletion and forbids another permit',async()=>{
 const f=fixture();await prepare(f);const original=[...globalThis.indexedDB.records.values()].find(r=>r.id.includes(':ph:'));
 await admitParticipantDispatch(f.session,value(),()=>true);
 for(const [id,record] of globalThis.indexedDB.records)if(record.id.includes(':pd:'))globalThis.indexedDB.records.delete(id);
 globalThis.indexedDB.records.set(original.id,original);
 expect((await inspectParticipantPreparation(f.session,value())).state).toBe('unknown');await expect(send(f)).rejects.toThrow();expect(f.state.posts).toBe(0);await f.session.seal();
});
test.each(['payload','attachments','origin','request'])('a changed %s cannot reuse the original prepared command',async kind=>{
 const f=fixture();await prepare(f);const changed=value();
 if(kind==='payload')changed.form.body+=' changed';
 if(kind==='attachments')changed.form.attachment_ids=['another-file'];
 if(kind==='request')changed.pendingCreate.request_id='33333333-3333-4333-8333-333333333333';
 if(kind==='origin'){
  const record=[...globalThis.indexedDB.records.values()].find(r=>r.id.includes(':po:'));
  const identity={request_id:value().pendingCreate.request_id,revision:record.revision,write_id:'wrong',cipher_digest:'0'.repeat(64),device_id:f.session.deviceId};
  globalThis.indexedDB.records.set(record.id,{...record,...await encryptDraft(f.session.key,binding,record.revision,{version:1,kind:'origin',identity})});
 }
 await expect(inspectParticipantPreparation(f.session,changed)).rejects.toThrow();expect(f.state.posts).toBe(0);await f.session.seal();
});
test('intent committed but no HTTP command stays unknown after reopening, with no automatic replay',async()=>{
 const f=fixture();await prepare(f);await admitParticipantDispatch(f.session,value(),()=>true);await f.session.seal();
 const next=new ProtectedDraftSession({api:f.api});await next.open(descriptor,'owner','barn');
 expect((await inspectParticipantPreparation(next,value())).state).toBe('unknown');await expect(send(f,next)).rejects.toThrow();expect(f.state.posts).toBe(0);await next.seal();
});

test('an aborted local dispatch transaction grants no permit and cannot call the reply endpoint',async()=>{
 const f=fixture();await prepare(f);globalThis.indexedDB.faults.abortOn=record=>record.id.includes(':pd:');
 await expect(send(f)).rejects.toThrow();expect(f.state.posts).toBe(0);
 expect([...globalThis.indexedDB.records.values()].filter(r=>r.control_for_draft_id)).toHaveLength(2);
 expect([...f.state.branches.values()].filter(r=>r.branch_id.includes(':pd:'))).toHaveLength(0);await f.session.seal();
});
test.each(['lost-ack','foreign-inventory','truncated-after-ack'])('%s holds a positive dispatch without a POST, retry or different request',async kind=>{
 const f=fixture();await prepare(f);if(kind==='lost-ack')f.state.lostAck=true;if(kind==='foreign-inventory')f.state.foreignInventory=true;if(kind==='truncated-after-ack')f.state.truncateAfterAck=true;
 await expect(send(f)).rejects.toThrow();expect(f.state.posts).toBe(0);
 f.state.foreignInventory=false;f.state.truncateAfterAck=false;
 expect((await inspectParticipantPreparation(f.session,value())).state).toBe('unknown');
 await expect(send(f)).rejects.toThrow();const different=value();different.pendingCreate.request_id='33333333-3333-4333-8333-333333333333';
 await expect(admitParticipantDispatch(f.session,different,()=>true)).rejects.toThrow();expect(f.state.posts).toBe(0);await f.session.seal();
});
test('a current-context cut after server dispatch acknowledgment leaves an unknown intent and no command',async()=>{
 const f=fixture();await prepare(f);let current=true;f.state.onDispatchAck=()=>{current=false;};
 await expect(admitParticipantDispatch(f.session,value(),()=>current)).rejects.toThrow();expect(f.state.posts).toBe(0);
 expect((await inspectParticipantPreparation(f.session,value())).state).toBe('unknown');await f.session.seal();
});
test('generic input removal cannot prune preparation or dispatch controls into a false empty history',async()=>{
 const f=fixture();await prepare(f);await admitParticipantDispatch(f.session,value(),()=>true);
 await f.session.journal.removeDraft(binding.draft_id);
 expect(await f.session.journal.draftIds()).toContain(binding.draft_id);expect(await f.session.journal.participantControls(binding.draft_id)).toHaveLength(3);
 await expect(inspectParticipantPreparation(f.session,value())).rejects.toThrow();expect(f.state.posts).toBe(0);await f.session.seal();
});


// Exact reviewer regression cases retained without weakening their assertions.
test.each(['different-body','same-body-distinct-writer'])('peer: late same-journal offline sibling %s must hold prepared continuation before a POST',async kind=>{
 const f=fixture();await prepare(f);
 const sibling=new ProtectedDraftSession({api:{...f.api,put:async()=>{throw new Error('Peer-controlled offline sibling');}}});
 await sibling.open(descriptor,'owner','barn');
 const other={form:{body:kind==='same-body-distinct-writer'?value().form.body:'PEER LATE OFFLINE INPUT',attachment_ids:[]},pendingCreate:null};
 await sibling.write(other);await sibling.mirror();
 const before=await f.session.journal.list(binding.draft_id);
 expect(before.some(r=>!r.acknowledged&&!r.completed&&!r.conflict_archive&&r.write_id!==f.session.record.write_id)).toBe(true);
 let failed=false;try{await send(f);}catch{failed=true;}
 const after=await f.session.journal.list(binding.draft_id);
 console.info('PEER_LATE_SIBLING_RESULT',JSON.stringify({kind,dispatchRejected:failed,domainPOSTs:f.state.posts,beforeRecords:before.length,afterRecords:after.length,rawSiblingRetained:after.some(r=>!r.acknowledged&&!r.completed&&!r.conflict_archive&&r.write_id!==f.session.record.write_id)}));
 await f.session.seal();await sibling.seal();
 expect(failed).toBe(true);expect(f.state.posts).toBe(0);
 expect(after.some(r=>!r.acknowledged&&!r.completed&&!r.conflict_archive)).toBe(true);
});


// Exact reviewer account-await race retained.
test('peer: sibling committed during account source verification must hold at atomic dispatch admission',async()=>{
 const f=fixture();await prepare(f);let injected=false,sibling;const prior=f.api.get.getMockImplementation();
 f.api.get.mockImplementation(async(path,...rest)=>{const response=await prior(path,...rest);
  if(path===`/recovery-drafts/${binding.draft_id}`&&!injected){injected=true;
   sibling=new ProtectedDraftSession({api:{...f.api,put:async()=>{throw new Error('Peer late-await offline sibling');}}});
   await sibling.open(descriptor,'owner','barn');await sibling.write({form:{body:'PEER DURING FINAL SOURCE AWAIT',attachment_ids:[]},pendingCreate:null});await sibling.mirror();
  }return response;});
 let rejected=false;try{await send(f);}catch{rejected=true;}
 const remaining=await f.session.journal.list(binding.draft_id);
 console.info('PEER_ATOMIC_RAW_RESULT',JSON.stringify({injected,dispatchRejected:rejected,domainPOSTs:f.state.posts,pendingSiblingRetained:remaining.some(r=>!r.acknowledged&&!r.completed&&!r.conflict_archive&&r.write_id!==f.session.record.write_id)}));
 await f.session.seal();if(sibling)await sibling.seal();
 expect(injected).toBe(true);expect(rejected).toBe(true);expect(f.state.posts).toBe(0);
});
