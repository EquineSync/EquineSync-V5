import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";
import useProtectedDraft from "./useProtectedDraft";
import { inviteLimitWords } from "../lib/sendAgainAfter";

export const operationError = (error, fallback = "The action could not be confirmed. Keep this draft and check its receipt.") => {
  const limited = inviteLimitWords(error);   // R1: a capped invitation mail names when sending can start again
  if (limited) return limited;
  const detail = error?.response?.data?.detail;
  const message = typeof detail === "string" ? detail : detail?.message;
  return (typeof message === "string" && message) || (typeof error?.message === "string" && error.message) || fallback;
};

// Captures both identity dimensions before every asynchronous operation. A
// forced expiry seals this component until its parent remounts after sign-in.
export function useOperationalContext(onLock) {
  const { user } = useAuth() || {};
  const barnId = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  const identity = JSON.stringify([user?.id, barnId, user?.role, user?.platform_role]);
  const initialIdentity = useRef(identity);
  const generation = useRef(0);
  const live = useRef(true);
  const blocked = useRef(false);
  const lockCallback = useRef(onLock); lockCallback.current = onLock;
  const currentIdentity = useRef(identity); currentIdentity.current = identity;
  const [locked, setLocked] = useState(false);
  const requestConfig = useMemo(() => ({ _expectedUser: user?.id, _expectedBarn: barnId }), [user?.id, barnId]);
  const lock = useCallback(() => {
    blocked.current = true; generation.current += 1;
    if (live.current) { setLocked(true); lockCallback.current?.(); }
  }, []);
  useEffect(() => {
    live.current = true;
    const remove = registerRecoveryLifecycle({ seal: () => { lock(); return true; } });
    return () => { live.current = false; generation.current += 1; remove(); };
  }, [lock]);
  useEffect(() => { if (identity !== initialIdentity.current) lock(); }, [identity, lock]);
  const capture = useCallback(() => {
    const attempt = generation.current;
    const captured = currentIdentity.current;
    return () => live.current && !blocked.current && attempt === generation.current && captured === currentIdentity.current && captured === initialIdentity.current;
  }, []);
  return { user, barnId, requestConfig, capture, lock, locked: locked || initialIdentity.current !== identity };
}

