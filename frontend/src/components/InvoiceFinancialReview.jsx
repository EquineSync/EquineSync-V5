import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import useFinanceEditor from "../hooks/useFinanceEditor";
import FinanceRecovery from "./FinanceRecovery";
import InvoiceFinancialEvidence from "./InvoiceFinancialEvidence";

// FF-34-R001: no type is preselected; the reviewer chooses one, then sees its effect before confirming.
const emptyAdjustment = { kind: "", payment_method: "", received_date: "", amount_cents: "", reason: "", evidence_reference: "", related_entry_id: "", credit_note_id: "", legacy_entries: [] };
const emptyDisclosure = { invoice_id: "", recipient_id: "", source_reference: "", reason: "", effective_through: "" };
const amount = value => Number.isSafeInteger(value) ? (value / 100).toFixed(2) : "Needs review";

const paymentMethods = { cash: "Cash", check: "Check", external: "Externally received payment" };
const adjustmentTypes = [
  ["external_payment", "Payment received outside EquineSync"], ["credit", "Credit"], ["external_refund", "Refund paid outside EquineSync"],
  ["processor_refund", "Refund to the original payment method"], ["payment_returned", "Payment returned unpaid"],
  ["returned_fee", "Returned-payment fee"], ["returned_fee_payment", "Returned-payment fee paid"], ["waive_returned_fee", "Waive the returned-payment fee"],
  ["discount", "Discount"], ["reversal", "Reverse an entry recorded in error"],
];
// FF-34-R001 slice B: listed so the choice is explicit, refused until FF-34-R002 (a second approver).
const awaitingSecondApprover = [["waiver", "Waiver"], ["write_off", "Write-off"]];
const refundKinds = ["external_refund", "processor_refund", "payment_returned"];
// Entries a reversal may undo: recorded here from reviewed evidence, not processor-confirmed, not a
// reversal, not already reversed. The API also refuses one another entry still relies on.
const reversible = entries => {
  const reversed = new Set(entries.filter(e => e.kind === "reversal").map(e => e.related_entry_id));
  return entries.filter(e => e.kind !== "reversal" && !e.kind.startsWith("processor_") && e.payment_basis !== "verified_processor_terminal_event" && !reversed.has(e.id) && !(e.kind === "credit" && e.credit_note_id));
};
// FU-FIN-03: a returned-payment fee names the return it was charged for. Returns it may name: recorded
// here, not reversed, and with no fee standing against them yet. The API checks the same.
const openReturns = entries => {
  const reversed = new Set(entries.filter(e => e.kind === "reversal").map(e => e.related_entry_id));
  const charged = new Set(entries.filter(e => e.kind === "returned_fee" && e.links_return && !reversed.has(e.id)).map(e => e.related_entry_id));
  return entries.filter(e => e.kind === "payment_returned" && !reversed.has(e.id) && !charged.has(e.id));
};
const exactCents = value => /^\d+$/.test(value || "") && Number.isSafeInteger(Number(value)) && Number(value) > 0;
// The inputs a preview depends on: a changed one makes the shown effect stale.
const previewKey = form => JSON.stringify([form.kind, form.amount_cents, form.related_entry_id || null, form.credit_note_id || null,
  form.kind === "external_payment" ? form.evidence_reference.trim() : null]);
const validReceivedDate = value => /^\d{4}-\d{2}-\d{2}$/.test(value || "") && !Number.isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;

