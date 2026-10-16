import { invoiceDraftSubtotal, validateInvoiceDraftLine } from "./invoiceDraftLines";

const line = (quantity, unit_amount, extra = {}) => ({ description: "Service", quantity, unit_amount, ...extra });

test("cent arithmetic avoids binary floating point multiplication and sum drift", () => {
  const results = [line("3", "0.1"), line("1", "0.2"), line("1.5", "20")].map(validateInvoiceDraftLine);
  expect(results.map((r) => r.cents)).toEqual([30, 20, 3000]);
  expect(invoiceDraftSubtotal(results)).toBe(30.5);
  expect(results[0].item).toEqual({ description: "Service", quantity: 3, unit_amount: 0.1 });
});

test.each(["NaN", "Infinity", "1e999", "-2", "", "0", "0.123456789012345678901"])("quantity %s is rejected", (value) => {
  const result = validateInvoiceDraftLine(line(value, "25"));
  expect(result.item).toBeNull();
  expect(result.errors.quantity).toBeTruthy();
});

test.each(["NaN", "Infinity", "-1", "", "0.001", "1e999"])("unit price %s is rejected", (value) => {
  const result = validateInvoiceDraftLine(line("1", value));
  expect(result.item).toBeNull();
  expect(result.errors.unit_amount).toBeTruthy();
});

test("fractional cents are not silently rounded without a configured policy", () => {
  const result = validateInvoiceDraftLine(line("1.25", "19.99"));
  expect(result.item).toBeNull();
  expect(result.cents).toBeNull();
  expect(result.errors.amount).toMatch(/fraction of a cent/);
});

test("an explicit zero unit price is distinct from a missing price", () => {
  const result = validateInvoiceDraftLine(line("1", "0"));
  expect(result.item).toEqual({ description: "Service", quantity: 1, unit_amount: 0 });
  expect(result.cents).toBe(0);
  expect(invoiceDraftSubtotal([result])).toBe(0);
});

test("an invalid line makes the subtotal unavailable, rather than silently dropping it", () => {
  const results = [line("1", "25"), line("1", "")].map(validateInvoiceDraftLine);
  expect(invoiceDraftSubtotal(results)).toBeNull();
});
