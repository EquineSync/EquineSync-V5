import { OWNER_NAVIGATION } from "./roleNavigation";

// F-27-5 (Directive 27, 1 Oct 2026): the barn owner's Billing menu item used to
// point at the owner dashboard, which lists no invoices; the Pay flow is on the
// Owner Portal. The founder, paying the B4 proof invoice, could not find it.
test("the barn owner's Billing item opens the Owner Portal", () => {
  const items = OWNER_NAVIGATION.flatMap((g) => g.items);
  const billing = items.find((i) => i.label === "Billing");
  expect(billing.to).toBe("/owner-portal");
});
