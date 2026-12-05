import { invoiceAgingState, invoiceAgingText, validAgingBasis } from "../lib/invoiceAging";
import { localInvoiceDate } from "../lib/invoiceLocalDate";
import { invoiceServicePeriod, invoiceServicePeriodText } from "../lib/invoiceServicePeriods";
import InvoiceFinancialReview from "../components/InvoiceFinancialReview";
import { FacilityTaxSettings, InvoiceTaxDetails } from "../components/FacilityInvoiceTax";
import BarnZoneMissing from "../components/BarnZoneMissing";
import { Link } from "react-router-dom";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, fmtDate, money } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { Logo } from "../components/Logo";
import { ChevronDown } from "lucide-react";
import { toast } from "sonner";
import { InvoiceLineItems } from "../components/InvoiceLineItems";
import { InvoiceBreakdown } from "../components/InvoiceBreakdown";
import { normalizeInvoiceForDisplay, isPastDue, statusTone, pastDueTone, pastDueWord } from "../lib/invoices";
import ConnectStatusPanel from "../components/ConnectStatusPanel";
import BarnCatalogCard from "../components/BarnCatalogCard";
import BarnRecurringChargesCard from "../components/BarnRecurringChargesCard";
import AiInvoiceDraftPanel from "../components/AiInvoiceDraftPanel";
import { invoiceDraftSubtotal, validateInvoiceDraftLine } from "../lib/invoiceDraftLines";
import { invoiceFinancialProjection, invoiceMoney, recordedPaymentSummary } from "../lib/invoiceFinancialProjection";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import InvoiceDraftAttachments from "../components/InvoiceDraftAttachments";
import InvoiceAttachments, { InvoiceAttachmentReview, invoiceAttachmentList } from "../components/InvoiceAttachments";
import InvoiceDocumentActions from "../components/InvoiceDocumentActions";
import FinancialImportObservations from "../components/FinancialImportObservations";

