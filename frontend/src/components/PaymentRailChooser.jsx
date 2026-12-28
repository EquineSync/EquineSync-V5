/**
 * PaymentRailChooser — the owner picks card or bank transfer in EquineSync's
 * own UI before Stripe Checkout opens (FD-2026-09-27-37 clause 7.1, extended
 * to every surface by FD-2026-09-28-39). Both prices are shown first, with the
 * settlement wait and the returned-payment fee, and the platform service fee
 * is itemised so the buyer never meets it as a surprise line at checkout.
 *
 * `pricing` is the API's derivation for this surface: proceeds_cents (what the
 * seller receives), platform_service_fee_cents, buyer_price_cents,
 * ach_discount_cents, ach_price_cents. `rails` is the API's payment-options
 * list. Nothing here computes money; it displays what the API said.
 */
import React, { useState } from "react";

export const centsToMoney = (c) => `$${(Number(c || 0) / 100).toFixed(2)}`;

const nonnegativeCents = (value) => Number.isSafeInteger(value) && value >= 0;
export function availablePaymentRails(pricing, rails) {
  if (!Array.isArray(rails) || pricing?.collectable === false ||
      ![pricing?.proceeds_cents, pricing?.platform_service_fee_cents, pricing?.buyer_price_cents].every(nonnegativeCents) ||
      pricing.buyer_price_cents <= 0 || pricing.proceeds_cents + pricing.platform_service_fee_cents !== pricing.buyer_price_cents) return [];
  // The API supplies the permitted methods. Missing/disabled/unknown methods
  // and incomplete quotes must never manufacture a default Card option.
  const seen = new Set();
  return rails.filter((option) => {
    if (!option || option.enabled === false || seen.has(option.rail) || !["card", "bank_transfer"].includes(option.rail)) return false;
    seen.add(option.rail);
    if (option.rail === "card") return true;
    return nonnegativeCents(pricing.ach_discount_cents) && nonnegativeCents(pricing.ach_price_cents) &&
      pricing.ach_price_cents > 0 && pricing.ach_price_cents === pricing.buyer_price_cents - pricing.ach_discount_cents &&
      Number.isSafeInteger(option.settlement_business_days) && option.settlement_business_days > 0 &&
      nonnegativeCents(option.returned_payment_fee_cents);
  });
}

// FF-03-R008: ``offline`` turns Continue off while the browser reports no connection (lib/onlineRequired.js); the
// caller says why beside it.
export default function PaymentRailChooser({ id, pricing, rails, sellerLabel = "Amount invoiced", busy = false, offline = false,
  onConfirm, onCancel }) {
  const available = availablePaymentRails(pricing, rails);
  const bank = available.find((r) => r.rail === "bank_transfer");
  const card = available.find((r) => r.rail === "card");
  const [choice, setChoice] = useState(() => ({ id, rail: available[0]?.rail }));
  const rail = choice.id === id && available.some((r) => r.rail === choice.rail) ? choice.rail : null;
  const price = pricing?.buyer_price_cents;
  const discount = bank ? pricing.ach_discount_cents : 0;
  const option = (value, label, amount, note, testId) => (
    <label className={`flex items-start gap-3 rounded-lg border px-3 py-2.5 cursor-pointer ${rail === value ? "border-equine-lilac bg-equine-lilac/10" : "border-equine-graphite/60"}`} data-testid={testId}>
      <input type="radio" name={`rail-${id}`} value={value} checked={rail === value} disabled={busy} onChange={() => setChoice({ id, rail: value })} className="mt-1" />
      <span className="flex-1 min-w-0">
        <span className="flex items-center justify-between gap-3 text-[15px] text-equine-ink">
          <span>{label}</span><span className="font-display">{centsToMoney(amount)}</span>
        </span>
        {note && <span className="block text-sm text-equine-inkMuted mt-0.5">{note}</span>}
      </span>
    </label>
  );
  return (
    <div className="mt-3 space-y-2" data-testid={`rail-chooser-${id}`}>
      {available.length > 0 ? <><dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-0.5 text-sm rounded-lg border border-equine-hairline px-3 py-2" data-testid={`rail-chooser-breakdown-${id}`}>
        <dt className="text-equine-inkMuted">{sellerLabel}</dt>
        <dd className="text-right text-equine-ink">{centsToMoney(pricing?.proceeds_cents)}</dd>
        <dt className="text-equine-inkMuted">EquineSync platform service fee</dt>
        <dd className="text-right text-equine-ink">{centsToMoney(pricing?.platform_service_fee_cents)}</dd>
        <dt className="text-equine-ink">You pay</dt>
        <dd className="text-right text-equine-ink font-display">{centsToMoney(price)}</dd>
      </dl>
      <div className="text-sm text-equine-inkMuted">Choose a payment method.</div>
      {card && option("card", "Card", price, "Pay securely by card.", `rail-card-${id}`)}
      {bank && option(
            "bank_transfer",
            discount > 0 ? `Bank transfer — save ${centsToMoney(discount)}` : "Bank transfer — same price",
            pricing.ach_price_cents,
            `Complete once the transfer settles, usually within ${bank.settlement_business_days} business days. A returned transfer carries a ${centsToMoney(bank.returned_payment_fee_cents)} returned-payment fee.`,
            `rail-bank-${id}`,
      )}</> : <p role="status">Payment options are unavailable. Contact the issuer before trying to pay.</p>}
      <div className="flex gap-2">
        <button type="button" disabled={busy || !rail || offline} onClick={() => { if (!busy && rail && !offline) onConfirm(rail); }} className="btn-primary text-sm !py-2 !px-3 disabled:opacity-40" data-testid={`rail-continue-${id}`}>
          {busy ? "Opening Checkout…" : "Continue to Payment"}
        </button>
        {onCancel && <button type="button" onClick={onCancel} className="btn-secondary text-sm !py-2 !px-3">Cancel</button>}
      </div>
    </div>
  );
}
