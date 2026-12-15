import { useEffect, useRef, useState } from 'react';
import { useAuth } from '../context/AuthContext';
import { api, activeBarn } from '../lib/api';
import { PrivateAttachmentSession } from '../lib/privateAttachments';
import { registerRecoveryLifecycle } from '../lib/recoveryLifecycle';

export default function usePrivateAttachments({ adapter, subjectId=null, recordId=null, sourceVersion=null, enabled=true }) {
  const {user}=useAuth(), barnId=activeBarn?.get?.()||user?.barn_id||user?.primary_barn_id;
  const session=useRef(null), generation=useRef(0), [files,setFiles]=useState([]), [error,setError]=useState(''), [busy,setBusy]=useState(false), [ready,setReady]=useState(false);
  // retry() opens the file list again, e.g. after it couldn't be opened (FF-28-R010 PR 1).
  // reads counts the list reads applied, so a page can tell a list read after something it did (FF-28-R010 PR 1).
  const [attempt,setAttempt]=useState(0), [offline,setOffline]=useState(false), [reads,setReads]=useState(0);
  const identity=JSON.stringify([user?.id,barnId,adapter,subjectId,recordId,sourceVersion,enabled]);
  useEffect(()=>{
    // An action still running in the session this replaces can't clear busy (its generation is gone), so clear it here.
    const version=++generation.current; setFiles([]);setError('');setReady(false);setBusy(false);setOffline(false);
    if(!enabled||!user?.id)return undefined;
    const current=new PrivateAttachmentSession({api,descriptor:{adapter,subject_id:subjectId,record_id:recordId,source_version:sourceVersion},userId:user.id,barnId}); session.current=current;
    const lock=()=>{current.lock();generation.current+=1;setFiles([]);setReady(false);setBusy(false);return true;};
    const remove=registerRecoveryLifecycle({seal:lock});
    current.open().then(items=>{if(version===generation.current){setFiles(items);setOffline(Boolean(current.listedOffline));setReads(n=>n+1);setReady(true);}}).catch(e=>{if(version===generation.current)setError(e.message);});
    return()=>{current.lock();generation.current+=1;remove();};
    // Primitive context changes close keys and unmount private file content.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[identity,attempt]);
  const run=async action=>{const current=session.current,version=generation.current;if(!current||current.locked)throw new Error('Private files are not ready.');setBusy(true);setError('');try{const result=await action(current);if(version!==generation.current)throw new Error('Private file context changed.');const items=await current.list();if(version!==generation.current)throw new Error('Private file context changed.');setFiles(items);setOffline(Boolean(current.listedOffline));setReads(n=>n+1);return result;}catch(e){if(version===generation.current){setError(e.message);if(current.locked){setFiles([]);setReady(false);}}throw e;}finally{if(version===generation.current)setBusy(false);}};
  return {files,error,busy,ready,offline,reads,refresh:()=>run(async()=>undefined),draftId:session.current?.draftId,preserve:file=>run(s=>s.preserve(file)),restore:id=>run(s=>s.restore(id)),remove:id=>run(s=>s.discard(id)),sync:()=>run(s=>s.sync()),messageAttachment:id=>run(s=>s.messageAttachment(id)),reference:(id,purpose,targetId)=>run(s=>s.reference(id,purpose,targetId)),clearDisplay:()=>setFiles([]),retry:()=>setAttempt(n=>n+1)};
}
