import { invoiceAgingText } from "../lib/invoiceAging";
import React, { useEffect, useMemo, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { Wallet, ChevronDown, CreditCard } from "lucide-react";
import { InvoiceLineItems } from "./InvoiceLineItems";
import { InvoiceTaxDetails } from "./FacilityInvoiceTax";
import { InvoiceBreakdown } from "./InvoiceBreakdown";
import { normalizeInvoiceForDisplay, isPastDue, statusTone, pastDueTone, pastDueWord } from "../lib/invoices";
import { useAuth } from "../context/AuthContext";
import { invoiceFinancialProjection, invoiceMoney } from "../lib/invoiceFinancialProjection";
import PaymentRailChooser, { availablePaymentRails } from "./PaymentRailChooser";
import OnlineRequiredNote from "./OnlineRequiredNote";
import { offlineAware, useOnline } from "../lib/onlineRequired";
import InvoiceAttachments from "./InvoiceAttachments";
import InvoiceDocumentActions from "./InvoiceDocumentActions";
import { refusalText } from "../lib/recordWrites";

const readableText = (value) => typeof value === "string" ? value.trim() : "";
const invoiceIssueDate = (value) => {
  const date = readableText(value);
  return /^\d{4}-\d{2}-\d{2}$/.test(date) && !Number.isNaN(Date.parse(date)) &&
    new Date(date).toISOString().slice(0, 10) === date ? fmtDate(date) : null;
};

/**
 * Phase 7D-1 — owner-facing billing summary, with payment since
 * FD-2026-09-28-39: an open or overdue invoice has a Pay control that shows
 * the barn's total, the platform service fee and what the owner pays, lets
 * them choose card or bank transfer, then opens Stripe Checkout. Card data
 * never touches this app. Refusals from the API (barn not onboarded, live
 * flag, guardian guard) are shown as returned; nothing is charged.
 */
function OwnerInvoiceRow({ inv, requestContext, requested = false }) {
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [open, setOpen] = useState(requested);
  useEffect(() => { if (requested) setOpen(true); }, [requested]);
  const [paying, setPaying] = useState(false);
  const [pricing, setPricing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  // FF-03-R008: paying needs a connection, so Pay and Continue are turned off, with the reason, while there is none.
  const online = useOnline();
  const d = normalizeInvoiceForDisplay(inv);
  const pastDue = isPastDue(inv);
  const financial = invoiceFinancialProjection(inv);
  const reference = readableText(inv.invoice_number);
  const issued = invoiceIssueDate(inv.issue_date);
  // Use only names supplied on this authorized invoice. The API may fall back
  // to a raw subject id when a name is missing; that is not a readable label.
  const horseName = readableText(inv.horse_name);
  const riderName = readableText(inv.rider_name);
  const payable = financial?.collectable === true && financial?.state === "payable" && ["open", "overdue"].includes(inv.status);
  const hold = financial?.collection_hold || (!financial ? "The current balance needs verification before payment." : null);
  const awaitingSettlement = inv.status !== "paid" && inv.payment_rail === "bank_transfer" && inv.settlement_status === "processing";

  let statusLabel = pastDueWord(inv) || (inv.status === "overdue" ? "open" : inv.status);
  if (awaitingSettlement) {
    statusLabel = "awaiting bank transfer";
  } else if (financial?.issuer_kind === "facility" && financial.state === "pending_confirmation" && ["open", "overdue"].includes(inv.status)) {
    statusLabel = "Confirmation pending";
  } else if (hold) {
    statusLabel = "Needs review";
  }

  const startPay = async () => {
    setNotice(null);
    setPricing(null);
    setPaying(true);
    try {
      const { data } = await api.get(`/invoices/${inv.id}/fee-preview`, requestContext);
      if (!mounted.current) return;
      const quote = { proceeds_cents: data?.amount_cents, platform_service_fee_cents: data?.fee_cents, buyer_price_cents: data?.buyer_price_cents,
        ach_discount_cents: data?.ach_discount_cents, ach_price_cents: data?.ach_price_cents, collectable: data?.collectable };
      const rails = availablePaymentRails(quote, data?.payment_options?.rails);
      if (data?.invoice_id !== inv.id || data?.currency !== "USD" || data?.merchant?.id !== financial?.issuer_id ||
          !readableText(data?.merchant?.display_name) || data?.collectable !== true || data?.payment_options?.status !== "ready" || !rails.length) {
        setNotice(data?.collectable === false && readableText(data?.collection_hold)
          ? data.collection_hold : "Payment options are unavailable. Contact the issuer before trying to pay. Nothing was charged.");
        setPaying(false);
        return;
      }
      setPricing({ ...quote, rails, merchant: data.merchant.display_name });
    } catch (err) {
      if (!mounted.current) return;
      setNotice(err?.response?.data?.detail || "Could not price this invoice. Nothing was charged.");
      setPaying(false);
    }
  };
  const confirm = async (rail) => {
    if (!mounted.current || busy || !online || !pricing || !availablePaymentRails(pricing, pricing.rails).some((r) => r.rail === rail)) return;
    setBusy(true);
    setNotice(null);
    try {
      const { data } = await api.post(`/invoices/${inv.id}/checkout`, { payment_rail: rail, ...(inv.payer_assignment_id ? { payer_assignment_version: inv.payer_assignment_version } : {}) }, requestContext);
      if (!mounted.current) return;
      if (data?.url) { window.location.assign(data.url); return; }
      setNotice("Checkout status is unavailable. Refresh your bills before trying again.");
    } catch (err) {
      // An object detail (503 payment_not_recorded) is shown by its words (refusalText), never as an object.
      if (mounted.current) setNotice(offlineAware(err, refusalText(err, "Payment status is unavailable. Refresh your bills before trying again.")));
    } finally {
      if (mounted.current) setBusy(false);
    }
  };
  return (
    <div className="hairline" data-testid={`owner-invoice-${inv.id}`}>
      <button
        onClick={() => setOpen((v) => !v)}
        data-testid={`invoice-expand-${inv.id}`}
        aria-expanded={open}
        className="w-full flex items-center gap-3 py-2.5 text-left"
      >
        <ChevronDown
          strokeWidth={1.5}
          className={`w-4 h-4 shrink-0 text-equine-inkMuted transition-transform duration-200 ${open ? "rotate-180" : ""}`}
        />
        <div className="flex-1 min-w-0">
          <div className="text-[15px] font-medium text-equine-ink break-words">{reference ? `Invoice ${reference}` : "Invoice reference unavailable"}</div>
          <div className="text-sm text-equine-inkMuted">{issued ? `Issued ${issued}` : "Issue date unavailable"}</div>
          {horseName && horseName !== inv.horse_id && <div className="text-sm text-equine-inkMuted break-words">Horse: {horseName}</div>}
          {riderName && riderName !== inv.rider_id && <div className="text-sm text-equine-inkMuted break-words">Rider: {riderName}</div>}
          <div className="text-[15px] text-equine-ink">{financial?.state === "payable" ? `${invoiceMoney(financial.quote.buyer_price_cents)} due` : `${invoiceMoney(Math.round(d.total * 100))} issued`}</div>
          {financial?.state === "payable" && <div className="text-sm text-equine-inkMuted">Includes {invoiceMoney(financial.quote.platform_service_fee_cents)} service fee</div>}
          <div className={`text-sm ${pastDue ? "text-equine-clay font-medium" : "text-equine-inkMuted"}`}>
            Due {inv.due_date ? fmtDate(inv.due_date) : "—"}{invoiceAgingText(inv) ? ` · ${invoiceAgingText(inv)}` : ""}
          </div>
        </div>
        <StatusPill tone={pastDue ? pastDueTone(inv, Boolean(hold)) : statusTone(inv.status === "overdue" ? "open" : inv.status)}>{statusLabel}</StatusPill>
      </button>
      {hold && <p className="pb-2 pl-7 text-sm text-equine-clay" data-testid={`owner-invoice-hold-${inv.id}`}>{hold}</p>}
      {payable && !awaitingSettlement && !paying && (
        <div className="pb-2 pl-7">
          <button type="button" onClick={startPay} disabled={!online} className="btn-primary text-sm !py-1.5 !px-3 inline-flex items-center gap-1.5 disabled:opacity-50" data-testid={`owner-invoice-pay-${inv.id}`}>
            <CreditCard strokeWidth={1.5} className="w-3.5 h-3.5" /> Pay
          </button>
        </div>
      )}
      {paying && pricing && pricing.collectable !== false && (
        <div className="pb-3 pl-7 pr-1">
          <p className="text-sm" data-testid={`owner-invoice-merchant-${inv.id}`}>Paying {pricing.merchant}</p>
          <PaymentRailChooser id={inv.id} pricing={pricing} rails={pricing.rails} sellerLabel="Remaining invoice amount" busy={busy} offline={!online} onConfirm={confirm} onCancel={() => { setPaying(false); setPricing(null); }} />
        </div>
      )}
      {!online && ((payable && !awaitingSettlement && !paying) || (paying && pricing)) && (
        <div className="pb-2 pl-7"><OnlineRequiredNote testId={`owner-invoice-online-required-${inv.id}`} /></div>
      )}
      {notice && (
        <div className="pb-2 pl-7 text-sm text-equine-clay" role="status" data-testid={`owner-invoice-notice-${inv.id}`}>{notice}</div>
      )}
      {open && (
        <div className="pb-3 pl-7 pr-1" data-testid={`owner-invoice-detail-${inv.id}`}>
          {/* The invoice's notes, as its PDF prints them: what the sender wrote on the invoice form, a recurring
              charge's description, or a credit's reason. Above the lines, as on the Billing page. */}
          {readableText(inv.notes) && (
            <section className="mb-2 text-sm text-equine-ink" aria-label="Invoice notes" data-testid={`owner-invoice-notes-${inv.id}`}>
              <h3 className="font-medium">Invoice Notes</h3>
              <p className="whitespace-pre-line break-words">{readableText(inv.notes)}</p>
            </section>
          )}
          <InvoiceLineItems invoiceId={inv.id} lines={d.lines} />
          <InvoiceBreakdown invoiceId={inv.id} {...d} totalLabel="Original invoice total" />
          {inv.status !== "draft" && inv.created_by_role !== "trainer" && <InvoiceTaxDetails details={inv.tax_details} />}
          <InvoiceAttachments invoiceId={inv.id} attachments={inv.attachments} />
          <InvoiceDocumentActions invoiceId={inv.id} invoiceNumber={inv.invoice_number} />
          {financial && <dl className="mt-3 space-y-1.5 border-t border-equine-hairline pt-3 text-sm" data-testid={`owner-invoice-balance-${inv.id}`}>
            {[
              ["Recorded payments", financial.recorded_payment_cents],
              ["Applied credits", financial.recorded_credit_cents],
              ["Discounts", financial.recorded_discount_cents],
              ["Returned payments", financial.recorded_return_cents],
              ["Recorded refunds", financial.recorded_refund_cents],
              ["Returned-payment fee still due", financial.returned_payment_fee_due_cents],
            ].filter(([, amount]) => Number.isSafeInteger(amount) && amount > 0).map(([label, amount]) => (
              <div key={label} className="flex items-center justify-between gap-3"><dt>{label}</dt><dd>{invoiceMoney(amount)}</dd></div>
            ))}
            {Number.isSafeInteger(financial.remaining_service_amount_cents) && <div className="flex items-center justify-between gap-3"><dt>Remaining service amount</dt><dd>{invoiceMoney(financial.remaining_service_amount_cents)}</dd></div>}
            {financial.state === "payable" && <>
              <div className="flex items-center justify-between gap-3"><dt>Service fee</dt><dd>{invoiceMoney(financial.quote.platform_service_fee_cents)}</dd></div>
              <div className="flex items-center justify-between gap-3 font-semibold"><dt>Amount due including service fee</dt><dd>{invoiceMoney(financial.quote.buyer_price_cents)}</dd></div>
            </>}
          </dl>}
        </div>
      )}
    </div>
  );
}

export default function OwnerBillingCard({ endpoint = "/billing/my-invoices", requestedInvoiceId = null }) {
  const user = useAuth()?.user;
  const barnId = user?.barn_id || user?.primary_barn_id || "primary";
  const context = `${user?.id || "signed-out"}:${barnId}:${user?.role || ""}:${user?.minor_status || ""}`;
  const [loadedContext, setLoadedContext] = useState(null);
  const [invoiceRows, setInvoices] = useState(null);
  const invoices = loadedContext === context ? invoiceRows : null;
  const requestContext = { _expectedUser: user?.id, _expectedBarn: user?.id ? barnId : undefined };
  const [billingError, setBillingError] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    setInvoices(null);
    setBillingError(false);
    api
      .get(endpoint, { _expectedUser: user?.id, _expectedBarn: user?.id ? barnId : undefined })
      .then((r) => {
        if (!active) return;
        // An unavailable or malformed response is not evidence of a zero balance.
        if (!Array.isArray(r.data)) throw new Error("Invalid invoice response");
        const rows = r.data;
        setLoadedContext(context);
        setInvoices(rows);
        // Founder notes, 30 Sep 2026: the barn sees "Sent, not viewed" until the
        // owner has had the invoice in front of them. First view wins; never blocks.
        rows.filter((i) => i.sent_at && !i.viewed_at).forEach((i) => { api.post(`/invoices/${i.id}/viewed`).catch(() => {}); });
      })
      .catch(() => { if (active) setBillingError(true); });
    return () => { active = false; };
  }, [loadAttempt, endpoint, context, user?.id, barnId]);

  const { balance, nextDue, needsReview } = useMemo(() => {
    let total = 0;
    let due = null;
    const seen = new Set();
    for (const inv of invoices || []) {
      const p = invoiceFinancialProjection(inv);
      if (!inv.id || seen.has(inv.id) || !p || p.currency !== "USD" || p.collection_hold ||
          !["payable", "zero_balance", "history"].includes(p.state)) {
        return { balance: null, nextDue: null, needsReview: true };
      }
      seen.add(inv.id);
      if (p.state !== "payable") continue;
      const amount = p.quote?.buyer_price_cents;
      if (!Number.isSafeInteger(amount) || amount < 0 || !Number.isSafeInteger(total + amount)) {
        return { balance: null, nextDue: null, needsReview: true };
      }
      total += amount;
      if (inv.due_date && (!due || inv.due_date < due)) due = inv.due_date;
    }
    return { balance: total / 100, nextDue: due, needsReview: false };
  }, [invoices]);

  return (
    <Card className="mb-8" data-testid="owner-billing-card">
      <div className="flex items-center gap-3 mb-5">
        <div className="w-10 h-10 rounded-xl bg-equine-soft border border-equine-hairline flex items-center justify-center">
          <Wallet strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
        </div>
        <div>
          <h2 className="font-display text-2xl text-equine-ink">Billing</h2>
          <div className="text-sm text-equine-inkMuted">Your invoices and balance with the barn.</div>
        </div>
      </div>

      {billingError && (
        <div className="py-6 text-center text-sm" role="alert" data-testid="owner-billing-error">
          <p className="text-equine-clay">We couldn&apos;t load your invoices. Your balance is unavailable.</p>
          <button type="button" className="btn-secondary mt-3" onClick={() => setLoadAttempt((attempt) => attempt + 1)}>Try Again</button>
        </div>
      )}

      {!billingError && invoices === null && (
        <div className="py-8 text-center text-equine-inkMuted text-sm">Loading your billing…</div>
      )}
      {invoices !== null && requestedInvoiceId && !invoices.some((row) => row.id === requestedInvoiceId) && <p role="status" className="mb-4">This invoice is not available to your account in the current facility. Check the selected facility or contact the issuer.</p>}

      {invoices !== null && invoices.length === 0 && (
        <div className="py-8 text-center text-equine-inkMuted text-sm" data-testid="owner-billing-empty">
          No invoices on file.
        </div>
      )}

      {invoices !== null && invoices.length > 0 && (
        <>
          <div className="grid grid-cols-2 gap-4 mb-5">
            <div className="bg-equine-soft/60 border border-equine-hairline rounded-xl px-4 py-3" data-testid="owner-balance">
              <div className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted mb-1">Amount due</div>
              <div className="font-display text-2xl text-equine-ink">{needsReview ? "Needs review" : invoiceMoney(Math.round(balance * 100))}</div>
              <p className="text-sm text-equine-inkMuted mt-1">{needsReview ? "A payment or adjustment needs reconciliation. Your full balance is unavailable; review the notes on each bill." : "Includes platform service fees on eligible invoices. Package purchases and provider invoices are separate."}</p>
            </div>
            <div className="bg-equine-soft/60 border border-equine-hairline rounded-xl px-4 py-3" data-testid="owner-next-due">
              <div className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted mb-1">Next due</div>
              <div className="font-display text-2xl text-equine-ink">{nextDue ? fmtDate(nextDue) : "—"}</div>
            </div>
          </div>

          <div className="space-y-1">
            {invoices.map((inv) => (
              <OwnerInvoiceRow key={`${context}:${inv.id}:${JSON.stringify([inv.status, inv.financial_projection, inv.payer_assignment_version])}`} inv={inv} requestContext={requestContext} requested={inv.id === requestedInvoiceId} />
            ))}
          </div>
        </>
      )}
    </Card>
  );
}
