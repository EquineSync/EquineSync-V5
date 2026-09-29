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

export default function PaymentRailChooser({ id, pricing, rails, sellerLabel = "Amount invoiced", busy = false, onConfirm, onCancel }) {
  const bank = (rails || []).find((r) => r.rail === "bank_transfer");
  const [rail, setRail] = useState("card");
  const price = pricing?.buyer_price_cents ?? 0;
  const discount = bank ? (pricing?.ach_discount_cents ?? 0) : 0;
  const option = (value, label, amount, note, testId) => (
    <label className={`flex items-start gap-3 rounded-lg border px-3 py-2.5 cursor-pointer ${rail === value ? "border-equine-lilac bg-equine-lilac/10" : "border-equine-graphite/60"}`} data-testid={testId}>
      <input type="radio" name={`rail-${id}`} value={value} checked={rail === value} onChange={() => setRail(value)} className="mt-1" />
      <span className="flex-1 min-w-0">
        <span className="flex items-center justify-between gap-3 text-[13.5px] text-equine-ink">
          <span>{label}</span><span className="font-display">{centsToMoney(amount)}</span>
        </span>
        {note && <span className="block text-[12px] text-equine-inkMuted mt-0.5">{note}</span>}
      </span>
    </label>
  );
  return (
    <div className="mt-3 space-y-2" data-testid={`rail-chooser-${id}`}>
      <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-0.5 text-[12.5px] rounded-lg border border-equine-hairline px-3 py-2" data-testid={`rail-chooser-breakdown-${id}`}>
        <dt className="text-equine-inkMuted">{sellerLabel}</dt>
        <dd className="text-right text-equine-ink">{centsToMoney(pricing?.proceeds_cents)}</dd>
        <dt className="text-equine-inkMuted">EquineSync platform service fee</dt>
        <dd className="text-right text-equine-ink">{centsToMoney(pricing?.platform_service_fee_cents)}</dd>
        <dt className="text-equine-ink">You pay</dt>
        <dd className="text-right text-equine-ink font-display">{centsToMoney(price)}</dd>
      </dl>
      {bank ? (
        <>
          <div className="text-[12.5px] text-equine-inkMuted">How would you like to pay?</div>
          {option("card", "Card", price, "Paid right away.", `rail-card-${id}`)}
          {option(
            "bank_transfer",
            discount > 0 ? `Bank transfer — save ${centsToMoney(discount)}` : "Bank transfer — same price",
            price - discount,
            `Complete once the transfer settles, usually within ${bank.settlement_business_days || 4} business days. A returned transfer carries a ${centsToMoney(bank.returned_payment_fee_cents || 2500)} returned-payment fee.`,
            `rail-bank-${id}`,
          )}
        </>
      ) : (
        <div className="text-[12.5px] text-equine-inkMuted">Paid by card.</div>
      )}
      <div className="flex gap-2">
        <button type="button" disabled={busy} onClick={() => onConfirm(bank ? rail : "card")} className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40" data-testid={`rail-continue-${id}`}>
          {busy ? "Opening checkout…" : "Continue to payment"}
        </button>
        {onCancel && <button type="button" onClick={onCancel} className="btn-secondary text-[12px] !py-2 !px-3">Cancel</button>}
      </div>
    </div>
  );
}
