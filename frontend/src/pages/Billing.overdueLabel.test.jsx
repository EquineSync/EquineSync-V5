// Founder, 7 Nov: on the barn's Billing screen a past-due invoice says "Overdue" first and is the solid urgent
// label, whatever its delivery state. Staff act on a held balance, so a hold doesn't stop urgent; a payment in
// flight, a zero balance or a wholly disputed balance does.
import { deliveryLabel, deliveryTone } from "./Billing";

const aging = { version: "facility-invoice-aging-v1", basis: "issuance_snapshot", issuer_timezone: "America/Chicago", due_date: "2026-10-16", state: "past_due" };
const pastDue = (extra = {}) => ({ status: "open", due_date: "2026-10-16", aging_projection: aging, ...extra });

test.each([
  ["stored open, not sent", {}, "Overdue · open, not sent"],
  ["sent and viewed", { delivery_state: "viewed" }, "Overdue · sent and viewed"],
  ["sent, not viewed", { delivery_state: "sent" }, "Overdue · sent, not viewed"],
  ["stored overdue", { status: "overdue" }, "Overdue"],
])("a past-due invoice %s reads %p and is urgent", (_, extra, label) => {
  expect(deliveryLabel(pastDue(extra))).toBe(label);
  expect(deliveryTone(pastDue(extra))).toBe("urgent");
});

test("a past-due invoice whose bank transfer is settling stays critical", () => {
  expect(deliveryTone(pastDue({ payment_rail: "bank_transfer", settlement_status: "processing",
    financial_projection: { state: "pending_settlement", collection_hold: "Payment confirmation is pending; do not pay again." } }))).toBe("critical");
});

test("an invoice that isn't past due keeps its delivery words and tone", () => {
  const current = { status: "open", delivery_state: "viewed", due_date: "2026-10-16", aging_projection: { ...aging, state: "current" } };
  expect(deliveryLabel(current)).toBe("Sent and viewed");
  expect(deliveryTone(current)).toBe("info");
  expect(deliveryTone({ status: "draft" })).toBe("brass");
});

test("a past-due invoice held for review is still urgent for staff, who act on the hold", () => {
  const held = pastDue({ financial_projection: { state: "review_required", collectable: false, quote: null, collection_hold: "Issuer reconciliation is needed." } });
  expect(deliveryTone(held)).toBe("urgent");
  expect(deliveryLabel(held)).toBe("Overdue · open, not sent");
});

test("a past-due invoice whose payment is still being confirmed stays critical", () => {
  expect(deliveryTone(pastDue({ financial_projection: { state: "pending_confirmation" } }))).toBe("critical");
});

test("a wholly disputed past-due invoice says In dispute and stays critical", () => {
  const disputed = pastDue({ delivery_state: "viewed", financial_projection: { state: "payable", remaining_service_amount_cents: 5000, in_dispute: true, disputed_amount_cents: 5000 } });
  expect(deliveryLabel(disputed)).toBe("In dispute · sent and viewed");
  expect(deliveryTone(disputed)).toBe("critical");
});

test("a zero-balance invoice stored as overdue owes nothing, so it reads Open, not Overdue", () => {
  const zero = pastDue({ status: "overdue", financial_projection: { state: "zero_balance", remaining_service_amount_cents: 0, collectable: false } });
  expect(deliveryLabel(zero)).toBe("Open");
  expect(deliveryTone(zero)).toBe("critical");
});
