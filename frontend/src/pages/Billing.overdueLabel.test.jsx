// Founder, 7 Nov: on the barn's Billing screen a past-due invoice says "Overdue" first and is the solid urgent
// label, whatever its delivery state, unless a bank transfer is already settling it.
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
  expect(deliveryTone(pastDue({ payment_rail: "bank_transfer", settlement_status: "processing" }))).toBe("critical");
});

test("an invoice that isn't past due keeps its delivery words and tone", () => {
  const current = { status: "open", delivery_state: "viewed", due_date: "2026-10-16", aging_projection: { ...aging, state: "current" } };
  expect(deliveryLabel(current)).toBe("Sent and viewed");
  expect(deliveryTone(current)).toBe("info");
  expect(deliveryTone({ status: "draft" })).toBe("brass");
});
