import { isPastDue, pastDueTone, paymentSettling } from "./invoices";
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
  ["past due with nothing in the way", {}, false, "urgent"],
  ["past due while a bank transfer settles", { payment_rail: "bank_transfer", settlement_status: "processing" }, false, "critical"],
  ["past due with a hold the screen applies", {}, true, "critical"],
])("%s is %s", (_, extra, held, tone) => {
  expect(pastDueTone({ ...row("past_due"), ...extra }, held)).toBe(tone);
});
test("a card payment is not a settling transfer", () => {
  expect(paymentSettling({ status: "open", payment_rail: "card", settlement_status: "processing" })).toBe(false);
  expect(paymentSettling({ status: "paid", payment_rail: "bank_transfer", settlement_status: "processing" })).toBe(false);
});
