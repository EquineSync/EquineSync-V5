import React, { useEffect, useRef, useState } from "react";
import { AlertCircle, X } from "lucide-react";
import { Select } from "./onboarding/FormPrimitives";

// FF-36-R005 slice C: correct an expense with a reason. The server keeps the
// first-recorded values and every correction; this sheet only sends what changed.
export const MAX_REASON = 500;
const STALE = "This expense changed since you opened it. Reload and correct the current version.";

const asText = (value) => (value === null || value === undefined ? "" : String(value));
// A complete number, as the Add sheet accepts it; anything else (blank, "$30", "30,00") is not one.
const asNumber = (value) => (asText(value).trim() === "" ? null : (Number.isFinite(Number(value)) ? Number(value) : null));

/** Number fields whose typed text is not a complete number. Blank is left to the server's required check. */
export function badNumbers(form, fields) {
  return fields.filter((f) => f.type === "number" && asText(form[f.key]).trim() !== "" && asNumber(form[f.key]) === null);
}

/**
 * The fields that differ from the stored expense: only these are sent. A number field compares as a number
 * (25 and "25.00" are no change) and is sent as one, the way the Add sheet stores it; other fields compare as text.
 */
export function changedFields(before, form, fields) {
  const changed = {};
  for (const f of fields) {
    const typed = form[f.key];
    if (f.type === "number" && asNumber(typed) !== null) {
      if (asNumber(typed) !== asNumber(before?.[f.key])) changed[f.key] = asNumber(typed);
    } else if (asText(typed) !== asText(before?.[f.key])) changed[f.key] = typed;
  }
  return changed;
}

/** Words for a refused or unknown save. The typed correction stays on the sheet. */
export function correctionError(err) {
  const status = err?.response?.status;
  const detail = err?.response?.data?.detail;
  const said = typeof detail === "string" ? detail : (typeof detail?.message === "string" ? detail.message : null);
  if (status === 409) return { stale: true, message: STALE };
  if (status === 422) return { message: said || "This correction was not accepted. Check the fields and the reason." };
  if (status === 403 || status === 404) return { message: "You can no longer correct this expense. It may have been archived, or your access changed." };
  return { message: "The correction may not have been saved. Reload the expenses before trying again." };
}

