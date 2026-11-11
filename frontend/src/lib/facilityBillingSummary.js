import { agingBasisText } from "./invoiceAging";
// Facility dashboards consume the same authoritative service balance as Billing.
// Old gross totals, unavailable reads and reconciliation holds are not balances.
// Founder, 11 Nov: the disputed part of invoices disputed before their due date is counted on its own, never with
// overdue; the undisputed rest of a past-due invoice stays in the overdue figures ("Disputed part only").
const disputedInTime = (p) => (Number.isSafeInteger(p.disputed_in_time_invoice_count) && p.disputed_in_time_invoice_count > 0
  && Number.isSafeInteger(p.disputed_in_time_cents) && p.disputed_in_time_cents >= 0
  ? ` ${(p.disputed_in_time_cents / 100).toLocaleString("en-US", { style: "currency", currency: "USD" })} disputed before the due date across ${p.disputed_in_time_invoice_count} invoice(s), counted separately.` : "");

export const facilityBillingDisplay = (summary, failed = false) => {
  const p = summary?.billing_summary;
  if (p?.status === "not_authorized") return { visible: false };
  const amounts = [p?.outstanding_cents];
  const counts = [p?.outstanding_invoice_count];
  const agingValid = [p?.overdue_cents, p?.overdue_invoice_count].every(n => Number.isSafeInteger(n) && n >= 0)
    && p.overdue_cents <= p.outstanding_cents && p.overdue_invoice_count <= p.outstanding_invoice_count;
  const agingUnknown = p?.aging_status === "unavailable" && p.overdue_cents === null && p.overdue_invoice_count === null;
  const valid = !failed && p?.status === "ready" && p.currency === "USD"
    && [...amounts, ...counts].every((n) => Number.isSafeInteger(n) && n >= 0)
    && (agingValid || agingUnknown);
  if (!valid) {
    const review = !failed && p?.status === "review_required";
    return { visible: true, value: review ? "Needs review" : "Unavailable",
      caption: "Open Billing to review current balances.",
      alertTitle: review ? "Billing needs review" : "Billing balance unavailable",
      alertDescription: "Open Billing to review current balances." };
  }
  const money = (cents) => (cents / 100).toLocaleString("en-US", {
    style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
  return { visible: true, value: money(p.outstanding_cents),
    caption: `${p.outstanding_invoice_count} invoice(s) with a remaining service balance`,
    alertTitle: `${money(p.outstanding_cents)} outstanding service balance`,
    alertDescription: p.aging_status === "ready" && agingValid
      ? `${p.overdue_invoice_count} invoice(s) past due · ${money(p.overdue_cents)} overdue service balance.${disputedInTime(p)}${p.aging_bases?.length ? ` ${agingBasisText(p.aging_bases)}` : ""}`
      : "Overdue status unavailable. Open Billing to review the facility timezone basis." };
};
