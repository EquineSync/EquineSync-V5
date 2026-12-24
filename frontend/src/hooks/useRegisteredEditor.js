import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import useProtectedDraft from "./useProtectedDraft";
import { operationError, useOperationalContext } from "./useOperationalRecovery";
import { RECEIPT_NOT_RETURNED, isAuditUnavailable } from "../lib/adminErrorText";

export const REVIEW_REQUIRED = "review-required-after-rejected-payment";
// Beside "Withdraw this action" the server's own words ("... Keep this input held.") would say the opposite of the button.
const NO_RECEIPT = "The original action has no available receipt.";
const NOT_SAVED = "Nothing was saved. What you entered is still here.";

const originalScopeValid = value => value !== null && typeof value === "object" && !Array.isArray(value)
  && Object.keys(value).sort().join(",") === "actor_id,barn_id" && ["actor_id", "barn_id"].every(key =>
    typeof value[key] === "string" && value[key].trim().length > 0 && value[key].length <= 256);
const originalAttemptValid = attempt => attempt !== null && typeof attempt === "object" && !Array.isArray(attempt)
  && Object.keys(attempt).sort().join(",") === "action,original_scope,request_id,state" && typeof attempt.request_id === "string"
  && /^[A-Za-z0-9_-]{6,128}$/.test(attempt.request_id)
  && typeof attempt.action === "string" && attempt.action.length > 0 && attempt.action.length <= 128
  && attempt.state === "unknown" && originalScopeValid(attempt.original_scope);
const immutableAttempt = attempt => attempt && typeof attempt === "object" && !Array.isArray(attempt)
  ? Object.freeze({ ...attempt, ...(attempt.original_scope && typeof attempt.original_scope === "object"
    ? { original_scope: Object.freeze({ ...attempt.original_scope }) } : {}) }) : attempt;
// The server's two exact messages (core/editor_commands.py). Any other text keeps the action held.
const reviewMessage = "Nothing was saved by this action. Review the current records before another.";
const notAppliedMessages = ["Nothing was saved by this action. Submit it again.", reviewMessage];
// G5: an adapter's own words for an action not applied because its record changed after it was opened
// (_CHANGED_MESSAGES in core/editor_commands.py), accepted for that adapter only.
const adapterNotAppliedMessages = Object.freeze({
  admin_facility_editor: "This facility was changed after you opened it, so your edit was not saved. Reload the facility and make your edit again.",
});
const knownNotAppliedMessage = receipt => notAppliedMessages.includes(receipt.message)
  || (Object.prototype.hasOwnProperty.call(adapterNotAppliedMessages, receipt.adapter)
      && adapterNotAppliedMessages[receipt.adapter] === receipt.message);
const notAppliedEnvelope = receipt => receipt !== null && typeof receipt === "object" && !Array.isArray(receipt)
  && Object.keys(receipt).sort().join(",") === "action,adapter,message,rejection_code,request_id,retry_with_new_request,state"
  && receipt.state === "rejected" && receipt.rejection_code === "command_not_applied"
  && receipt.retry_with_new_request === true && knownNotAppliedMessage(receipt);
const usableBaseline = value => typeof value === "string" && value.length > 0 && value.length <= 256;
const scopeHeld = "This action's original context is unavailable. Keep the saved input and check its original receipt; do not submit it again.";

