import { invoiceAgingState } from "./invoiceAging";
import { invoiceServicePeriodText } from "./invoiceServicePeriods";
// Phase 9C — tolerant invoice display normalizer.
// Handles both 9A-structured invoices and legacy invoices (label-only items,
// no subtotal/discount/tax fields) without ever crashing the UI.

export const lineLabel = (li) => li?.description || li?.label || "Item";

export const normalizeInvoiceForDisplay = (inv) => {
  const items = Array.isArray(inv?.items) ? inv.items : [];
  const lines = items.map((li) => {
    const amount =
      li?.amount != null
        ? Number(li.amount)
        : li?.quantity != null && li?.unit_amount != null
        ? Number(li.quantity) * Number(li.unit_amount)
        : 0;
    return {
      label: lineLabel(li),
      quantity: li?.quantity ?? null,
      unitAmount: li?.unit_amount ?? null,
      amount: Number.isFinite(amount) ? amount : 0,
      servicePeriodText: invoiceServicePeriodText(li, inv),
    };
  });

  const total = Number(inv?.total) || 0;
  // Legacy invoices lack the breakdown fields → fall back gracefully.
  const subtotal = inv?.subtotal != null ? Number(inv.subtotal) : total;
  const discount = inv?.discount != null ? Number(inv.discount) : 0;
  const taxRate = inv?.tax_rate != null ? Number(inv.tax_rate) : 0;
  const taxAmount = inv?.tax_amount != null ? Number(inv.tax_amount) : 0;

  return { lines, subtotal, discount, taxRate, taxAmount, total };
};

// Date-only calendar formatting helper; aging uses the server projection below.
export const dueDateAsLocalDay = (value) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value || ""));
  const due = m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : new Date(value);
  return Number.isNaN(due.getTime()) ? null : due;
};

export const isPastDue = (inv) => invoiceAgingState(inv) === "past_due";

// A payment already in flight is paying the invoice, so nobody has anything to do yet. The server marks it
// pending_settlement or pending_confirmation (billing_projection.py, as payment_recovery.py treats them); a processing
// bank transfer is the same case on rows without a projection.
export const paymentSettling = (inv) => inv?.status !== "paid" && (["pending_settlement", "pending_confirmation"].includes(inv?.financial_projection?.state)
  || (inv?.payment_rail === "bank_transfer" && inv?.settlement_status === "processing"));

// The server's aging still says past due for a disputed balance, but its overdue totals leave the disputed share out
// (BPF-REQ-053) and both sides see neutral words (BPF-REQ-056). A partial dispute still leaves money owed, so it isn't this.
// A held row has no remaining amount to compare, so a dispute on it reads as in dispute rather than as overdue.
const whollyDisputed = (inv) => {
  const p = inv?.financial_projection || {};
  if (p.in_dispute !== true) return false;
  if (!Number.isSafeInteger(p.remaining_service_amount_cents)) return true;
  return Number.isSafeInteger(p.disputed_amount_cents) && p.disputed_amount_cents >= p.remaining_service_amount_cents;
};
const zeroBalance = (inv) => inv?.financial_projection?.state === "zero_balance";

// The word a past-due invoice shows: "in dispute" for a wholly disputed balance, nothing for a zero balance (it owes
// nothing), otherwise "overdue". Null when the server's aging doesn't say past due.
export const pastDueWord = (inv) => (!isPastDue(inv) || zeroBalance(inv) ? null : whollyDisputed(inv) ? "in dispute" : "overdue");

// The solid urgent label (founder, 7 Nov) is for a past-due invoice that still needs someone. Callers gate on
// isPastDue first, which follows the server's aging rather than the stored status; this then keeps the quieter
// critical while a payment settles, nothing is left to collect, or the screen's own hold applies.
export const pastDueTone = (inv, held = false) => (paymentSettling(inv) || zeroBalance(inv) || whollyDisputed(inv) || held ? "critical" : "urgent");

export const statusTone = (s) =>
  s === "paid" ? "success" : s === "overdue" ? "critical" : "info";
