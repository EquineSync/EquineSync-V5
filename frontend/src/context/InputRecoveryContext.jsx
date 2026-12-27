import React, { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { UNSAFE_NavigationContext } from "react-router-dom";
import { setRecoveryLeaveHandler } from "../lib/recoveryLifecycle";
import { useAuth } from "./AuthContext";

const InputRecoveryContext = createContext(null);
export const useInputRecovery = () => useContext(InputRecoveryContext);
const previewFields = (value, prefix = "") => Object.entries(value || {}).flatMap(([key, item]) => {
  const name = `${prefix}${key}`.replace(/_/g, " ");
  // A message draft's chosen files are private ids that mean nothing to the author; the count does (FF-28-R010 PR 1).
  if (key === "draft_attachment_ids" && Array.isArray(item)) return item.length ? [`${prefix}files chosen: ${item.length}`] : [];
  if (item && typeof item === "object") return previewFields(item, `${name} · `);
  return item === null || item === "" ? [] : [`${name}: ${String(item)}`];
});

// ``busy``: the form is sending, and a retained copy chosen now would be finished by that save's cleanup.
export function RecoveryStatus({ recovery, className = "", busy = false }) {
  if (!recovery) return null;
  const labels = {
    preparing: "Preparing private recovery…", ready: "Private recovery ready",
    preserving: "Preserving your changes…", device: "Preserved on this device",
    account: "Private draft saved to your account", unavailable: "Private recovery unavailable",
    error: "Changes need attention", conflict: "Private draft conflict", locked: "Private draft locked",
    completed: "Submitted work recorded", inactive: "",
  };
  if (recovery.status === "inactive") return null;
  return <div className={`text-sm leading-relaxed ${className}`} role="status" data-testid="private-recovery-status">
    <span>{labels[recovery.status] || "Private recovery needs attention"}</span>
    {recovery.restored && <span> · Saved input restored</span>}
    {recovery.error && <div className="text-equine-clay">{recovery.error}</div>}
    {!recovery.openFailed && (recovery.status === "conflict" || (recovery.retainedCopies && recovery.ready)) && <button type="button" className="underline mt-1" disabled={busy} onClick={recovery.loadConflicts}>Review retained copies</button>}
    {recovery.conflicts && <div className="mt-2 space-y-3">
      <p>Review a saved copy. The other encrypted copies remain on this device; no official record changes.</p>
      {recovery.conflicts.map((copy, index) => <div key={copy.id} className="border rounded-lg p-3">
        <div className="font-semibold">{copy.label} {index + 1}</div>
        <ul className="max-h-48 overflow-auto break-words my-2">{previewFields(copy.value).map((line, i) => <li key={i}>{line}</li>)}</ul>
        <button type="button" className="btn-secondary" disabled={busy} onClick={() => recovery.chooseConflict(copy.id)}>Continue with this copy</button>
      </div>)}
    </div>}
  </div>;
}

export function InputRecoveryProvider({ children }) {
  const navigation = useContext(UNSAFE_NavigationContext);
  const actorId = useAuth()?.user?.id || null;
  const entries = useRef(new Map());
  const pending = useRef(null);
  const bypass = useRef(false);
  const actor = useRef(actorId);
  const generation = useRef(0);
  const [dialog, setDialog] = useState(null);
  const [leaveDialogContainer, setLeaveDialogContainer] = useState(null);
  const registerLeaveDialogContainer = useCallback((container) => {
    setLeaveDialogContainer(container);
    return () => setLeaveDialogContainer((current) => current === container ? null : current);
  }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const dialogRef = useRef(null);
  const priorFocus = useRef(null);
  const dirtyEntries = useCallback((entryId) => {
    const selected = entryId === undefined ? [...entries.current.values()] : [entries.current.get(entryId)].filter(Boolean);
    return selected.filter((entry) => entry.dirty());
  }, []);
  // A local editor close may select its own registration. Navigation and
  // sign-out omit the selection and continue protecting every dirty editor.
  const requestLeave = useCallback(async (action, entryId) => {
    if (bypass.current || dirtyEntries(entryId).length === 0) return action();
    if (pending.current) return Promise.resolve(false);
    const decision = new Promise((resolve, reject) => { pending.current = { action, resolve, reject, entryId }; });
    priorFocus.current = document.activeElement;
    setError(null); setDialog(dirtyEntries(entryId).map((entry) => entry.label));
    return decision;
  }, [dirtyEntries]);
  // A leave decision belongs to the account which opened it. Signing out or
  // replacing that account cannot retain its dialog or run a late continuation.
  useLayoutEffect(() => {
    if (actor.current === actorId) return;
    actor.current = actorId; generation.current += 1;
    const previous = pending.current;
    pending.current = null; entries.current.clear(); bypass.current = false;
    setDialog(null); setBusy(false); setError(null); priorFocus.current = null;
    previous?.resolve(false);
  }, [actorId]);
  const register = useCallback((id, entry) => {
    entries.current.set(id, entry);
    if (pending.current) setDialog(old => old ? [...old] : old);
    return () => {
      if (entries.current.get(id) === entry) entries.current.delete(id);
      if (pending.current) setDialog(old => old ? [...old] : old);
    };
    // Re-register surviving editors for the new account after old entries clear.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actorId]);
  useEffect(() => setRecoveryLeaveHandler(requestLeave), [requestLeave]);
  useEffect(() => {
    if (dialog) dialogRef.current?.querySelector("button")?.focus();
  }, [dialog]);

  // BrowserRouter exposes its navigator, but not a data-router blocker. Wrap
  // deliberate navigation and reverse a known browser history delta before
  // asking. Unknown external history entries retain standard unload behavior.
  // Window-target listeners execute in registration order. Install before
  // BrowserRouter subscribes in its parent layout effect, while drafts exist.
  useLayoutEffect(() => {
    const navigator = navigation?.navigator;
    if (!navigator) return undefined;
    const originals = {};
    let index = window.history.state?.idx;
    let reversing = null;
    let approvedPop = false;
    // go/back/forward emit popstate and must use its single guard path.
    // Wrapping go here would ask once now and again when its pop arrives.
    for (const name of ["push", "replace"]) {
      if (typeof navigator[name] !== "function") continue;
      originals[name] = navigator[name];
      navigator[name] = (...args) => requestLeave(() => {
        const previousBypass = bypass.current;
        bypass.current = true;
        try { const result = originals[name].apply(navigator, args); index = window.history.state?.idx; return result; }
        finally { bypass.current = previousBypass; }
      });
    }
    const pop = (event) => {
      const next = event.state?.idx;
      if (approvedPop) { approvedPop = false; index = next; return; }
      if (reversing !== null) {
        event.stopImmediatePropagation();
        const delta = reversing; reversing = null;
        requestLeave(() => { approvedPop = true; window.history.go(delta); });
        return;
      }
      if (!dirtyEntries().length) { index = next; return; }
      if (Number.isInteger(index) && Number.isInteger(next) && next !== index) {
        event.stopImmediatePropagation();
        reversing = next - index;
        window.history.go(-reversing);
      }
    };
    window.addEventListener("popstate", pop, true);
    return () => {
      for (const [name, fn] of Object.entries(originals)) navigator[name] = fn;
      window.removeEventListener("popstate", pop, true);
    };
  }, [navigation, requestLeave, dirtyEntries]);
  useEffect(() => {
    const unload = (event) => {
      if (!dirtyEntries().length) return;
      event.preventDefault(); event.returnValue = "";
    };
    const flush = () => { for (const entry of dirtyEntries()) entry.flush().catch(() => {}); };
    window.addEventListener("beforeunload", unload);
    window.addEventListener("pagehide", flush);
    document.addEventListener("visibilitychange", flush);
    return () => { window.removeEventListener("beforeunload", unload); window.removeEventListener("pagehide", flush); document.removeEventListener("visibilitychange", flush); };
  }, [dirtyEntries]);
  const stay = () => {
    if (busy) return;
    pending.current?.resolve(false); pending.current = null; setDialog(null); setError(null);
    priorFocus.current?.focus?.();
  };
  const submissionAvailable = (entryId) => dirtyEntries(entryId).every(entry => entry.canSubmit?.() !== false);
  const unavailableSubmission = "Submitting is not available in the current context. Save private input or stay to review it.";
  const choose = async (choice) => {
    const continuation = pending.current;
    const currentGeneration = generation.current;
    const isCurrent = () => pending.current === continuation && generation.current === currentGeneration;
    if (!continuation || busy) return;
    setBusy(true); setError(null);
    try {
      if (choice === "submit" && !submissionAvailable(continuation.entryId)) throw new Error(unavailableSubmission);
      for (const entry of dirtyEntries(continuation.entryId)) {
        if (!isCurrent()) return;
        if (choice === "save") await entry.flush();
        if (choice === "delete") await entry.discard();
        if (choice === "submit") {
          if (entry.canSubmit?.() === false) throw new Error(unavailableSubmission);
          if (await entry.submit() !== true) throw new Error("Finish the required validation or confirmation before submitting. Your input remains here.");
        }
      }
      if (!isCurrent()) return;
      if (choice === "submit" && !submissionAvailable(continuation.entryId)) throw new Error(unavailableSubmission);
      const previousBypass = bypass.current;
      // A local close cannot grant permission to leave other editors.
      if (continuation.entryId === undefined) bypass.current = true;
      try {
        const result = await continuation.action();
        if (!isCurrent()) return;
        pending.current = null; setDialog(null);
        continuation.resolve(result === undefined ? true : result);
      } finally { if (generation.current === currentGeneration) bypass.current = previousBypass; }
    } catch (failure) {
      if (isCurrent()) setError(failure?.message || "Your draft needs attention. Stay here to keep your input.");
    } finally { if (generation.current === currentGeneration) setBusy(false); }
  };
  const leaveDialogOpen = Boolean(dialog);
  const value = useMemo(() => ({ register, requestLeave, leaveDialogOpen, registerLeaveDialogContainer }),
    [register, requestLeave, leaveDialogOpen, registerLeaveDialogContainer]);
  const leaveDialog = dialog && <div className="fixed inset-0 z-[110] bg-black/60 flex items-center justify-center p-4">
      <div ref={dialogRef} role="alertdialog" aria-modal="true" aria-labelledby="leave-draft-title" aria-describedby="leave-draft-description" className="w-full max-w-lg rounded-xl bg-equine-surface text-equine-ink p-5 shadow-xl" onKeyDown={(event) => {
        if (event.key === "Escape") { event.preventDefault(); stay(); }
        if (event.key === "Tab") {
          const buttons = [...event.currentTarget.querySelectorAll("button:not(:disabled)")];
          if (!buttons.length) { event.preventDefault(); return; }
          const first = buttons[0], last = buttons[buttons.length - 1];
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
          else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
      }}>
        <h2 id="leave-draft-title" className="text-lg font-semibold">Keep Your Input</h2>
        <p id="leave-draft-description" className="mt-2 text-sm text-equine-inkMuted">{dialog.join(", ")} has input to preserve. Saving a private draft does not submit or send anything.</p>
        {error && <p role="alert" className="mt-3 text-sm text-equine-clay">{error}</p>}
        <div className="mt-4 flex flex-wrap gap-2">
          <button disabled={busy} className="btn-primary" onClick={() => choose("save")}>Save Draft</button>
          <button disabled={busy || !submissionAvailable(pending.current?.entryId)} className="btn-secondary" onClick={() => choose("submit")}>Submit Changes</button>
          <button disabled={busy} className="btn-secondary" onClick={() => choose("delete")}>Delete Draft</button>
          <button disabled={busy} className="btn-secondary" onClick={stay}>Stay</button>
        </div>
      </div>
    </div>;
  return <InputRecoveryContext.Provider value={value}>
    {children}
    {leaveDialog && (leaveDialogContainer ? createPortal(leaveDialog, leaveDialogContainer) : leaveDialog)}
  </InputRecoveryContext.Provider>;
}
