// Founder, 10 Nov 2026: payment info before access. The server's payment_required (core/paywall_gate.py) sends a
// self-serve horse owner to billing; the user row's stale "pending_payment" no longer does, so a paying owner is not
// sent there at every sign-in. "free" is never offered to a self-serve horse owner.
import { shouldRouteToSubscriptionBilling, resolvePostLoginPath } from "./roleLanding";
import { plansShownFor } from "../pages/Signup";

const owner = { id: "o", role: "horse_owner", role_intake_completed: true, subscription_plan_code: "individual_owner" };

test("the server's payment_required sends an owner to billing", () => {
  expect(shouldRouteToSubscriptionBilling({ ...owner, payment_required: true })).toBe(true);
  expect(resolvePostLoginPath({ ...owner, payment_required: true })).toBe("/billing/subscription");
});

test("a stale pending_payment on the user row alone no longer does", () => {
  expect(shouldRouteToSubscriptionBilling({ ...owner, subscription_status: "pending_payment", payment_required: false })).toBe(false);
});

test("a past-due owner still goes to billing as before", () => {
  expect(shouldRouteToSubscriptionBilling({ ...owner, subscription_status: "past_due" })).toBe(true);
});

test("a self-serve horse owner is never offered free; other roles see every plan", () => {
  const plans = [
    { tier_code: "free", monthly_price_cents: 0 },
    { tier_code: "individual_owner", monthly_price_cents: 1499 },
    { tier_code: "enterprise", monthly_price_cents: 0, contact_sales: true },
  ];
  expect(plansShownFor("horse_owner", plans).map((p) => p.tier_code)).toEqual(["individual_owner", "enterprise"]);
  expect(plansShownFor("trainer", plans).map((p) => p.tier_code)).toEqual(["free", "individual_owner", "enterprise"]);
});
