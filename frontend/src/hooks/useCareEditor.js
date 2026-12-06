import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import useRegisteredEditor, { REVIEW_REQUIRED } from "./useRegisteredEditor";

// Domain forms retain their raw fields and explicit validation. Restoring a
// private snapshot never invokes the command or restores transient approval.
export default function useCareEditor({ name, subjectId, recordId = null, form, setForm, emptyForm = {}, enabled = true, label, onRestore, onLock, onDiscard, onSuccess }) {
  const routePrefix = name === "access_guardian" ? "/student-profiles" : name.startsWith("community_") ? "/community-help" : name === "transfer" ? "/horse-transfers" : "";
  const completed = useRef(null);
  const submitted = useRef(null);
  const metadata = useRef({ acknowledged: null, submittedAction: null });
  const preparing = useRef(false);
  const [preparingInput,setPreparingInput] = useState(false);
  const [,metadataChanged] = useState(0);
  const [baseVersion, setBaseVersion] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [sourceReview, setSourceReview] = useState(null);
  // Every read of the source (a refresh or a review) is numbered when it is asked for, and a response or failure asked for
  // no later than the latest one applied is dropped: an older record never replaces a newer one or flags it as
  // unreadable, whatever order the answers come back in. Each review the person asks for (reviewSource without acceptIf)
  // is theirs from the moment they ask until it settles (the acting lead's review on #1778, 6 Dec), and accepted records
  // the latest read asked for when they last accepted a review. A lock or a restore drops every read still outstanding.
  const reads = useRef({ asked: 0, applied: 0, accepted: 0, mine: new Set() });
  const closeReviews = () => { reads.current.applied = reads.current.asked; reads.current.mine.clear(); };
  const [noticeRepair, setNoticeRepair] = useState(null);
  const [repairBusy, setRepairBusy] = useState(false);
  const repairGate = useRef(false);
  const editor = useRegisteredEditor({ adapter: `care_editor_${name}`, subjectId, recordId,
    form, setForm, emptyForm, enabled, label, baseVersion, setBaseVersion, routePrefix,
    recoveryMetadata: metadata.current,
    retainedSnapshot: (snapshot, receipt, attempt) => {
      const acknowledged = metadata.current.submittedAction?.action === attempt.action ? metadata.current.submittedAction : null;
      metadata.current.acknowledged = acknowledged; metadata.current.submittedAction = null;
      metadataChanged(n => n + 1);
      return { ...snapshot, ...metadata.current };
    },
    onRestore: saved => { metadata.current.acknowledged = saved.acknowledged || null; metadata.current.submittedAction = saved.submittedAction || null; closeReviews(); setSourceReview(null); onRestore?.(saved); }, onLock: () => { metadata.current.acknowledged = null; metadata.current.submittedAction = null; closeReviews(); setSourceReview(null); onLock?.(); }, onDiscard: () => { metadata.current.acknowledged = null; metadata.current.submittedAction = null; completed.current = null; onDiscard?.(); }, onSuccess: async (result, action) => {
      completed.current = submitted.current && submitted.current.action === action ? submitted.current : null;
      await onSuccess?.(result, action); await refreshSource();
    }, retainOnSuccess: () => true });
  const editorRef = useRef(editor); editorRef.current = editor;
  const baseRef = useRef(baseVersion); baseRef.current = baseVersion;
  const reviewRef = useRef(sourceReview); reviewRef.current = sourceReview;
  const read = useCallback(async (path, config = {}) => {
    const active = editorRef.current; const current = active.capture();
    if (active.locked) throw new Error("This editor's context changed.");
    const response = await api.get(path, { ...config, ...active.requestConfig });
    if (!current()) throw new Error("This editor's context changed.");
    return response;
  }, []);
  // acceptIf (reviewSource({ acceptIf }) only): a review a caller asks for after a change of its own (DelegationCard,
  // after an Accept or Decline). When it arrives (and no read asked after it has applied) it quietly becomes the baseline
  // only if the person has not accepted a review since it was asked (their acceptance stands), the editor does not
  // require a review (a rejected payment or completion), no review of the person's is outstanding and none is on show
  // (theirs is theirs to accept, from the moment they ask), no command is pending or locked, and acceptIf() says nothing
  // would be lost; otherwise it opens as any review.
  const refreshSource = async (review = false, acceptIf = null) => {
    const active = editorRef.current;
    if (!enabled || active.locked) return false;
    const current = active.capture();
    const ledger = reads.current;
    const order = ++ledger.asked;
    if (review === true && !acceptIf) ledger.mine.add(order);
    try {
      const r = await api.get(`${routePrefix}/editor-sources/care_editor_${name}`, { ...active.requestConfig, params: { ...(review === true ? { review: true } : {}), subject_id: subjectId || active.barnId, ...(recordId ? { record_id: recordId } : {}) } });
      ledger.mine.delete(order);
      if (!current()) return false;
      if (order <= ledger.applied) return true;  // asked for before the latest read applied: dropped
      if (review === true && acceptIf) {
        const now = editorRef.current;
        ledger.applied = order;
        if (ledger.accepted < order && baseRef.current !== REVIEW_REQUIRED && ledger.mine.size === 0 && !reviewRef.current
            && !now.locked && !now.pending && acceptIf()) {
          baseRef.current = r.data.source_version; setBaseVersion(r.data.source_version); setSourceReview(null); setSourceError(""); return true;
        }
        setSourceReview(r.data);
      } else if (review === true) { ledger.applied = order; setSourceReview(r.data); }
      else { ledger.applied = order; baseRef.current = r.data.source_version; setBaseVersion(r.data.source_version); setSourceReview(null); }
      setSourceError(""); return true;
    } catch {
      ledger.mine.delete(order);
      if (!current() || order <= ledger.applied) return false;  // an older read's failure says nothing of the newer one
      ledger.applied = order;
      setSourceError("The current record could not be checked. Your private input is retained; retry before submitting."); return false;
    }
  };
  useEffect(() => {
    if (!enabled) return;
    // Only a new editor acquires a fresh source baseline automatically.
    // A restored older baseline must stay old until explicitly reviewed.
    if (!baseVersion && editor.recovery?.ready) refreshSource();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, editor.recovery?.ready, baseVersion]);
  const pendingId = editor.pendingAttempt?.request_id;
  const pendingAction = editor.pendingAttempt?.action;
  const noticePath = pendingId && pendingAction ? `${routePrefix}/editor-commands/care_editor_${name}/${encodeURIComponent(pendingAction)}/${encodeURIComponent(pendingId)}/local-notices` : null;
  const eligibleNotices = ["access_lease", "access_ledger", "access_report"].includes(name) && ["create", "revoke", "extend", "terms", "request_removal", "approve_removal", "cancel_removal", "undo_removal"].includes(pendingAction);
  useEffect(() => {
    setNoticeRepair(null);
    if (!eligibleNotices || !noticePath || editor.locked || editor.busy) return;
    let active = true; const current = editor.capture();
    api.get(noticePath, editor.requestConfig).then(response => {
      if (active && current() && response.data?.available === true) setNoticeRepair({ path: noticePath, count: response.data.count });
    }).catch(() => {});
    return () => { active = false; };
    // The fixed path identifies this exact actor-bound pending action.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [eligibleNotices, noticePath, editor.locked, editor.busy]);
  const repairNotices = async () => {
    if (!noticeRepair || noticeRepair.path !== noticePath || editor.locked || editor.busy || repairGate.current) return;
    repairGate.current = true; setRepairBusy(true); const current = editor.capture();
    try {
      await api.post(noticeRepair.path, {}, editor.requestConfig);
      if (!current()) return;
      setNoticeRepair(null); await editor.check();
    } catch (failure) { if (current()) editor.setError(typeof failure?.response?.data?.detail === "string" ? failure.response.data.detail : "These saved inbox notices could not be completed. Keep the original action held and check its saved state."); }
    finally { repairGate.current = false; if (current()) setRepairBusy(false); }
  };
  return { ...editor, busy: editor.busy || preparingInput || repairBusy, noticeRepair: editor.pending && !editor.locked ? noticeRepair : null, repairNotices, sourceError, sourceReview, refreshSource, read,
    reviewSource: (options) => refreshSource(true, typeof options?.acceptIf === "function" ? options.acceptIf : null),
    acceptReviewedSource: () => { if (editor.locked || editor.pending || !sourceReview?.source_version) return; reads.current.accepted = reads.current.asked; baseRef.current = sourceReview.source_version; setBaseVersion(sourceReview.source_version); setSourceReview(null); setSourceError(""); editor.setError(""); },
    disabled: editor.disabled || preparingInput || !baseVersion || Boolean(sourceError),
    execute: async (...args) => {
      if (!baseVersion || sourceError) { setSourceError("Review the current record before submitting this private input."); return null; }
      if (editor.pending) return editor.check();
      if (editor.busy || editor.locked || preparing.current) return null;
      preparing.current = true; setPreparingInput(true);
      const current = editor.capture();
      try {
        const hash = async value => Array.from(new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(value)))), byte => byte.toString(16).padStart(2,"0")).join("");
        const fingerprint = { action: args[0], input_hash: await hash(form), data_hash: await hash(args[1]) };
        if (!current()) return null;
        if (JSON.stringify(metadata.current.acknowledged) === JSON.stringify(fingerprint)) {
          editor.setError("This exact action has already been recorded. Review the record before making another change."); return null;
        }
        // The metadata object is stable and shared with the snapshot factory;
        // its digest is included in the same preserved pending snapshot before
        // any command is sent. It survives reload without retaining a payload.
        metadata.current.submittedAction = fingerprint;
        submitted.current = { action: args[0], input: JSON.stringify(form), data: JSON.stringify(args[1]) };
        return await editor.execute(...args);
      } catch {
        if (current()) editor.setError("This input could not be protected. Keep it open and try again."); return null;
      } finally { preparing.current = false; if(current())setPreparingInput(false); }
    } };
}
