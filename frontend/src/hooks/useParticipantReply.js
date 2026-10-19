import { useEffect, useMemo, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn } from "../lib/api";
import { completedReply } from "../lib/participantInbox";
import useProtectedDraft from "./useProtectedDraft";
const empty = () => ({ body: "", attachment_ids: [] });
// A preparation keeps one immutable payload and request at its original source.
export default function useParticipantReply({ root, parent, sourceVersion, readCurrent, canReply, onCompleted }) {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barn }), [user?.id, barn]);
  const [form, setForm] = useState(empty), [pendingCreate, setPending] = useState(null);
  const [preparation, setPreparation] = useState("none");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [recorded, setRecorded] = useState(false);
  const generation = useRef(0), actionLock = useRef(null), submitRef = useRef(null), currentRead = useRef(readCurrent);
  currentRead.current = readCurrent;
  const binding = JSON.stringify([user?.id, barn, root, parent, sourceVersion]);
  const currentBinding = useRef(binding), currentCanReply = useRef(canReply);
  currentBinding.current = binding; currentCanReply.current = canReply;
  useEffect(() => { if (!readCurrent) generation.current += 1; }, [readCurrent]);
  useEffect(() => () => { generation.current += 1; }, []);
  const recovery = useProtectedDraft({ adapter: "participant_reply", subjectId: root, recordId: parent, sourceVersion,
    reviewCompletion: true, value: { form, pendingCreate }, label: "Conversation reply", onSubmit: () => submitRef.current?.(),
    canSubmit: () => {
      if (actionLock.current || busy || !readCurrent || !recovery.ready) return false;
      if (pendingCreate && (pendingCreate.state !== "prepared" || preparation !== "prepared")) {
        return typeof pendingCreate.request_id === "string" && pendingCreate.request_id.trim().length > 0;
      }
      return canReply && !recorded;
    },
    onRestore: saved => {
      if (typeof saved?.form?.body !== "string" || !Array.isArray(saved.form.attachment_ids)) { setError("The retained reply needs review. Its private copy has not been changed."); return; }
      setForm(saved.form); setPending(saved.pendingCreate || null); setPreparation("none");
    },
    onDiscard: () => { setForm(empty()); setPending(null); setPreparation("none"); setError(""); },
    onLock: () => { generation.current += 1; actionLock.current = null; setForm(empty()); setPending(null); setPreparation("none"); setBusy(false); setError(""); },
  });
  const savedValue = JSON.stringify({form,pendingCreate});
  const {ready: recoveryReady, inspectPreparedReply} = recovery;
  useEffect(() => {
    let alive=true;
    if(pendingCreate?.state!=="prepared"){setPreparation("none");return undefined;}
    if(!readCurrent||!recoveryReady){setPreparation("held");return undefined;}
    if(busy){setPreparation("checking");return undefined;}
    setPreparation("checking");
    inspectPreparedReply(JSON.parse(savedValue)).then(result=>{if(alive)setPreparation(result.state);}).catch(()=>{if(alive)setPreparation("held");});
    return ()=>{alive=false;};
  }, [savedValue, pendingCreate?.state, readCurrent, recoveryReady, inspectPreparedReply, busy]);
  const finish = async (receipt, current, preparedValue) => {
    completedReply(receipt, root, parent);
    const cleaned = await recovery.complete(preparedValue ? {participantPreparation:preparedValue} : undefined);
    if (!current()) return false;
    setRecorded(true); setForm(empty()); setPending(null); setPreparation("none");
    if (!cleaned) setError("Your reply is recorded. Private draft cleanup needs attention; do not send it again.");
    onCompleted?.(); return true;
  };
  const check = async () => {
    if (actionLock.current || !readCurrent || !pendingCreate?.request_id) return false;
    const operation={};actionLock.current=operation;setBusy(true);setError("");
    const epoch=generation.current,current=()=>epoch===generation.current&&currentRead.current&&currentBinding.current===binding;
    try {
      const {data}=await api.get("/messages/conversation/reply-receipts",{...requestContext,params:{conversation_id:root,request_id:pendingCreate.request_id}});
      if(!current())return false;
      return await finish(data,current,pendingCreate.state==="prepared"?{form,pendingCreate}:null);
    } catch {if(current())setError("The original reply is not confirmed yet. Keep this private draft and check the action again. Do not send another copy.");return false;}
    finally{if(actionLock.current===operation){actionLock.current=null;setBusy(false);}}
  };
  const submit = async () => {
    if(pendingCreate && (pendingCreate.state!=="prepared"||preparation!=="prepared"))return check();
    if(actionLock.current||!readCurrent||!canReply||!recovery.ready||recorded)return false;
    if(!form.body.trim()||form.body.length>4000){setError("Enter a reply of up to 4,000 characters.");return false;}
    if(form.attachment_ids.length){setError("This draft includes retained files. Keep them privately; file review is not available in this reply form yet.");return false;}
    const operation={};actionLock.current=operation;setBusy(true);setError("");
    const epoch=generation.current,current=()=>epoch===generation.current&&currentRead.current&&currentBinding.current===binding;
    const canDispatch=()=>current()&&currentCanReply.current;
    const pending=pendingCreate||{request_id:crypto.randomUUID(),state:"prepared"};
    const value=JSON.parse(JSON.stringify({form,pendingCreate:pending}));
    let posted=false;
    try {
      if(!pendingCreate)await recovery.preserve(value,{accountAcknowledgement:true,participantPreparation:true});
      if(!canDispatch())return false;
      setPending(pending);
      await recovery.dispatchPreparedReply(value,canDispatch);
      if(!canDispatch())return false;
      setPreparation("unknown");posted=true;
      const {data}=await api.post("/messages/conversation/replies",{request_id:pending.request_id,parent_message_id:parent,expected_context_version:sourceVersion,body:value.form.body,attachment_ids:[...value.form.attachment_ids]},{...requestContext,params:{conversation_id:root}});
      if(!current())return false;
      return await finish(data,current,value);
    } catch {
      if(current()){
        setPending(pending);
        setError(posted?"Your reply was not confirmed. Your input is retained; check the original action before trying anything else.":"Reply preparation needs review. Your private input is retained; no reply is sent automatically.");
      }
      return false;
    } finally{if(actionLock.current===operation){actionLock.current=null;setBusy(false);}}
  };
  submitRef.current=submit;
  return {form,setForm,pending:Boolean(pendingCreate),preparation,busy,error,recorded,recovery,submit,check};
}
