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
  if ([p.recorded_payment_cents, p.recorded_credit_cents, p.recorded_discount_cents, p.recorded_return_cents,
       p.recorded_refund_cents, p.returned_payment_fee_due_cents].some((n) => n != null && !cents(n))) return null;
  // FF-34-R001: a discount reduces the remaining balance too (absent from older projections: none).
  const discount = p.recorded_discount_cents ?? 0;
  if (p.payment_basis === "issuer_reviewed_allocation_ledger" &&
      (![p.issued_amount_cents, p.remaining_service_amount_cents, p.recorded_payment_cents,
         p.recorded_credit_cents, p.recorded_return_cents].every(cents) ||
       p.issued_amount_cents - p.recorded_credit_cents - discount - p.recorded_payment_cents + p.recorded_return_cents !== p.remaining_service_amount_cents)) return null;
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
// An invoice's stored totals and line amounts are dollars; printed in the same format as invoiceMoney, cents included.
// A float that rounds to no cents is zero, not -0, so it never reads "-$0.00".
export const invoiceDollars = (amount) => invoiceMoney(Math.round((Number(amount) || 0) * 100) || 0);

// Gross recorded payments, not invoice face values, credits, net revenue or
// provider settlement. A list projection cannot establish lifetime coverage.
export function recordedPaymentSummary(invoices) {
  const rows = invoices.filter((invoice) => !["draft", "credit"].includes(invoice.status));
  const identities = new Map();
  const identity = (invoice) => JSON.stringify([invoice.barn_id || "primary", invoice.id]);
  rows.forEach((invoice) => identities.set(identity(invoice), (identities.get(identity(invoice)) || 0) + 1));
  const summary = { payments: 0, refunds: 0, returns: 0, knownCount: 0, reviewCount: 0, overflow: false };
  for (const invoice of rows) {
    const p = invoiceFinancialProjection(invoice);
    const values = [p?.recorded_payment_cents, p?.recorded_refund_cents, p?.recorded_return_cents];
    if (!invoice.id || identities.get(identity(invoice)) !== 1 || !p || p.collection_hold ||
        !["payable", "history", "zero_balance"].includes(p.state) ||
        p.payment_basis !== "issuer_reviewed_allocation_ledger" || !values.every(cents) ||
        !Number.isSafeInteger(values[1] + values[2]) || values[1] + values[2] > values[0]) {
      summary.reviewCount += 1;
      continue;
    }
    summary.knownCount += 1;
    for (const [index, key] of ["payments", "refunds", "returns"].entries()) {
      if (!Number.isSafeInteger(summary[key] + values[index])) summary.overflow = true;
      else summary[key] += values[index];
    }
  }
  if (summary.overflow) summary.payments = summary.refunds = summary.returns = null;
  return summary;
}