export default function InvoiceFinancialReview({ invoice, onChanged, reviewRequest = 0 }) {
  const paymentMethod = useRef(null);
  const [form, setForm] = useState(emptyAdjustment), [confirmed, setConfirmed] = useState(false), [ledger, setLedger] = useState(null), [refundPreview, setRefundPreview] = useState(null);
  const [effect, setEffect] = useState(null), [previewEpoch, setPreviewEpoch] = useState(0), focusPayment = useRef(false), handledReview = useRef(0);
  // The historical reconciliation has its own confirmation: it is not an adjustment and has no preview.
  const [legacyConfirmed, setLegacyConfirmed] = useState(false);
  const editor = useFinanceEditor({ adapter: "financial_reconciliation", subjectId: invoice.id, recordId: invoice.id,
    label: "Invoice allocation review", form, setForm, emptyForm: emptyAdjustment,
    // A restore (saved input, a rejection, or reviewed current values) re-reads the effect even when
    // the inputs are unchanged: the invoice may have changed, which is what the preview token binds.
    onRestore: () => { setConfirmed(false); setLegacyConfirmed(false); setRefundPreview(null); setEffect(null); setPreviewEpoch(n => n + 1); },
    onLock: () => { setConfirmed(false); setLegacyConfirmed(false); setLedger(null); setRefundPreview(null); setEffect(null); setPreviewEpoch(n => n + 1); },
    onSuccess: async () => { setConfirmed(false); setLegacyConfirmed(false); setRefundPreview(null); setEffect(null); setPreviewEpoch(n => n + 1); await load(); await onChanged?.(); },
  });
  // "Record payment" is itself the choice of a payment: it opens this form with that type chosen.
  useEffect(() => {
    if (!reviewRequest || editor.disabled || handledReview.current === reviewRequest) return;
    handledReview.current = reviewRequest;  // once per click, not again after each completed action
    focusPayment.current = true; setForm(value => value.kind ? value : { ...value, kind: "external_payment" });
  }, [reviewRequest, editor.disabled]);
  useEffect(() => { if (focusPayment.current && paymentMethod.current) { focusPayment.current = false; paymentMethod.current.focus(); } });
  const { capture, requestConfig } = editor;
  // FF-34-R001: the effect of the chosen adjustment, read from the API before it can be confirmed.
  const key = previewKey(form);
  const feeReturns = openReturns(ledger?.entries || []);
  const needsEntry = refundKinds.includes(form.kind) || form.kind === "reversal" || (form.kind === "returned_fee" && feeReturns.length > 0);
  const previewable = form.kind && form.kind !== "processor_refund" && exactCents(form.amount_cents) && (!needsEntry || form.related_entry_id);
  useEffect(() => {
    if (!previewable) return undefined;
    let live = true; const current = capture();
    api.get(`/invoices/${invoice.id}/financial-adjustment-preview`, { ...requestConfig, params: { kind: form.kind, amount_cents: form.amount_cents,
      related_entry_id: form.related_entry_id || undefined, credit_note_id: form.credit_note_id || undefined,
      evidence_reference: form.kind === "external_payment" ? form.evidence_reference || undefined : undefined } })
      .then(({ data }) => { if (live && current()) setEffect(data?.after && data?.before ? { key, data } : { key, error: "The effect of this adjustment is unavailable." }); })
      .catch(error => { if (live && current()) setEffect({ key, error: typeof error?.response?.data?.detail === "string" ? error.response.data.detail : "The effect of this adjustment is unavailable." }); });
    return () => { live = false; };
  }, [key, previewable, previewEpoch, invoice.id, capture, requestConfig]); // eslint-disable-line react-hooks/exhaustive-deps
  const shownEffect = previewable && effect?.key === key ? effect : null;
  const reviewed = form.kind === "processor_refund" ? Boolean(refundPreview) : Boolean(shownEffect?.data);
  const load = useCallback(async () => { const current = capture(); try { const { data } = await api.get(`/invoices/${invoice.id}/financial-ledger`, requestConfig); if (current()) setLedger(data); } catch { if (current()) setLedger(null); } }, [invoice.id, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  // A credit note belongs to a credit only: choosing another type drops it.
  const change = key => event => { setConfirmed(false); setRefundPreview(null); setForm(value => ({ ...value, [key]: event.target.value, ...(key === "kind" && event.target.value !== "credit" ? { credit_note_id: "" } : {}), ...(key === "kind" ? { related_entry_id: "" } : {}), ...(key === "kind" && (event.target.value === "reversal" || value.kind === "reversal") ? { amount_cents: "" } : {}) })); };
  const submit = async event => { event.preventDefault(); if (!form.kind) { editor.setError("Choose the adjustment type."); return; } if (!confirmed || !exactCents(form.amount_cents)) { editor.setError("Review and confirm an exact positive amount in cents."); return; } if (form.kind !== "processor_refund" && !shownEffect?.data) { editor.setError("Review this adjustment's effect before confirming."); return; } if (form.kind === "external_payment" && (!paymentMethods[form.payment_method] || !validReceivedDate(form.received_date))) { editor.setError("Choose how this payment was received and its actual received date."); return; } if (form.kind === "processor_refund") { if (!refundPreview || refundPreview.payment_entry_id !== form.related_entry_id || refundPreview.payer_refund_cents !== Number(form.amount_cents)) { editor.setError("Preview the exact processor refund before confirming."); return; } await editor.execute("processor_refund", { target_id: invoice.id, payload: { request_id: "replaced-by-command", payment_entry_id: form.related_entry_id, amount_cents: Number(form.amount_cents), reason: form.reason, confirmed: true } }); return; } await editor.execute("adjust", { target_id: invoice.id, payload: { ...Object.fromEntries(Object.entries(form).filter(([key]) => key !== "legacy_entries" && (form.kind === "external_payment" || !["payment_method", "received_date"].includes(key)))), amount_cents: Number(form.amount_cents), related_entry_id: form.related_entry_id || null, credit_note_id: form.credit_note_id || null, preview_token: shownEffect.data.preview_token, request_id: "replaced-by-command", confirmed: true } }); };
  if (editor.locked) return <p>Financial review is locked. Reopen after signing in.</p>;
  return <section className="border rounded p-4 mt-4">
    <h3>Payments, credits and reconciliation</h3>
    <p>Record reviewed external evidence. External adjustments record evidence. A separately previewed processor refund returns money to the original payment method.</p>
    {ledger && <><p>Issued: {amount(ledger.projection.issued_amount_cents)} {ledger.projection.currency} · Remaining service amount: {amount(ledger.projection.remaining_service_amount_cents)} · Returned-payment fee due: {amount(ledger.projection.returned_payment_fee_due_cents || 0)}</p>{ledger.projection.collection_hold && <p role="note">{ledger.projection.collection_hold}</p>}<ul>{ledger.entries.map(entry => <li key={entry.id}>{entry.kind.replaceAll("_", " ")} · {amount(entry.amount_cents)} {entry.currency} · {entry.evidence_reference}{entry.kind === "external_payment" && <><p>Recorded outside EquineSync — {entry.payment_basis === "issuer_reviewed_external_evidence" ? "issuer-reviewed evidence" : entry.payment_basis === "issuer_reviewed_historical_evidence" ? "issuer-reviewed historical evidence" : "evidence classification unavailable"}. This is not provider-confirmed settlement.</p><p>Method: {paymentMethods[entry.payment_method] || "Not recorded"} · Date received: {entry.received_date || "Not recorded"} · Recorded at: {entry.recorded_at || "Not recorded"} · Recorded by: {entry.recorded_by_name || "Name unavailable"}</p></>}</li>)}</ul></>}
    {invoice.financial_command?.kind === "processor_refund" && <button disabled={editor.disabled} onClick={async()=>{const current=capture();try{await api.get(`/invoices/${invoice.id}/legacy-processor-refund-receipt`,requestConfig);if(current()){await load();await onChanged?.();}}catch(error){if(current())editor.setError(typeof error?.response?.data?.detail === "string"?error.response.data.detail:"The saved processor refund is still unconfirmed.");}}}>Check saved processor refund</button>}
    <FinanceRecovery editor={editor} />
    <form onSubmit={submit}><fieldset disabled={editor.disabled} className="grid gap-2 my-3">
      <label>Adjustment type<select value={form.kind} onChange={change("kind")} required><option value="">Choose the adjustment type</option>{adjustmentTypes.map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}{awaitingSecondApprover.map(([kind, label]) => <option key={kind} value={kind} disabled>{label} (needs a second approver; not available yet)</option>)}</select></label>
      {form.kind === "external_payment" && <><label>Payment method<select ref={paymentMethod} value={form.payment_method || ""} onChange={change("payment_method")} required><option value="">Choose how payment was received</option>{Object.entries(paymentMethods).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label><label>Date received<input type="date" value={form.received_date || ""} onChange={change("received_date")} required /></label><p>Record the actual receipt date from your evidence. EquineSync records the entry time separately.</p></>}
      {form.kind === "reversal" && <label>Entry to reverse<select value={form.related_entry_id} onChange={event => { const target = (ledger?.entries || []).find(e => e.id === event.target.value); setConfirmed(false); setForm(value => ({ ...value, related_entry_id: event.target.value, amount_cents: target ? String(target.amount_cents) : "" })); }} required><option value="">Choose the entry recorded in error</option>{reversible(ledger?.entries || []).map(entry => <option key={entry.id} value={entry.id}>{(adjustmentTypes.find(([k]) => k === entry.kind) || [entry.kind, entry.kind.replaceAll("_", " ")])[1]} · {amount(entry.amount_cents)} · {entry.evidence_reference}</option>)}</select></label>}
      <label>{form.kind === "processor_refund" ? "Amount returned to payer, including its proportional fee, in cents" : form.kind === "reversal" ? "Amount in cents (the whole entry)" : "Amount in cents"}<input value={form.amount_cents} inputMode="numeric" onChange={change("amount_cents")} readOnly={form.kind === "reversal"} required /></label>
      {refundKinds.includes(form.kind) && <label>Original payment allocation<select value={form.related_entry_id} onChange={change("related_entry_id")} required={refundKinds.includes(form.kind)}><option value="">Choose when refunding or returning a payment</option>{[...(ledger?.entries || []), ...form.legacy_entries].filter(entry => ["external_payment", "processor_payment"].includes(entry.kind)).map(entry => <option key={entry.id} value={entry.id}>{entry.evidence_reference} · {amount(entry.amount_cents)}</option>)}</select></label>}
      {form.kind === "returned_fee" && feeReturns.length > 0 && <label>Returned payment this fee is for<select value={form.related_entry_id} onChange={change("related_entry_id")} required><option value="">Choose the returned payment</option>{feeReturns.map(entry => <option key={entry.id} value={entry.id}>{entry.evidence_reference} · {amount(entry.amount_cents)}</option>)}</select></label>}
      {form.kind === "credit" && <label>Existing credit note (optional)<select value={form.credit_note_id} onChange={change("credit_note_id")}><option value="">New reviewed credit</option>{(ledger?.credit_notes || []).map(note => <option key={note.id} value={note.id}>{note.id} · {note.total} {note.currency || "USD"}</option>)}</select></label>}
      {form.kind !== "processor_refund" && <label>Evidence reference<input value={form.evidence_reference} onChange={change("evidence_reference")} minLength={3} required /></label>}
      <label>Reason<textarea value={form.reason} onChange={change("reason")} minLength={3} required /></label>
      {form.kind === "processor_refund" && <><button type="button" onClick={async () => { const current = capture(); setConfirmed(false); setRefundPreview(null); try { const { data } = await api.get(`/invoices/${invoice.id}/processor-refund-preview`, { ...requestConfig, params: { payment_entry_id: form.related_entry_id, amount_cents: form.amount_cents } }); if (current()) setRefundPreview(data); } catch (error) { if (current()) editor.setError(typeof error?.response?.data?.detail === "string" ? error.response.data.detail : "Refund preview unavailable."); } }}>Preview processor refund</button>{refundPreview && <p>Payer receives {amount(refundPreview.payer_refund_cents)} {refundPreview.currency}: service {amount(refundPreview.service_refund_cents)}, proportional fee {amount(refundPreview.fee_refund_cents)}.</p>}</>}
      {/* Kept mounted so assistive technology announces each new effect. */}
      <div role="status" aria-live="polite">{shownEffect?.data && <div data-testid={`adjustment-effect-${invoice.id}`}>
        <p>{shownEffect.data.effect} {shownEffect.data.external_funds}</p>
        <p>Remaining service amount: {amount(shownEffect.data.before.remaining_service_cents)} → {amount(shownEffect.data.after.remaining_service_cents)} {shownEffect.data.currency}{shownEffect.data.status_before !== shownEffect.data.status_after ? ` · Invoice becomes ${shownEffect.data.status_after}` : ""}{shownEffect.data.before.returned_fee_due_cents !== shownEffect.data.after.returned_fee_due_cents ? ` · Returned-payment fee due: ${amount(shownEffect.data.before.returned_fee_due_cents)} → ${amount(shownEffect.data.after.returned_fee_due_cents)}` : ""}</p>
      </div>}</div>
      {shownEffect?.error && <p role="alert">{shownEffect.error}</p>}
      {form.kind && form.kind !== "processor_refund" && !shownEffect && <p>{form.kind === "reversal" ? "Choose the entry recorded in error" : `Enter the amount${refundKinds.includes(form.kind) ? " and the original payment" : ""}`} to see this adjustment's effect.</p>}
      <label><input type="checkbox" checked={confirmed} disabled={!reviewed} onChange={event => setConfirmed(event.target.checked)} /> I reviewed this amount and its exact supporting record.</label>
      <button className="btn-primary" disabled={!confirmed || !reviewed}>{form.kind === "external_payment" ? "Record payment" : "Record adjustment"}</button>
    </fieldset></form>
    {ledger && !ledger.has_ledger && <details><summary>Reconcile historical allocations</summary><p>Enter each historical payment, credit, refund or return using the fields above, then add it to this reviewed history. Amounts must explain the existing records. This cannot resolve an unknown processor payment.</p><fieldset disabled={editor.disabled}>
      <button type="button" disabled={!form.kind || form.kind === "processor_refund"} onClick={() => { if (!form.kind || form.kind === "processor_refund" || !/^\d+$/.test(form.amount_cents) || Number(form.amount_cents) <= 0 || !Number.isSafeInteger(Number(form.amount_cents)) || form.evidence_reference.trim().length < 3) { editor.setError("Enter an exact amount and evidence reference first."); return; } setConfirmed(false); setForm(value => ({ ...value, legacy_entries: [...value.legacy_entries, { id: globalThis.crypto?.randomUUID?.() || `entry-${Date.now()}`, kind: value.kind, amount_cents: Number(value.amount_cents), evidence_reference: value.evidence_reference, related_entry_id: value.related_entry_id || null, credit_note_id: value.credit_note_id || null, ...(value.kind === "external_payment" && (value.payment_method || value.received_date) ? { payment_method: value.payment_method, received_date: value.received_date } : {}) }], amount_cents: "", related_entry_id: "" })); }}>Add to historical allocations</button>
      <ul>{form.legacy_entries.map(entry => <li key={entry.id}>{entry.kind.replaceAll("_", " ")} · {amount(entry.amount_cents)} · {entry.evidence_reference} <button type="button" onClick={() => { setConfirmed(false); setForm(value => ({ ...value, legacy_entries: value.legacy_entries.filter(item => item.id !== entry.id) })); }}>Remove entry</button></li>)}</ul>
      <p>The reason and evidence reference above apply to this entire reconciliation.</p><label><input type="checkbox" checked={legacyConfirmed} disabled={!form.legacy_entries.length} onChange={event => setLegacyConfirmed(event.target.checked)} /> I reviewed these historical allocations and their exact supporting records.</label><button type="button" disabled={!legacyConfirmed || !form.legacy_entries.length || form.reason.trim().length < 3 || form.evidence_reference.trim().length < 3} onClick={() => editor.execute("reconcile_legacy", { target_id: invoice.id, payload: { request_id: "replaced-by-command", entries: form.legacy_entries, reason: form.reason, evidence_reference: form.evidence_reference, confirmed: true } })}>Save reviewed historical ledger</button>
    </fieldset></details>}
    <InvoiceFinancialEvidence invoiceId={invoice.id} contextKey={JSON.stringify([editor.user?.id, editor.barnId, editor.user?.role])} capture={capture} requestConfig={requestConfig} locked={editor.locked} />
    <HistoricalDisclosure invoice={invoice} />
  </section>;
}

function HistoricalDisclosure({ invoice }) {
  const [form, setForm] = useState({ ...emptyDisclosure, invoice_id: invoice.id, recipient_id: invoice.owner_id || "" }), [confirmed, setConfirmed] = useState(false), [grants, setGrants] = useState([]);
  const editor = useFinanceEditor({ adapter: "financial_disclosure", subjectId: invoice.id, recordId: invoice.id, form, setForm,
    emptyForm: { ...emptyDisclosure, invoice_id: invoice.id }, label: "Historical invoice disclosure",
    onRestore: () => setConfirmed(false), onLock: () => { setConfirmed(false); setGrants([]); }, onSuccess: async () => { setConfirmed(false); await load(); },
  });
  const { capture, requestConfig } = editor;
  const load = useCallback(async () => { const current = capture(); try { const { data } = await api.get(`/invoices/${invoice.id}/historical-disclosures`, requestConfig); if (current()) setGrants(data); } catch { if (current()) setGrants([]); } }, [capture, requestConfig, invoice.id]);
  useEffect(() => { load(); }, [load]);
  const change = key => event => { setConfirmed(false); setForm(value => ({ ...value, [key]: event.target.value })); };
  const submit = async event => { event.preventDefault(); if (!confirmed) return; const { invoice_id, ...raw } = form; await editor.execute("grant", { target_id: invoice.id, payload: { ...raw, effective_through: raw.effective_through || null, request_id: "replaced-by-command", confirmed: true } }); };
  if (editor.locked) return null;
  return <details className="mt-4"><summary>Share this historical invoice</summary><p>Grants this exact issued record to the named adult. It grants no payment permission and does not change the payer.</p><FinanceRecovery editor={editor} /><form onSubmit={submit}><fieldset disabled={editor.disabled} className="grid gap-2 my-3">
    <label>Verified adult account ID<input value={form.recipient_id} onChange={change("recipient_id")} required /></label>
    <label>Disclosure authority reference<input value={form.source_reference} onChange={change("source_reference")} minLength={3} required /></label>
    <label>Reason<textarea value={form.reason} onChange={change("reason")} minLength={3} required /></label>
    <label>Access through (optional)<input type="date" value={form.effective_through} onChange={change("effective_through")} /></label>
    <label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} /> I reviewed this adult's authority to read this exact invoice.</label>
    <button disabled={!confirmed} className="btn-secondary">Grant historical read access</button>
  </fieldset></form><ul>{grants.map(grant => <li key={grant.id}>{grant.recipient_id} · {grant.status} · Version {grant.revision}{grant.status === "active" && <button type="button" disabled={editor.disabled || !confirmed || form.reason.trim().length < 3} onClick={() => editor.execute("revoke", { target_id: grant.id, payload: { revision: grant.revision, reason: form.reason, confirmed: true } })}>End this access</button>}</li>)}</ul><p>To end access, enter the reason above and confirm the current record.</p></details>;
}