// Explicit commands only: recovery of an uncertain attempt performs GET, never
// repeats a write. Confirmation, CSV previews and invitation tokens are excluded.
export default function useOperationalRecovery({ adapter, subjectId, action, form, setForm, emptyForm, baseVersion = "new", setBaseVersion, enabled = true, label, onSuccess, onRestore, onLock, onDiscard, retainOnSuccess, csv = false }) {
  const [pendingCreate, setPending] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [epoch, setEpoch] = useState(0);
  const [lastResult, setLastResult] = useState(null);
  const gate = useRef(false);
  const scope = useOperationalContext(() => {
    gate.current = false; setBusy(false); setPending(null); setError(""); setLastResult(null);
    setForm(emptyForm); onLock?.();
  });
  const value = (pending = pendingCreate, result = lastResult) => ({ ...(csv ? { csvText: form, lastResult: result } : { form }), baseVersion, pendingCreate: pending });
  const recovery = useProtectedDraft({ adapter, subjectId: subjectId || scope.barnId, sourceVersion: "operational-onboarding:v1", enabled: enabled && !scope.locked,
    value: value(), resetToken: epoch, label,
    onRestore: saved => {
      setForm(csv ? saved.csvText || "" : { ...emptyForm, ...saved.form });
      setBaseVersion?.(saved.baseVersion || "new"); setPending(saved.pendingCreate || null); setLastResult(saved.lastResult || null); setError(""); onRestore?.(saved);
    },
    onLock: scope.lock,
    onDiscard: () => { setForm(emptyForm); setPending(null); setLastResult(null); setError(""); onDiscard?.(); },
    // Leaving can retain or discard a draft. It cannot infer confirmation for
    // invite delivery, sharing, CSV review or any other business write.
    onSubmit: async () => { setError("Review this form and use its save or action button before leaving."); return false; },
  });
  const finish = async (receipt, current) => {
    const result = receipt?.result;
    const valid = receipt?.state === "completed" && (csv
      ? ["created", "skipped", "held", "errors"].every(key => Number.isInteger(result?.[key]) && result[key] >= 0) && (!result.kind || result.kind === subjectId)
      : Boolean(result?.id));
    if (!valid) throw new Error("This action is still awaiting a verified receipt. Check again without submitting another action.");
    const retained = Boolean(retainOnSuccess?.(result));
    if (retained) {
      await recovery.preserve(value(null, csv ? result : null));
      if (!current()) return false;
      setPending(null); if (csv) setLastResult(result);
    } else {
      await recovery.complete();
      if (!current()) return false;
      setPending(null); setForm(emptyForm);
    }
    await onSuccess?.(result);
    if (!current()) return false;
    if (!retained) setEpoch(n => n + 1);
    return true;
  };
  const reject = async (receipt, current) => {
    await recovery.preserve(value(null));
    if (!current()) return false;
    setPending(null); setError(receipt.message || "The server declined this action. Review your input before trying again.");
    return false;
  };
  const check = async () => {
    if (gate.current || scope.locked || !pendingCreate?.request_id) return false;
    gate.current = true; setBusy(true); setError(""); const current = scope.capture();
    try {
      const { data } = await api.get(`/onboarding/receipts/${action}/${encodeURIComponent(pendingCreate.request_id)}`, scope.requestConfig);
      if (!current()) return false;
      return data?.state === "rejected" ? await reject(data, current) : await finish(data, current);
    } catch (failure) { if (current()) setError(operationError(failure)); return false; }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  const submit = async (data, version = baseVersion) => {
    if (gate.current || scope.locked || !enabled) return false;
    if (pendingCreate) return check();
    gate.current = true; setBusy(true); setError(""); const current = scope.capture();
    try {
      const pending = { request_id: globalThis.crypto?.randomUUID?.() || `onboarding-${Date.now()}-${Math.random().toString(36).slice(2)}`, state: "unknown" };
      await recovery.preserve(value(pending));
      if (!current()) return false;
      setPending(pending);
      const response = await api.post(`/onboarding/commands/${action}`, { request_id: pending.request_id, base_version: version, data }, scope.requestConfig);
      if (!current()) return false;
      return response.data?.state === "rejected" ? await reject(response.data, current) : await finish(response.data, current);
    } catch (failure) {
      if (current() && failure?.response?.data?.detail?.code === "onboarding_command_rejected") {
        try { await recovery.preserve(value(null)); if (current()) setPending(null); }
        catch { /* Keep the original unresolved marker when safe clearing fails. */ }
      }
      if (current()) setError(operationError(failure)); return false;
    }
    finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  // FF-05-R012: a cancelled import is finished (its untouched rows were cancelled), so it may be closed even though
  // the acknowledgement still counts them; the caller passes the cancel it read from the row results.
  const startNewImport = async ({ cancelled = false } = {}) => {
    const unfinished = ["held", "errors", "pending", "not_started"].some(key => lastResult?.[key] > 0);
    if (!csv || gate.current || scope.locked || pendingCreate || !lastResult || (unfinished && !cancelled)) return false;
    gate.current = true; setBusy(true); const current = scope.capture();
    try {
      if (!await recovery.complete() || !current()) return false;
      setForm(emptyForm); setLastResult(null); setError(""); setEpoch(n => n + 1); return true;
    } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  return { ...scope, startNewImport, recovery, lastResult, pendingAttempt: pendingCreate, pending: Boolean(pendingCreate), busy, error, submit, check, setError, disabled: scope.locked || busy || Boolean(pendingCreate) };
}
