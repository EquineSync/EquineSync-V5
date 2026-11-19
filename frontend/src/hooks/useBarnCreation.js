import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../lib/api';
import useProtectedDraft from './useProtectedDraft';
import { browserZone } from '../lib/barnZones';
import { useOperationalContext, operationError } from './useOperationalRecovery';

// This one command intentionally changes facility. Its actor receipt survives
// that change; the old private input is retained without a false clear claim.
// The codes of a create the server refused before it claimed anything (backend core/editor_commands.py: the general
// code, and the two barn-creation refusals that keep their own, KEPT_REFUSAL_CODES). Nothing was made, so the attempt is
// let go: held as pending, the form would stay disabled and the next press would check a receipt that does not exist.
// The server asks the same question again after the claim (the route, then core/barn_joining.create_own_barn), each
// time before any write. If the answer changed, it releases the receipt it claimed and answers with that receipt, not
// an error: `released` below lets the attempt go, with the refusal's words.
const REFUSED_BEFORE_CLAIM=new Set(['editor_command_rejected','horse_owner_cannot_create_barn','trainer_cannot_create_barn']);
// Of those, the two that say this KIND of account cannot create a barn. The form was offered from an answer that is
// no longer true, so the page is told (onRefused) and can read again what the account may do. The general code is
// about the form, not the account, so the page is not told. The page is also told of every creation the server
// RELEASED (below): the refusal after a claim arrives that way, and a re-read is harmless for the other kind.
// And of a create refused for PAYMENT (status 402: the account's plan lapsed since the page loaded). It arrives under
// the general code, which the server gives every refusal before the claim; the status is what says the account must
// pay. The page reads the signed-in account again, and the app's payment gate takes it from there.
const ACCOUNT_CANNOT_CREATE=new Set(['horse_owner_cannot_create_barn','trainer_cannot_create_barn']);
export default function useBarnCreation({ form, setForm, enabled, onAccepted, onRefused }) {
  const [baseVersion,setBaseVersion]=useState('');
  const [pending,setPending]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const gate=useRef(false);const baseline=useRef(JSON.stringify(form));
  const scope=useOperationalContext(()=>{setForm({name:'',kind:'boarding'});setPending(null);setBusy(false);});
  const value=(attempt=pending)=>({form,baseVersion,pendingCreate:attempt});
  const recovery=useProtectedDraft({adapter:'care_editor_barn_create',subjectId:scope.user?.id,sourceVersion:'everyday-editor:v1',enabled:enabled&&!scope.locked,value:value(),dirty:!!pending||JSON.stringify(form)!==baseline.current,label:'Create a facility',
    onRestore:saved=>{setForm(saved.form||{name:'',kind:'boarding'});setBaseVersion(saved.baseVersion||'');setPending(saved.pendingCreate||null);},onLock:scope.lock,
    onSubmit:async()=>{setError('Review the facility name and use Create barn.');return false;},onDiscard:()=>{setForm({name:'',kind:'boarding'});setPending(null);}});
  const {capture,requestConfig,user,locked}=scope;
  // `notice` is the sentence shown when a creation is released ("nothing was saved"). It is its own state, which no
  // load of the source clears (a load clears `error`, and several can be in flight at once): it goes when the person
  // next presses Create. It is shown WITH an error, never in its place: a source that cannot be read again after a
  // release must not take away the sentence that says what happened to the barn.
  const [notice,setNotice]=useState('');
  // Loads of the source are numbered here: only the latest one started may set the version. One started before a
  // creation was released, and finishing after the reload that followed it, would otherwise put an older version
  // back, and the next Create would be sent with it (CodeRabbit, 14 Nov 2026).
  const loads=useRef(0);
  const loadSource=useCallback(async()=>{if(!enabled||locked)return false;const current=capture();const mine=++loads.current;const latest=()=>current()&&mine===loads.current;try{const r=await api.get('/editor-sources/care_editor_barn_create',{...requestConfig,params:{subject_id:user.id}});if(latest()){setBaseVersion(r.data.source_version);setError('');return true;}}catch{if(latest())setError('Current account could not be checked. Your private input is retained.');}return false;},[enabled,locked,capture,requestConfig,user.id]);
  useEffect(()=>{if(enabled&&recovery.ready&&!baseVersion)loadSource();},[enabled,recovery.ready,baseVersion,loadSource]);
  // A creation the server KNOWS did not happen (core/barn_joining.py BarnNotCreated): its receipt says nothing was
  // saved. The attempt is let go, with a fresh source, so Create works again with a new request. Any other outcome
  // that is not a confirmed creation stays held, as before.
  const released=(receipt,attempt)=>receipt?.adapter==='care_editor_barn_create'&&receipt?.action==='create'&&receipt?.request_id===attempt.request_id&&receipt?.state==='rejected'&&receipt?.rejection_code==='module_action_not_applied'&&receipt?.requires_source_review===true;
  const finish=async(receipt,attempt,current)=>{
    if(!current())return false;
    if(released(receipt,attempt)){
      await recovery.preserve({form,baseVersion:'',pendingCreate:null});if(!current())return false;
      // Any load of the source already in flight is from before the release: it may not set the version. (The reload
      // this starts is numbered later, but only once its effect runs.)
      loads.current++;
      setPending(null);setBaseVersion('');
      setNotice(receipt.message||'Your barn was not created, and nothing was saved. Please try again.');
      await onRefused?.();      // the page reads again what the account may do
      // The page's reads include the signed-in account, which moves the session's identity version: a request in
      // flight across that is rejected (lib/api.js). The reload of the source started when the version was cleared
      // above may be that request, so the source is read again now. Loads are numbered: the latest one sets it.
      if(current())loadSource();
      return false;
    }
    if(receipt?.adapter!=='care_editor_barn_create'||receipt?.action!=='create'||receipt?.request_id!==attempt.request_id||receipt?.state!=='completed'||!receipt.result?.id)throw new Error('The creation outcome is still awaiting confirmation.');
    // Do not complete/purge an old-facility draft after the account moves.
    setError('Facility creation is confirmed. The original private input remains retained.');
    await onAccepted?.(receipt.result);return true;
  };
  const check=async()=>{
    if(gate.current||scope.locked||!pending)return false;gate.current=true;setBusy(true);const current=scope.capture();
    try{const r=await api.get(`/editor-commands/care_editor_barn_create/create/${pending.request_id}`,scope.requestConfig);return await finish(r.data,pending,current);}catch(e){if(current())setError(operationError(e));return false;}finally{gate.current=false;if(current())setBusy(false);}
  };
  const execute=async()=>{
    if(gate.current||scope.locked||!enabled||!recovery.ready||!baseVersion)return false;if(pending)return check();
    gate.current=true;setBusy(true);setError('');setNotice('');const current=scope.capture();const attempt={request_id:globalThis.crypto?.randomUUID?.()||`barn-${Date.now()}-${Math.random().toString(36).slice(2)}`,action:'create',state:'unknown'};
    try{await recovery.preserve(value(attempt));if(!current())return false;setPending(attempt);
      const response=await api.post('/editor-commands/care_editor_barn_create/create',{request_id:attempt.request_id,base_version:baseVersion,context:{subject_id:scope.user.id,record_id:null,source_version:'everyday-editor:v1'},data:{name:form.name.trim(),facility_type:form.kind,timezone:browserZone()}},scope.requestConfig);
      return await finish(response.data,attempt,current);
    }catch(e){if(current()){if(REFUSED_BEFORE_CLAIM.has(e?.response?.data?.detail?.code)){await recovery.preserve(value(null));if(current())setPending(null);}setError(operationError(e));if(ACCOUNT_CANNOT_CREATE.has(e?.response?.data?.detail?.code)||e?.response?.status===402)await onRefused?.();}return false;}finally{gate.current=false;if(current())setBusy(false);}
  };
  return {...scope,recovery,busy,pending,error:notice&&error?`${notice} ${error}`:error||notice,execute,check,reviewSource:loadSource,disabled:scope.locked||busy||!!pending||!recovery.ready||!baseVersion};
}
