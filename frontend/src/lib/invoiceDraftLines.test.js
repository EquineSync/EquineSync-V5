import { invoiceDraftSubtotal, usdCents, validateInvoiceDraftLine } from "./invoiceDraftLines";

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

// FF-34-R004 PR 2 (the lead on #1670, 7903775290): other invoice screens take dollars through the editor's own
// unit-price parse. It answers the exact cents, or the reason it can't: not a number, too many decimals, too large.
test.each([["12.50", 1250], ["0.1", 10], ["20", 2000], [".5", 50], [" 7 ", 700], ["0", 0]])("dollars %s are %i cents", (text, cents) => {
  expect(usdCents(text)).toEqual({ cents });
});

test.each([
  ["", "invalid"], ["abc", "invalid"], ["-1", "invalid"], ["$5", "invalid"], ["1,000", "invalid"], ["NaN", "invalid"],
  ["0.001", "precision"], ["19.999", "precision"],
  ["1e999", "invalid"], ["99999999999999.99", "large"], ["1e17", "large"],
])("dollars %s are refused as %s, never rounded", (text, reason) => {
  expect(usdCents(text)).toEqual({ reason });
});

test("the editor's unit price and usdCents agree on every input, and the editor's words follow its reason", () => {
  const words = { invalid: "Enter a valid unit price, including 0 for a free item.",
    precision: "Use no more than two decimal places for the USD unit price.", large: "This price is too large to save accurately." };
  for (const text of ["12.50", "0.001", "-1", "", "1e2", "99999999999999.99", "0", "1e999"]) {
    const result = validateInvoiceDraftLine({ description: "Service", quantity: "1", unit_amount: text });
    const parsed = usdCents(text);
    if (parsed.reason) expect(result.errors.unit_amount).toBe(words[parsed.reason]);
    else expect([result.errors.unit_amount, result.cents]).toEqual([undefined, parsed.cents]);
  }
});
