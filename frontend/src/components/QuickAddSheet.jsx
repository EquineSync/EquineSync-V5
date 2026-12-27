import React, { useState, useEffect, useRef, useCallback, useId } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { X, AlertCircle } from "lucide-react";
import { toast } from "sonner";
import { enqueue as enqueueWrite } from "../lib/writeQueue";
import { api } from "../lib/api";
import { Select } from "./onboarding/FormPrimitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { quickAddRecoveryAdapter } from "../lib/recoveryAdapters";
import { browserOffline } from "../lib/saveOutcome";

// A queued save (an incident report) is either sent now or waits on this device for the connection.
const QUEUED_ONLINE = "Saved. Sending now.";
const QUEUED_OFFLINE = "Saved on this device. It will be sent when the connection returns.";

/**
 * Shallow-equal for primitive object comparisons — used to gate the
 * "reset form to initial" effect so that parent re-renders that produce
 * a new object literal but the same VALUES don't blow away in-progress edits.
 */
const EMPTY_INITIAL_VALUES = {};
const shallowEqual = (a, b) => {
  if (a === b) return true;
  if (!a || !b) return false;
  const ak = Object.keys(a), bk = Object.keys(b);
  if (ak.length !== bk.length) return false;
  for (const k of ak) if (a[k] !== b[k]) return false;
  return true;
};

/**
 * QuickAddSheet — calm right-side modal for "Add X" flows.
 *
 * Registered forms use protected private recovery. Unregistered forms show
 * recovery unavailable and keep their current in-memory edits. Legacy
 * endpoint-only sessionStorage copies are neither imported nor deleted.
 *
 * Props:
 *   open / onClose / title / eyebrow
 *   fields          [{ key, label, type?, kind?, opts?, required?, placeholder?, full?, rows? }]
 *   endpoint        POST endpoint (e.g. "/owners")
 *   initialValues?  object merged BEFORE any restored draft. Use for smart defaults.
 *   transform?      (form) => payload remap before POST
 *   onCreated(doc)  called after successful POST
 *   queueKind?      WS-D4: when set, the POST goes through lib/writeQueue (unsent state shown, retried,
 *                   idempotent on client_write_id); onCreated receives null and the item id
 *   submitLabel?    default "Add"
 *   testidPrefix?   default derived from endpoint
 */
export default function QuickAddSheet(props) {
  return <QuickAddEditor key={props.endpoint} {...props} />;
}

