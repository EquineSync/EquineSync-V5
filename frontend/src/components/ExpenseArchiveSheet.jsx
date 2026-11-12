import React, { useEffect, useRef, useState } from "react";
import { AlertCircle, X } from "lucide-react";
import { MAX_REASON } from "./ExpenseCorrectionSheet";

// FF-36-R005 slice D. Founder, 12 Nov 2026 (item 3f): "Explanation for removing an expense is optional, but it is
// recommended to support transparency principal". So this one step asks for a reason, says it is recommended and why,
// and archives with or without one. It is the confirmation too: one Archive button and a Cancel, nothing more.
const inputCls = "w-full bg-equine-soft border border-equine-field rounded-lg px-3 py-2.5 text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[14px] transition-colors";

function archiveError(err) {
  const status = err?.response?.status;
  const detail = err?.response?.data?.detail;
  if (status === 422) return typeof detail === "string" ? detail : `Keep the reason to ${MAX_REASON} characters.`;
  if (status === 403 || status === 404) return "This expense can no longer be archived here. It may already be archived, or your access changed.";
  return "The expense may not have been archived. Reload before trying again.";
}

export default function ExpenseArchiveSheet({ record, onSubmit, onClose }) {
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const field = useRef(null);
  const sending = useRef(false);

  useEffect(() => { field.current?.focus(); }, []);

  const submit = async (e) => {
    e.preventDefault();
    if (sending.current) return;
    sending.current = true;
    setSaving(true);
    setError(null);
    try {
      await onSubmit(reason.trim());
    } catch (err) {
      setError(archiveError(err));
    } finally {
      sending.current = false;
      setSaving(false);
    }
  };

  const data = record?.data || {};
  return (
    <div className="fixed inset-0 z-[60] flex justify-end" data-testid="expense-archive-sheet"
      onKeyDown={(e) => { if (e.key === "Escape" && !saving) onClose(); }}>
      <div className="absolute inset-0 bg-equine-black/70 backdrop-blur-sm" onClick={() => { if (!saving) onClose(); }} />
      <div role="dialog" aria-modal="true" aria-labelledby="expense-archive-title"
        className="relative h-full w-full max-w-md bg-equine-card border-l border-equine-hairline shadow-2xl overflow-y-auto scrollbar-luxe">
        <div className="sticky top-0 z-10 bg-equine-card/95 backdrop-blur-md border-b border-equine-hairline px-6 py-5 flex items-start justify-between gap-3">
          <div>
            <div className="label-eyebrow mb-1">Financial</div>
            <h2 id="expense-archive-title" className="font-display text-2xl text-equine-ink">Archive expense</h2>
          </div>
          <button type="button" onClick={onClose} disabled={saving} aria-label="Close" data-testid="expense-archive-close"
            className="text-equine-inkMuted hover:text-equine-ink p-1.5 rounded-md tap-44">
            <X strokeWidth={1.6} className="w-5 h-5" />
          </button>
        </div>
        <form onSubmit={submit} className="px-6 py-6 space-y-4">
          <p className="text-[13px] text-equine-ink" data-testid="expense-archive-subject">
            {[data.vendor, data.category, data.spent_at].filter(Boolean).join(" · ") || "This expense"}
          </p>
          <p className="text-[12.5px] text-equine-inkMuted">
            Archiving takes this expense off the list, the financial report and the accounting export.
          </p>
          <label className="block">
            <div className="label-eyebrow mb-1.5">Why are you archiving it? (optional)</div>
            <textarea ref={field} rows={3} value={reason} maxLength={MAX_REASON} disabled={saving}
              onChange={(e) => { setReason(e.target.value); setError(null); }}
              data-testid="expense-archive-reason" aria-describedby="expense-archive-reason-hint"
              className={`${inputCls} resize-y`} />
            <div id="expense-archive-reason-hint" className="text-[12px] text-equine-inkMuted mt-1" data-testid="expense-archive-reason-hint">
              Recommended: a reason keeps the barn's records transparent. It is kept with the expense. {reason.length}/{MAX_REASON}
            </div>
          </label>
          {error && (
            <div role="alert" data-testid="expense-archive-error"
              className="flex items-start gap-2.5 px-3.5 py-2.5 rounded-lg bg-equine-clay/10 border border-equine-clay/30 text-equine-ink text-[12.5px] leading-relaxed">
              <AlertCircle strokeWidth={1.6} className="w-4 h-4 mt-px shrink-0 text-equine-clay" />
              <span className="flex-1">{error}</span>
            </div>
          )}
          <div className="sticky bottom-0 -mx-6 px-6 pt-3 pb-1 mt-4 bg-equine-card/95 backdrop-blur-md border-t border-equine-hairline flex items-center justify-end gap-2">
            <button type="button" onClick={onClose} disabled={saving} className="btn-secondary tap-44" data-testid="expense-archive-cancel">Cancel</button>
            <button type="submit" disabled={saving} className="btn-primary tap-44 disabled:opacity-60" data-testid="expense-archive-submit">
              {saving ? "Archiving…" : "Archive"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
