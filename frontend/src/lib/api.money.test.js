// G-044 (FF-32-R001 (m), widened by the lead on 20 Dec): money() prints cents, and so every amount its callers print.
// money() is the dollar formatter of the catalogue, the new-invoice form, monthly charges, invoice drafts, the owner's
// provider invoices, a provider's invoices, recurring billing, care prices and vet costs. It now prints an amount
// exactly as an invoice does (invoiceDollars, #2158), so the same item never reads "$45" in one place and "$45.00" on
// its bill.
import { money } from "./api";
import { invoiceDollars } from "./invoiceFinancialProjection";

test.each([
  [45.5, "$45.50"], [45, "$45.00"], [3, "$3.00"], [1234.5, "$1,234.50"], [12000, "$12,000.00"], [0.1 + 0.2, "$0.30"],
  ["12.3", "$12.30"], [0, "$0.00"], [null, "$0.00"], [undefined, "$0.00"], ["not a number", "$0.00"],
])("money(%p) prints %s", (amount, text) => {
  expect(money(amount)).toBe(text);
});

test("money prints a dollar amount exactly as an invoice prints it", () => {
  for (const amount of [0, 3, 25.5, 99.99, 650, 1500, 12345.67]) expect(money(amount)).toBe(invoiceDollars(amount));
});

// A float that rounds to no cents reads $0.00, never "-$0.00" (Math.round(-0.5) and smaller is -0), on a bill as here.
test.each([-0.001, -0.004, -0.005])("money(%p) prints $0.00, not -$0.00", (amount) => {
  expect(money(amount)).toBe("$0.00");
  expect(invoiceDollars(amount)).toBe("$0.00");
});

test("an amount below zero keeps its sign", () => {
  expect(money(-0.01)).toBe("-$0.01");
  expect(money(-12.5)).toBe("-$12.50");
});
