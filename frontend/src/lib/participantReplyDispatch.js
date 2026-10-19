// Local preparation is not a domain receipt. A supported send needs one
// atomic local dispatch permit AND an exact current account-branch ACK.
import {encryptDraft,decryptDraft,recoveryId,isolatedParticipantRecord} from './protectedDraftJournal';
const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const fail=()=>{throw new Error('The saved reply preparation needs review. Its private copies have not been changed.');};
const uuid=value=>typeof value==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
const fields=(value,keys)=>value&&typeof value==='object'&&!Array.isArray(value)&&same(Object.keys(value).sort(),[...keys].sort());
const ensure=session=>{if(session?.binding?.adapter!=='participant_reply'||!session.key||session.locked||session.sealing)fail();};
const payload=value=>{
 if(!fields(value,['form','pendingCreate'])||!fields(value.form,['body','attachment_ids'])||typeof value.form.body!=='string'||!Array.isArray(value.form.attachment_ids)||!fields(value.pendingCreate,['request_id','state'])||value.pendingCreate.state!=='prepared'||!uuid(value.pendingCreate.request_id))fail();
 return value;
};
const digest=async value=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify(value))))).map(n=>n.toString(16).padStart(2,'0')).join('');
const cipherDigest=record=>digest({revision:record.revision,nonce_b64:record.nonce_b64,ciphertext_b64:record.ciphertext_b64});
const ids=(session,request)=>({origin:`${session.id}:po:${request}`,head:`${session.id}:ph:${request}`,dispatch:`${session.id}:pd:${request}`});
const branchId=(session,request)=>{const id=ids(session,request).dispatch;if(id.length>128||!/^[-A-Za-z0-9_.:]+$/.test(id))fail();return id;};
async function control(session,id,kind,identity,phase){
 return {id,control_for_draft_id:session.id,revision:identity.revision,write_id:recoveryId(),...await encryptDraft(session.key,session.binding,identity.revision,{version:1,kind,identity,...(phase?{phase}:{})})};
}
async function inventory(session){
 ensure(session);const {data}=await session.api.get(`/recovery-drafts/${session.id}/branches`,session.requestConfig());ensure(session);
 if(!data||data.truncated!==false||!Array.isArray(data.items)||data.items.length>1000||typeof data.all_devices_accounted!=='boolean')fail();
 for(const row of data.items)if(!row||typeof row.branch_id!=='string'||typeof row.device_id!=='string'||typeof row.write_id!=='string'||!Number.isSafeInteger(row.revision)||!['retained','acknowledged','discarded'].includes(row.state))fail();
 return data.items;
}
export async function createParticipantPreparation(session,value){
 ensure(session);payload(value);const record=session.record;
 if(!record||!same(session.latest,value))fail();
 const identity={request_id:value.pendingCreate.request_id,revision:record.revision,write_id:record.write_id,cipher_digest:await cipherDigest(record),device_id:session.deviceId};
 const keys=ids(session,identity.request_id);
 const origin=await control(session,keys.origin,'origin',identity),head=await control(session,keys.head,'head',identity,'prepared');ensure(session);
 if(!await session.journal.createParticipantOrigin(origin,head))fail();
 return identity;
}
async function localPreparation(session,value){
 ensure(session);payload(value);const keys=ids(session,value.pendingCreate.request_id);
 const records=await session.journal.participantControls(session.id);ensure(session);
 if(![2,3].includes(records.length)||new Set(records.map(r=>r.id)).size!==records.length)fail();
 const origin=records.find(r=>r.id===keys.origin),head=records.find(r=>r.id===keys.head),dispatch=records.find(r=>r.id===keys.dispatch);
 if(!origin||!head)fail();
 const opened=[];
 for(const record of records){
  if(record.draft_id||record.control_for_draft_id!==session.id)fail();
  const value=await decryptDraft(session.key,session.binding,record);ensure(session);
  if(!fields(value,value.kind==='head'?['version','kind','identity','phase']:['version','kind','identity'])||value.version!==1||!['origin','head','dispatch'].includes(value.kind))fail();
  opened.push({record,value});
 }
 const o=opened.find(x=>x.record===origin).value,h=opened.find(x=>x.record===head).value;
 const identity=o.identity;
 if(o.kind!=='origin'||h.kind!=='head'||!fields(identity,['request_id','revision','write_id','cipher_digest','device_id'])||identity.request_id!==value.pendingCreate.request_id||identity.device_id!==session.deviceId||!Number.isSafeInteger(identity.revision)||typeof identity.write_id!=='string'||!same(identity,h.identity))fail();
 if(dispatch){const d=opened.find(x=>x.record===dispatch).value;if(d.kind!=='dispatch'||h.phase!=='dispatch_intent'||!same(d.identity,identity))fail();}
 else if(h.phase!=='prepared')fail();
 const raw=await session.journal.list(session.id);ensure(session);
 const prepared=[];
 for(const r of raw)if(!r.completed&&r.write_id===identity.write_id&&r.revision===identity.revision&&await cipherDigest(r)===identity.cipher_digest)prepared.push(r);
 if(prepared.length!==1||!isolatedParticipantRecord(raw,prepared[0])||!same(await decryptDraft(session.key,session.binding,prepared[0]),value))fail();
 if(raw.some(r=>r.completed&&r.write_id===identity.write_id))fail();
 return {origin,head,dispatch,identity,record:prepared[0]};
}
export async function inspectParticipantPreparation(session,value){
 const local=await localPreparation(session,value),rows=await inventory(session);
 const matching=rows.filter(r=>r.branch_id===branchId(session,local.identity.request_id));
 return {...local,state:local.dispatch||matching.length?'unknown':'prepared'};
}
async function accountPrepared(session,local){
 const {data}=await session.api.get(`/recovery-drafts/${session.id}`,session.requestConfig());
 try{session.validateContext(data,session.descriptor,session.expectedUser,session.expectedBarn);ensure(session);if(data.revision!==local.identity.revision||!data.snapshot||await cipherDigest(data.snapshot)!==local.identity.cipher_digest)fail();}
 finally{if(data)delete data.key_b64;}
}
export async function admitParticipantDispatch(session,value,current){
 const local=await inspectParticipantPreparation(session,value);if(local.state!=='prepared'||!current())fail();
 await session.synchronize();ensure(session);if(!current())fail();await accountPrepared(session,local);if(!current())fail();
 const keys=ids(session,local.identity.request_id),dispatch=await control(session,keys.dispatch,'dispatch',local.identity),head=await control(session,keys.head,'head',local.identity,'dispatch_intent');
 if(!current()||!await session.journal.admitParticipantDispatch(local.origin,local.head,dispatch,head,local.record))fail();
 // A failure/cancellation after this append is conservative unknown, even if
 // no HTTP send happened. Another tab never receives this dispatch permit.
 if(!current())fail();
 const branch={device_id:session.deviceId,branch_id:branchId(session,local.identity.request_id),revision:local.identity.revision,write_id:local.identity.write_id,state:'acknowledged'};
 const {data}=await session.api.post(`/recovery-drafts/${session.id}/branches`,branch,session.requestConfig());
 if(!current()||data?.recorded!==true||data.branch_id!==branch.branch_id)fail();
 const rows=await inventory(session),matches=rows.filter(r=>r.branch_id===branch.branch_id);
 if(!current()||matches.length!==1||Object.keys(branch).some(key=>matches[0][key]!==branch[key]))fail();
 return true;
}
export async function bindParticipantCompletion(session,value){
 const local=await localPreparation(session,value);if(!local.dispatch)fail();
 await accountPrepared(session,local);ensure(session);
 // The verified command receipt is checked by the caller first. Adopt only
 // the exact acknowledged prepared ciphertext, never equal visible text.
 if(!await session.journal.acknowledge(local.record))fail();
 session.record={...local.record,acknowledged:true};session.latest=value;
 return true;
}
