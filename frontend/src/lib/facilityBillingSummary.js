// Facility dashboards consume the same authoritative service balance as Billing.
// Old gross totals, unavailable reads and reconciliation holds are not balances.
export const facilityBillingDisplay = (summary, failed = false) => {
  const p = summary?.billing_summary;
  if (p?.status === "not_authorized") return { visible: false };
  const amounts = [p?.outstanding_cents, p?.overdue_cents];
  const counts = [p?.outstanding_invoice_count, p?.overdue_invoice_count];
  const valid = !failed && p?.status === "ready" && p.currency === "USD"
    && [...amounts, ...counts].every((n) => Number.isSafeInteger(n) && n >= 0)
    && p.overdue_cents <= p.outstanding_cents
    && p.overdue_invoice_count <= p.outstanding_invoice_count;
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
    alertDescription: `${p.overdue_invoice_count} invoice(s) past due · ${money(p.overdue_cents)} overdue service balance.` };
};