function QuickAddEditor({
  open,
  onClose,
  title,
  eyebrow,
  fields,
  endpoint,
  initialValues = EMPTY_INITIAL_VALUES,
  transform,
  onCreated,
  queueKind,
  queueMeta,
  renderWarnings,
  submissionBlockReason,
  renderTop,
  submitLabel = "Add",
  testidPrefix,
  returnFocusRef,
}) {
  const [form, setForm] = useState(() => ({ ...(initialValues || {}) }));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const [submission, setSubmission] = useState(null);
  const [edited, setEdited] = useState(false);
  const attemptGate=useRef(false);
  const scope=useOperationalContext(()=>{setForm({});setSubmission(null);setEdited(false);setSaving(false);onClose?.();});
  const adapter=quickAddRecoveryAdapter(endpoint);
  const formRef = useRef(null);
  const closeRef = useRef(null);
  const panelRef = useRef(null);
  const opener = useRef(null);
  const errorId = useId();
  // Track the last "applied" initialValues by VALUE not by reference so
  // a parent that re-allocates the object literal every render doesn't
  // wipe in-progress user input.
  const appliedInitialRef = useRef(null);
  // Timestamp of last open — used to guard against Radix Select firing
  // onValueChange("") on its own mount, which would otherwise wipe the
  // smart-default we just set.
  const openedAtRef = useRef(0);
  const recovery = useProtectedDraft({
    adapter, enabled: open && !scope.locked, value: { form, submission }, dirty: edited, label: title || "New record",
    onRestore: (saved) => { setForm(saved.form || {}); setSubmission(saved.submission || null); setEdited(true); },
    onLock: () => { setForm({}); setSubmission(null); setEdited(false); onClose?.(); },
    onSubmit: () => submit(), onDiscard: () => { setForm({ ...(initialValues || {}) }); setSubmission(null); },
  });
  const close = () => { if (!saving) recovery.guardLocalLeave(() => onClose?.()); };
  const persistDraft = recovery.update;
  const { registerLeaveDialogContainer } = recovery;
  const attachLeaveDialogContainer = useCallback((container) => {
    if (container) return registerLeaveDialogContainer?.(container);
    return undefined;
  }, [registerLeaveDialogContainer]);

  // Reset + smart-default + draft-restore on open (or when initial values change in *value*).
  useEffect(() => {
    if (!open) {
      appliedInitialRef.current = null;
      setEdited(false);
      setError(null);
      return undefined;
    }
    // Skip if these initialValues (by value) were already applied during this open cycle.
    if (appliedInitialRef.current && (edited || shallowEqual(appliedInitialRef.current, initialValues))) return undefined;
    appliedInitialRef.current = initialValues || {};
    openedAtRef.current = Date.now();

    // Legacy endpoint-only drafts have no trustworthy author/barn identity.
    // Leave those copies untouched; never silently import or overwrite them.
    const initial = { ...(initialValues || {}) };
    setForm(initial);
    setSubmission(null);
    setError(null);

    return undefined;
  }, [open, endpoint, initialValues, edited]);

  const prefix = testidPrefix || `${endpoint.replace(/^\//, "").replace(/[^a-z]+/gi, "-")}-add`;

  const update = useCallback((key, val) => {
    // Defensive guard: Radix Select can fire onValueChange("") during its
    // own mount even when given a non-empty controlled value. Within the
    // first 600ms of opening, ignore empty-string updates that would
    // clobber a smart-default we deliberately set.
    if (
      val === ""
      && Date.now() - openedAtRef.current < 600
      && appliedInitialRef.current
      && appliedInitialRef.current[key] !== undefined
      && appliedInitialRef.current[key] !== ""
    ) {
      return;
    }
    setEdited(true);
    setForm((s) => { const next = { ...s, [key]: val }; persistDraft({ form: next, submission }).catch(() => {}); return next; });
    if (error) setError(null);
  }, [error, persistDraft, submission]);

  const finish = async (result,current) => {
    await recovery.complete();
    if(!current())return false;
    setSubmission(null);setForm({ ...(initialValues || {}) });setEdited(false);
    toast.success("Added");onCreated?.(result);onClose?.();return true;
  };
  const check = async () => {
    if(attemptGate.current || scope.locked || !submission?.request_id)return false;
    attemptGate.current=true;setSaving(true);setError(null);const current=scope.capture();
    try {
      const r=await api.get(`/quick-add-receipts/${adapter}/${submission.request_id}`,scope.requestConfig);
      if(!current())return false;
      if(r.data?.state!=="completed" || r.data?.request_id!==submission.request_id || r.data?.adapter!==adapter || !r.data?.result?.id)throw new Error("This action still needs confirmation. Your input remains held.");
      return await finish(r.data.result,current);
    }catch(e){if(current())setError(e?.response?.data?.detail?.message || e?.message || "The action is not yet confirmed.");return false;}
    finally{if(current()){attemptGate.current=false;setSaving(false);}}
  };
  const blocked = submissionBlockReason?.(form);
  const submit = async (e) => {
    e?.preventDefault();
    if (blocked) return false;
    if (attemptGate.current || scope.locked || !recovery.ready || saving || submission?.state === "unknown") { setError("This submission needs reconciliation before another attempt. Your input is retained."); return false; }
    for (const f of fields) {
      if (f.required && (form[f.key] === undefined || form[f.key] === "")) {
        setError(`${f.label} is required`);
        return false;
      }
    }
    for (const f of fields) {
      const raw = form[f.key];
      if (f.type === "number" && typeof f.parseNumber === "function") {
        try { f.parseNumber(raw); }
        catch (error) {
          setError({ field: f.key, message: error.message || `${f.label} must be a complete number. Your input is retained.` });
          return false;
        }
      } else if (f.type === "number" && raw !== undefined && raw !== "" && (String(raw).trim() === "" || !Number.isFinite(Number(raw)))) {
        setError({ field: f.key, message: `${f.label} must be a complete number. Your input is retained.` });
        return false;
      }
    }
    attemptGate.current=true;const current=scope.capture();
    setSaving(true);
    setError(null);
    let acknowledged = false;
    let submitted = false;
    try {
      let payload = { ...form };
      fields.forEach((f) => {
        if (f.type === "number" && typeof f.parseNumber === "function") {
          payload[f.key] = f.parseNumber(payload[f.key]);
        } else if (f.type === "number" && payload[f.key] !== undefined && payload[f.key] !== "") {
          payload[f.key] = Number(payload[f.key]);
        }
      });
      if (typeof transform === "function") payload = transform(payload);
      if (queueKind) {
        const id = await enqueueWrite(queueKind, { path: endpoint, body: payload, meta: { ...(queueMeta || {}), horse_id: payload.horse_id || null } });
        acknowledged = true;
        if(!current())return false;
        await recovery.complete();
        if(!current())return false;
        setForm({ ...(initialValues || {}) }); setEdited(false);
        // FF-39-R004: the queue starts sending at once when connected (lib/writeQueue.js), so only offline does it wait.
        toast.success(browserOffline() ? QUEUED_OFFLINE : QUEUED_ONLINE);
        onCreated?.(null, id);
        onClose?.();
        return true;
      }
      if(!adapter)throw new Error("This editor has no registered action. Keep your input while support reviews it.");
      const attempt = { state: "unknown", request_id: globalThis.crypto?.randomUUID?.() || `quick-${Date.now()}-${Math.random().toString(36).slice(2)}`, started_at: new Date().toISOString() };
      setSubmission(attempt);
      await recovery.preserve({ form, submission: attempt });
      if(!current())return false;
      submitted = true;
      const r = await api.post(endpoint, payload, {...scope.requestConfig,headers:{"X-Editor-Request-ID":attempt.request_id}});
      if(!current())return false;
      if(!r.data?.id)throw new Error("The server did not return a complete record acknowledgement.");
      acknowledged = true;
      return await finish(r.data,current);
    } catch (err) {
      if(!current())return false;
      if (acknowledged) { setError("The record was accepted. Refresh this list; do not submit the same record again."); return true; }
      // Post-claim HTTP errors can follow effects. Keep the exact attempt held
      // unless the server marks a clean refusal (no receipt is held).
      const detail = err?.response?.data?.detail;
      const rejected = submitted && err?.response?.data?.code === "quick_add_rejected";
      if (!submitted) setSubmission(null);
      else if(rejected && await recovery.preserve({form,submission:null}).then(()=>true,()=>false)){if(current())setSubmission(null);}
      if(!current())return false;
      // No durability claim is inferred from a failed domain request.
      setError(
        detail?.message || (typeof detail === "string" ? detail : null)
        || (rejected && Array.isArray(detail) ? detail.map((d) => d?.msg).filter(Boolean).join(" ") : null)
        || (rejected ? "This action was not accepted. Review the form; your input is retained." : null)
        || (!submitted ? err?.message : null)
        || "The submission outcome is uncertain. Your input remains here; reconcile the record before trying again.",
      );
      return false;
    } finally {
      if(current()){attemptGate.current=false;setSaving(false);}
    }
  };

  if (!open) return null;

  return (
    <Dialog.Root open={open}>
      <Dialog.Portal>
        <div className="fixed inset-0 z-[60] flex justify-end">
          <Dialog.Overlay
            className="absolute inset-0 bg-equine-black/70 backdrop-blur-sm animate-in fade-in-0 duration-200"
            data-testid={`${prefix}-backdrop`}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => {
              if (!panelRef.current?.contains(document.activeElement)) closeRef.current?.focus();
              close();
            }}
          />
          <Dialog.Content
            ref={panelRef}
            className="relative h-full w-full max-w-md bg-equine-card border-l border-equine-hairline shadow-2xl overflow-y-auto scrollbar-luxe animate-in slide-in-from-right-4 duration-300"
            data-testid={`${prefix}-sheet`}
            aria-modal={recovery.leaveDialogOpen ? undefined : true}
            aria-describedby={undefined}
            onInteractOutside={(event) => event.preventDefault()}
            onEscapeKeyDown={(event) => {
              event.preventDefault();
              if (!recovery.leaveDialogOpen) close();
            }}
            onOpenAutoFocus={(event) => {
              event.preventDefault();
              opener.current = returnFocusRef?.current || document.activeElement;
              const firstField = formRef.current?.querySelector(
                'input:not([type="hidden"]):not(:disabled), textarea:not(:disabled), button[role="combobox"]:not(:disabled)',
              );
              (firstField || closeRef.current)?.focus();
            }}
            onCloseAutoFocus={(event) => {
              event.preventDefault();
              if (opener.current?.isConnected) opener.current.focus();
            }}
          >
            <div className="sticky top-0 z-10 bg-equine-card/95 backdrop-blur-md border-b border-equine-hairline px-6 py-5 flex items-start justify-between gap-3">
              <div>
                {eyebrow && <div className="label-eyebrow mb-1">{eyebrow}</div>}
                <Dialog.Title className="font-display text-2xl text-equine-ivory">{title}</Dialog.Title>
              </div>
              <button
                type="button"
                ref={closeRef}
                onClick={close}
                data-testid={`${prefix}-close`}
                className="text-equine-inkMuted hover:text-equine-ivory p-1.5 rounded-md hover:bg-white/[0.05] transition-colors tap-44"
                aria-label="Close"
              >
                <X strokeWidth={1.6} className="w-5 h-5" />
              </button>
            </div>

            <RecoveryStatus recovery={recovery} className="px-5 py-2" />
            <form onSubmit={submit} ref={formRef} className="px-6 py-6 space-y-4">
              <fieldset disabled={saving || scope.locked || !recovery.ready || Boolean(submission)}>
              {/* Optional content rendered above the form fields (e.g. soft
                  usage indicators surfaced inside the create flow). */}
              {/* fill(values) merges reviewed values into the form, as the person's own edit (they still save). */}
              {typeof renderTop === "function" && renderTop(form, { prefix, fill: values => { setForm(f => ({ ...f, ...values })); setEdited(true); } })}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                {fields.map((f) => {
                  // G1 WS-E: a field may depend on the rest of the form (incident facts by type).
                  if (typeof f.showWhen === "function" && !f.showWhen(form)) return null;
                  const wrapperCls = f.full ? "sm:col-span-2" : "";
                  if (f.kind === "select") {
                    const opts = f.opts
                      .map((o) => (typeof o === "string" ? { v: o, l: o.replace(/_/g, " ") } : o))
                      .filter((o) => o.v !== "" && o.v !== undefined && o.v !== null);
                    return (
                      <div key={f.key} className={wrapperCls}>
                        <Select
                          label={f.label}
                          value={form[f.key] ?? ""}
                          onChange={(v) => update(f.key, v)}
                          options={opts}
                          testid={`${prefix}-${f.key}`}
                        contentClassName="z-[70]"
                        />
                      </div>
                    );
                  }
                  if (f.kind === "textarea") {
                    return (
                      <label key={f.key} className={`block ${wrapperCls}`}>
                        <div className="label-eyebrow mb-1.5">{f.label}</div>
                        <textarea
                          rows={f.rows || 3}
                          value={form[f.key] ?? ""}
                          placeholder={f.placeholder}
                          onChange={(e) => update(f.key, e.target.value)}
                          data-testid={`${prefix}-${f.key}`}
                          className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[15px] transition-colors resize-y"
                        />
                      </label>
                    );
                  }
                  return (
                    <div key={f.key} className={wrapperCls}>
                      <label className="block">
                        <div className="label-eyebrow mb-1.5">{f.label}</div>
                        <input
                          type={f.type === "number" ? "text" : f.type || "text"}
                          inputMode={f.type === "number" ? "decimal" : undefined}
                          aria-invalid={error?.field === f.key ? true : undefined}
                          aria-describedby={error?.field === f.key ? errorId : undefined}
                          value={form[f.key] ?? ""}
                          onChange={(e) => update(f.key, e.target.value)}
                          placeholder={f.placeholder}
                          data-testid={`${prefix}-${f.key}`}
                          className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[15px] transition-colors min-h-[44px]"
                        />
                      </label>
                    </div>
                  );
                })}
              </div>

              </fieldset>
              <div role="alert">
                {error && (
                  <div
                    id={errorId}
                    data-testid={`${prefix}-error`}
                    className="flex items-start gap-2.5 px-3.5 py-2.5 rounded-lg bg-equine-amber/10 border border-equine-amber/25 text-equine-ink text-sm leading-relaxed"
                  >
                    <AlertCircle strokeWidth={1.6} className="w-4 h-4 mt-px shrink-0" />
                    <span>{typeof error === "string" ? error : error.message}</span>
                  </div>
                )}
              </div>

              {/* Soft, informational notes computed from the current form
                  state. Used for scheduling-conflict awareness — never
                  blocking, always supportive in tone. */}
              {typeof renderWarnings === "function" && renderWarnings(form, {
                prefix,
              })}

              {blocked && !submission && <p role="status" className="text-sm text-equine-inkMuted">{blocked}</p>}
              {submission?.state === "unknown" && <button type="button" className="btn-secondary" disabled={saving || scope.locked || !submission.request_id} onClick={check}>Check saved action</button>}
              <div className="sticky bottom-0 -mx-6 px-6 pt-3 pb-1 mt-4 bg-equine-card/95 backdrop-blur-md border-t border-equine-hairline flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={close}
                  data-testid={`${prefix}-cancel`}
                  className="btn-secondary tap-44"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={Boolean(blocked) || scope.locked || !recovery.ready || saving || submission?.state === "unknown"}
                  data-testid={`${prefix}-submit`}
                  className="btn-primary tap-44"
                >
                  {saving ? "Saving…" : submitLabel}
                </button>
              </div>
            </form>
            {/* Keep deferred draft confirmation inside the modal focus boundary. */}
            <div ref={attachLeaveDialogContainer} />
          </Dialog.Content>
        </div>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

// Legacy endpoint-only drafts are intentionally left untouched.
