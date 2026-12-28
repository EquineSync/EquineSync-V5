/**
 * OwnerProviderInvoicesCard — the owner's invoices from vets, farriers and
 * other providers (FD-2026-09-28-39). Before this the API could take a
 * payment but nothing let the owner start one. Pay shows the provider's
 * total, the platform service fee and what the owner pays, offers card or
 * bank transfer, and opens Stripe Checkout. Nothing here moves money itself.
 */
import React, { useCallback, useEffect, useState } from "react";
import { Stethoscope } from "lucide-react";
import { api, fmtDate, money } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import PaymentRailChooser from "./PaymentRailChooser";
import OnlineRequiredNote from "./OnlineRequiredNote";
import { offlineAware, useOnline } from "../lib/onlineRequired";
import useDisputes from "../features/disputes/useDisputes";
import { InvoiceDisputeControl, PayerDisputesSection } from "../features/disputes/PayerDisputes";
import { refusalText } from "../lib/recordWrites";

const TONE = { open: "warning", paid: "success", refunded: "neutral", void: "neutral", draft: "neutral" };

function label(inv) {
  if (inv.status === "open" && inv.payment_rail === "bank_transfer" && inv.settlement_status === "processing") return "awaiting bank transfer";
  if (inv.status === "open" && inv.settlement_status === "returned") return "payment returned";
  return inv.status;
}

function Row({ inv, rails, disputes }) {
  const [paying, setPaying] = useState(false);
  const [pricing, setPricing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  // FF-03-R008: paying needs a connection, so Pay and Continue are turned off, with the reason, while there is none.
  const online = useOnline();
  const awaiting = inv.payment_rail === "bank_transfer" && inv.settlement_status === "processing";
  const payable = inv.financial_projection ? inv.financial_projection.collectable : inv.status === "open" && !awaiting;

  const startPay = async () => {
    setNotice(null);
    try {
      const { data } = await api.get(`/provider-invoices/${inv.id}/pricing`);
      setPricing(data);
      setPaying(true);
    } catch (err) {
      setNotice(err?.response?.data?.detail || "Could not price this invoice. Nothing was charged.");
    }
  };
  const confirm = async (rail) => {
    if (!online) return;
    setBusy(true);
    setNotice(null);
    try {
      const { data } = await api.post(`/provider-invoices/${inv.id}/checkout`, { payment_rail: rail });
      if (data?.url) { window.location.assign(data.url); return; }
      setNotice("The payment result is unconfirmed. Refresh this invoice before another attempt.");
    } catch (err) {
      // An object detail (503 payment_not_recorded) is shown by its words (refusalText), never as an object.
      setNotice(offlineAware(err, refusalText(err, "The payment result is unconfirmed. Refresh the invoice before trying another payment.")));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="hairline py-2.5" data-testid={`owner-provider-invoice-${inv.id}`}>
      <div className="flex items-center gap-3 flex-wrap">
        <div className="flex-1 min-w-[160px]">
          <div className="text-[15px] text-equine-ink">{inv.branding?.business_name || inv.provider_name || "Provider"}{inv.horse_name ? ` · ${inv.horse_name}` : ""}</div>
          <div className="text-sm text-equine-inkMuted">{money(inv.total)}{inv.due_date ? ` · Due ${fmtDate(inv.due_date)}` : ""}</div>
        </div>
        <StatusPill tone={TONE[inv.status] || "neutral"}>{label(inv)}</StatusPill>
        {payable && !paying && (
          <button type="button" onClick={startPay} disabled={!online} className="btn-primary text-sm !py-1.5 !px-3 disabled:opacity-50" data-testid={`owner-provider-invoice-pay-${inv.id}`}>Pay</button>
        )}
      </div>
      {inv.settlement_status === "returned" && inv.status === "open" && (
        <div className="text-sm text-equine-clay mt-1" data-testid={`owner-provider-invoice-returned-${inv.id}`}>
          Your bank transfer was returned unpaid; the invoice is still due. A $25.00 returned-payment fee applies.
        </div>
      )}
      {paying && pricing && (
        <PaymentRailChooser id={inv.id} pricing={pricing} rails={rails} sellerLabel={`${inv.provider_name || "Provider"} invoice`} busy={busy} offline={!online} onConfirm={confirm} onCancel={() => setPaying(false)} />
      )}
      {!online && ((payable && !paying) || (paying && pricing)) && (
        <OnlineRequiredNote testId={`owner-provider-invoice-online-required-${inv.id}`} className="mt-2" />
      )}
      {inv.financial_projection?.collection_hold && <p role="note">{inv.financial_projection.collection_hold}</p>}
      <InvoiceDisputeControl invoice={inv} disputes={disputes} />
      {notice && <div className="text-sm text-equine-clay mt-1" role="status" data-testid={`owner-provider-invoice-notice-${inv.id}`}>{notice}</div>}
    </div>
  );
}

export default function OwnerProviderInvoicesCard({ className = "", endpoint = "/provider-invoices" }) {
  const [invoices, setInvoices] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [rails, setRails] = useState([{ rail: "card", label: "Card", discount_bps: 0 }]);
  // FF-27-R008: disputes show only once GET /disputes answers (PROVIDER_FEATURES=disputes).
  const disputes = useDisputes();
  const load = useCallback(() => {
    setLoadError(false);
    api.get(endpoint).then((r) => { if (!Array.isArray(r.data)) throw new Error("Invalid response"); setInvoices(r.data); }).catch(() => setLoadError(true));
    api.get("/provider-invoices/payment-options").then((r) => { if (r.data?.rails?.length) setRails(r.data.rails); }).catch(() => {});
  }, [endpoint]);
  useEffect(() => { load(); }, [load]);

  if (loadError) return <div role="alert" className="my-4"><p>Provider bills are unavailable.</p><button className="btn-secondary" onClick={load}>Try Again</button></div>;
  if (invoices === null) return <p role="status">Loading provider bills…</p>;
  const hasCases = disputes.available && disputes.items.some((row) => row.respondent_user_id !== disputes.uid);
  if (invoices.length === 0 && !hasCases) return null;
  return (
    <Card className={className} data-testid="owner-provider-invoices-card">
      <div className="flex items-center gap-3 mb-4">
        <div className="w-10 h-10 rounded-xl bg-equine-soft border border-equine-hairline flex items-center justify-center">
          <Stethoscope strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
        </div>
        <div>
          <h2 className="font-display text-2xl text-equine-ink">Provider Invoices</h2>
          <div className="text-sm text-equine-inkMuted">From your vets, farriers and other providers. The price you pay includes the platform service fee.</div>
        </div>
      </div>
      <div className="space-y-1">
        {invoices.map((inv) => <Row key={inv.id} inv={inv} rails={rails} disputes={disputes} />)}
      </div>
      <PayerDisputesSection disputes={disputes} invoices={invoices} />
    </Card>
  );
}
