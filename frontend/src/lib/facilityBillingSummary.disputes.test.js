// Founder, 11 Nov: the disputed part of invoices disputed before their due date is counted on its own, never with overdue.
import { facilityBillingDisplay } from "./facilityBillingSummary";

const summary = (extra = {}) => ({ billing_summary: { status: "ready", currency: "USD", aging_status: "ready", aging_bases: [],
  outstanding_cents: 100000, outstanding_invoice_count: 3, overdue_cents: 40000, overdue_invoice_count: 1, ...extra } });

test("the dashboard alert names disputes raised in time separately", () => {
  const shown = facilityBillingDisplay(summary({ disputed_in_time_invoice_count: 2, disputed_in_time_cents: 30000 }));
  expect(shown.alertDescription).toContain("1 invoice(s) past due · $400.00 overdue service balance.");
  expect(shown.alertDescription).toContain("$300.00 disputed before the due date across 2 invoice(s), counted separately.");
});

test("no separate line when nothing is disputed in time, or the server sends no count", () => {
  expect(facilityBillingDisplay(summary({ disputed_in_time_invoice_count: 0, disputed_in_time_cents: 0 })).alertDescription).not.toContain("disputed");
  expect(facilityBillingDisplay(summary()).alertDescription).not.toContain("disputed");
});
