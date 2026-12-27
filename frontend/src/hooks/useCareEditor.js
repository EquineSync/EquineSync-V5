import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import useRegisteredEditor, { REVIEW_REQUIRED } from "./useRegisteredEditor";

// Domain forms retain their raw fields and explicit validation. Restoring a
// private snapshot never invokes the command or restores transient approval.
// holdsInput: see useRegisteredEditor. versionFirst: after a recorded action the version is read before onSuccess reads
// the rows, not after, so the next action is never checked against a version newer than the rows on screen.
// What is left once an action is recorded (FF-39-R001/R002): nothing it sent comes back as an unsent draft, and leaving
// asks about nothing that was sent. So the private copy is completed, and then the form opens empty on emptyForm if the
// editor gives one, or stays as onSuccess leaves it, which is what the next change is measured against.
// An editor whose one copy holds several forms gives holdsInput and clears, in onSuccess, only what the action sent: its
// copy is kept, follows the form, and still holds whatever was typed in the others.
// retainOnSuccess(result, action) decides it instead, where an editor needs to (FF-07-R009).
export default function useCareEditor({ name, subjectId, recordId = null, form, setForm, emptyForm, enabled = true, label, onRestore, onLock, onDiscard, onSuccess, holdsInput, versionFirst = false, resendOnRecovery = false, retainOnSuccess = () => Boolean(holdsInput) }) {
  const routePrefix = name === "access_guardian" ? "/student-profiles" : name.startsWith("community_") ? "/community-help" : name === "transfer" ? "/horse-transfers" : "";
  const completed = useRef(null);
  const submitted = useRef(null);
  // The last action recorded from a form that stayed on screen, so the same press again is refused while it is open.
  const recorded = useRef(null);
  const metadata = useRef({ acknowledged: null, submittedAction: null });
  const preparing = useRef(false);
  const [preparingInput,setPreparingInput] = useState(false);
  const [,metadataChanged] = useState(0);
  const [baseVersion, setBaseVersion] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [sourceReview, setSourceReview] = useState(null);
  // The review on show, kept in step as it changes (not at the next render), so two responses handled before React
  // renders again still see each other.
  const reviewRef = useRef(null);
  // Every read of the source (a refresh or a review) is numbered when it is asked for, so an older record never replaces
  // a newer one, whatever order the answers come back in. based is the latest read the baseline came from (a refresh, a
  // quiet acceptance or a review the person accepted) or a refresh that failed; shown is the latest review that opened
  // or failed, and onShow the one on show. A refresh is dropped only behind a newer baseline; it closes an older review
  // (whether it succeeds or fails, so a version from before the person's own command never becomes their starting
  // version) and leaves a newer one on show. A review is dropped behind a newer baseline or review. baseFailed is a
  // refresh that failed and reviewFailed a review that failed: each stays flagged until a newer read clears it, a
  // refresh failure only by a newer baseline (a review that merely opens does not). Each review the person asks for
  // (reviewSource without acceptIf) is theirs from the moment they ask until it settles (the acting lead's review on
  // #1778, 6 Dec), and accepted is the latest read asked for when they last accepted a review. A lock or a restore drops
  // every read still outstanding.
  const reads = useRef({ asked: 0, based: 0, shown: 0, onShow: 0, accepted: 0, baseFailed: 0, reviewFailed: 0, mine: new Set() });
  const closeReviews = () => { const l = reads.current; l.based = l.shown = l.asked; l.mine.clear(); };
  const showReview = (data, order = 0) => { reviewRef.current = data; reads.current.onShow = data ? order : 0; setSourceReview(data); };
  const UNREADABLE = "The current record could not be checked. Your private input is retained; retry before submitting.";
  const showFailures = () => { const l = reads.current; setSourceError(l.baseFailed || l.reviewFailed ? UNREADABLE : ""); };
  const clearFailuresBefore = (order) => { const l = reads.current; if (l.baseFailed < order) l.baseFailed = 0; if (l.reviewFailed < order) l.reviewFailed = 0; };
  const [noticeRepair, setNoticeRepair] = useState(null);
  const [repairBusy, setRepairBusy] = useState(false);
  const repairGate = useRef(false);
  const editor = useRegisteredEditor({ adapter: `care_editor_${name}`, subjectId, recordId,
    form, setForm, emptyForm: emptyForm || {}, keepFormOnSuccess: !emptyForm, enabled, label, baseVersion, setBaseVersion, routePrefix, resendOnRecovery, holdsInput,
    recoveryMetadata: metadata.current,
    retainedSnapshot: (snapshot, receipt, attempt) => {
      const acknowledged = metadata.current.submittedAction?.action === attempt.action ? metadata.current.submittedAction : null;
      metadata.current.acknowledged = acknowledged; metadata.current.submittedAction = null;
      metadataChanged(n => n + 1);
      return { ...snapshot, ...metadata.current };
    },
    onRestore: saved => { metadata.current.acknowledged = saved.acknowledged || null; metadata.current.submittedAction = saved.submittedAction || null; closeReviews(); showReview(null); onRestore?.(saved); }, onLock: () => { metadata.current.acknowledged = null; metadata.current.submittedAction = null; recorded.current = null; closeReviews(); showReview(null); onLock?.(); }, onDiscard: () => { metadata.current.acknowledged = null; metadata.current.submittedAction = null; completed.current = null; recorded.current = null; onDiscard?.(); }, onSuccess: async (result, action) => {
      completed.current = submitted.current && submitted.current.action === action ? submitted.current : null;
      if (versionFirst) await refreshSource();
      await onSuccess?.(result, action);
      if (!versionFirst) await refreshSource();
    }, retainOnSuccess: (result, action) => {
      const keep = retainOnSuccess(result, action);
      // A copy that is not kept takes its fingerprints with it, so the next copy carries nothing of what was sent.
      const sent = metadata.current.submittedAction;
      recorded.current = !keep && !emptyForm && sent?.action === action ? sent : null;
      if (!keep) { metadata.current.acknowledged = null; metadata.current.submittedAction = null; }
      return keep;
    } });
  const editorRef = useRef(editor); editorRef.current = editor;
  const baseRef = useRef(baseVersion); baseRef.current = baseVersion;
  const read = useCallback(async (path, config = {}) => {
    const active = editorRef.current; const current = active.capture();
    if (active.locked) throw new Error("This editor's context changed.");
    const response = await api.get(path, { ...config, ...active.requestConfig });
    if (!current()) throw new Error("This editor's context changed.");
    return response;
  }, []);
  // acceptIf (reviewSource({ acceptIf }) only): a review a caller asks for after a change of its own (DelegationCard,
  // after an Accept or Decline). When it arrives (and nothing newer stands) it quietly becomes the baseline only if the
  // person has not accepted a review since it was asked (their acceptance stands), the editor does not require a review
  // (a rejected payment or completion), no review of the person's is outstanding and none is on show (theirs is theirs
  // to accept, from the moment they ask), no command is being protected, sent, pending or locked (read as it is now, not
  // as at the last render), and acceptIf() says nothing would be lost; otherwise it opens as any review.
  const refreshSource = async (review = false, acceptIf = null) => {
    const active = editorRef.current;
    if (!enabled || active.locked) return false;
    const current = active.capture();
    const ledger = reads.current;
    const order = ++ledger.asked;
    const isReview = review === true;
    if (isReview && !acceptIf) ledger.mine.add(order);
    const setBase = (version) => { ledger.based = order; baseRef.current = version; setBaseVersion(version); clearFailuresBefore(order); };
    // A refresh closes a review on show that is older than it, whatever newer review has failed meanwhile. (A review
    // asked before it can no longer open: the baseline, which only moves forward, now stands at this refresh.)
    const closeOlderReview = () => { if (ledger.onShow && ledger.onShow < order) showReview(null); };
    try {
      const r = await api.get(`${routePrefix}/editor-sources/care_editor_${name}`, { ...active.requestConfig, params: { ...(isReview ? { review: true } : {}), subject_id: subjectId || active.barnId, ...(recordId ? { record_id: recordId } : {}) } });
      ledger.mine.delete(order);
      if (!current()) return false;
      if (!isReview) {
        if (order <= ledger.based) return true;  // a newer baseline stands
        setBase(r.data.source_version); closeOlderReview(); showFailures();
        return true;
      }
      if (order <= ledger.based || order <= ledger.shown) return true;  // a newer baseline or review stands
      ledger.shown = order;
      const now = editorRef.current;
      if (acceptIf && ledger.accepted < order && baseRef.current !== REVIEW_REQUIRED && ledger.mine.size === 0 && !reviewRef.current
          && !now.locked && !now.pending && !now.busy && !preparing.current && acceptIf()) {
        setBase(r.data.source_version); showReview(null); showFailures(); return true;
      }
      showReview(r.data, order);
      if (ledger.reviewFailed < order) ledger.reviewFailed = 0;  // a newer review stands for an older one that failed
      showFailures(); return true;
    } catch {
      ledger.mine.delete(order);
      if (!current() || order <= ledger.based || (isReview && order <= ledger.shown)) return false;  // something newer stands
      if (isReview) { ledger.shown = order; ledger.reviewFailed = order; }
      else { ledger.based = order; ledger.baseFailed = order; closeOlderReview(); }
      showFailures(); return false;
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
    acceptReviewedSource: () => {
      // Only the review the person sees: one that a newer review replaced, or a refresh closed, before React rendered
      // again is not theirs to accept (the newer review renders for them to accept).
      const review = reviewRef.current;  // the review on show now, with the order it was read at
      if (editor.locked || editor.pending || !review?.source_version || review !== sourceReview) return;
      const ledger = reads.current; const accepting = ledger.onShow;
      ledger.accepted = ledger.asked; ledger.based = Math.max(ledger.based, accepting); clearFailuresBefore(accepting + 1);
      baseRef.current = review.source_version; setBaseVersion(review.source_version); showReview(null);
      showFailures(); editor.setError("");
    },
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
        if ([metadata.current.acknowledged, recorded.current].some(last => last && JSON.stringify(last) === JSON.stringify(fingerprint))) {
          editor.setError("This exact action has already been recorded. Review the record before making another change."); return null;
        }
        // The metadata object is stable and shared with the snapshot factory;
        // its digest is included in the same preserved pending snapshot before
        // any command is sent. It survives reload without retaining a payload (an editor
        // that opts in to resendOnRecovery keeps its exact input on the held attempt).
        metadata.current.submittedAction = fingerprint;
        submitted.current = { action: args[0], input: JSON.stringify(form), data: JSON.stringify(args[1]) };
        return await editor.execute(...args);
      } catch {
        if (current()) editor.setError("This input could not be protected. Keep it open and try again."); return null;
      } finally { preparing.current = false; if(current())setPreparingInput(false); }
    } };
}