const todayIso = localInvoiceDate;
const reviewMoney = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const isInvoiceDate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value || "") && !Number.isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value;
const sendRequestId = () => globalThis.crypto?.randomUUID?.() || `send-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// Sum only current server-projected service balances. An issued total or an
// uncertain allocation is not a fallback for money that remains outstanding.
const outstandingSummary = (invoices, { requireAging = false } = {}) => invoices.reduce((summary, invoice) => {
  if (!["open", "overdue"].includes(invoice.status)) return summary;
  if (requireAging && invoiceAgingState(invoice) === "unavailable") return { ...summary, reviewCount: summary.reviewCount + 1, agingReviewCount: summary.agingReviewCount + 1 };
  const projection = invoiceFinancialProjection(invoice);
  const remaining = projection?.remaining_service_amount_cents;
  if (!projection || projection.collection_hold || !["payable", "zero_balance"].includes(projection.state) ||
      !Number.isSafeInteger(remaining) || remaining < 0 || !Number.isSafeInteger(summary.cents + remaining)) {
    return { ...summary, reviewCount: summary.reviewCount + 1 };
  }
  return { ...summary, cents: summary.cents + remaining };
}, { cents: 0, reviewCount: 0, agingReviewCount: 0 });

function OutstandingBalance({ summary, testId }) {
  return <div data-testid={testId}>
    {summary.reviewCount ? <><span>{summary.agingReviewCount ? "Overdue status unavailable" : "Needs review"}</span><div className="text-[12px] font-sans text-equine-inkMuted">{summary.reviewCount} invoice{summary.reviewCount === 1 ? "" : "s"} need{summary.reviewCount === 1 ? "s" : ""} review{summary.cents > 0 ? ` · Verified remaining ${invoiceMoney(summary.cents)}` : ""}</div></> : invoiceMoney(summary.cents)}
  </div>;
}

const inboxNoticeLabel = (delivery) => {
  const inboxState = delivery.in_app?.status || (delivery.inbox ? 'created' : 'unknown');
  return ({ created: 'In-app notice created', pending: 'In-app notice pending confirmation',
    failed: 'In-app notice failed', held: 'In-app notice held by recipient rules',
    guardian_copies: "In-app notice sent to the recipient's guardians" })[inboxState] || 'In-app notice outcome unknown';
};

const isCurrentEmailEvidence = (delivery, evidence) => evidence?.protocol === 'invoice-email-delivery-v1'
  && delivery?.request_id && evidence.request_id === delivery.request_id;

export const invoiceNoticeSummary = (delivery, evidence) => {
  if (!delivery) return "Notification status unavailable. Check before sending again.";
  const inbox = `${inboxNoticeLabel(delivery)}.`;
  if (delivery.in_app?.reason === 'superseded_send') return 'A later Send superseded this notice before dispatch.';
  const email = delivery.email || {};
  if (isCurrentEmailEvidence(delivery, evidence)) {
    if (evidence.status === 'held') return `${inbox} Email held for all intended recipients.`;
    if (evidence.status === 'awaiting_receipt') return `${inbox} Email accepted by the provider; delivery is not confirmed.`;
    if (evidence.status === 'not_sent' && !['disabled', 'sandbox', 'failed'].includes(email.status)) return `${inbox} Email was not sent.`;
    if (evidence.status === 'delivered') return `${inbox} Email delivered to the recipient mail server; this does not confirm the invoice was viewed.`;
    if (evidence.status === 'bounced') return `${inbox} Email bounced: the recipient mail server rejected it. The issued invoice is unchanged.`;
    if (evidence.status === 'conflicting') return `${inbox} Email delivery evidence conflicts and needs review. Do not send again automatically.`;
    if (evidence.status === 'partial') {
      const counts = [
        ['delivered', 'delivered to a mail server'], ['bounced', 'bounced'], ['conflicting', 'conflicting'],
        ['awaiting_receipt', 'accepted by the provider and awaiting delivery confirmation'],
        ['not_sent', 'not sent'], ['held', 'held'],
      ].filter(([key]) => evidence[key] > 0).map(([key, label]) => `${evidence[key]} ${label}`);
      if (counts.length) {
        const unknown = evidence.unknown > 0
          ? ` Transport outcomes for other recipients remain unconfirmed (${evidence.unknown} unknown).` : '';
        const confirmation = evidence.delivered > 0 ? 'This does not confirm an invoice view.' : 'No delivery has been confirmed.';
        return `${inbox} Email delivery: ${counts.join(', ')}.${unknown} ${confirmation}`;
      }
    }
  }
  if (email.status === "pending") return `${inbox} Email pending confirmation.`;
  if (email.status === "provider_accepted") return `${inbox} Email accepted by the provider; delivery is not confirmed.`;
  if (email.status === "disabled") return `${inbox} Email not sent: email sending is disabled.`;
  if (email.status === "sandbox") return `${inbox} Email not sent: restricted by the email sandbox.`;
  if (email.status === "failed") return `${inbox} Email failed.`;
  if (email.status === "held") return `${inbox} Email held by recipient delivery rules.`;
  if (email.status === "partial") return `${inbox} Email: ${email.provider_accepted || 0} accepted by the provider; ${email.failed || 0} failed, ${email.held || 0} held, ${email.disabled || 0} disabled, ${email.sandbox || 0} sandbox restricted, ${email.unknown || 0} unknown. Delivery is not confirmed.`;
  if (email.status === "not_attempted") return `${inbox} Email was not attempted.`;
  return `${inbox} Email outcome unknown. Check before sending again.`;
};

const showInvoiceSendOutcome = (invoice, ownerName) => {
  const delivery = invoice.delivery;
  const message = `Invoice ${invoice.invoice_number || ""} issued to ${ownerName || "the owner"}. ${invoiceNoticeSummary(delivery, invoice.email_delivery)}`.replace(/\s+/g, " ");
  const adverseEvidence = invoice.email_delivery?.bounced || invoice.email_delivery?.conflicting;
  if (delivery?.inbox && delivery?.email?.status === "provider_accepted" && !adverseEvidence) toast.success(message);
  else toast.warning(message);
};

// Founder notes, 30 Sep 2026: the list reads "Sent, not viewed" / "Sent and
// viewed" / "Paid" rather than the raw status word.
export const deliveryLabel = (inv) => {
  const state = inv.delivery_state || inv.status;
  // Keep the financial state first when an invoice is past due or in dispute.
  const word = pastDueWord(inv);
  const head = word && `${word.charAt(0).toUpperCase()}${word.slice(1)}`;
  let label = state === 'overdue' && head ? head : deliveryStateLabel(inv, state);
  if (isCurrentEmailEvidence(inv.last_delivery, inv.email_delivery)) {
    const email = ({ held: 'Email held', awaiting_receipt: 'Email accepted, awaiting delivery confirmation',
      delivered: 'Email delivered to mail server', bounced: 'Email bounced', conflicting: 'Email evidence conflicts',
      not_sent: 'Email not sent', partial: 'Mixed email outcomes' })[inv.email_delivery.status];
    if (email) {
      const channels = `${inboxNoticeLabel(inv.last_delivery)} · ${email}`;
      label = state === 'sent' || state?.startsWith('notification_') ? channels : `${label} · ${channels}`;
    }
  }
  if (!head || state === 'overdue') return label;
  return `${head} · ${label.charAt(0).toLowerCase()}${label.slice(1)}`;
};
const deliveryStateLabel = (inv, state) => {
  if (state === "draft") return "Draft";
  if (state === "sent") return "Sent, not viewed";
  if (state === "viewed") return "Sent and viewed";
  if (state === "paid") return "Paid";
  if (state === "overdue") return "Open";   // a past-due one says Overdue or In dispute in deliveryLabel; a zero balance owes nothing
  if (state === "open") return "Open, not sent";
  if (state === "notification_pending") return "Issued; notices pending confirmation";
  if (state === "notification_failed") {
    if (inv.last_delivery?.in_app?.status === "held" && inv.last_delivery?.email?.status === "held") return "Issued; notices held";
    return "Issued; notices failed";
  }
  if (state === "notification_unknown") return "Issued; notice status unknown";
  return state || "—";
};
// Staff act on a held balance, so here a hold doesn't keep a past-due invoice from urgent; a payment in flight, a zero
// balance or a wholly disputed one still does (pastDueTone).
export const deliveryTone = (inv) => {
  const state = inv.delivery_state || inv.status;
  if (state === "draft") return "brass";
  if (isPastDue(inv)) return pastDueTone(inv);
  if (state === "viewed") return "info";
  return statusTone(inv.status === "overdue" ? "open" : inv.status);
};

function InvoiceRow({ inv, onSend, onRecover, pendingRequest, sending, onChanged, focusRequest, onFocused }) {
  const [open, setOpen] = useState(false);
  const rowRef = useRef(null);
  useEffect(() => {
    if (!focusRequest || !rowRef.current) return;
    setOpen(true);
    rowRef.current.focus({ preventScroll: true });
    rowRef.current.scrollIntoView?.({ block: "center", behavior: "auto" });
    onFocused?.();
  }, [focusRequest, onFocused]);
  const [reviewRequest, setReviewRequest] = useState(0);
  const repairing = useRef(false);
  const [repairBusy, setRepairBusy] = useState(false);
  const [repairMessage, setRepairMessage] = useState('');
  const repairInbox = async () => {
    if (repairing.current || !inv.last_delivery?.request_id) return;
    repairing.current = true; setRepairBusy(true); setRepairMessage('');
    try {
      const { data } = await api.post(`/invoices/${inv.id}/notifications/inbox/reconcile`,
        { request_id: inv.last_delivery.request_id });
      setRepairMessage(invoiceNoticeSummary(data.delivery));
      onChanged?.();
    } catch (error) {
      const detail = error?.response?.data?.detail;
      setRepairMessage(typeof detail === 'string' ? detail :
        'In-app notice outcome remains unknown. Check the same notice again; no email was resent.');
    } finally { repairing.current = false; setRepairBusy(false); }
  };
  const d = normalizeInvoiceForDisplay(inv);
  const pastDue = isPastDue(inv);
  const labels = d.lines.map((l) => l.label).join(", ");
  const who = inv.owner_name || inv.owner_id || "—";
  const horse = inv.horse_name || inv.horse_id;
  const sendable = ["draft", "open", "overdue"].includes(inv.status);

  return (
    <div ref={rowRef} tabIndex={-1} className="hairline" data-testid={`invoice-row-${inv.id}`}>
      <div className="py-4 flex items-center gap-4">
        <button onClick={() => setOpen((v) => !v)} data-testid={`invoice-expand-${inv.id}`} aria-expanded={open} className="flex-1 flex items-start gap-3 text-left min-w-0">
          <ChevronDown strokeWidth={1.5} className={`w-4 h-4 mt-1 shrink-0 text-equine-inkMuted transition-transform duration-200 ${open ? "rotate-180" : ""}`} />
          <div className="flex-1 min-w-0">
            <div className="text-equine-ink truncate">
              <span className="text-equine-inkMuted text-[12.5px] mr-2" data-testid={`invoice-number-${inv.id}`}>{inv.invoice_number || "—"}</span>
              {labels || "Invoice"} to {who}{horse ? ` (${horse})` : ""}
            </div>
            <div className={`text-[11.5px] mt-0.5 ${pastDue ? "text-equine-clay font-medium" : "text-equine-inkMuted"}`}>
              <span>{isInvoiceDate(inv.issue_date) ? `Invoice date ${fmtDate(inv.issue_date)}` : "Invoice date unavailable"}</span>
              {inv.sent_at && <> · <span>Send requested {fmtDate(inv.sent_at)}</span></>} · Due {fmtDate(inv.due_date)}{invoiceAgingText(inv) ? ` · ${invoiceAgingText(inv)}` : ""}
            </div>
          </div>
        </button>
        <div className="font-display text-2xl text-equine-ink w-36 text-right shrink-0" data-testid={`invoice-original-amount-${inv.id}`}><div className="text-[11.5px] font-sans text-equine-inkMuted">{inv.status === "draft" ? "Draft total" : "Original invoice total"}</div>{money(d.total)}</div>
        <StatusPill tone={deliveryTone(inv)}>{deliveryLabel(inv)}</StatusPill>
        {pendingRequest && (
          <button type="button" disabled={sending} onClick={() => onRecover(inv, { action: "check", requestId: pendingRequest })}
            className="btn-secondary !py-1.5 !px-4 text-[12.5px] shrink-0 disabled:opacity-50">{sending ? "Working…" : "Check original Send receipt"}</button>
        )}
        {pendingRequest && sendable && (
          <div>
            <button type="button" disabled={sending} aria-describedby={`retry-description-${inv.id}`}
              onClick={() => onRecover(inv, { action: "retry", requestId: pendingRequest })}
              className="btn-primary !py-1.5 !px-4 text-[12.5px] disabled:opacity-50">Retry original Send</button>
            <p id={`retry-description-${inv.id}`} className="text-[12.5px] text-equine-inkMuted">
              {inv.status === "draft" ? "Retrying may issue this invoice and notify the payer." : "Retrying may notify the payer."}
            </p>
          </div>
        )}
        {!pendingRequest && sendable && (
          <button disabled={sending} onClick={() => onSend(inv)} data-testid={`send-${inv.id}`} className="btn-primary !py-1.5 !px-4 text-[12.5px] shrink-0 disabled:opacity-50">
            {sending ? "Working…" : inv.sent_at ? "Send again" : "Send"}
          </button>
        )}
        {!inv.financial_ledger && inv.status !== "paid" && inv.status !== "draft" && (
          <button onClick={() => { setOpen(true); setReviewRequest(value => value + 1); }} data-testid={`pay-${inv.id}`} className="btn-secondary !py-1.5 !px-4 text-[12.5px] shrink-0">Record payment</button>
        )}
      </div>
      {open && (
        <div className="pb-4 pl-7 pr-2" data-testid={`invoice-detail-${inv.id}`}>
          {inv.last_delivery && <p className="text-[12.5px] mb-2" data-testid={`invoice-notice-${inv.id}`}>{invoiceNoticeSummary(inv.last_delivery, inv.email_delivery)}</p>}
          {inv.last_delivery?.inbox_reconciliation_available && <button type="button"
            className="btn-secondary mb-2" disabled={repairBusy} data-testid={`repair-inbox-${inv.id}`} onClick={repairInbox}>
            {repairBusy ? 'Checking in-app notice…' : 'Repair in-app notice'}
          </button>}
          {inv.last_delivery?.inbox_reconciliation_available && <p className="text-sm mb-2">Checks or creates only this original in-app notice. Email is not resent.</p>}
          {repairMessage && <p role="status" data-testid={`repair-inbox-result-${inv.id}`}>{repairMessage}</p>}
          {inv.notes && <div className="text-[12.5px] text-equine-inkMuted mb-2">{inv.notes}</div>}
          <InvoiceLineItems invoiceId={inv.id} lines={d.lines.map((line, index) => ({ ...line, sourceLabel: inv.items[index]?.catalog_item_id ? "Catalogue item" : "No catalogue link" }))} showSources />
          <InvoiceBreakdown invoiceId={inv.id} {...d} totalLabel={inv.status === "draft" ? "Draft total" : "Original invoice total"} />
          {inv.status !== "draft" && inv.created_by_role !== "trainer" && <InvoiceTaxDetails details={inv.tax_details} />}
          <InvoiceAttachments invoiceId={inv.id} attachments={inv.attachments} />
          <InvoiceDocumentActions invoiceId={inv.id} invoiceNumber={inv.invoice_number} />
          {inv.status !== "draft" && <InvoiceFinancialReview invoice={inv} onChanged={onChanged} reviewRequest={reviewRequest} />}
        </div>
      )}
    </div>
  );
}

// Sending a draft dated earlier than today asks whether the invoice date
// should move to the send date (founder notes, 30 Sep 2026). Inline choice,
// not window.confirm, so it reads the same in tests and in the app.
function SendDatePrompt({ inv, onChoose, onCancel }) {
  const promptRef = useRef(null);
  const presentedInvoice = useRef(null);
  useEffect(() => {
    const panel = promptRef.current;
    if (!panel || presentedInvoice.current === inv.id) return;
    presentedInvoice.current = inv.id;
    panel.focus({ preventScroll: true });
    panel.scrollIntoView?.({ block: "center", behavior: "auto" });
  }, [inv.id]);
  const [dueDate, setDueDate] = useState("");
  const [basis, setBasis] = useState(null);
  const [basisFailed, setBasisFailed] = useState(false);
  const [basisAttempt, setBasisAttempt] = useState(0);
  const [reviewed, setReviewed] = useState(false);
  const user = useAuth()?.user;
  const needsBasis = inv.status === "draft";
  useEffect(() => {
    let current = true;
    setBasis(null); setBasisFailed(false); setReviewed(false);
    if (needsBasis) api.get("/billing/aging-basis").then(({ data }) => {
      if (!validAgingBasis(data)) throw new Error("Facility timezone unavailable");
      if (current) setBasis(data);
    }).catch(() => { if (current) setBasisFailed(true); });
    return () => { current = false; };
  }, [needsBasis, inv.id, basisAttempt, user?.id, user?.barn_id]);
  const [issueToday, setIssueToday] = useState(false);
  const [taxResult, setTaxResult] = useState(null);
  const [approvedTax, setApprovedTax] = useState(null);
  const taxRequired = Boolean(basis?.tax_review_required && inv.created_by_role !== "trainer");
  const selectedIssue = issueToday ? todayIso() : null;
  const query = new URLSearchParams();
  if (selectedIssue) query.set("issue_date", selectedIssue);
  if (isInvoiceDate(dueDate)) query.set("due_date", dueDate);
  const reviewPath = taxRequired ? `/invoices/${inv.id}/tax-review${query.toString() ? `?${query}` : ""}` : null;
  useEffect(() => {
    let active = true;
    setApprovedTax(null); setTaxResult(null);
    if (reviewPath) api.get(reviewPath).then(({ data }) => {
      if (active && data?.tax_details && Array.isArray(data.reviewed_invoice?.items) && data.reviewed_invoice.items.length && /^[0-9a-f]{64}$/.test(data.tax_review_version)) {
        setReviewed(false);
        setTaxResult({ path: reviewPath, ...data });
      } else if (active) setTaxResult({ path: reviewPath, error: "Tax details are unavailable" });
    }).catch(err => {
      const unidentified = err?.response?.data?.detail?.code === "invoice_payer_unidentifiable";
      if (active) setTaxResult({ path: reviewPath, error: unidentified ? payerIdentificationHelp : "Tax details are unavailable" });
    });
    return () => { active = false; };
  }, [reviewPath, basisAttempt]);
  const tax = taxResult?.path === reviewPath ? taxResult : null;
  const terms = tax?.reviewed_invoice;
  const payerLabel = payerDisplay(terms?.owner_name, terms?.owner_email);
  const taxReady = !taxRequired || Boolean(payerLabel && tax?.tax_review_version && approvedTax === tax.tax_review_version);
  const recovery = useProtectedDraft({ adapter: "invoice_send_date", subjectId: inv.id, recordId: inv.id,
    sourceVersion: inv.updated_at || inv.sent_at || null, value: { due_date: dueDate },
    onRestore: (value) => setDueDate(value.due_date || ""), onLock: () => { setDueDate(""); setReviewed(false); setBasis(null); }, label: "Invoice sending details",
    onSubmit: async () => false, onDiscard: () => setDueDate("") });
  const originalIssue = taxRequired ? tax?.saved_issue_date ?? terms?.issue_date : inv.issue_date;
  const savedDue = taxRequired ? terms?.due_date : inv.due_date;
  const needsDueDate = taxRequired ? Boolean(dueDate || (terms && !isInvoiceDate(savedDue))) : !isInvoiceDate(inv.due_date);
  const oldDraft = inv.status === "draft" && originalIssue && originalIssue < todayIso();
  const sendDisabled = !taxReady || (needsDueDate && !isInvoiceDate(dueDate)) || (needsBasis && (!basis || !reviewed));
  const choose = async (issue, due) => {
    if (sendDisabled) return;
    const result = await onChoose(issue, due, needsBasis ? basis.basis_version : null, taxRequired ? approvedTax : null);
    if (result === true) await recovery.complete();
  };
  return (
    <div className="rounded-xl border border-equine-hairline p-4 mb-4 flex flex-wrap items-center gap-3" role="dialog" ref={promptRef} tabIndex={-1} aria-labelledby={`send-date-title-${inv.id}`} data-testid={`send-date-prompt-${inv.id}`}>
      <h2 id={`send-date-title-${inv.id}`} className="w-full text-[14px] font-medium">Review invoice {inv.invoice_number || ""} before sending</h2>
      <div className="text-[13px] text-equine-ink flex-1 min-w-[200px]">
        {oldDraft ? `${inv.invoice_number} is dated ${fmtDate(originalIssue)}. Change the invoice date to today, the send date?` : needsDueDate ? `${inv.invoice_number} needs a due date before sending.` : `Review invoice ${inv.invoice_number || ""} before sending.`}
      </div>
      <RecoveryStatus recovery={recovery} />
      {needsBasis && <div className="basis-full text-sm" data-testid="invoice-aging-review">
        {!basis && !basisFailed && <p role="status">Loading facility timezone…</p>}
        {basisFailed && <p role="alert">Could not verify the facility timezone. <button type="button" className="underline" onClick={() => setBasisAttempt(n => n + 1)}>Retry timezone review</button></p>}
        {basis?.zone_missing && <BarnZoneMissing />}
        {basis && <><p>Due {isInvoiceDate(savedDue) ? savedDue : dueDate || (taxRequired && !terms ? "awaiting review" : "date required")} · {basis.status === "ready" ? `Facility timezone: ${basis.issuer_timezone}. This timezone will be saved when the invoice is issued.` : "Facility timezone unavailable. The invoice may be issued, but its overdue status will be unavailable."}</p>
          <label><input type="checkbox" checked={reviewed} onChange={event => setReviewed(event.target.checked)} aria-label="I reviewed the invoice due date and facility timezone" /> I reviewed the invoice due date and facility timezone.</label></>}
      </div>}
      {needsDueDate && <label>Due date<input type="date" aria-label="Required invoice due date" value={dueDate} onChange={(e) => { setDueDate(e.target.value); setReviewed(false); }} /></label>}
      {taxRequired && <div className="basis-full">
        {(oldDraft || issueToday || (tax?.error && inv.issue_date < todayIso())) && <label>Invoice date<select value={issueToday ? "today" : "original"}
          onChange={e => setIssueToday(e.target.value === "today")}><option value="original">{originalIssue ? `Keep ${originalIssue}` : "Keep saved issue date"}</option>
          <option value="today">Date it today ({todayIso()})</option></select></label>}
        {terms ? <>
          <p>Payer: {payerLabel || "Payer identification unavailable"}</p>
          {terms.horse_name && <p>Horse: {terms.horse_name}</p>}
          {terms.rider_name && <p>Rider: {terms.rider_name}</p>}
          {terms.student_name && <p>Student: {terms.student_name}</p>}
          <p>Issue date: {terms.issue_date || "Date unavailable"}</p>
          <InvoiceLineItems invoiceId={inv.id} lines={normalizeInvoiceForDisplay(terms).lines} formatMoney={reviewMoney.format} />
          {terms.discount > 0 && <p>Invoice discount: {reviewMoney.format(terms.discount)}</p>}
          <InvoiceTaxDetails details={tax.tax_details} />
          <label><input type="checkbox" disabled={!payerLabel} checked={taxReady} onChange={e => setApprovedTax(e.target.checked ? tax.tax_review_version : null)} /> I reviewed the tax details.</label></>
          : tax?.error ? <><p role="alert">{tax.error}</p><button type="button" onClick={() => setBasisAttempt(n => n + 1)}>Retry tax review</button></>
          : <p role="status">Loading tax details…</p>}
      </div>}
      {oldDraft && !taxRequired && <button disabled={sendDisabled} type="button" className="btn-primary text-[12.5px]" onClick={() => choose(todayIso(), dueDate || null)} data-testid={`send-date-today-${inv.id}`}>Date it today</button>}
      <button disabled={sendDisabled} type="button" className="btn-secondary text-[12.5px]" onClick={() => choose(taxRequired ? selectedIssue : null, dueDate || null)} data-testid={`send-date-keep-${inv.id}`}>{oldDraft && !taxRequired ? `Keep ${fmtDate(inv.issue_date)}` : "Send invoice"}</button>
      <button type="button" className="text-[12.5px] text-equine-inkMuted underline" onClick={() => recovery.guardLeave(onCancel)}>Cancel</button>
    </div>
  );
}

// Quick-add: a multi-select of the barn's reusable lines. Several picks land
// as lines in one go; typed lines stay as they are.
function QuickAdd({ items, onAdd, onCreate, onDelete, onRefresh, parentReady = true }) {
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState([]);
  const [draft, setDraft] = useState({ description: "", unit_amount: "" });
  const [recoveryEpoch, setRecoveryEpoch] = useState(0);
  const [pendingCreate, setPendingCreate] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const recovery = useProtectedDraft({ adapter: "invoice_quick_item", enabled: open, resetToken: recoveryEpoch,
    value: { ...draft, picked, pendingCreate }, onRestore: (value) => { setDraft({ description: value.description || "", unit_amount: value.unit_amount || "" }); setPicked(value.picked || []); setPendingCreate(value.pendingCreate || null); },
    onLock: () => { setDraft({ description: "", unit_amount: "" }); setPicked([]); setPendingCreate(null); setOpen(false); },
    label: "Reusable invoice item", onSubmit: () => create(), onDiscard: () => { setDraft({ description: "", unit_amount: "" }); setPicked([]); } });
  const editable = parentReady && recovery.ready && !busy && !pendingCreate;
  const toggle = (id) => { if (editable) setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id])); };
  const add = () => { if (!editable) return; onAdd(items.filter((i) => picked.includes(i.id))); setPicked([]); if (!pendingCreate && !draft.description && !draft.unit_amount) { recovery.complete(); setOpen(false); } };
  const finish = async () => {
    await recovery.complete(); await onRefresh?.();
    setPendingCreate(null); setDraft({ description: "", unit_amount: "" }); setRecoveryEpoch((n) => n + 1);
    return true;
  };
  const create = async () => {
    if (busy || (!pendingCreate && (!parentReady || !recovery.ready))) return false;
    let validatedItem = null;
    if (!pendingCreate) {
      const validation = validateInvoiceDraftLine({ description: draft.description, quantity: "1", unit_amount: draft.unit_amount });
      if (!validation.item || validation.cents <= 0) {
        setError(validation.errors.description ? "Enter a description for this reusable item." : validation.errors.unit_amount || validation.errors.amount || "Enter a price greater than zero.");
        return false;
      }
      validatedItem = validation.item;
    }
    setBusy(true); setError(""); let submitted = false;
    try {
      if (pendingCreate) {
        const { data } = await api.get(`/invoices/quick-items/create-receipts/${encodeURIComponent(pendingCreate.request_id)}`);
        if (data.state === "complete" && data.item) return await finish();
        throw new Error("The creation outcome is still unknown. Check the same request again.");
      }
      const body = { description: validatedItem.description, unit_amount: validatedItem.unit_amount };
      const command = { request_id: sendRequestId(), body };
      await recovery.preserve({ ...draft, picked, pendingCreate: command });
      setPendingCreate(command); submitted = true;
      await onCreate({ ...body, request_id: command.request_id });
      return await finish();
    } catch (err) {
      if (submitted && [400, 403, 404, 422].includes(err?.response?.status)) setPendingCreate(null);
      setError(typeof err?.response?.data?.detail === "string" ? err.response.data.detail : !submitted && !pendingCreate ? (err.message || "Private recovery is unavailable. Nothing was saved.") : "The creation outcome is unknown. Check this request before creating another item.");
      return false;
    } finally { setBusy(false); }
  };
  const input = "bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2 text-equine-ink outline-none text-[13px]";
  return (
    <div className="relative" data-testid="quick-add">
      <button type="button" onClick={() => open ? recovery.guardLeave(() => setOpen(false)) : setOpen(true)} className="btn-secondary text-[12.5px]" aria-expanded={open} data-testid="quick-add-toggle">Quick add{picked.length ? ` (${picked.length})` : ""}</button>
      {open && (
        <div className="absolute z-20 mt-2 w-[min(92vw,420px)] rounded-xl border border-equine-hairline bg-equine-card shadow-lg p-3" data-testid="quick-add-menu">
          <RecoveryStatus recovery={recovery} />
          {error && <p role="alert" className="text-sm">{error}</p>}
          {pendingCreate && <p className="text-sm">Confirm this item’s creation before making another change.</p>}
          {items.length === 0 && <div className="text-[12.5px] text-equine-inkMuted px-1 pb-2">No quick items yet. Add one below.</div>}
          <ul className="max-h-56 overflow-auto" role="listbox" aria-multiselectable="true">
            {items.map((i) => (
              <li key={i.id} className="flex items-center gap-2 px-1 py-1.5">
                <label className="flex-1 flex items-center gap-2 text-[13px] text-equine-ink cursor-pointer">
                  <input type="checkbox" disabled={!editable} checked={picked.includes(i.id)} onChange={() => toggle(i.id)} data-testid={`quick-item-${i.id}`} />
                  <span className="flex-1">{i.description}</span>
                  <span className="text-equine-inkMuted">{money(i.unit_amount)}</span>
                </label>
                <button type="button" disabled={!editable} onClick={() => onDelete(i.id)} className="text-[11.5px] text-equine-inkMuted underline" aria-label={`Remove ${i.description}`}>remove</button>
              </li>
            ))}
          </ul>
          <div className="flex items-center gap-2 pt-2 border-t border-equine-hairline mt-2">
            <input disabled={!editable} value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} placeholder="New quick item" className={`${input} flex-1 min-w-0`} data-testid="quick-item-new-desc" />
            <input disabled={!editable} type="text" inputMode="decimal" value={draft.unit_amount} onChange={(e) => setDraft({ ...draft, unit_amount: e.target.value })} placeholder="USD" className={`${input} w-24`} data-testid="quick-item-new-amount" />
            <button type="button" disabled={busy || (!pendingCreate && (!parentReady || !recovery.ready))} onClick={create} className="text-[12.5px] text-equine-inkMuted underline" data-testid="quick-item-create">{pendingCreate ? "Check saved item" : "Save"}</button>
          </div>
          <div className="pt-3 flex justify-end">
            <button type="button" onClick={add} disabled={!editable || picked.length === 0} className="btn-primary text-[12.5px] disabled:opacity-50" data-testid="quick-add-selected">Add {picked.length || ""} selected</button>
          </div>
        </div>
      )}
    </div>
  );
}

// B4 prep (29 Sep 2026) rewritten to the founder's 30 Sep notes: issue date
// and due date, quick-add lines, Save draft and Send as separate acts.
const emptyLine = (placeholder = false) => ({ id: sendRequestId(), description: "", quantity: "1", unit_amount: "", service_from: "", service_through: "", placeholder });
const emptyInvoiceForm = () => ({ owner_id: "", horse_id: "", issue_date: todayIso(), due_date: "", service_from: "", service_through: "", notes: "" });
const payerIdentificationHelp = "The displayed details cannot distinguish the payer. Review the eligible payer choices.";
const payerDisplay = (name, email) => [name?.trim(), email?.trim()].filter(Boolean).join(" · ");

function identifiableChoices(choices) {
  const key = payer => payerDisplay(payer.full_name, payer.email).normalize("NFC").replace(/\s+/gu, " ").toUpperCase().normalize("NFC");
  const accounts = new Map();
  for (const payer of choices) {
    const label = key(payer);
    if (!accounts.has(label)) accounts.set(label, new Set());
    accounts.get(label).add(payer.id);
  }
  return choices.filter(payer => {
    const label = key(payer);
    return label && accounts.get(label).size === 1;
  });
}

const payerKey = (payer) => payer.payer_assignment_id || payer.id;
const validPayerChoices = (data) => Array.isArray(data) && data.every((payer) =>
  payer && typeof payer.id === "string" && payer.id.trim() &&
  ["full_name", "email", "reviewed_terms"].every((field) => payer[field] == null || typeof payer[field] === "string") &&
  (payer.payer_assignment_id == null || (typeof payer.payer_assignment_id === "string" && payer.payer_assignment_id.trim() &&
    Number.isSafeInteger(payer.payer_assignment_version) && payer.payer_assignment_version > 0))) &&
  new Set(data.map(payerKey)).size === data.length;

export function NewInvoiceForm({ onCreated, onSendInvoice, catalogVersion = 0, draftOnly = false, draftScope = null, onAccessDenied }) {
  const user = useAuth()?.user;
  const [open, setOpen] = useState(false);
  const [payerChoices, setPayerChoices] = useState([]);
  const payers = useMemo(() => identifiableChoices(payerChoices), [payerChoices]);
  const heldPayers = payerChoices.length > payers.length;
  const [payerStatus, setPayerStatus] = useState("idle");
  const [payerRetry, setPayerRetry] = useState(0);
  const [horses, setHorses] = useState([]);
  const [quickItems, setQuickItems] = useState([]);
  const [form, setForm] = useState(emptyInvoiceForm);
  const [lines, setLines] = useState([emptyLine(true)]);
  const [showLineErrors, setShowLineErrors] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const [pendingCreate, setPendingCreate] = useState(null);
  const [recoveryEpoch, setRecoveryEpoch] = useState(0);
  const [fileStatus, setFileStatus] = useState({ ready: false, busy: false, files: [] });
  const attachmentRefs = form.attachment_refs || [];
  const changeAttachments = useCallback((change) => setForm((previous) => ({ ...previous,
    attachment_refs: change(previous.attachment_refs || []) })), []);
  const attachmentsReady = attachmentRefs.length === 0 || (!draftOnly && fileStatus.ready && !fileStatus.busy &&
    attachmentRefs.every((ref) => ref.private_draft_id === fileStatus.draftId && fileStatus.files.some((file) =>
      file.attachment_id === ref.private_attachment_id && file.state === "ready")));
  const pendingCreateRef = useRef(null);
  const draftArgs = draftOnly && draftScope ? [draftScope.requestConfig] : [];
  const captureDraft = () => draftOnly && draftScope ? draftScope.capture() : () => true;
  const denyDraft = (failure) => { if (draftOnly && [401, 403].includes(failure?.response?.status)) onAccessDenied?.(); };

  const recoveryValue = useMemo(() => ({ form, lines, open, pendingCreate }), [form, lines, open, pendingCreate]);
  const recovery = useProtectedDraft({ adapter: "invoice_composer", value: recoveryValue, resetToken: recoveryEpoch,
    onRestore: (value) => {
      if (value.form) setForm(value.form);
      if (Array.isArray(value.lines)) setLines(value.lines);
      setPendingCreate(value.pendingCreate || null); pendingCreateRef.current = value.pendingCreate || null;
      setOpen(true);
    }, onLock: () => { setForm(emptyInvoiceForm()); setLines([emptyLine(true)]); setPendingCreate(null); pendingCreateRef.current = null; setOpen(false); if (draftOnly) draftScope?.lock(); }, label: "Invoice", onSubmit: () => submit("draft"), onDiscard: () => reset() });

  const loadQuick = () => api.get("/invoices/quick-items").then((r) => setQuickItems(Array.isArray(r.data) ? r.data : [])).catch(() => setQuickItems([]));
  useEffect(() => {
    let current = true;
    const scopeCurrent = captureDraft();
    setPayerChoices([]);
    if (draftOnly) { setHorses([]); setQuickItems([]); }
    setPayerStatus(open ? "loading" : "idle");
    if (open) {
      api.get(draftOnly ? "/billing/drafts/options" : "/invoices/payers", ...draftArgs).then(({ data }) => {
        if (!current || !scopeCurrent()) return;
        const choices = draftOnly ? data?.payers : data;
        if (!validPayerChoices(choices) || (draftOnly && (!Array.isArray(data?.horses) || !Array.isArray(data?.quick_items)))) { setPayerStatus("error"); return; }
        setPayerChoices(choices);
        if (draftOnly) { setHorses(data.horses); setQuickItems(data.quick_items); }
        setPayerStatus("ready");
      }).catch((failure) => { if (current && scopeCurrent()) { setPayerStatus("error"); denyDraft(failure); } });
    }
    return () => { current = false; };
    // The dedicated workspace remounts on actor/facility/capability changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, catalogVersion, payerRetry, user?.id, user?.barn_id, draftOnly]);
  useEffect(() => {
    if (draftOnly) return;
    setHorses([]); setQuickItems([]);
    if (!open) return;
    let current = true;
    api.get("/horses").then((r) => { if (current) setHorses(Array.isArray(r.data) ? r.data : []); }).catch(() => { if (current) setHorses([]); });
    api.get("/invoices/quick-items").then((r) => { if (current) setQuickItems(Array.isArray(r.data) ? r.data : []); }).catch(() => { if (current) setQuickItems([]); });
    return () => { current = false; };
  }, [open, catalogVersion, user?.id, user?.barn_id, draftOnly]);

  const ownerHorses = horses.filter((h) => form.payer_assignment_id ? h.id === form.horse_id : !form.owner_id || h.owner_id === form.owner_id || h.primary_owner_id === form.owner_id || (h.owner_user_ids || []).includes(form.owner_id));
  const lineResults = lines.map(validateInvoiceDraftLine);
  const defaultServicePeriod = invoiceServicePeriod(form);
  const lineServicePeriods = lines.map(invoiceServicePeriod);
  const subtotal = invoiceDraftSubtotal(lineResults);
  const selectedPayerKey = form.payer_assignment_id || form.owner_id;
  const selectedPayer = payers.find((payer) => payerKey(payer) === selectedPayerKey);
  const payersAvailable = payerStatus === "ready" && payers.length > 0;
  const missingPayerSelection = Boolean(selectedPayerKey) && !selectedPayer;
  const payerName = payers.find((p) => p.id === form.owner_id)?.full_name;
  const choosePayer = (key) => {
    if (!payersAvailable) return;
    const selected = payers.find((p) => payerKey(p) === key);
    setForm({ ...form, owner_id: selected?.id || "", horse_id: selected?.horse_id || "",
      payer_assignment_id: selected?.payer_assignment_id || null, payer_assignment_version: selected?.payer_assignment_version || null,
      rider_id: selected?.rider_id || null, student_profile_id: selected?.student_profile_id || null, billing_agreement_id: selected?.billing_agreement_id || null });
  };

  const addQuick = (items) => {
    const fresh = items.map((i) => ({ ...emptyLine(), description: i.description, unit_amount: String(i.unit_amount), catalog_item_id: i.id }));
    // Replace only the untouched starter row. Incomplete rows the person
    // actually added or edited remain visible and must be fixed or removed.
    setLines((prev) => [...prev.filter((l) => !l.placeholder), ...fresh]);
  };
  const editLine = (id, field, value) => setLines((prev) => prev.map((line) => line.id === id ? { ...line, [field]: value, placeholder: false } : line));
  const createQuick = async (body) => { await api.post("/invoices/quick-items", body); await loadQuick(); };
  const deleteQuick = async (id) => { await api.delete(`/invoices/quick-items/${id}`); await loadQuick(); };

  const reset = () => { setPendingCreate(null); pendingCreateRef.current = null; setRecoveryEpoch((n) => n + 1); setForm(emptyInvoiceForm()); setLines([emptyLine(true)]); setShowLineErrors(false); setOpen(false); };

  const finishCreated = async (created, mode, current = () => true) => {
    if (!current()) return false;
    await recovery.complete();
    if (!current()) return false;
    reset(); onCreated();
    if (mode === "send" && !draftOnly) {
      if (attachmentRefs.length && !invoiceAttachmentList(created.attachments)?.length) {
        toast.warning("The draft was saved. Refresh its attachments before reviewing and sending; nothing was sent.");
        return true;
      }
      if (created.attachments?.length) toast.success(`Draft ${created.invoice_number || ""} saved. Review its attachments and recipient before sending.`.replace(/\s+/g, " "));
      await onSendInvoice({ ...created, owner_name: payerName }, null);
    }
    else toast.success(`Draft ${created.invoice_number || ""} saved. It is not sent yet.`.replace(/\s+/g, " "));
    return true;
  };
  const reconcileCreation = async () => {
    const attempt = pendingCreateRef.current;
    if (!attempt) return false;
    const current = captureDraft();
    if (!current()) return false;
    setSaving(true); setError(null);
    try {
      const { data } = await api.get(`/invoices/create-receipts/${encodeURIComponent(attempt.request_id)}`, ...draftArgs);
      if (!current()) return false;
      if (data.state === "complete" && data.invoice) return await finishCreated(data.invoice, "draft", current);
      setError("The creation outcome is still pending. Keep this request for reconciliation; another invoice has not been created.");
    } catch (failure) {
      if (current()) { setError("The creation outcome cannot yet be confirmed. Check this same request again before creating another invoice."); denyDraft(failure); }
    } finally { if (current()) setSaving(false); }
    return false;
  };
  const submit = async (mode) => {
    if (draftOnly) mode = "draft";
    const current = captureDraft();
    if (!current()) return false;
    if (pendingCreateRef.current) return reconcileCreation();
    if (!recovery.ready || saving || fileStatus.busy) return false;
    if (!payersAvailable || missingPayerSelection) { setError("Choose an available payer after the eligible payer list loads. Your invoice inputs have not been changed."); return false; }
    if (!attachmentsReady) { setError(draftOnly ? "This retained input includes attachments that draft preparation cannot share. Keep it private and return to an authorized issuer for review." : "Wait for every selected file to be privately saved before saving the invoice."); return false; }
    setShowLineErrors(true);
    if ([defaultServicePeriod, ...lineServicePeriods].some((period) => Object.keys(period.errors).length)) {
      setError("Correct the service dates below before saving. Your dates and invoice lines have been kept.");
      return false;
    }
    if (lineResults.some((r) => !r.item) || !lines.length || subtotal === null) {
      setError("Correct the invoice lines below or remove an unwanted line before saving. No lines have been discarded.");
      return false;
    }
    // Quantity and price are the inputs. The server computes each amount and
    // the saved invoice total; never send a stale client line-total override.
    const items = lineResults.map((r, index) => ({ ...r.item, ...lineServicePeriods[index].fields }));
    if (!form.owner_id || (mode === "send" && !form.due_date) || items.length === 0) { setError("Choose who to bill and at least one line with an amount. A due date is required before sending."); return false; }
    setSaving(true);
    setError(null);
    let submitted = false;
    try {
      const body = {
        owner_id: form.owner_id, horse_id: form.horse_id || null, items,
        issue_date: form.issue_date || todayIso(), due_date: form.due_date,
        ...defaultServicePeriod.fields,
        notes: form.notes.trim() || null, status: "draft",
        ...(attachmentRefs.length ? { attachment_refs: attachmentRefs } : {}),
        ...(form.payer_assignment_id ? { payer_assignment_id: form.payer_assignment_id, payer_assignment_version: form.payer_assignment_version,
          rider_id: form.rider_id || null, student_profile_id: form.student_profile_id || null, billing_agreement_id: form.billing_agreement_id || null } : {}),
      };
      const attempt = { request_id: sendRequestId(), body, phase: "submitted" };
      pendingCreateRef.current = attempt; setPendingCreate(attempt);
      // Keep the command identity private before the POST. An uncertain result
      // is only reconciled; recovery never creates or sends an invoice itself.
      await recovery.preserve({ form, lines, open: true, pendingCreate: attempt });
      if (!current()) return false;
      submitted = true;
      const { data: created } = await api.post("/invoices", { ...body, request_id: attempt.request_id }, ...draftArgs);
      return await finishCreated(created, mode, current);
    } catch (err) {
      if (!current()) return false;
      denyDraft(err);
      const detail = err?.response?.data?.detail;
      const status = err?.response?.status;
      if (!submitted || (status && status >= 400 && status < 500 && status !== 408 && status !== 409 && status !== 429)) {
        pendingCreateRef.current = null; setPendingCreate(null);
      }
      setError(typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map((e) => e.msg).join(" ") : !submitted ? (err.message || "Private recovery is unavailable. The invoice was not submitted.") : "Could not save the invoice.");
    } finally { if (current()) setSaving(false); }
    return false;
  };

  const input = "w-full bg-equine-soft border border-equine-hairline rounded-lg px-3 py-2.5 text-equine-ink outline-none text-[14px] min-h-[44px]";
  const label = "text-[10.5px] uppercase tracking-[0.22em] text-equine-inkMuted mb-1 block";
  return (
    <div className="mb-8" data-testid="new-invoice">
      <button type="button" onClick={() => open ? recovery.guardLeave(() => setOpen(false)) : setOpen(true)} className="btn-secondary text-[12.5px]" data-testid="new-invoice-toggle">{open ? "Close" : "New invoice"}</button>
      {open && (
        <form noValidate onSubmit={(e) => { e.preventDefault(); submit(draftOnly ? "draft" : "send"); }} className="mt-4 grid grid-cols-1 md:grid-cols-4 gap-3 rounded-xl border border-equine-hairline p-4" data-testid="new-invoice-form">
          <RecoveryStatus recovery={recovery} className="md:col-span-4" />
          {pendingCreate && <div role="alert" className="md:col-span-4 rounded-lg border border-equine-hairline p-3 text-sm">This invoice submission needs confirmation. Checking it will not create or send another invoice.
            <button type="button" disabled={saving} className="btn-secondary ml-2" onClick={reconcileCreation}>Check invoice creation</button>
          </div>}
          <fieldset disabled={!recovery.ready || saving || fileStatus.busy || Boolean(pendingCreate)} className="contents">
          <div className="md:col-span-2">
            <label className={label} htmlFor="new-invoice-owner">Bill to</label>
            <select id="new-invoice-owner" value={selectedPayerKey} disabled={!payersAvailable} aria-busy={payerStatus === "loading"}
              aria-describedby="new-invoice-payer-status" onChange={(e) => choosePayer(e.target.value)} className={input} data-testid="new-invoice-owner">
              <option value="">{payerStatus === "loading" ? "Loading eligible payers…" : payerStatus === "error" ? "Payer list unavailable" : payerStatus === "ready" && !payerChoices.length ? "No eligible payers" : "Bill to…"}</option>
              {missingPayerSelection && <option value={selectedPayerKey} disabled>Saved payer selection (not currently available)</option>}
              {payers.map((p) => <option key={payerKey(p)} value={payerKey(p)}>{payerDisplay(p.full_name, p.email)}{p.payer_assignment_id ? ` · ${p.reviewed_terms || "Designated payer"}` : ""}</option>)}
            </select>
            <div id="new-invoice-payer-status" className="mt-2 text-[12.5px] text-equine-inkMuted" role={payerStatus === "error" ? "alert" : "status"}>
              {payerStatus === "loading" && <p>Loading eligible payers. You can keep editing this invoice.</p>}
              {payerStatus === "error" && <p>Could not load eligible payers. Retry to check who can be billed. Your invoice inputs have not been changed.</p>}
              {heldPayers && <p>Some payer choices lack distinguishing details or have the same label. Review their names and contact details, then retry the payer list.</p>}
              {payerStatus === "ready" && !payerChoices.length && <p>No eligible payers are available in this facility. Payers must meet adult billing eligibility requirements and have access to this facility. Horse owners and parents/guardians may be billed directly; other payers need an accepted billing responsibility. You can keep editing this invoice. Check the private draft status above before leaving this page.</p>}
              {payersAvailable && missingPayerSelection && <p>The saved payer selection is not in the current eligible list. Choose an available payer before creating or sending the invoice. Your other invoice inputs have not been changed.</p>}
            </div>
            {(payerStatus === "error" || (payerStatus === "ready" && (!payers.length || heldPayers))) &&
              <button type="button" className="text-[12.5px] underline min-h-[44px]" onClick={() => setPayerRetry((value) => value + 1)}>Retry payer list</button>}
          </div>
          <div className="md:col-span-2">
            <span className={label}>Horse (optional)</span>
            <select disabled={Boolean(form.payer_assignment_id)} value={form.horse_id} onChange={(e) => setForm({ ...form, horse_id: e.target.value })} className={input} data-testid="new-invoice-horse">
              <option value="">Horse (optional)</option>
              {ownerHorses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select>
          </div>
          <div>
            <span className={label}>Invoice date</span>
            <input type="date" value={form.issue_date} onChange={(e) => setForm({ ...form, issue_date: e.target.value })} className={input} aria-label="Invoice date" data-testid="new-invoice-issue" />
          </div>
          <div>
            <span className={label}>Due date</span>
            <input type="date" value={form.due_date} onChange={(e) => setForm({ ...form, due_date: e.target.value })} className={input} aria-label="Due date" data-testid="new-invoice-due" />
          </div>
          <div className="md:col-span-4 grid grid-cols-1 md:grid-cols-2 gap-3 rounded-lg border border-equine-hairline p-3">
            <p className="md:col-span-2 text-[12.5px] text-equine-inkMuted">Service dates (optional). These dates apply to every line unless that line has its own dates. Use YYYY-MM-DD; a start date alone means one day.</p>
            {[['service_from', 'Service from'], ['service_through', 'Service through']].map(([field, title]) => {
              const dateError = showLineErrors && defaultServicePeriod.errors[field];
              return <label key={field}><span className={label}>{title}</span>
                <input type="text" placeholder="YYYY-MM-DD" value={form[field] || ""} onChange={(e) => setForm({ ...form, [field]: e.target.value })} className={input}
                  aria-label={title} aria-invalid={Boolean(dateError)} aria-describedby={dateError ? `invoice-${field}-error` : undefined} data-testid={`new-invoice-${field}`} />
                {dateError && <span id={`invoice-${field}-error`} className="text-equine-clay text-[12px]">{dateError}</span>}
              </label>;
            })}
          </div>
          </fieldset>
          <div className="md:col-span-2 flex items-end">
            {draftOnly ? <div className="flex gap-2 flex-wrap" aria-label="Available catalogue items">
              {quickItems.map((item) => <button key={item.id} type="button" className="btn-secondary text-sm"
                disabled={!recovery.ready || saving || Boolean(pendingCreate)} onClick={() => addQuick([item])}>Add {item.description} · {money(item.unit_amount)}</button>)}
            </div> : <QuickAdd items={quickItems} onAdd={addQuick} onCreate={createQuick} onDelete={deleteQuick} onRefresh={loadQuick} parentReady={recovery.ready && !saving && !fileStatus.busy && !pendingCreate} />}
          </div>
          <fieldset disabled={!recovery.ready || saving || fileStatus.busy || Boolean(pendingCreate)} className="contents">
          {lines.map((l, i) => {
            const result = lineResults[i];
            const errors = showLineErrors ? result.errors : {};
            return (
              <fieldset key={l.id} className="md:col-span-4 grid grid-cols-2 md:grid-cols-6 gap-3 border border-equine-hairline rounded-lg p-3" data-testid={`new-invoice-line-${i}`}>
                <legend className="text-[12px] px-1">Line {i + 1} · <span>{l.catalog_item_id ? "Catalogue item" : "Manual entry"}</span></legend>
                <label className="col-span-2 md:col-span-3"><span className={label}>Description</span>
                  <input aria-label={`Line ${i + 1} description`} aria-invalid={Boolean(errors.description)} aria-describedby={errors.description ? `line-${l.id}-description-error` : undefined} value={l.description} onChange={(e) => editLine(l.id, "description", e.target.value)} placeholder="Board, October" className={input} data-testid={`new-invoice-line-desc-${i}`} />
                  {errors.description && <span id={`line-${l.id}-description-error`} className="text-equine-clay text-[12px]">{errors.description}</span>}
                </label>
                <label><span className={label}>Quantity</span>
                  <input aria-label={`Line ${i + 1} quantity`} aria-invalid={Boolean(errors.quantity)} aria-describedby={errors.quantity ? `line-${l.id}-quantity-error` : undefined} type="text" inputMode="decimal" value={l.quantity} onChange={(e) => editLine(l.id, "quantity", e.target.value)} className={input} data-testid={`new-invoice-line-quantity-${i}`} />
                  {errors.quantity && <span id={`line-${l.id}-quantity-error`} className="text-equine-clay text-[12px]">{errors.quantity}</span>}
                </label>
                <label><span className={label}>Unit price (USD)</span>
                  <input aria-label={`Line ${i + 1} unit price in USD`} aria-invalid={Boolean(errors.unit_amount)} aria-describedby={errors.unit_amount ? `line-${l.id}-price-error` : undefined} type="text" inputMode="decimal" value={l.unit_amount} onChange={(e) => editLine(l.id, "unit_amount", e.target.value)} className={input} data-testid={`new-invoice-line-amount-${i}`} />
                  {errors.unit_amount && <span id={`line-${l.id}-price-error`} className="text-equine-clay text-[12px]">{errors.unit_amount}</span>}
                </label>
                <div className="col-span-2 md:col-span-1"><span className={label}>Line total</span>
                  <output aria-label={`Line ${i + 1} total`} className="block py-2.5" data-testid={`new-invoice-line-total-${i}`}>{result.cents === null ? "—" : money(result.cents / 100)}</output>
                  <button type="button" onClick={() => setLines((prev) => prev.filter((line) => line.id !== l.id))} className="text-[12px] underline min-h-[44px]" aria-label={`Remove line ${i + 1}`} data-testid={`new-invoice-remove-line-${i}`}>Remove line</button>
                </div>
                {errors.amount && <p className="col-span-2 md:col-span-6 text-equine-clay text-[12px]">{errors.amount}</p>}
                {[['service_from', 'Service from (optional override)'], ['service_through', 'Service through (optional override)']].map(([field, title]) => {
                  const dateError = showLineErrors && lineServicePeriods[i].errors[field];
                  return <label key={field} className="col-span-2"><span className={label}>{title}</span>
                    <input type="text" placeholder="YYYY-MM-DD" value={l[field] || ""} onChange={(e) => editLine(l.id, field, e.target.value)} className={input}
                      aria-label={`Line ${i + 1} ${title.toLowerCase()}`} aria-invalid={Boolean(dateError)} aria-describedby={dateError ? `line-${l.id}-${field}-error` : undefined} data-testid={`new-invoice-line-${field}-${i}`} />
                    {dateError && <span id={`line-${l.id}-${field}-error`} className="text-equine-clay text-[12px]">{dateError}</span>}
                  </label>;
                })}
                <p className="col-span-2 text-[12px] text-equine-inkMuted self-center" data-testid={`new-invoice-line-service-period-${i}`}>{invoiceServicePeriodText(l, form)}</p>
              </fieldset>
            );
          })}
          <div className="md:col-span-4 flex items-center justify-between gap-3 flex-wrap">
            <button type="button" onClick={() => setLines([...lines, emptyLine()])} className="text-[12.5px] text-equine-inkMuted underline" data-testid="new-invoice-add-line">Add a line</button>
            <div className="text-[13px] text-equine-inkMuted" data-testid="new-invoice-subtotal">Subtotal {subtotal === null ? "—" : money(subtotal)} · the payer pays this plus the platform service fee</div>
          </div>
          <textarea value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} placeholder="Notes to the owner (optional)" rows={2} className={`${input} md:col-span-4`} data-testid="new-invoice-notes" />
          </fieldset>
          {user && !draftOnly && <InvoiceDraftAttachments selected={attachmentRefs} onChange={changeAttachments} onStatus={setFileStatus}
            disabled={!recovery.ready || saving || Boolean(pendingCreate)} />}
          {error && <div className="md:col-span-4 text-[12.5px] text-equine-clay" role="alert" data-testid="new-invoice-error">{error}</div>}
          <div className="md:col-span-4 flex flex-wrap items-center gap-3">
            {!draftOnly && <button type="submit" disabled={!recovery.ready || saving || fileStatus.busy || !attachmentsReady || Boolean(pendingCreate) || !payersAvailable || missingPayerSelection} className="btn-primary text-[12.5px] disabled:opacity-50" data-testid="new-invoice-send">{saving ? "Working…" : "Send invoice"}</button>}
            <button type="button" disabled={!recovery.ready || saving || fileStatus.busy || !attachmentsReady || Boolean(pendingCreate) || !payersAvailable || missingPayerSelection} onClick={() => submit("draft")} className="btn-secondary text-[12.5px] disabled:opacity-50" data-testid="new-invoice-submit">Save draft</button>
            {!draftOnly && attachmentRefs.length > 0 && <p className="text-sm basis-full">Send saves this draft first, then asks you to review its attachments and recipient. Nothing is shared before you approve.</p>}
            <span className="text-[12px] text-equine-inkMuted basis-full sm:basis-auto">{draftOnly ? "Preparation only. An authorized issuer must review and send this draft; it is not visible to the payer yet." : "A draft is not visible to the owner until you send it."}</span>
          </div>
        </form>
      )}
    </div>
  );
}

const groupKey = (inv, by) => (by === "horse" ? (inv.horse_id || "none") : (inv.owner_id || "none"));
const groupName = (inv, by) => (by === "horse" ? (inv.horse_name || (inv.horse_id ? inv.horse_id : "No horse")) : (inv.owner_name || inv.owner_id || "Unknown owner"));

export default function Billing() {
  const user = useAuth()?.user;
  if (isMinorAccount(user) || user?.billing_capabilities?.manage_invoices === false) {
    return <div role="status" className="p-6">
      <h1 className="font-display text-2xl">Billing is unavailable for this account</h1>
      <p className="mt-2 text-sm">Contact a facility manager if you need help with billing access.</p>
    </div>;
  }
  return <BillingWorkspace key={JSON.stringify([user?.id, user?.barn_id, user?.role])} user={user} />;
}

function BillingWorkspace({ user }) {
  const [invoices, setInvoices] = useState([]);
  const [invoiceLoadStatus, setInvoiceLoadStatus] = useState("loading");
  const [draftFocus, setDraftFocus] = useState(null);
  const [groupBy, setGroupBy] = useState("owner");
  const [expanded, setExpanded] = useState({});
  const [pendingSend, setPendingSend] = useState(null);
  const [attachmentReview, setAttachmentReview] = useState(null);
  const [catalogVersion, setCatalogVersion] = useState(0);
  const sendAttempts = useRef({});
  const [sendDraft, setSendDraft] = useState({});
  const [sendEpoch, setSendEpoch] = useState(0);
  const sendRecovery = useProtectedDraft({ adapter: "invoice_send_attempts", value: { attempts: sendDraft }, resetToken: sendEpoch,
    label: "Invoice notification requests", onRestore: (value) => { sendAttempts.current = value.attempts || {}; setSendDraft(value.attempts || {}); },
    onLock: () => { sendAttempts.current = {}; setSendDraft({}); }, onSubmit: async () => false });
  const activeSends = useRef(new Set());
  const [sending, setSending] = useState({});
  const load = () => {
    setInvoiceLoadStatus("loading");
    return api.get("/invoices").then((r) => {
      if (!Array.isArray(r.data)) { setInvoiceLoadStatus("error"); return; }
      setInvoices(r.data); setInvoiceLoadStatus("ready");
    }).catch(() => setInvoiceLoadStatus("error"));
  };
  useEffect(() => { load(); }, []);

  const openPreparedDraft = async (id) => {
    const { data } = await api.get("/invoices");
    const rows = Array.isArray(data) ? data : [];
    const target = rows.find((invoice) => invoice.id === id);
    if (!target) throw new Error("This saved draft is not available in the current invoice list.");
    setInvoices(rows); setInvoiceLoadStatus("ready");
    setExpanded((old) => ({ ...old, [groupKey(target, groupBy)]: true }));
    setDraftFocus((old) => ({ id, request: (old?.request || 0) + 1 }));
  };


  const doSend = async (inv, { action = "send", requestId, issueDate, dueDate, attachmentReviewHash, agingBasisVersion, taxReviewVersion } = {}) => {
    const previousAttempt = sendAttempts.current[inv.id];
    const receiptOnly = action === "check";
    if (activeSends.current.has(inv.id)) return false;
    if (action === "send" && previousAttempt) return false;
    if (action !== "send" && (!requestId || requestId !== previousAttempt?.request_id)) return false;
    if (!receiptOnly && !["draft", "open", "overdue"].includes(inv.status)) return false;
    activeSends.current.add(inv.id);
    setSending((prev) => ({ ...prev, [inv.id]: true }));
    // Retain the same command after a lost response; a later deliberate
    // Send again starts a new command only once a receipt was obtained.
    let submitted = false;
    const body = previousAttempt || { request_id: sendRequestId(), ...(issueDate ? { issue_date: issueDate } : {}), ...(dueDate ? { due_date: dueDate } : {}),
      ...(attachmentReviewHash ? { attachment_review_hash: attachmentReviewHash } : {}),
      ...(taxReviewVersion ? { tax_review_version: taxReviewVersion } : {}),
      ...(agingBasisVersion ? { aging_basis_version: agingBasisVersion } : {}) };
    sendAttempts.current[inv.id] = body;
    setSendDraft({ ...sendAttempts.current });
    try {
      await sendRecovery.preserve({ attempts: { ...sendAttempts.current } });
      submitted = true;
      const path = `/invoices/${inv.id}/send`;
      const { data } = receiptOnly
        ? await api.post(path, body, { params: { receipt_only: true } })
        : await api.post(path, body);
      delete sendAttempts.current[inv.id];
      showInvoiceSendOutcome(data, body.tax_review_version ? data.owner_name : inv.owner_name);
      return true;
    } catch (err) {
      const detail = err?.response?.data?.detail;
      const status = err?.response?.status;
      const agingChanged = status === 409 && detail?.code === "invoice_aging_basis_changed";
      const taxChanged = status === 409 && detail?.code === "invoice_tax_review_required";
      const rejected = status === 409 && detail?.code === "invoice_send_rejected";
      // Access and invoice lookup can fail before the server reads an earlier command.
      const accessDeniedBeforeReceipt = previousAttempt && [403, 404].includes(status);
      if ((receiptOnly && !rejected) || accessDeniedBeforeReceipt) {
        toast.error(typeof detail === "string" ? detail : "The original Send receipt is unconfirmed. Check again.");
        return false;
      }
      const payerChanged = status === 409 && ["invoice_responsibility_changed", "invoice_payer_unidentifiable"].includes(detail?.code);
      const denied = [400, 403, 404, 422].includes(status);
      const attachmentChanged = status === 422 && detail?.code === "invoice_attachment_review_required";
      const definitiveDenial = attachmentChanged || (denied && !(previousAttempt && body.tax_review_version));
      if ((!submitted && !previousAttempt) || definitiveDenial || rejected || agingChanged || taxChanged || payerChanged) delete sendAttempts.current[inv.id];
      toast.error(!submitted ? (err.message || "Private recovery is unavailable. No send was attempted.") :
        payerChanged && detail.code === "invoice_payer_unidentifiable" ? payerIdentificationHelp :
        payerChanged ? "Review the current payer and billing responsibility, then reopen Send." :
        taxChanged ? "Review the facility tax settings, then reopen Send to review the current tax details." :
        agingChanged ? "The facility timezone changed before issuing. Open Send and review the current due date and timezone before sending again." :
        rejected ? "The invoice changed before sending. Review its current details and attachments before starting a new send." :
        attachmentChanged ? "Review the current attachments and payer before sending this invoice." :
        typeof detail === "string" ? detail : "The invoice is saved, but its notification outcome is unknown. Check the original Send receipt.");
      return false;
    } finally {
      setSendDraft({ ...sendAttempts.current });
      if (submitted && Object.keys(sendAttempts.current).length === 0) { await sendRecovery.complete(); setSendEpoch((n) => n + 1); }
      else await sendRecovery.update({ attempts: { ...sendAttempts.current } }).catch(() => {});
      activeSends.current.delete(inv.id);
      setSending((prev) => ({ ...prev, [inv.id]: false }));
      setPendingSend(null);
      load();
    }
  };
  const send = (inv, attachmentReviewHash) => {
    if (inv.status === "paid" || sendAttempts.current[inv.id]) return false;
    if (inv.attachments?.length && !attachmentReviewHash) { setAttachmentReview(inv); return; }
    if (inv.status === "draft" || !isInvoiceDate(inv.due_date)) { setPendingSend({ ...inv, attachment_review_hash: attachmentReviewHash }); return; }
    return doSend(inv, { attachmentReviewHash });
  };

  const sum = (s) => invoices.filter((i) => i.status === s).reduce((a, i) => a + (Number(i.total) || 0), 0);
  // Unknown facility aging is disclosed separately from a confirmed overdue balance.
  const overdue = invoices.filter((inv) => ["past_due", "unavailable"].includes(invoiceAgingState(inv)));
  const totals = { open: outstandingSummary(invoices), overdue: outstandingSummary(overdue, { requireAging: true }), payments: recordedPaymentSummary(invoices), draft: sum("draft") };

  const groups = useMemo(() => {
    const map = new Map();
    for (const inv of invoices) {
      const k = groupKey(inv, groupBy);
      if (!map.has(k)) map.set(k, { key: k, name: groupName(inv, groupBy), rows: [] });
      const g = map.get(k);
      g.rows.push(inv);
    }
    return [...map.values()].map((group) => ({ ...group, outstanding: outstandingSummary(group.rows) })).sort((a, b) => a.name.localeCompare(b.name));
  }, [invoices, groupBy]);

  return (
    <div data-testid="billing-page">
      <div className="mb-4"><Logo size={68} /></div>
      <PageHeader eyebrow="Finance" title="Billing & Revenue" subtitle="Invoice status, overdue alerts and revenue per owner and horse." />
      <Link className="btn-secondary inline-block my-3" to="/billing/trainer-agreements">Trainer agreements</Link>

      {/* Barn Connect status (routes/billing.py): hidden for roles the backend refuses. */}
      <ConnectStatusPanel surface="barn" testid="barn-connect-status" className="!mb-8" />

      {Object.keys(sendDraft).length > 0 && <div className="mb-4 rounded-lg border border-equine-hairline p-3 text-sm" role="status">An invoice notification outcome needs confirmation. Choose Check original Send receipt to look up the recorded outcome. Eligible unpaid invoices also offer Retry original Send.
        <RecoveryStatus recovery={sendRecovery} />
      </div>}
      <NewInvoiceForm onCreated={load} onSendInvoice={send} catalogVersion={catalogVersion} />
      <AiInvoiceDraftPanel onCreated={load} onOpenDraft={openPreparedDraft} />
      <FinancialImportObservations />

      {["barn_owner", "barn_manager", "admin"].includes(user?.role) && <FacilityTaxSettings barnId={user.barn_id} newRequestId={sendRequestId} />}
      <BarnCatalogCard onChange={() => setCatalogVersion((v) => v + 1)} />
      <BarnRecurringChargesCard catalogVersion={catalogVersion} onGenerated={load} />

      <div className="grid grid-cols-1 md:grid-cols-4 gap-5 mb-8">
        <Card><div className="label-eyebrow">Open service balance</div><div className="font-display text-4xl mt-2 text-equine-lilac"><OutstandingBalance summary={totals.open} testId="billing-open-balance" /></div></Card>
        <Card><div className="label-eyebrow">Overdue service balance</div><div className="font-display text-4xl mt-2 text-equine-clay"><OutstandingBalance summary={totals.overdue} testId="billing-overdue-balance" /></div></Card>
        <Card><div className="label-eyebrow">Recorded payments (USD)</div>
          <div data-testid="billing-recorded-payments">
            <div className="font-display text-4xl mt-2 text-equine-sage">
              {invoiceLoadStatus === "loading" ? "Loading…" : invoiceLoadStatus !== "ready" || totals.payments.overflow || (totals.payments.reviewCount > 0 && !totals.payments.knownCount)
                ? "Unavailable" : totals.payments.reviewCount ? "Needs review" : invoiceMoney(totals.payments.payments)}
            </div>
            {invoiceLoadStatus === "error" && <p className="text-sm">Could not refresh payment totals.</p>}
            {invoiceLoadStatus === "ready" && <>
              {totals.payments.overflow ? <p className="text-sm">Recorded amounts exceed the supported summary range.</p> : <>
                {totals.payments.reviewCount > 0 && <p className="text-sm">{totals.payments.reviewCount} {totals.payments.reviewCount === 1 ? "invoice needs" : "invoices need"} payment review{totals.payments.knownCount > 0 && <> · Known recorded payments {invoiceMoney(totals.payments.payments)}</>}</p>}
                {totals.payments.refunds > 0 && <p className="text-sm">Recorded refunds {invoiceMoney(totals.payments.refunds)}</p>}
                {totals.payments.returns > 0 && <p className="text-sm">Recorded returned payments {invoiceMoney(totals.payments.returns)}</p>}
              </>}
              <p className="text-xs mt-2">From available payment allocations in the invoices shown. Credits are excluded; refunds and returns are separate. This is not a processor settlement or net revenue report.</p>
            </>}
          </div>
        </Card>
        <Card><div className="label-eyebrow">Drafts</div><div className="font-display text-4xl mt-2 text-equine-inkMuted">{money(totals.draft)}</div></Card>
      </div>

      <Card>
        <div className="flex items-center justify-between gap-3 flex-wrap mb-4">
          <h2 className="font-display text-2xl">All Invoices</h2>
          <div className="flex items-center gap-2 text-[12.5px]" role="radiogroup" aria-label="Group invoices">
            <span className="text-equine-inkMuted">Group by</span>
            {["owner", "horse"].map((by) => (
              <button key={by} type="button" role="radio" aria-checked={groupBy === by} onClick={() => setGroupBy(by)} className={groupBy === by ? "btn-primary !py-1 !px-3 text-[12px]" : "btn-secondary !py-1 !px-3 text-[12px]"} data-testid={`group-by-${by}`}>{by === "owner" ? "Owner" : "Horse"}</button>
            ))}
          </div>
        </div>
        {attachmentReview && <InvoiceAttachmentReview key={attachmentReview.id} invoice={attachmentReview}
          onCancel={() => setAttachmentReview(null)} onConfirm={(review) => {
            setAttachmentReview(null);
            return send({ ...attachmentReview, attachments: review.attachments, owner_name: review.payer.display_name }, review.attachment_review_hash);
          }} />}
        {pendingSend && <SendDatePrompt key={pendingSend.id} inv={pendingSend} onChoose={(issueDate, dueDate, agingBasisVersion, taxReviewVersion) =>
          doSend(pendingSend, { issueDate, dueDate, agingBasisVersion, taxReviewVersion, attachmentReviewHash: pendingSend.attachment_review_hash })} onCancel={() => setPendingSend(null)} />}
        {invoices.length === 0 && (
          <div className="py-8 text-center text-equine-inkMuted text-[13px]">No invoices yet.</div>
        )}
        {groups.map((g) => {
          const isOpen = expanded[g.key] ?? false;
          return (
            <div key={g.key} className="hairline" data-testid={`invoice-group-${g.key}`}>
              <button type="button" onClick={() => setExpanded({ ...expanded, [g.key]: !isOpen })} aria-expanded={isOpen} className="w-full py-3 flex items-center gap-3 text-left" data-testid={`invoice-group-toggle-${g.key}`}>
                <ChevronDown strokeWidth={1.5} className={`w-4 h-4 shrink-0 text-equine-inkMuted transition-transform duration-200 ${isOpen ? "rotate-180" : ""}`} />
                <div className="flex-1 text-equine-ink">{g.name} <span className="text-[12px] text-equine-inkMuted">· {g.rows.length} invoice{g.rows.length === 1 ? "" : "s"}</span></div>
                <div className="text-[12.5px] text-equine-inkMuted">Outstanding service</div>
                <div className="font-display text-xl text-equine-ink min-w-24 text-right"><OutstandingBalance summary={g.outstanding} testId={`invoice-group-balance-${g.key}`} /></div>
              </button>
              {isOpen && <div className="pl-4">{g.rows.map((inv) => <InvoiceRow key={inv.id} inv={inv} onChanged={load} onSend={send} onRecover={doSend} pendingRequest={sendDraft[inv.id]?.request_id} sending={sending[inv.id]} focusRequest={draftFocus?.id === inv.id ? draftFocus.request : null} onFocused={() => setDraftFocus(null)} />)}</div>}
            </div>
          );
        })}
      </Card>
    </div>
  );
}
