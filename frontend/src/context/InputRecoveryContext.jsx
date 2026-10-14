import React, { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { UNSAFE_NavigationContext } from "react-router-dom";
import { setRecoveryLeaveHandler } from "../lib/recoveryLifecycle";

const InputRecoveryContext = createContext(null);
export const useInputRecovery = () => useContext(InputRecoveryContext);
const previewFields = (value, prefix = "") => Object.entries(value || {}).flatMap(([key, item]) => {
  const name = `${prefix}${key}`.replace(/_/g, " ");
  if (item && typeof item === "object") return previewFields(item, `${name} · `);
  return item === null || item === "" ? [] : [`${name}: ${String(item)}`];
});

export function RecoveryStatus({ recovery, className = "" }) {
  if (!recovery) return null;
  const labels = {
    preparing: "Preparing private recovery…", ready: "Private recovery ready",
    preserving: "Preserving your changes…", device: "Preserved on this device",
    account: "Private draft saved to your account", unavailable: "Private recovery unavailable",
    error: "Changes need attention", conflict: "Private draft conflict", locked: "Private draft locked",
    completed: "Submitted work recorded", inactive: "",
  };
  if (recovery.status === "inactive") return null;
  return <div className={`text-[12px] leading-relaxed ${className}`} role="status" data-testid="private-recovery-status">
    <span>{labels[recovery.status] || "Private recovery needs attention"}</span>
    {recovery.restored && <span> · Unfinished work restored</span>}
    {recovery.error && <div className="text-equine-clay">{recovery.error}</div>}
    {(recovery.status === "conflict" || (recovery.retainedCopies && recovery.ready)) && <button type="button" className="underline mt-1" onClick={recovery.loadConflicts}>Review retained copies</button>}
    {recovery.conflicts && <div className="mt-2 space-y-3">
      <p>Choose the copy to continue editing. The other encrypted copies remain on this device; no official record changes.</p>
      {recovery.conflicts.map((copy, index) => <div key={copy.id} className="border rounded-lg p-3">
        <div className="font-semibold">{copy.label} {index + 1}</div>
        <ul className="max-h-48 overflow-auto break-words my-2">{previewFields(copy.value).map((line, i) => <li key={i}>{line}</li>)}</ul>
        <button type="button" className="btn-secondary" onClick={() => recovery.chooseConflict(copy.id)}>Continue with this copy</button>
      </div>)}
    </div>}
  </div>;
}

export function InputRecoveryProvider({ children }) {
  const navigation = useContext(UNSAFE_NavigationContext);
  const entries = useRef(new Map());
  const pending = useRef(null);
  const bypass = useRef(false);
  const [dialog, setDialog] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const dialogRef = useRef(null);
  const priorFocus = useRef(null);
  const dirtyEntries = useCallback(() => [...entries.current.values()].filter((entry) => entry.dirty()), []);
  const requestLeave = useCallback(async (action) => {
    if (bypass.current || dirtyEntries().length === 0) return action();
    if (pending.current) return Promise.resolve(false);
    const decision = new Promise((resolve, reject) => { pending.current = { action, resolve, reject }; });
    priorFocus.current = document.activeElement;
    setError(null); setDialog(dirtyEntries().map((entry) => entry.label));
    return decision;
  }, [dirtyEntries]);
  const register = useCallback((id, entry) => { entries.current.set(id, entry); return () => entries.current.delete(id); }, []);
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
        bypass.current = true;
        try { const result = originals[name].apply(navigator, args); index = window.history.state?.idx; return result; }
        finally { bypass.current = false; }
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
  const choose = async (choice) => {
    setBusy(true); setError(null);
    try {
      for (const entry of dirtyEntries()) {
        if (choice === "save") await entry.flush();
        if (choice === "delete") await entry.discard();
        if (choice === "submit" && await entry.submit() !== true) throw new Error("Finish the required validation or confirmation before submitting. Your input remains here.");
      }
      const continuation = pending.current;
      bypass.current = true;
      try {
        const result = await continuation?.action();
        pending.current = null; setDialog(null);
        continuation?.resolve(result === undefined ? true : result);
      } finally { bypass.current = false; }
    } catch (failure) {
      setError(failure?.message || "Your draft needs attention. Stay here to keep your input.");
    } finally { setBusy(false); }
  };
  const value = useMemo(() => ({ register, requestLeave }), [register, requestLeave]);
  return <InputRecoveryContext.Provider value={value}>
    {children}
    {dialog && <div className="fixed inset-0 z-[110] bg-black/60 flex items-center justify-center p-4">
      <div ref={dialogRef} role="alertdialog" aria-modal="true" aria-labelledby="leave-draft-title" aria-describedby="leave-draft-description" className="w-full max-w-lg rounded-xl bg-white text-equine-ink p-5 shadow-xl" onKeyDown={(event) => {
        if (event.key === "Escape") { event.preventDefault(); stay(); }
        if (event.key === "Tab") {
          const buttons = [...event.currentTarget.querySelectorAll("button:not(:disabled)")];
          if (!buttons.length) { event.preventDefault(); return; }
          const first = buttons[0], last = buttons[buttons.length - 1];
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
          else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
      }}>
        <h2 id="leave-draft-title" className="text-lg font-semibold">Keep your unfinished work</h2>
        <p id="leave-draft-description" className="mt-2 text-sm text-equine-inkMuted">{dialog.join(", ")} has unfinished changes. Saving a private draft does not submit or send anything.</p>
        {error && <p role="alert" className="mt-3 text-sm text-equine-clay">{error}</p>}
        <div className="mt-4 flex flex-wrap gap-2">
          <button disabled={busy} className="btn-primary" onClick={() => choose("save")}>Save draft</button>
          <button disabled={busy} className="btn-secondary" onClick={() => choose("submit")}>Submit changes</button>
          <button disabled={busy} className="btn-secondary" onClick={() => choose("delete")}>Delete draft</button>
          <button disabled={busy} className="btn-secondary" onClick={stay}>Stay</button>
        </div>
      </div>
    </div>}
  </InputRecoveryContext.Provider>;
}
