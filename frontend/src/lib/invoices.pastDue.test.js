import { isPastDue, pastDueTone, pastDueWord, paymentSettling } from "./invoices";
import { invoiceAgingText } from "./invoiceAging";

const row = state => ({status:"open",due_date:"2026-10-16",aging_projection:{version:"facility-invoice-aging-v1",basis:"issuance_snapshot",issuer_timezone:"America/Chicago",due_date:"2026-10-16",as_of_date:"2026-10-16",state}});

test("server facility day is authoritative even if viewer clock is a different day", () => {
 expect(isPastDue(row("due"),new Date("2026-10-17T07:00:00Z"))).toBe(false);
 expect(isPastDue(row("past_due"),new Date("2026-10-16T00:00:00Z"))).toBe(true);
 expect(invoiceAgingText(row("due"))).toContain("Due today · America/Chicago");
});
test.each([null,{}, {version:"unknown",state:"past_due"}, {...row("past_due").aging_projection,due_date:"2026-10-15"}])("missing or mismatched aging is unavailable %p", aging_projection => {
 const invoice={...row("past_due"),aging_projection}; expect(isPastDue(invoice)).toBe(false); expect(invoiceAgingText(invoice)).toBe("Overdue status unavailable");
});
test("legacy basis is qualified and paid/draft records are not reclassified",()=>{
 const invoice=row("past_due");invoice.aging_projection.basis="legacy_current_facility_setting";
 expect(invoiceAgingText(invoice)).toContain("historical issuance timezone unavailable");
 expect(isPastDue({...invoice,status:"paid"})).toBe(false);expect(isPastDue({...invoice,status:"draft"})).toBe(false);
});

// Founder, 7 Nov: a past-due invoice that still needs someone is urgent; a settling transfer or a hold keeps it critical.
test.each([
  ["past due with nothing in the way", "urgent", {}, false],
  ["past due while a bank transfer settles", "critical", { payment_rail: "bank_transfer", settlement_status: "processing", financial_projection: { state: "pending_settlement", collection_hold: "Payment confirmation is pending; do not pay again." } }, false],
  ["past due with a hold the screen applies", "critical", {}, true],
])("%s is %s", (_, tone, extra, held) => {
  expect(pastDueTone({ ...row("past_due"), ...extra }, held)).toBe(tone);
});
test("a payment the server marks pending is settling whatever its rail, and a paid invoice never is", () => {
  expect(paymentSettling({ status: "open", payment_rail: "card", settlement_status: "processing", financial_projection: { state: "pending_settlement" } })).toBe(true);
  expect(paymentSettling({ status: "open", payment_rail: "card", financial_projection: { state: "payable" } })).toBe(false);
  expect(paymentSettling({ status: "paid", payment_rail: "bank_transfer", settlement_status: "processing" })).toBe(false);
});
test.each([
  ["the server marks the payment pending settlement", "critical", { financial_projection: { state: "pending_settlement" } }],
  ["the balance is zero", "critical", { financial_projection: { state: "zero_balance", remaining_service_amount_cents: 0 } }],
  ["the whole balance is in dispute", "critical", { financial_projection: { state: "payable", remaining_service_amount_cents: 5000, in_dispute: true, disputed_amount_cents: 5000 } }],
  ["only part of the balance is in dispute", "urgent", { financial_projection: { state: "payable", remaining_service_amount_cents: 5000, in_dispute: true, disputed_amount_cents: 2000 } }],
])("a past-due invoice where %s is %s", (_, tone, extra) => {
  expect(pastDueTone({ ...row("past_due"), ...extra })).toBe(tone);
});
test.each([
  ["a payment still being confirmed", "critical", { financial_projection: { state: "pending_confirmation" } }],
])("a past-due invoice with %s is %s", (_, tone, extra) => {
  expect(pastDueTone({ ...row("past_due"), ...extra })).toBe(tone);
});
test.each([
  ["owes money", "overdue", {}],
  ["is wholly in dispute", "in dispute", { financial_projection: { state: "payable", remaining_service_amount_cents: 5000, in_dispute: true, disputed_amount_cents: 5000 } }],
  ["is only partly in dispute", "overdue", { financial_projection: { state: "payable", remaining_service_amount_cents: 5000, in_dispute: true, disputed_amount_cents: 2000 } }],
  ["has a zero balance", null, { financial_projection: { state: "zero_balance", remaining_service_amount_cents: 0 } }],
])("a past-due invoice that %s reads %p", (_, word, extra) => {
  expect(pastDueWord({ ...row("past_due"), ...extra })).toBe(word);
});
test("an invoice that isn't past due has no past-due word", () => {
  expect(pastDueWord(row("current"))).toBe(null);
});
test("a dispute on a held row, which has no remaining amount, reads in dispute and stays critical", () => {
  const held = { ...row("past_due"), financial_projection: { state: "review_required", remaining_service_amount_cents: null, collection_hold: "Issuer reconciliation is needed.", in_dispute: true, disputed_amount_cents: 4000 } };
  expect(pastDueWord(held)).toBe("in dispute");
  expect(pastDueTone(held)).toBe("critical");
});
