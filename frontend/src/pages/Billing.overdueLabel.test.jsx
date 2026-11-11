// Founder, 7 Nov: on the barn's Billing screen a past-due invoice says "Overdue" first and is the solid urgent
// label, whatever its delivery state. Staff act on a held balance, so a hold doesn't stop urgent; a payment in
// flight, a zero balance or a wholly disputed balance does.
import { deliveryLabel, deliveryTone } from "./Billing";

const aging = { version: "facility-invoice-aging-v1", basis: "issuance_snapshot", issuer_timezone: "America/Chicago", due_date: "2026-10-16", state: "past_due" };
const pastDue = (extra = {}) => ({ id: "inv", status: "open", due_date: "2026-10-16", aging_projection: aging, ...extra });
// A projection invoiceFinancialProjection accepts, so dispute fields are read as the screens read them.
const fp = (extra = {}) => ({ version: "invoice-financial-projection-v1", invoice_id: "inv", currency: "USD", issuer_kind: "facility",
  issuer_id: "primary", state: "payable", collectable: true, remaining_service_amount_cents: 5000,
  quote: { proceeds_cents: 5000, buyer_price_cents: 5250, platform_service_fee_cents: 250 }, ...extra });

test.each([
  ["stored open, not sent", {}, "Overdue · open, not sent"],
  ["sent and viewed", { delivery_state: "viewed" }, "Overdue · sent and viewed"],
  ["sent, not viewed", { delivery_state: "sent" }, "Overdue · sent, not viewed"],
  ["stored overdue", { status: "overdue" }, "Overdue"],
])("a past-due invoice %s reads %p and is urgent", (_, extra, label) => {
  expect(deliveryLabel(pastDue(extra))).toBe(label);
  expect(deliveryTone(pastDue(extra))).toBe("urgent");
});

test("a past-due invoice whose bank transfer is settling reads Transfer in progress, not overdue", () => {
  const settling = pastDue({ delivery_state: "viewed", payment_rail: "bank_transfer", settlement_status: "processing",
    financial_projection: { state: "pending_settlement", collection_hold: "Payment confirmation is pending; do not pay again." } });
  expect(deliveryLabel(settling)).toBe("Transfer in progress");
  expect(deliveryTone(settling)).toBe("info");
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

test("a past-due invoice wholly disputed after its due date says Overdue · disputed and stays critical", () => {
  const disputed = pastDue({ delivery_state: "viewed", financial_projection: fp({ in_dispute: true, disputed_amount_cents: 5000, dispute_before_due: false }) });
  expect(deliveryLabel(disputed)).toBe("Overdue · disputed");
  expect(deliveryTone(disputed)).toBe("critical");
});

test("a past-due invoice wholly disputed before its due date says Disputed and carries no overdue", () => {
  const disputed = pastDue({ delivery_state: "viewed", financial_projection: fp({ in_dispute: true, disputed_amount_cents: 5000, dispute_before_due: true }) });
  expect(deliveryLabel(disputed)).toBe("Disputed");
  expect(deliveryTone(disputed)).toBe("warning");
});

test("a past-due invoice partly disputed before its due date is still overdue for the rest (founder, 11 Nov)", () => {
  const disputed = pastDue({ delivery_state: "viewed", financial_projection: fp({ in_dispute: true, disputed_amount_cents: 2000, dispute_before_due: true }) });
  expect(deliveryLabel(disputed)).toBe("Overdue · disputed");
  expect(deliveryTone(disputed)).toBe("urgent");
});

test("a zero-balance invoice stored as overdue owes nothing, so it reads Open, not Overdue", () => {
  const zero = pastDue({ status: "overdue", financial_projection: { state: "zero_balance", remaining_service_amount_cents: 0, collectable: false } });
  expect(deliveryLabel(zero)).toBe("Open");
  expect(deliveryTone(zero)).toBe("critical");
});
