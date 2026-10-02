import { GUARDIAN_NAVIGATION, OWNER_NAVIGATION } from "./roleNavigation";
import { isBillingPayer, isMinorAccount } from "./billingAccess";

// F-27-5 (Directive 27, 1 Oct 2026): the barn owner's Billing menu item used to
// point at the owner dashboard, which lists no invoices; the Pay flow is on the
// Owner Portal. The founder, paying the B4 proof invoice, could not find it.
test("the barn owner's Billing item opens the Owner Portal", () => {
  const items = OWNER_NAVIGATION.flatMap((g) => g.items);
  const billing = items.find((i) => i.label === "Billing");
  expect(billing.to).toBe("/owner-portal");
});

// FD-2026-10-02-41: a parent is a payer and reaches billing from the menu; an
// account whose holder is a minor is drawn no billing surface.
test("the guardian's Billing item opens the Owner Portal", () => {
  const billing = GUARDIAN_NAVIGATION.flatMap((g) => g.items).find((i) => i.label === "Billing");
  expect(billing.to).toBe("/owner-portal");
});

test("owners and parents are payers; a minor account never is", () => {
  expect(isBillingPayer({ role: "horse_owner" })).toBe(true);
  expect(isBillingPayer({ role: "parent" })).toBe(true);
  expect(isBillingPayer({ role: "rider" })).toBe(false);
  expect(isBillingPayer({ role: "horse_owner", minor_status: "minor_13_to_17" })).toBe(false);
  expect(isBillingPayer({ role: "horse_owner", minor_status: "adult" })).toBe(true);
  expect(isMinorAccount({ minor_status: "under_13" })).toBe(true);
  expect(isMinorAccount({})).toBe(false);
});

