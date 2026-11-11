import { invoiceAgingState } from "./invoiceAging";
import { invoiceServicePeriodText } from "./invoiceServicePeriods";
import { invoiceFinancialProjection } from "./invoiceFinancialProjection";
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
// A held row has no remaining amount to compare, so a dispute on it keeps the quieter tone rather than urgent.
const whollyDisputed = (inv, p = inv?.financial_projection || {}) => {
  if (p?.in_dispute !== true) return false;
  if (!Number.isSafeInteger(p.remaining_service_amount_cents)) return true;
  return Number.isSafeInteger(p.disputed_amount_cents) && p.disputed_amount_cents >= p.remaining_service_amount_cents;
};
const zeroBalance = (inv) => inv?.financial_projection?.state === "zero_balance";

// Founder, 9 Nov: a payment that has been made and is still settling never reads overdue. A bank transfer reads
// "Transfer in progress"; any other payment the server holds as pending settlement reads "Pending".
export const paymentInFlightWord = (inv) => {
  if (inv?.status === "paid") return null;
  if (inv?.payment_rail === "bank_transfer" && inv?.settlement_status === "processing") return "Transfer in progress";
  return invoiceFinancialProjection(inv)?.state === "pending_settlement" ? "Pending" : null;
};

// Founder, 9 Nov: a disputed invoice reads disputed. Raised on or before the due date (the server judges this on the
// issuer's own day) only the disputed part stops being overdue (founder, 11 Nov: "Disputed part only", BPF-REQ-053):
// a wholly disputed balance never carries overdue, while a past-due invoice with an undisputed rest still does. Raised
// after the due date, or when the server can't tell, overdue stays beside it. The dispute fields are read only from a
// projection that validates, as every other projection field is; a zero balance owes nothing, so it never carries overdue.
export const disputeWord = (inv) => {
  const p = invoiceFinancialProjection(inv);
  if (p?.in_dispute !== true) return null;
  const setAside = p.dispute_before_due === true && whollyDisputed(inv, p);
  return isPastDue(inv) && !zeroBalance(inv) && !setAside ? "overdue · disputed" : "disputed";
};

// The word a past-due invoice shows: its dispute words when it is disputed, nothing for a zero balance (it owes
// nothing), otherwise "overdue". Null when the server's aging doesn't say past due.
export const pastDueWord = (inv) => (!isPastDue(inv) || zeroBalance(inv) ? null : disputeWord(inv) || "overdue");

// The solid urgent label (founder, 7 Nov) is for a past-due invoice that still needs someone. Callers gate on
// isPastDue first, which follows the server's aging rather than the stored status; this then keeps the quieter
// critical while a payment settles, nothing is left to collect, or the screen's own hold applies.
export const pastDueTone = (inv, held = false) => (paymentSettling(inv) || zeroBalance(inv) || whollyDisputed(inv) || held ? "critical" : "urgent");

// Whether a screen should mark an invoice overdue at all (its red due line and "Past due"): not while a payment is in
// flight or a dispute raised in time covers what is left (founder, 9 and 11 Nov).
export const showsOverdue = (inv) => isPastDue(inv) && !paymentInFlightWord(inv) && disputeWord(inv) !== "disputed";

// The tone beside those words, one rule for every screen: a payment in flight is calm (info), a dispute raised in time
// waits on the issuer (warning), and a past-due invoice follows pastDueTone. A screen's own review hold outranks the
// dispute, as its "Needs review" words do. Null leaves the screen's own tone.
export const invoiceAttentionTone = (inv, held = false) => {
  if (paymentInFlightWord(inv)) return "info";
  if (!held && disputeWord(inv) === "disputed") return "warning";
  return isPastDue(inv) ? pastDueTone(inv, held) : null;
};

export const statusTone = (s) =>
  s === "paid" ? "success" : s === "overdue" ? "critical" : "info";
