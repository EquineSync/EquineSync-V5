import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import useProtectedDraft from "./useProtectedDraft";
import { operationError, useOperationalContext } from "./useOperationalRecovery";

export const REVIEW_REQUIRED = "review-required-after-rejected-payment";

// Only explicit, server-registered commands may mutate domain records. Recovery
// reads receipts; it never repeats a write whose outcome is uncertain.
export default function useRegisteredEditor({ adapter, subjectId, recordId = null,
  sourceVersion = "everyday-editor:v1", routePrefix = "", form, setForm, emptyForm = {},
  baseVersion = "new", setBaseVersion, enabled = true, label,
  onSuccess, onRestore, onLock, onDiscard, onRejected, retainOnSuccess, recoveryMetadata = {}, retainedSnapshot, dirty: dirtyOverride }) {
  const [pendingCreate, setPending] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [epoch, setEpoch] = useState(0);
  const [restored, setRestored] = useState(false);
  // P01-E (D-08, R-420-03): a completed command whose outcome-audit row was not
  // confirmed is still completed; the gap is shown, never hidden and never repaired
  // by repeating the action.
  const [auditNotice, setAuditNotice] = useState(null);
  const formBaseline = useRef(JSON.stringify(form));
  const gate = useRef(false);
  const pendingRef = useRef(null);
  const accepted = useRef(new Map());
  const scope = useOperationalContext(() => {
    gate.current = false; pendingRef.current = null;
    setBusy(false); setPending(null); setRestored(false); setError(""); setForm(emptyForm);
    onLock?.();
  });
  const identity = JSON.stringify([adapter, subjectId || scope.barnId, recordId, sourceVersion, routePrefix]);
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
  const value = (pending = pendingCreate, version = baseVersion) => ({ ...recoveryMetadata, form, baseVersion: version, pendingCreate: pending });
  const assignPending = pending => { pendingRef.current = pending; setPending(pending); };
  const recovery = useProtectedDraft({ adapter, subjectId: subjectId || scope.barnId, recordId, sourceVersion,
    enabled: enabled && !locked, value: value(), resetToken: epoch, label,
    dirty: Boolean(pendingCreate) || restored || (dirtyOverride === undefined ? JSON.stringify(form) !== formBaseline.current : Boolean(dirtyOverride)),
    onRestore: saved => {
      if (locked) return;
      setRestored(true); setForm({ ...emptyForm, ...saved.form }); setBaseVersion?.(saved.baseVersion || "new");
      assignPending(saved.pendingCreate || null); setError(""); onRestore?.(saved);
    },
    onLock: scope.lock,
    onDiscard: () => { setRestored(false); setForm(emptyForm); assignPending(null); setError(""); onDiscard?.(); },
    onSubmit: async () => { setError("Review this form and use its action button before leaving."); return false; },
  });
  const prefix = action => `${routePrefix}/editor-commands/${encodeURIComponent(adapter)}/${encodeURIComponent(action)}`;
  const finish = async (receipt, attempt, current) => {
    if (receipt?.request_id !== attempt.request_id || receipt?.adapter !== adapter || receipt?.action !== attempt.action) {
      throw new Error("This action is still awaiting a verified receipt. Check again without submitting another action.");
    }
    if (receipt.state === "rejected" && adapter === "financial_reconciliation" && attempt.action === "adjust"
        && receipt.rejection_code === "invoice_claim_not_acquired" && receipt.requires_source_review === true) {
      await recovery.preserve(value(null, REVIEW_REQUIRED));
      if (!current()) return null;
      setBaseVersion?.(REVIEW_REQUIRED); assignPending(null);
      onRejected?.();
      setError("This payment was not recorded by this action. Review the current saved information before trying again.");
      return null;
    }
    if (receipt.state === "rejected" && adapter === "lesson_completion"
        && receipt.rejection_code === "lesson_completion_not_applied" && receipt.requires_source_review === true) {
      await recovery.preserve(value(null, REVIEW_REQUIRED));
      if (!current()) return null;
      setBaseVersion?.(REVIEW_REQUIRED); assignPending(null); onRejected?.();
      setError(receipt.message || "Completion not recorded. Review the current lesson before another action.");
      return null;
    }
    if (receipt?.state !== "completed" || !receipt?.result || typeof receipt.result !== "object" || Array.isArray(receipt.result) || !Object.keys(receipt.result).length) {
      throw new Error("This action is still awaiting a verified receipt. Check again without submitting another action.");
    }
    const result = receipt.result;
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
      if (!current()) return null;
      await recovery.preserve(snapshot);
    }
    else await recovery.complete();
    if (!current()) return null;
    assignPending(null);
    if (!retained) { setForm(emptyForm); setRestored(false); formBaseline.current = JSON.stringify(emptyForm); }
    // Receipt checks after reload use the same completion callback as a direct
    // acknowledgement, so the visible record is refreshed in both paths.
    try { await onSuccess?.(result, attempt.action); }
    catch { if(current())setError("This action was recorded. Refresh the record to see its current state; do not submit it again."); }
    if (!current()) return null;
    // Reopen even retained forms after a known action so a later action receives
    // a fresh baseline; the retained snapshot remains privately recoverable.
    if (!retained) setEpoch(n => n + 1);
    return { data: result };
  };
  const check = async () => {
    const attempt = pendingRef.current;
    if (gate.current || locked || !attempt?.request_id || !attempt?.action) return null;
    gate.current = true; setBusy(true); setError(""); const current = capture();
    try {
      const response = await api.get(`${prefix(attempt.action)}/${encodeURIComponent(attempt.request_id)}`, scope.requestConfig);
      if (!current()) return null;
      return await finish(response.data, attempt, current);
    } catch (failure) { if (current()) setError(operationError(failure)); return null; }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const execute = async (action, data, version = baseVersion) => {
    if (gate.current || locked || !enabled || !recovery.ready || !action) return null;
    if (baseVersion === REVIEW_REQUIRED) { setError("Review the current saved information before trying again."); return null; }
    const acceptedKey=JSON.stringify([action,data,version]);
    if(accepted.current.has(acceptedKey)){setError("This exact action was already recorded. Refresh the record before making another change.");return {data:accepted.current.get(acceptedKey)};}
    if (pendingRef.current) return check();
    gate.current = true; setBusy(true); setError(""); const current = capture();
    const attempt = { request_id: globalThis.crypto?.randomUUID?.() || `editor-${Date.now()}-${Math.random().toString(36).slice(2)}`, action, state: "unknown" };
    try {
      await recovery.preserve(value(attempt, version));
      if (!current()) return null;
      assignPending(attempt);
      const response = await api.post(prefix(action), { request_id: attempt.request_id, base_version: version,
        context: { subject_id: subjectId || scope.barnId, record_id: recordId, source_version: sourceVersion }, data }, scope.requestConfig);
      if (!current()) return null;
      const result = await finish(response.data, attempt, current);
      if(result && current())accepted.current.set(acceptedKey,result.data);
      return result;
    } catch (failure) {
      // Only a server rejection explicitly guaranteed to precede the durable
      // claim releases the attempt. Timeouts and post-claim errors remain held.
      if (current() && failure?.response?.data?.detail?.code === "editor_command_rejected") {
        try { await recovery.preserve(value(null)); if (current()) assignPending(null); }
        catch { /* Keep the unresolved marker if safe clearing fails. */ }
      }
      if (current()) setError(operationError(failure)); return null;
    } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  return { ...scope, capture, locked, recovery, requestConfig: scope.requestConfig,
    pending: Boolean(pendingCreate), pendingAttempt: pendingCreate, busy, error, execute, check, setError, auditNotice,
    guardLeave: recovery.guardLeave, disabled: locked || busy || Boolean(pendingCreate) || !recovery.ready || baseVersion === REVIEW_REQUIRED };
}