export default function ExpenseCorrectionSheet({ record, fields, onSubmit, onClose, onReload }) {
  const before = record?.data || {};
  const [form, setForm] = useState(() => Object.fromEntries(fields.map((f) => [f.key, asText(before[f.key])])));
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const sending = useRef(false);
  const firstField = useRef(null);
  useEffect(() => { firstField.current?.focus(); }, []);

  const changed = changedFields(before, form, fields);
  const why = reason.trim();
  const ready = Object.keys(changed).length > 0 && why.length > 0 && why.length <= MAX_REASON;
  const update = (key, value) => { setForm((f) => ({ ...f, [key]: value })); setError(null); };

  const submit = async (event) => {
    event.preventDefault();
    if (!ready || sending.current) return;
    const bad = badNumbers(form, fields);
    if (bad.length) { setError({ message: `${bad[0].label} must be a complete number. Your input is retained.` }); return; }
    sending.current = true; setSaving(true); setError(null);
    try {
      await onSubmit({ data: changed, reason: why, seen_updated_at: record.updated_at });
    } catch (err) {
      setError(correctionError(err));
    } finally {
      sending.current = false; setSaving(false);
    }
  };

  const inputCls = "w-full bg-equine-soft border border-equine-field rounded-lg px-3 py-2.5 text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[15px] transition-colors";
  return (
    <div className="fixed inset-0 z-[60] flex justify-end" data-testid="expense-correct-sheet"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented && !saving) onClose();
      }}>
      <div className="absolute inset-0 bg-equine-black/70 backdrop-blur-sm" onClick={() => { if (!saving) onClose(); }} />
      <div role="dialog" aria-modal="true" aria-labelledby="expense-correct-title"
        className="relative h-full w-full max-w-md bg-equine-card border-l border-equine-hairline shadow-2xl overflow-y-auto scrollbar-luxe">
        <div className="sticky top-0 z-10 bg-equine-card/95 backdrop-blur-md border-b border-equine-hairline px-6 py-5 flex items-start justify-between gap-3">
          <div>
            <div className="label-eyebrow mb-1">Financial</div>
            <h2 id="expense-correct-title" className="font-display text-2xl text-equine-ink">Correct Expense</h2>
          </div>
          <button type="button" onClick={onClose} disabled={saving} aria-label="Close" data-testid="expense-correct-close"
            className="text-equine-inkMuted hover:text-equine-ink p-1.5 rounded-md tap-44">
            <X strokeWidth={1.6} className="w-5 h-5" />
          </button>
        </div>
        <form onSubmit={submit} className="px-6 py-6 space-y-4">
          <p className="text-sm text-equine-inkMuted">
            The first-recorded values and every correction are kept. Saving a correction marks this expense not reviewed until someone reviews it again.
          </p>
          <fieldset disabled={saving} className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            {fields.map((f, index) => {
              const wrapperCls = f.full ? "sm:col-span-2" : "";
              if (f.kind === "select") {
                const opts = [...new Set([...f.opts, form[f.key]].filter(Boolean))].map((o) => ({ v: o, l: o.replace(/_/g, " ") }));
                // No option is blank, so a blank value is never a choice: Radix Select can fire onValueChange("") on
                // its own mount, which would otherwise send the field as cleared.
                return <div key={f.key} className={wrapperCls}>
                  <Select label={f.label} value={form[f.key]} onChange={(v) => { if (v !== "") update(f.key, v); }} options={opts} testid={`expense-correct-${f.key}`} />
                </div>;
              }
              const common = { value: form[f.key], onChange: (e) => update(f.key, e.target.value), placeholder: f.placeholder,
                "data-testid": `expense-correct-${f.key}`, ref: index === 0 ? firstField : undefined };
              return <label key={f.key} className={`block ${wrapperCls}`}>
                <div className="label-eyebrow mb-1.5">{f.label}</div>
                {f.kind === "textarea"
                  ? <textarea rows={f.rows || 3} {...common} className={`${inputCls} resize-y`} />
                  : <input type={f.type === "number" ? "text" : f.type || "text"} inputMode={f.type === "number" ? "decimal" : undefined} {...common} className={`${inputCls} min-h-[44px]`} />}
              </label>;
            })}
            <label className="block sm:col-span-2">
              <div className="label-eyebrow mb-1.5">Why are you correcting this?</div>
              <textarea rows={3} value={reason} maxLength={MAX_REASON} onChange={(e) => { setReason(e.target.value); setError(null); }}
                data-testid="expense-correct-reason" aria-describedby="expense-correct-reason-count" className={`${inputCls} resize-y`} />
              <div id="expense-correct-reason-count" className="text-sm text-equine-inkMuted mt-1">{reason.length}/{MAX_REASON} · required</div>
            </label>
          </fieldset>
          {error && (
            <div role="alert" data-testid="expense-correct-error"
              className="flex items-start gap-2.5 px-3.5 py-2.5 rounded-lg bg-equine-clay/10 border border-equine-clay/30 text-equine-ink text-sm leading-relaxed">
              <AlertCircle strokeWidth={1.6} className="w-4 h-4 mt-px shrink-0 text-equine-clay" />
              <span className="flex-1">{error.message}</span>
              {error.stale && <button type="button" onClick={onReload} className="btn-secondary text-sm py-1 px-3" data-testid="expense-correct-reload">Reload</button>}
            </div>
          )}
          <div className="sticky bottom-0 -mx-6 px-6 pt-3 pb-1 mt-4 bg-equine-card/95 backdrop-blur-md border-t border-equine-hairline flex items-center justify-end gap-2">
            <button type="button" onClick={onClose} disabled={saving} className="btn-secondary tap-44" data-testid="expense-correct-cancel">Cancel</button>
            <button type="submit" disabled={!ready || saving} className="btn-primary tap-44 disabled:opacity-60" data-testid="expense-correct-submit">
              {saving ? "Saving…" : "Save Correction"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
