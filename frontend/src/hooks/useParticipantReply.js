import { useEffect, useMemo, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn } from "../lib/api";
import { completedReply } from "../lib/participantInbox";
import useProtectedDraft from "./useProtectedDraft";

const empty = () => ({ body: "", attachment_ids: [] });
// Binding is fixed for this editor. A later source/version never silently inherits it.
export default function useParticipantReply({ root, parent, sourceVersion, readCurrent, canReply, onCompleted }) {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  const requestContext = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barn }), [user?.id, barn]);
  const [form, setForm] = useState(empty), [pendingCreate, setPending] = useState(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [recorded, setRecorded] = useState(false);
  const generation = useRef(0), actionLock = useRef(false), submitRef = useRef(null), currentRead = useRef(readCurrent);
  currentRead.current = readCurrent;
  useEffect(() => () => { generation.current += 1; }, []);
  const recovery = useProtectedDraft({ adapter: "participant_reply", subjectId: root, recordId: parent, sourceVersion,
    reviewCompletion: true, value: { form, pendingCreate }, label: "Conversation reply", onSubmit: () => submitRef.current?.(),
    onRestore: saved => {
      if (typeof saved?.form?.body !== "string" || !Array.isArray(saved.form.attachment_ids)) { setError("The retained reply needs review. Its private copy has not been changed."); return; }
      setForm(saved.form); setPending(saved.pendingCreate || null);
    },
    onDiscard: () => { setForm(empty()); setPending(null); setError(""); },
    onLock: () => { generation.current += 1; actionLock.current = false; setForm(empty()); setPending(null); setBusy(false); setError(""); },
  });
  const finish = async (receipt, current) => {
    completedReply(receipt, root, parent);
    const cleaned = await recovery.complete();
    if (!current()) return false;
    setRecorded(true); setForm(empty()); setPending(null);
    if (!cleaned) setError("Your reply is recorded. Private draft cleanup needs attention; do not send it again.");
    onCompleted?.(); return true;
  };
  const check = async () => {
    if (actionLock.current || !readCurrent || !pendingCreate?.request_id) return false;
    actionLock.current = true; setBusy(true); setError("");
    const epoch = generation.current, current = () => epoch === generation.current && currentRead.current;
    try {
      const { data } = await api.get("/messages/conversation/reply-receipts", { ...requestContext, params: { conversation_id: root, request_id: pendingCreate.request_id } });
      if (!current()) return false;
      return await finish(data, current);
    } catch { if (current()) setError("The original reply is not confirmed yet. Keep this private draft and check the action again. Do not send another copy."); return false; }
    finally { if (epoch === generation.current) { actionLock.current = false; setBusy(false); } }
  };
  const submit = async () => {
    if (pendingCreate) return check();
    if (actionLock.current || !readCurrent || !canReply || !recovery.ready || recorded) return false;
    if (!form.body.trim() || form.body.length > 4000) { setError("Enter a reply of up to 4,000 characters."); return false; }
    if (form.attachment_ids.length) { setError("This draft includes retained files. Keep them privately; file review is not available in this reply form yet."); return false; }
    actionLock.current = true; setBusy(true); setError("");
    const epoch = generation.current, current = () => epoch === generation.current && currentRead.current;
    try {
      const pending = { request_id: crypto.randomUUID(), state: "unknown" };
      await recovery.preserve({ form, pendingCreate: pending });
      if (!current()) return false;
      setPending(pending);
      const { data } = await api.post("/messages/conversation/replies", {
        request_id: pending.request_id, parent_message_id: parent, expected_context_version: sourceVersion,
        body: form.body, attachment_ids: [],
      }, { ...requestContext, params: { conversation_id: root } });
      if (!current()) return false;
      return await finish(data, current);
    } catch (e) {
      // Even a403/404 may follow a durable commit. Only its original receipt
      // can release the pending marker; never infer no-effect from HTTP status.
      if (current()) setError("Your reply was not confirmed. Your input is retained; check the original action before trying anything else.");
      return false;
    } finally { if (epoch === generation.current) { actionLock.current = false; setBusy(false); } }
  };
  submitRef.current = submit;
  return { form, setForm, pending: Boolean(pendingCreate), busy, error, recorded, recovery, submit, check };
}
