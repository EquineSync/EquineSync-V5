const cents = (n) => Number.isSafeInteger(n) && n >= 0;

// A stale/malformed projection must not expose a full-amount Pay control or
// crash the bill list. The server remains authoritative at checkout.
export function invoiceFinancialProjection(inv) {
  const p = inv?.financial_projection;
  if (!p || p.version !== "invoice-financial-projection-v1" || p.invoice_id !== inv.id ||
      p.currency !== "USD" || String(inv.currency || "USD").toUpperCase() !== p.currency ||
      !["facility", "trainer"].includes(p.issuer_kind) || !p.issuer_id ||
      (p.issuer_kind === "trainer" && p.issuer_id !== inv.created_by_user_id) ||
      (p.issuer_kind === "facility" && p.issuer_id !== (inv.barn_id || "primary"))) return null;
  if ([p.recorded_payment_cents, p.recorded_credit_cents, p.recorded_return_cents,
       p.recorded_refund_cents, p.returned_payment_fee_due_cents].some((n) => n != null && !cents(n))) return null;
  if (p.payment_basis === "issuer_reviewed_allocation_ledger" &&
      (![p.issued_amount_cents, p.remaining_service_amount_cents, p.recorded_payment_cents,
         p.recorded_credit_cents, p.recorded_return_cents].every(cents) ||
       p.issued_amount_cents - p.recorded_credit_cents - p.recorded_payment_cents + p.recorded_return_cents !== p.remaining_service_amount_cents)) return null;
  if (p.state === "history" && (!["paid", "void", "refunded", "partially_refunded"].includes(inv.status) || p.remaining_service_amount_cents !== 0)) return null;
  if (p.state === "zero_balance" && (p.remaining_service_amount_cents !== 0 || p.collectable !== false)) return null;
  if (p.state !== "payable") return p;
  const q = p.quote;
  if (!q || p.collectable !== true || p.collection_hold || !["open", "overdue"].includes(inv.status) ||
      ![p.remaining_service_amount_cents, q.proceeds_cents, q.platform_service_fee_cents, q.buyer_price_cents].every(cents) ||
      p.remaining_service_amount_cents !== q.proceeds_cents ||
      q.buyer_price_cents !== q.proceeds_cents + q.platform_service_fee_cents) return null;
  return p;
}

export const invoiceMoney = (amount) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(amount / 100);