// Only explicit, server-registered commands may mutate domain records. Recovery
// reads receipts; it never runs a write whose outcome is uncertain a second time.
// resendOnRecovery (#1888, Question 1, approved 9 Dec 2026): the held attempt keeps
// its exact input in the private draft, and once the receipt read finds the claim
// the identical command is sent once. The server never runs a claimed command again:
// it authorizes, repairs (a lost link, an email that failed to queue) and records it.
// settlesRejected (domain protocol only): this command's receipt answers exactly {state: "rejected"} only once its save
// can no longer take effect (core/care_w1_activation._close_unsaved), so that answer releases the attempt and keeps the
// input. Without it, a rejected domain receipt stays held as before.
// holdsInput(form), optional: whether the person has typed anything in the form. With it, only typed input or a held
// action is kept, restored and asked about on leaving, not a value the page filled in or a form emptied by its own send.
// keepFormOnSuccess: when a recorded action's copy is not kept, the form is left as the page has it (it shows the saved
// record) instead of being emptied, and that form is what the next change is measured against (FF-39-R002).
export default function useRegisteredEditor({ adapter, subjectId, recordId = null, recoveryDraftId,
  sourceVersion = "everyday-editor:v1", routePrefix = "", form, setForm, emptyForm = {},
  baseVersion = "new", setBaseVersion, enabled = true, label,
  onSuccess, onRestore, onLock, onDiscard, onRejected, retainOnSuccess, keepFormOnSuccess = false, recoveryMetadata = {}, retainedSnapshot, dirty: dirtyOverride,
  holdsInput, retainOriginalScope = false, validateDomainResult, resendOnRecovery = false, settlesRejected = false }) {
  const domainProtocol = retainOriginalScope === true;
  const resend = resendOnRecovery === true && !domainProtocol;
  const [pendingCreate, setPending] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // The held action the server said it has no receipt for and lets this person withdraw (check below).
  const [unknownAttempt, setUnknownAttempt] = useState(null);
  const [epoch, setEpoch] = useState(0);
  const [restored, setRestored] = useState(false);
  // P01-E (D-08, R-420-03): a completed command whose outcome-audit row was not
  // confirmed is still completed; the gap is shown, never hidden and never repaired
  // by repeating the action.
  const [auditNotice, setAuditNotice] = useState(null);
  const formBaseline = useRef(JSON.stringify(form));
  // Taken at the render that reopens the copy, so whatever onSuccess did to the form is already in it.
  const baselineEpoch = useRef(epoch), leftOnScreen = useRef(false);
  if (baselineEpoch.current !== epoch) {
    baselineEpoch.current = epoch;
    if (leftOnScreen.current) { leftOnScreen.current = false; formBaseline.current = JSON.stringify(form); }
  }
  const gate = useRef(false);
  const pendingRef = useRef(null);
  const attemptGeneration = useRef(0);
  const accepted = useRef(new Map());
  const attemptedBaseline = useRef(null);
  const draftNow = useRef(null);
  draftNow.current = { ...recoveryMetadata, form };
  // This overlay remains through render adoption. An intermediate render must
  // not autosave the old pending marker after the confirmed clearing write.
  const rejectionSave = useRef(null);
  const scope = useOperationalContext(() => {
    gate.current = false; pendingRef.current = null; attemptedBaseline.current = null; rejectionSave.current = null;
    attemptGeneration.current += 1;
    setBusy(false); setPending(null); setRestored(false); setError(""); setForm(emptyForm);
    onLock?.();
  });
  const identity = JSON.stringify([adapter, subjectId || scope.barnId, recordId, sourceVersion, routePrefix, domainProtocol, recoveryDraftId]);
  const initialIdentity = useRef(identity);
  const currentIdentity = useRef(identity); currentIdentity.current = identity;
  // Reused drawers must remount for a new subject. Seal immediately so an old
  // async response cannot restore one horse's fields into another horse's form.
  const changed = identity !== initialIdentity.current;
  const lock = scope.lock;
  useEffect(() => { if (changed) lock(); }, [changed, lock]);
  const scopeCapture = scope.capture;
  const capture = useCallback(() => {
    const current = scopeCapture(); const subject = currentIdentity.current;
    return () => current() && subject === currentIdentity.current && subject === initialIdentity.current;
  }, [scopeCapture]);
  const locked = scope.locked || changed;
  const hasPending = pending => domainProtocol ? pending !== null && pending !== undefined : Boolean(pending);
  const pendingVersion = pending => attemptedBaseline.current?.attempt === pending
    ? attemptedBaseline.current.version : baseVersion;
  const value = (pending = pendingCreate, version = pendingVersion(pending)) => ({ ...recoveryMetadata, form, baseVersion: version, pendingCreate: pending });
  const assignPending = (pending, version) => {
    const retained = domainProtocol ? immutableAttempt(pending) : pending;
    attemptGeneration.current += 1;
    pendingRef.current = retained; setPending(retained);
    attemptedBaseline.current = retained ? { attempt: retained, generation: attemptGeneration.current, version } : null;
    rejectionSave.current = null;
    return retained;
  };
  let recoveryValue = value();
  const saving = rejectionSave.current;
  if (saving && saving.current()) {
    const sameAttempt = pendingRef.current === saving.attempt && attemptGeneration.current === saving.generation;
    const cleared = pendingRef.current === null && attemptGeneration.current === saving.clearedGeneration;
    if (sameAttempt || cleared) {
      if (sameAttempt && JSON.stringify(draftNow.current) !== saving.draftJson) saving.invalidated = true;
      recoveryValue = { ...draftNow.current, baseVersion: saving.version,
        pendingCreate: sameAttempt && saving.invalidated ? saving.attempt : null };
    }
  }
  const recovery = useProtectedDraft({ adapter, subjectId: subjectId || scope.barnId, recordId, sourceVersion,
    ...(recoveryDraftId ? { draftId: recoveryDraftId } : {}),
    enabled: enabled && !locked, value: recoveryValue, resetToken: epoch, label,
    dirty: hasPending(pendingCreate) || (holdsInput ? Boolean(holdsInput(form))
      : restored || (dirtyOverride === undefined ? JSON.stringify(form) !== formBaseline.current : Boolean(dirtyOverride))),
    ...(holdsInput ? { isEmptyCopy: saved => !hasPending(saved?.pendingCreate) && !holdsInput({ ...emptyForm, ...saved?.form }) } : {}),
    onRestore: saved => {
      if (locked) return;
      setRestored(true); setForm({ ...emptyForm, ...saved.form }); setBaseVersion?.(saved.baseVersion || "new");
      const savedPending = domainProtocol ? saved.pendingCreate ?? null : saved.pendingCreate || null;
      assignPending(savedPending, saved.baseVersion);
      setError(domainProtocol && hasPending(savedPending) && !originalAttemptValid(savedPending) ? scopeHeld : "");
      onRestore?.(saved);
    },
    onLock: scope.lock,
    onDiscard: () => { setRestored(false); setForm(emptyForm); assignPending(null); setError(""); onDiscard?.(); },
    onSubmit: async () => { setError("Review this form and use its action button before leaving."); return false; },
  });
  const prefix = action => `${routePrefix}/editor-commands/${encodeURIComponent(adapter)}/${encodeURIComponent(action)}`;
  const context = { subject_id: subjectId || scope.barnId, record_id: recordId, source_version: sourceVersion };
  const commandBody = (attempt, version, data) => ({ request_id: attempt.request_id, base_version: version, context, data,
    ...(domainProtocol ? { original_scope: attempt.original_scope } : {}) });
  // The receipt read found this attempt's own claim, settled or not.
  const foundClaim = (receipt, attempt) => receipt !== null && typeof receipt === "object" && !Array.isArray(receipt)
    && receipt.request_id === attempt.request_id && receipt.adapter === adapter && receipt.action === attempt.action
    && (receipt.state === "completed" || receipt.state === "pending");
  // A released attempt's page reload is waited for, so the action stays busy (and its controls off) until the page
  // shows what the base now describes. A failed reload cannot undo the receipt: the release stands either way.
  const rejected = async () => { try { await onRejected?.(); } catch { /* the page reports its own failed read */ } };
  const finish = async (receipt, attempt, current, generation) => {
    const receiptCurrent = () => current() && (!domainProtocol
      || (pendingRef.current === attempt && attemptGeneration.current === generation));
    if (domainProtocol && !receiptCurrent()) return null;
    if (!domainProtocol && receipt?.rejection_code === "command_not_applied"
        && (!current() || pendingRef.current !== attempt || attemptGeneration.current !== generation)) return null;
    // Domain receipts intentionally expose only state/result. Their original
    // identity is bound by this captured request, retained attempt and server
    // proof read, never by fabricated client-side echo fields or selectors.
    const domainEnvelope = receipt !== null && typeof receipt === "object" && !Array.isArray(receipt)
      && Object.keys(receipt).every(key => key === "state" || key === "result");
    if (domainProtocol ? !originalAttemptValid(attempt) || !domainEnvelope
      : receipt?.request_id !== attempt.request_id || receipt?.adapter !== adapter || receipt?.action !== attempt.action) {
      throw new Error("This action is still awaiting a verified receipt. Check again without submitting another action.");
    }
    if (domainProtocol && settlesRejected === true && Object.keys(receipt).join(",") === "state" && receipt.state === "rejected") {
      // The copy without the attempt is saved first; only then does the form come back, with what was typed.
      await recovery.preserve(value(null));
      if (!receiptCurrent()) return null;
      assignPending(null);
      await rejected();
      if (current()) setError(NOT_SAVED);
      return null;
    }
    if (!domainProtocol && receipt?.rejection_code === "command_not_applied") {
      const exactAttempt = () => current() && pendingRef.current === attempt && attemptGeneration.current === generation;
      if (!exactAttempt()) return null;
      const baseline = attemptedBaseline.current;
      if (!notAppliedEnvelope(receipt) || baseline?.attempt !== attempt || baseline.generation !== generation
          || !usableBaseline(baseline.version)) throw new Error("This action is still awaiting a verified receipt. Check again without submitting another action.");
      const draftJson = JSON.stringify(draftNow.current);
      const hold = { attempt, generation, current, version: baseline.version, draftJson, invalidated: false };
      rejectionSave.current = hold;
      const snapshot = { ...JSON.parse(draftJson), baseVersion: baseline.version, pendingCreate: null };
      try {
        const saved = await recovery.preserve(snapshot, { accountAcknowledgement: true });
        if (!exactAttempt()) return null;
        if (saved !== true || hold.invalidated || JSON.stringify(draftNow.current) !== draftJson) {
          throw new Error("The saved input changed before the rejection was confirmed. Keep it held and check the receipt again.");
        }
      } catch (failure) {
        // Keep any newly typed input and the exact old attempt. The overlay also
        // protects against a late render of the pre-clear pending state.
        if (exactAttempt()) {
          hold.invalidated = true;
          try { await recovery.preserve({ ...JSON.parse(JSON.stringify(draftNow.current)),
            baseVersion: baseline.version, pendingCreate: attempt }, { accountAcknowledgement: true }); }
          catch { /* Unknown preservation cannot authorize release. */ }
        }
        if (!exactAttempt()) return null;
        throw failure;
      }
      if (!exactAttempt()) return null;
      assignPending(null);
      hold.clearedGeneration = attemptGeneration.current;
      rejectionSave.current = hold;
      const clearedCurrent = () => current() && pendingRef.current === null
        && attemptGeneration.current === hold.clearedGeneration;
      await rejected();  // a callback cannot undo the confirmed no-effect receipt
      if (clearedCurrent()) setError(receipt.message);
      return null;
    }
    if (receipt.state === "rejected" && adapter === "financial_reconciliation" && attempt.action === "adjust"
        && receipt.rejection_code === "invoice_claim_not_acquired" && receipt.requires_source_review === true) {
      await recovery.preserve(value(null, REVIEW_REQUIRED));
      if (!current()) return null;
      setBaseVersion?.(REVIEW_REQUIRED); assignPending(null);
      await rejected();
      if (current()) setError("This payment was not recorded by this action. Review the current saved information before trying again.");
      return null;
    }
    if (receipt.state === "rejected" && adapter === "lesson_completion"
        && receipt.rejection_code === "lesson_completion_not_applied" && receipt.requires_source_review === true) {
      await recovery.preserve(value(null, REVIEW_REQUIRED));
      if (!current()) return null;
      setBaseVersion?.(REVIEW_REQUIRED); assignPending(null);
      await rejected();
      if (current()) setError(receipt.message || "Completion not recorded. Review the current lesson before another action.");
      return null;
    }
    // workspace_invite (R1, 13 Nov 2026): a create refused by the invitation mail limit before anything was written.
    // provider_client_editor: a client request refused before anything was written, by the mail limit, by its re-run
    // checks or its own (own address, plan, changed records), or by a duplicate key on its insert.
    // provider_document_editor: a dashboard document attach refused before the document was written, by a 4xx from
    // its re-run check (the file discarded, the plan's document uploads or the grant gone, the source changed) or by
    // a write that found the file discarded after that check.
    if (receipt.state === "rejected" && (adapter === "workspace_module" || adapter === "workspace_invite" || adapter === "workspace_invite_action"
        || adapter === "provider_client_editor" || adapter === "provider_document_editor" || adapter === "paperwork_renewal")
        && receipt.rejection_code === "module_action_not_applied" && receipt.requires_source_review === true) {
      // The base stays the version the person last read: a stale one is refused before any claim, never written over.
      // The page's onRejected reads the version and then its rows again, so the two stay together. A review-required
      // base would leave a page restored after a reload with every action off and nothing offering the review.
      const exactAttempt = () => current() && pendingRef.current === attempt && attemptGeneration.current === generation;
      if (!exactAttempt()) return null;
      await recovery.preserve(value(null));
      if (!exactAttempt()) return null;
      assignPending(null);
      await rejected();
      if (current()) setError(receipt.message || reviewMessage);
      return null;
    }
    // The action's own claim is closed, so it can never be applied (withdraw below, or an earlier one whose answer was
    // lost). The copy saying so is saved first; only then do the buttons come back, with the input.
    if (receipt.state === "withdrawn" && receipt.rejection_code === "withdrawn_before_claim") {
      await recovery.preserve(value(null));
      if (!current() || pendingRef.current !== attempt) return null;
      assignPending(null);
      setError(receipt.message);
      return null;
    }
    if (receipt?.state !== "completed" || !receipt?.result || typeof receipt.result !== "object" || Array.isArray(receipt.result) || !Object.keys(receipt.result).length) {
      throw new Error("This action is still awaiting a verified receipt. Check again without submitting another action.");
    }
    const result = receipt.result;
    if (domainProtocol && (typeof validateDomainResult !== "function" || validateDomainResult(result, attempt) !== true)) {
      throw new Error("This action is still awaiting a verified receipt. Check again without submitting another action.");
    }
    if (domainProtocol && !receiptCurrent()) return null;
    // R-420-D06: three distinct facts about the audit of a completed command.
    //   false → the outcome row is confirmed missing; null (key present) → its
    //   verification is unknown (unverified or still pending: the audit store
    //   could not be read, or the outcome row was not yet visible); absent →
    //   the command is not an audited action and nothing is claimed.
    const hasAuditStatus = Object.prototype.hasOwnProperty.call(result, "audit_outcome_recorded");
    const unknownAudit = hasAuditStatus && result.audit_outcome_recorded === null;
    if (result.audit_outcome_recorded === false || result.audit_outcome === "uncertain" || unknownAudit) {
      const id = result.audit_action_id || "unknown";
      const notice = { action: attempt.action, request_id: attempt.request_id, audit_action_id: result.audit_action_id || null,
        outcome: result.audit_outcome || null,
        recorded: result.audit_outcome_recorded === true ? true : result.audit_outcome_recorded === false ? false : null,
        message: result.audit_outcome === "uncertain"
          ? `The ${attempt.action} action's outcome is uncertain: it may have taken effect. Do not repeat it; check the record (audit action ${id}).`
          : unknownAudit
            ? `The ${attempt.action} action completed, but whether its audit outcome was recorded is not yet verified: the audit evidence is pending or the audit store could not be read (audit action ${id}). The effect stands; do not repeat it; the verification is pending: check the receipt later.`
            : `The ${attempt.action} action completed, but its audit outcome row was not confirmed (audit action ${id}). The effect stands; the audit gap is recorded.` };
      if (current()) setAuditNotice(notice);
      try { toast.warning(notice.message); } catch { /* toasts are a convenience, never the record */ }
    } else if (current()) setAuditNotice(null);
    const retained = Boolean(retainOnSuccess?.(result, attempt.action));
    if (retained) {
      const snapshot = retainedSnapshot ? await retainedSnapshot(value(null), receipt, attempt) : value(null);
      if (!receiptCurrent()) return null;
      await recovery.preserve(snapshot);
    }
    else await recovery.complete();
    if (!receiptCurrent()) return null;
    assignPending(null);
    const completedGeneration = attemptGeneration.current;
    const completionCurrent = () => current() && (!domainProtocol || attemptGeneration.current === completedGeneration);
    if (!retained) {
      setRestored(false);
      if (!keepFormOnSuccess) { setForm(emptyForm); formBaseline.current = JSON.stringify(emptyForm); }
    }
    // Receipt checks after reload use the same completion callback as a direct
    // acknowledgement, so the visible record is refreshed in both paths.
    try { await onSuccess?.(result, attempt.action); }
    catch { if(completionCurrent())setError("This action was recorded. Refresh the record to see its current state; do not submit it again."); }
    if (!completionCurrent()) return null;
    // Reopen even retained forms after a known action so a later action receives
    // a fresh baseline; the retained snapshot remains privately recoverable.
    if (!retained) { leftOnScreen.current = keepFormOnSuccess; setEpoch(n => n + 1); }
    return { data: result };
  };
  const check = async () => {
    const attempt = pendingRef.current;
    if (domainProtocol && !gate.current && !locked && hasPending(attempt) && !originalAttemptValid(attempt)) {
      setError(scopeHeld); return null;
    }
    if (gate.current || locked || !attempt?.request_id || !attempt?.action) return null;
    gate.current = true; setBusy(true); setError(""); setUnknownAttempt(null); const current = capture();
    const generation = attemptGeneration.current;
    const held = () => current() && pendingRef.current === attempt;  // a kept copy chosen meanwhile brings its own action
    try {
      const config = domainProtocol ? { ...scope.requestConfig, params: {
        ...scope.requestConfig?.params, original_actor_id: attempt.original_scope.actor_id,
        original_barn_id: attempt.original_scope.barn_id,
      } } : scope.requestConfig;
      const response = await api.get(`${prefix(attempt.action)}/${encodeURIComponent(attempt.request_id)}`, config);
      if (!held()) return null;
      if (resend && attempt.data !== undefined && foundClaim(response.data, attempt)) {
        // The identical command, once: its answer, not the read, settles the attempt.
        let again;
        try { again = await api.post(prefix(attempt.action), commandBody(attempt, pendingVersion(attempt), attempt.data), scope.requestConfig); }
        catch (failure) {
          if (!held()) return null;
          const recorded = response.data.state === "completed";
          // Input that is not this claim's can never be sent identically: the recorded receipt settles it, as without
          // the opt-in. Anything else keeps the attempt held, saying whether the action itself was recorded.
          if (recorded && failure?.response?.status === 409 && failure?.response?.data?.detail?.code === "editor_command_mismatch") {
            return await finish(response.data, attempt, current, generation);
          }
          if (recorded) throw new Error(`This action was recorded, but finishing it did not succeed: ${operationError(failure).replace(/[.\s]+$/, "")}. Check it again later; do not submit it again.`);
          throw failure;
        }
        if (!held()) return null;
        return await finish(again.data, attempt, current, generation);
      }
      return await finish(response.data, attempt, current, generation);
    } catch (failure) {
      // A receipt check refused because its own record could not be saved (audit_unavailable) says
      // nothing about the change. The server's sentence for that code is about actions ("so it was
      // not performed"), which would read as the change having failed; the attempt stays held.
      if (held()) {
        const detail = failure?.response?.data?.detail;
        const offered = detail?.code === "editor_receipt_unknown" && detail.can_withdraw === true;
        if (offered) setUnknownAttempt(attempt);
        setError(offered ? NO_RECEIPT : isAuditUnavailable(failure) ? RECEIPT_NOT_RETURNED : operationError(failure));
      }
      return null;
    }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  // Offered once Check has answered that the server has no receipt for this exact action. The server closes the action's
  // own claim, so a copy still on its way can never be applied; if that copy got there first, its receipt comes back
  // instead, and the action stays held unless that receipt settles it.
  const canWithdraw = Boolean(unknownAttempt) && unknownAttempt === pendingCreate;
  const withdraw = async () => {
    const attempt = pendingRef.current;
    if (gate.current || !attempt || unknownAttempt !== attempt) return null;
    gate.current = true; setBusy(true); setError(""); const current = capture();
    const generation = attemptGeneration.current;
    const held = () => current() && pendingRef.current === attempt;
    try {
      const response = await api.post(`${prefix(attempt.action)}/withdraw`,
        { request_id: attempt.request_id, barn_id: scope.barnId, context }, scope.requestConfig);
      if (!held()) return null;
      setUnknownAttempt(null);  // there is a receipt now, whichever of the two it is
      return await finish(response.data, attempt, current, generation);
    } catch (failure) { if (held()) setError(operationError(failure)); return null; }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const execute = async (action, data, version = baseVersion) => {
    if (gate.current || locked || !enabled || !recovery.ready || !action) return null;
    if (baseVersion === REVIEW_REQUIRED) { setError("Review the current saved information before trying again."); return null; }
    if (domainProtocol && hasPending(pendingRef.current)) return check();
    const acceptedKey=JSON.stringify([action,data,version]);
    if(accepted.current.has(acceptedKey)){setError("This exact action was already recorded. Refresh the record before making another change.");return domainProtocol ? null : {data:accepted.current.get(acceptedKey)};}
    if (pendingRef.current) return check();
    const originalScope = domainProtocol ? { actor_id: scope.user?.id, barn_id: scope.barnId } : null;
    if (domainProtocol && (!originalScopeValid(originalScope) || typeof validateDomainResult !== "function"
        || typeof action !== "string" || action.length > 128)) {
      setError(scopeHeld); return null;
    }
    // The copy the held attempt keeps, taken before anything is held or sent; the first send carries the same copy.
    let kept;
    if (resend) {
      try { kept = JSON.parse(JSON.stringify(data)); }
      catch { setError("This input could not be kept for recovery. Keep it open and try again."); return null; }
    }
    gate.current = true; setBusy(true); setError(""); const current = capture();
    const generation = attemptGeneration.current;
    let assigned = false;
    let attempt = { request_id: globalThis.crypto?.randomUUID?.() || `editor-${Date.now()}-${Math.random().toString(36).slice(2)}`, action, state: "unknown",
      ...(domainProtocol ? { original_scope: Object.freeze(originalScope) } : {}),
      ...(resend ? { data: kept } : {}) };
    if (domainProtocol) attempt = immutableAttempt(attempt);
    try {
      await recovery.preserve(value(attempt, version), { holdsAction: true });
      if (!current() || (domainProtocol && attemptGeneration.current !== generation)) return null;
      attempt = assignPending(attempt, version);
      const assignedGeneration = attemptGeneration.current;
      assigned = true;
      const response = await api.post(prefix(action), commandBody(attempt, version, resend ? attempt.data : data), scope.requestConfig);
      if (!current()) return null;
      const result = await finish(response.data, attempt, current, assignedGeneration);
      if(result && current())accepted.current.set(acceptedKey,result.data);
      return result;
    } catch (failure) {
      // A kept copy chosen while this was out brings its own words and action: a refusal of this one never clears those.
      const sameAttempt = () => (assigned ? pendingRef.current === attempt : attemptGeneration.current === generation);
      let releasedGeneration = null;
      // Only a server rejection explicitly guaranteed to precede the durable
      // claim releases the attempt. Timeouts and post-claim errors remain held.
      if (current() && sameAttempt() && failure?.response?.data?.detail?.code === "editor_command_rejected") {
        try {
          await recovery.preserve(value(null));
          if (current() && sameAttempt()) { assignPending(null); releasedGeneration = attemptGeneration.current; }
        }
        catch { /* Keep the unresolved marker if safe clearing fails. */ }
      }
      if (current() && (!domainProtocol || sameAttempt() || (releasedGeneration !== null && pendingRef.current === null
          && attemptGeneration.current === releasedGeneration))) setError(operationError(failure));
      return null;
    } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  // #1888, the lead's ruling on 4015cd75 (item 2): the protected draft's own context, for an exit asked by it (the care
  // plan's held-save exit), and a way to open the draft again once that exit has cleared it.
  const recoveryContext = { adapter, ...context };
  const reopen = () => setEpoch(n => n + 1);
  return { ...scope, capture, locked, recovery, recoveryContext, reopen, requestConfig: scope.requestConfig,
    pending: hasPending(pendingCreate), pendingAttempt: pendingCreate, busy, error, execute, check, canWithdraw, withdraw, setError, auditNotice,
    guardLeave: recovery.guardLeave, disabled: locked || busy || hasPending(pendingCreate) || !recovery.ready || baseVersion === REVIEW_REQUIRED };
}
