import React, { useEffect, useMemo, useState } from "react";
import { api, fmtDate, money } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { Wallet, ChevronDown, CreditCard } from "lucide-react";
import { InvoiceLineItems } from "./InvoiceLineItems";
import { InvoiceBreakdown } from "./InvoiceBreakdown";
import { normalizeInvoiceForDisplay, isPastDue, statusTone } from "../lib/invoices";
import PaymentRailChooser from "./PaymentRailChooser";

/**
 * Phase 7D-1 — owner-facing billing summary, with payment since
 * FD-2026-09-28-39: an open or overdue invoice has a Pay control that shows
 * the barn's total, the platform service fee and what the owner pays, lets
 * them choose card or bank transfer, then opens Stripe Checkout. Card data
 * never touches this app. Refusals from the API (barn not onboarded, live
 * flag, guardian guard) are shown as returned; nothing is charged.
 */
function OwnerInvoiceRow({ inv, rails }) {
  const [open, setOpen] = useState(false);
  const [paying, setPaying] = useState(false);
  const [pricing, setPricing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const d = normalizeInvoiceForDisplay(inv);
  const pastDue = isPastDue(inv);
  const payable = ["open", "overdue"].includes(inv.status) && Number(inv.total) > 0;
  const awaitingSettlement = inv.status !== "paid" && inv.payment_rail === "bank_transfer" && inv.settlement_status === "processing";

  const startPay = async () => {
    setNotice(null);
    setPaying(true);
    try {
      const { data } = await api.get(`/invoices/${inv.id}/fee-preview`);
      setPricing({ proceeds_cents: data.amount_cents, platform_service_fee_cents: data.fee_cents, buyer_price_cents: data.buyer_price_cents,
        ach_discount_cents: data.ach_discount_cents, ach_price_cents: data.ach_price_cents, collectable: data.collectable });
      if (data.collectable === false) setNotice(data.collection_hold || "This barn has not finished setting up payments yet. Nothing was charged.");
    } catch (err) {
      setNotice(err?.response?.data?.detail || "Could not price this invoice. Nothing was charged.");
      setPaying(false);
    }
  };
  const confirm = async (rail) => {
    setBusy(true);
    setNotice(null);
    try {
      const { data } = await api.post(`/invoices/${inv.id}/checkout`, { payment_rail: rail, ...(inv.payer_assignment_id ? { payer_assignment_version: inv.payer_assignment_version } : {}) });
      if (data?.url) { window.location.assign(data.url); return; }
      setNotice("Checkout could not be started. Nothing was charged.");
    } catch (err) {
      setNotice(err?.response?.data?.detail || "The payment could not be started. Nothing was charged.");
    } finally {
      setBusy(false);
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
          className={`w-4 h-4 shrink-0 text-equine-inkSoft transition-transform duration-200 ${open ? "rotate-180" : ""}`}
        />
        <div className="flex-1 min-w-[140px]">
          <div className="text-[13.5px] text-equine-ink">{money(d.total)}</div>
          <div className={`text-[12px] ${pastDue ? "text-equine-clay font-medium" : "text-equine-inkMuted"}`}>
            Due {inv.due_date ? fmtDate(inv.due_date) : "—"}{pastDue ? " · Past due" : ""}
          </div>
        </div>
        <StatusPill tone={statusTone(inv.status)}>{awaitingSettlement ? "awaiting bank transfer" : inv.status}</StatusPill>
      </button>
      {payable && !awaitingSettlement && !paying && (
        <div className="pb-2 pl-7">
          <button type="button" onClick={startPay} className="btn-primary text-[12px] !py-1.5 !px-3 inline-flex items-center gap-1.5" data-testid={`owner-invoice-pay-${inv.id}`}>
            <CreditCard strokeWidth={1.5} className="w-3.5 h-3.5" /> Pay
          </button>
        </div>
      )}
      {paying && pricing && pricing.collectable !== false && (
        <div className="pb-3 pl-7 pr-1">
          <PaymentRailChooser id={inv.id} pricing={pricing} rails={rails} sellerLabel="Barn invoice" busy={busy} onConfirm={confirm} onCancel={() => { setPaying(false); setPricing(null); }} />
        </div>
      )}
      {notice && (
        <div className="pb-2 pl-7 text-[12.5px] text-equine-clay" role="status" data-testid={`owner-invoice-notice-${inv.id}`}>{notice}</div>
      )}
      {open && (
        <div className="pb-3 pl-7 pr-1" data-testid={`owner-invoice-detail-${inv.id}`}>
          <InvoiceLineItems invoiceId={inv.id} lines={d.lines} />
          <InvoiceBreakdown invoiceId={inv.id} {...d} />
        </div>
      )}
    </div>
  );
}

export default function OwnerBillingCard({ endpoint = "/billing/my-invoices" }) {
  const [invoices, setInvoices] = useState(null);
  const [billingError, setBillingError] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [rails, setRails] = useState([{ rail: "card", label: "Card", discount_bps: 0 }]);

  useEffect(() => {
    let active = true;
    setInvoices(null);
    setBillingError(false);
    api
      .get(endpoint)
      .then((r) => {
        if (!active) return;
        // An unavailable or malformed response is not evidence of a zero balance.
        if (!Array.isArray(r.data)) throw new Error("Invalid invoice response");
        const rows = r.data;
        setInvoices(rows);
        // Founder notes, 30 Sep 2026: the barn sees "Sent, not viewed" until the
        // owner has had the invoice in front of them. First view wins; never blocks.
        rows.filter((i) => i.sent_at && !i.viewed_at).forEach((i) => { api.post(`/invoices/${i.id}/viewed`).catch(() => {}); });
      })
      .catch(() => { if (active) setBillingError(true); });
    api.get("/invoices/payment-options").then((r) => { if (active && r.data?.rails?.length) setRails(r.data.rails); }).catch(() => {});
    return () => { active = false; };
  }, [loadAttempt, endpoint]);

  const { balance, nextDue } = useMemo(() => {
    // Explicit allow-list of "owing" statuses (the invoice model uses open/paid/overdue).
    const OWING = ["open", "overdue"];
    const open = (invoices || []).filter((i) => OWING.includes(i.status));
    const bal = open.reduce((s, i) => s + (Number(i.total) || 0), 0);
    const due = open
      .map((i) => i.due_date)
      .filter(Boolean)
      .sort()[0] || null;
    return { balance: bal, nextDue: due };
  }, [invoices]);

  return (
    <Card className="mb-8" data-testid="owner-billing-card">
      <div className="flex items-center gap-3 mb-5">
        <div className="w-10 h-10 rounded-xl bg-equine-soft border border-equine-hairline flex items-center justify-center">
          <Wallet strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
        </div>
        <div>
          <h2 className="font-display text-2xl text-equine-ink">Billing</h2>
          <div className="text-[12.5px] text-equine-inkMuted">Your invoices and balance with the barn.</div>
        </div>
      </div>

      {billingError && (
        <div className="py-6 text-center text-[13px]" role="alert" data-testid="owner-billing-error">
          <p className="text-equine-clay">We couldn&apos;t load your invoices. Your balance is unavailable.</p>
          <button type="button" className="btn-secondary mt-3" onClick={() => setLoadAttempt((attempt) => attempt + 1)}>Try again</button>
        </div>
      )}

      {!billingError && invoices === null && (
        <div className="py-8 text-center text-equine-inkSoft text-[13px]">Loading your billing…</div>
      )}

      {invoices !== null && invoices.length === 0 && (
        <div className="py-8 text-center text-equine-inkSoft text-[13px]" data-testid="owner-billing-empty">
          No invoices on file.
        </div>
      )}

      {invoices !== null && invoices.length > 0 && (
        <>
          <div className="grid grid-cols-2 gap-4 mb-5">
            <div className="bg-equine-soft/60 border border-equine-hairline rounded-xl px-4 py-3" data-testid="owner-balance">
              <div className="text-[10.5px] uppercase tracking-[0.22em] text-equine-inkSoft mb-1">Listed service charges</div>
              <div className="font-display text-2xl text-equine-ink">{money(balance)}</div>
              <p className="text-xs text-equine-inkMuted mt-1">Open invoices in this list, excluding platform service fees. Review the full payment price before confirming.</p>
            </div>
            <div className="bg-equine-soft/60 border border-equine-hairline rounded-xl px-4 py-3" data-testid="owner-next-due">
              <div className="text-[10.5px] uppercase tracking-[0.22em] text-equine-inkSoft mb-1">Next due</div>
              <div className="font-display text-2xl text-equine-ink">{nextDue ? fmtDate(nextDue) : "—"}</div>
            </div>
          </div>

          <div className="space-y-1">
            {invoices.map((inv) => (
              <OwnerInvoiceRow key={inv.id} inv={inv} rails={rails} />
            ))}
          </div>
        </>
      )}
    </Card>
  );
}
