import { isPastDue, pastDueTone, pastDueWord, paymentSettling, paymentInFlightWord, disputeWord, invoiceAttentionTone, showsOverdue } from "./invoices";
import { invoiceAgingText } from "./invoiceAging";
// A projection invoiceFinancialProjection accepts, so dispute fields are read as the screens read them.
const fp = (extra = {}) => ({ version: "invoice-financial-projection-v1", invoice_id: "inv", currency: "USD", issuer_kind: "facility",
  issuer_id: "primary", state: "payable", collectable: true, remaining_service_amount_cents: 5000,
  quote: { proceeds_cents: 5000, buyer_price_cents: 5250, platform_service_fee_cents: 250 }, ...extra });

const row = state => ({id:"inv",status:"open",due_date:"2026-10-16",aging_projection:{version:"facility-invoice-aging-v1",basis:"issuance_snapshot",issuer_timezone:"America/Chicago",due_date:"2026-10-16",as_of_date:"2026-10-16",state}});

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
  ["the whole balance is in dispute", "critical", { financial_projection: fp({ in_dispute: true, disputed_amount_cents: 5000 }) }],
  ["only part of the balance is in dispute", "urgent", { financial_projection: fp({ in_dispute: true, disputed_amount_cents: 2000 }) }],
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
  ["is wholly disputed after its due date", "overdue · disputed", { financial_projection: fp({ in_dispute: true, disputed_amount_cents: 5000, dispute_before_due: false }) }],
  ["is partly disputed after its due date", "overdue · disputed", { financial_projection: fp({ in_dispute: true, disputed_amount_cents: 2000, dispute_before_due: false }) }],
  ["was wholly disputed before its due date", "disputed", { financial_projection: fp({ in_dispute: true, disputed_amount_cents: 5000, dispute_before_due: true }) }],
  // Founder, 11 Nov ("Disputed part only"): the undisputed rest of a past-due invoice is still overdue.
  ["was partly disputed before its due date", "overdue · disputed", { financial_projection: fp({ in_dispute: true, disputed_amount_cents: 2000, dispute_before_due: true }) }],
  ["is disputed but the server can't tell when", "overdue · disputed", { financial_projection: fp({ in_dispute: true, disputed_amount_cents: 2000, dispute_before_due: null }) }],
  ["has a zero balance", null, { financial_projection: { state: "zero_balance", remaining_service_amount_cents: 0 } }],
])("a past-due invoice that %s reads %p", (_, word, extra) => {
  expect(pastDueWord({ ...row("past_due"), ...extra })).toBe(word);
});
test("an invoice that isn't past due has no past-due word", () => {
  expect(pastDueWord(row("current"))).toBe(null);
});
test("a dispute on a held row, which has no remaining amount, reads disputed and stays critical", () => {
  const held = { ...row("past_due"), financial_projection: fp({ state: "review_required", collectable: false, quote: null, remaining_service_amount_cents: null, collection_hold: "Issuer reconciliation is needed.", in_dispute: true, disputed_amount_cents: 4000 }) };
  expect(pastDueWord(held)).toBe("overdue · disputed");
  expect(pastDueTone(held)).toBe("critical");
});

// Founder, 9 Nov: a payment made and still settling never reads overdue; a dispute raised in time never does either.
const projection = (extra) => ({ financial_projection: fp({ ...extra }) });
test.each([
  ["a bank transfer processing", { payment_rail: "bank_transfer", settlement_status: "processing" }, "Transfer in progress"],
  ["a bank transfer awaiting authorisation, which the server holds as pending settlement", { payment_rail: "bank_transfer", settlement_status: "awaiting_authorization", ...projection({ state: "pending_settlement", collection_hold: "Payment confirmation is pending; do not pay again." }) }, "Pending"],
  ["a checkout still being confirmed", projection({ state: "pending_confirmation" }), null],
  ["a paid invoice", { status: "paid", payment_rail: "bank_transfer", settlement_status: "processing" }, null],
  // The pending state is read only from a projection that validates, as the dispute fields are.
  ["a pending state on a projection that doesn't validate", { financial_projection: { ...fp({ state: "pending_settlement" }), invoice_id: "someone-else" } }, null],
])("%s reads %p", (_, extra, word) => {
  const inv = { ...row("past_due"), ...extra };
  expect(paymentInFlightWord(inv)).toBe(word);
  if (word) {
    expect(invoiceAttentionTone(inv)).toBe("info");
    expect(showsOverdue(inv)).toBe(false);
  }
});
test("a dispute raised before the due date on the whole balance is disputed, waits on the issuer, and marks nothing overdue", () => {
  const inv = { ...row("past_due"), ...projection({ in_dispute: true, disputed_amount_cents: 5000, dispute_before_due: true }) };
  expect(disputeWord(inv)).toBe("disputed");
  expect(invoiceAttentionTone(inv)).toBe("warning");
  expect(showsOverdue(inv)).toBe(false);
  // A screen's own review hold outranks the dispute, as its "Needs review" words do.
  expect(invoiceAttentionTone(inv, true)).toBe("critical");
});
test("a dispute raised before the due date on part of the balance leaves the undisputed rest overdue (founder, 11 Nov)", () => {
  const inv = { ...row("past_due"), ...projection({ in_dispute: true, disputed_amount_cents: 2000, dispute_before_due: true }) };
  expect(disputeWord(inv)).toBe("overdue · disputed");
  expect(pastDueWord(inv)).toBe("overdue · disputed");
  expect(invoiceAttentionTone(inv)).toBe("urgent");
  expect(showsOverdue(inv)).toBe(true);
});
test("a dispute raised after the due date keeps overdue beside it, and the remainder still owed stays urgent", () => {
  const inv = { ...row("past_due"), ...projection({ in_dispute: true, disputed_amount_cents: 2000, dispute_before_due: false }) };
  expect(disputeWord(inv)).toBe("overdue · disputed");
  expect(invoiceAttentionTone(inv)).toBe("urgent");
  expect(showsOverdue(inv)).toBe(true);
});
test("a dispute on an invoice that isn't due yet reads disputed", () => {
  const inv = { ...row("current"), ...projection({ in_dispute: true, disputed_amount_cents: 2000 }) };
  expect(disputeWord(inv)).toBe("disputed");
  expect(invoiceAttentionTone(inv)).toBe("warning");
});
test("an invoice with nothing to say has no attention tone, so the screen keeps its own", () => {
  expect(invoiceAttentionTone(row("current"))).toBe(null);
  expect(showsOverdue(row("current"))).toBe(false);
  expect(showsOverdue(row("past_due"))).toBe(true);
});

test("dispute fields on a projection that doesn't validate are not read, as no other field of it is", () => {
  const inv = { ...row("past_due"), financial_projection: { ...fp({ in_dispute: true, disputed_amount_cents: 5000, dispute_before_due: true }), invoice_id: "someone-else" } };
  expect(disputeWord(inv)).toBe(null);
  expect(showsOverdue(inv)).toBe(true);
});
test("a zero balance with a dispute still open reads disputed, never overdue", () => {
  const inv = { ...row("past_due"), financial_projection: fp({ state: "zero_balance", collectable: false, quote: null, remaining_service_amount_cents: 0, in_dispute: true, disputed_amount_cents: 2000, dispute_before_due: false }) };
  expect(disputeWord(inv)).toBe("disputed");
});
