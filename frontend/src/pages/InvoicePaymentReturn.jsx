/**
 * InvoicePaymentReturn — where Stripe Checkout sends an authorized payer back after
 * paying a barn invoice (/billing/invoices/:invoiceId) or a provider invoice
 * (/billing/provider-invoices/:invoiceId). Reads the payer's own invoices and
 * shows this one: paid with an itemised receipt (terms section 6), a bank
 * transfer still processing (terms 3.2), a returned transfer (3.4, 3.6), or a
 * checkout that was not completed. `?paid=1` means Checkout finished; the
 * webhook may not have landed yet, so a card payment is re-read a few times.
 */
import React, { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { CheckCircle2, ArrowRight, RefreshCw } from "lucide-react";
import { api } from "../lib/api";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { isPastDue, pastDueWord, paymentInFlightWord, disputeWord, invoiceAttentionTone } from "../lib/invoices";
import { invoiceFinancialProjection } from "../lib/invoiceFinancialProjection";

const cents = (c) => `$${(Number(c || 0) / 100).toFixed(2)}`;
const TONE = { paid: "success", open: "warning", overdue: "warning", refunded: "neutral", partially_refunded: "neutral", void: "neutral" };

// F-26-6: the headline follows the invoice's own state, never the query string alone.
export function headline(row, paid) {
  if (row === undefined) return "Loading…";
  if (row === null) return "We could not find this invoice.";
  if (row.financial_projection?.collection_hold) return row.financial_projection.collection_hold;
  if (row.status === "paid") return "Paid — thank you.";
  if (row.status === "refunded") return "This payment was refunded.";
  if (row.status === "partially_refunded") return "Part of this payment was refunded.";
  if (row.status === "void") return "This invoice was voided.";
  if (row.settlement_status === "returned") return "Your bank transfer was returned; the invoice is still due.";
  if (row.payment_rail === "bank_transfer" && row.settlement_status === "processing") return "Thanks — your bank transfer is processing.";
  if (paid) return "No completed payment has been confirmed yet.";
  return "No completed payment is confirmed for this invoice.";
}

export default function InvoicePaymentReturn({ kind = "barn" }) {
  const { user } = useAuth();
  const { invoiceId } = useParams();
  const [params] = useSearchParams();
  const paid = params.get("paid") === "1";
  const [result, setResult] = useState(null);
  const [tries, setTries] = useState(0);
  const [branding, setBranding] = useState(null);
  const listPath = kind === "provider" ? "/billing/my-provider-invoices" : "/billing/my-invoices";
  const title = kind === "provider" ? "Provider invoice" : "Barn invoice";
  const minor = isMinorAccount(user);
  const context = `${user?.id}:${user?.barn_id || user?.primary_barn_id || "primary"}:${user?.role}:${user?.minor_status || ""}:${kind}:${invoiceId}`;
  const row = result?.context === context ? result.row : undefined;
  const error = result?.context === context && result.error;
  const brand = branding?.context === context ? branding.value : null;
  const signedIn = Boolean(user?.id);

  useEffect(() => { setTries(0); }, [context]);
  useEffect(() => {
    let current = true;
    if (minor || !signedIn) return () => { current = false; };
    api.get(listPath).then(({ data }) => {
      if (!Array.isArray(data)) throw new Error("Invalid invoice response");
      if (current) setResult({ context, row: data.find((i) => i.id === invoiceId) || null });
    }).catch(() => { if (current) setResult({ context, error: true }); });
    return () => { current = false; };
  }, [context, invoiceId, listPath, minor, signedIn, tries]);
  useEffect(() => {
    let current = true;
    if (minor || !signedIn || kind !== "provider" || !row?.id) return () => { current = false; };
    api.get(`/provider-invoices/${row.id}/branding`).then((r) => {
      if (current) setBranding({ context, value: r.data || null });
    }).catch(() => { if (current) setBranding({ context, value: null }); });
    return () => { current = false; };
  }, [context, kind, row?.id, minor, signedIn]);
  useEffect(() => {
    if (!paid || !row || !["open", "overdue"].includes(row.status) || row.settlement_status === "returned" || row.payment_rail === "bank_transfer" || tries >= 5) return undefined;
    const t = setTimeout(() => setTries((n) => n + 1), 2000);
    return () => clearTimeout(t);
  }, [paid, row, tries]);

  const processing = row && row.status !== "paid" && row.payment_rail === "bank_transfer" && row.settlement_status === "processing";
  const returned = row && row.status !== "paid" && row.settlement_status === "returned";
  const unconfirmed = row && ["open", "overdue"].includes(row.status) && !processing && !returned;
  const charged = row?.amount_charged_cents ?? row?.buyer_price_cents;
  const totalCents = row ? Math.round(Number(row.total || 0) * 100) : 0;

  if (minor || !signedIn) return <p>Billing is not available on this account.</p>;

  return (
    <div data-testid="invoice-payment-return-page">
      <PageHeader eyebrow="Billing" title={title} subtitle={error ? "Invoice status is unavailable." : headline(row, paid)} />
      <Card>
        {error && <div role="alert"><p>We could not load the current invoice status. Try again before taking another payment action.</p><button className="btn-secondary mt-3" onClick={() => setTries((n) => n + 1)}>Try again</button></div>}
        {!error && row === undefined && <div className="text-[13px] text-equine-inkMuted">Loading…</div>}
        {row === null && <div className="text-[13px] text-equine-inkMuted" data-testid="invoice-payment-missing">We could not find this invoice on your account.</div>}
        {row && (
          <div data-testid={`invoice-payment-${row.id}`}>
            {kind === "provider" && brand && (brand.logo_url || brand.display_name) && (
              <div className="flex items-center gap-3 mb-4" data-testid="invoice-payment-branding">
                {brand.logo_url && <img src={brand.logo_url} alt="" className="h-10 w-auto rounded" data-testid="invoice-payment-logo" />}
                <div>
                  <div className="text-equine-ink text-[15px]">{brand.display_name}</div>
                  {brand.tagline && <div className="text-[12px] text-equine-inkMuted">{brand.tagline}</div>}
                </div>
              </div>
            )}
            <div className="flex items-center gap-3 mb-3">
              {row.status === "paid" && !row.financial_projection?.collection_hold ? <CheckCircle2 className="w-6 h-6 text-equine-sage" /> : <RefreshCw className="w-6 h-6 text-equine-inkMuted" />}
              <div>
                <div className="text-equine-ink text-[16px]">{kind === "provider" ? (row.branding?.business_name || row.provider_name || "Provider") : "Barn"} invoice</div>
                <div className="text-[12.5px] text-equine-inkMuted">{row.horse_name ? `${row.horse_name} · ` : ""}{row.due_date ? `Due ${row.due_date}` : ""}</div>
              </div>
              <StatusPill tone={invoiceAttentionTone(row, !invoiceFinancialProjection(row) || Boolean(row.financial_projection?.collection_hold)) || TONE[row.status] || "neutral"}>{paymentInFlightWord(row) || (row.financial_projection?.collection_hold ? "Needs review" : isPastDue(row) && !invoiceFinancialProjection(row) ? "Needs review" : disputeWord(row) || (returned ? (pastDueWord(row) === "overdue" ? "overdue · payment returned" : pastDueWord(row) || "payment returned") : pastDueWord(row) || (row.status === "overdue" ? "open" : row.status)))}</StatusPill>
            </div>
            {row.platform_service_fee_cents != null && !row.financial_projection?.collection_hold && (
              <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-0.5 text-[12.5px] mb-3 rounded-lg border border-equine-hairline px-3 py-2" data-testid="invoice-payment-receipt">
                <dt className="text-equine-inkMuted">Invoice total</dt>
                <dd className="text-equine-ink text-right">{cents(totalCents)}</dd>
                <dt className="text-equine-inkMuted">EquineSync platform service fee</dt>
                <dd className="text-equine-ink text-right">{cents(row.platform_service_fee_cents)}</dd>
                {row.discount_cents > 0 && (
                  <>
                    <dt className="text-equine-inkMuted">Bank transfer discount</dt>
                    <dd className="text-equine-ink text-right">{`−${cents(row.discount_cents)}`}</dd>
                  </>
                )}
                <dt className="text-equine-ink">You {row.status === "paid" ? "paid" : "pay"}</dt>
                <dd className="text-equine-ink text-right font-display">{cents(charged)}</dd>
              </dl>
            )}
            {processing && (
              <div className="text-[13px] text-equine-inkMuted" data-testid="invoice-payment-awaiting-settlement">
                Your bank transfer is processing. The invoice shows as paid once it settles, usually within 4 business days. Nothing further is needed from you.
              </div>
            )}
            {returned && (
              <div className="text-[13px] text-equine-inkMuted" data-testid="invoice-payment-returned">
                Your bank transfer was returned unpaid. The invoice is still due.{Number.isSafeInteger(row.returned_payment_fee_due_cents) ? ` A $${(row.returned_payment_fee_due_cents / 100).toFixed(2)} returned-payment fee is recorded.` : " Any returned-payment fee needs verification."} Ask the issuer to reconcile the payment and fee before paying again.
              </div>
            )}
            {unconfirmed && paid && (
              <div className="text-[13px] text-equine-inkMuted" data-testid="invoice-payment-pending">
                {tries < 5 ? "Checking for a completed payment. Return to My bills to check the current status before retrying payment." : "No completed payment has been confirmed. Return to My bills to check the current status before retrying payment."}
              </div>
            )}
            {unconfirmed && !paid && (
              <div className="text-[13px] text-equine-inkMuted" data-testid="invoice-payment-not-completed">No completed payment is confirmed for this invoice. A payment may still be in progress; return to My bills to check its current status before retrying payment.</div>
            )}
            {kind === "provider" && brand?.footer && (
              <div className="text-[11.5px] text-equine-inkMuted mt-3 whitespace-pre-line" data-testid="invoice-payment-footer">{brand.footer}</div>
            )}
          </div>
        )}
        {row && <button className="btn-secondary mt-4 mr-4" onClick={() => setTries((n) => n + 1)}>Refresh status</button>}
        <Link to="/my-bills" className="inline-flex items-center gap-2 mt-4 text-[13px] text-equine-navy" data-testid="invoice-payment-back">
          Back to My bills <ArrowRight className="w-4 h-4" />
        </Link>
      </Card>
    </div>
  );
}
