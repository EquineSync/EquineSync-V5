// R-1b (promotion 78 rehearsal; lead, 16 Nov 2026): the Subscription page showed the plan's stored code with CSS
// capitalize ("Current plan: Starter_barn", "Your Starter_barn plan is ...", and as each plan card's title). It shows
// the plan's name from the catalog. With no name to show it says "Your plan". "Free" is said only of an account the
// page has READ as having no plan and nothing in force (R-1c): behind the paywall that account reads "No plan yet",
// and a plan in force that the page cannot name is "Your plan". The code is never on the page.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("../components/AddOnCatalogCard", () => () => null);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false, storeManagedNote: () => "Store managed" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(), waitForStoreSubscription: jest.fn() }));

const PLANS = [
  { tier_code: "starter_barn", name: "Starter Barn", monthly_price_cents: 6999, has_monthly: true },
  { tier_code: "advanced_barn", name: "Advanced Barn", monthly_price_cents: 12999, has_monthly: true },
];
// The live catalog lists the free tier too, under a name that is not for this heading.
const WITH_FREE = [...PLANS, { tier_code: "free", name: "Invited Horse Owner Portal" }];
const sub = (extra = {}) => ({ plan_tier_code: "starter_barn", status: "active", billing_cycle: "monthly", billing_provider: "stripe",
  current_period_end: "2026-12-15T00:00:00+00:00", manage_through: "stripe", ...extra });
const serve = ({ subscription, plans = PLANS, inForce = !!subscription, usageTier, usageRead = true }) => api.get.mockImplementation((path) => (
  path === "/billing/plans" ? (plans ? Promise.resolve({ data: plans }) : Promise.reject({ response: { status: 403 } }))
    : path === "/billing/usage" && !usageRead ? Promise.reject({ response: { status: 403 } })
    : Promise.resolve({ data: path === "/subscriptions/me"
      ? { barn_id: "barn-a", subscription, account: { scope: "barn" }, stripe_plan_in_force: inForce, plan_in_force_tiers: inForce ? ["starter_barn"] : [] }
      : { plan_tier_code: usageTier || subscription?.plan_tier_code || "free", usage: {}, limits: {} } })));
const view = () => <MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>;
const CODES = ["starter_barn", "advanced_barn", "legacy_plan_x"];
const noCodeOnThePage = () => {
  const text = document.body.textContent.toLowerCase();
  CODES.forEach((code) => expect(text).not.toContain(code));
};

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
});

test("the current plan is named as the catalog names it", async () => {
  serve({ subscription: sub() });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Starter Barn");
  noCodeOnThePage();
});

test("each plan card is titled with the plan's name, once", async () => {
  serve({ subscription: sub() });
  render(view());
  const card = await screen.findByTestId("plan-card-advanced_barn");
  expect(within(card).getAllByText("Advanced Barn")).toHaveLength(1);
  noCodeOnThePage();
});

test("the sentence about a plan that needs attention names the plan", async () => {
  serve({ subscription: sub({ status: "past_due" }) });
  render(view());
  expect((await screen.findByTestId("subscription-resume-words")).textContent).toMatch(/^Your Starter Barn plan is Payment past due\./);
  noCodeOnThePage();
});

test("a plan the catalog does not list is called your plan, in the heading and in the sentence", async () => {
  serve({ subscription: sub({ plan_tier_code: "legacy_plan_x", status: "past_due" }) });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Your plan");
  expect(screen.getByTestId("subscription-resume-words").textContent).toMatch(/^Your plan is Payment past due\./);
  noCodeOnThePage();
});

test("when the plan list cannot be read the plan is still not shown by its code", async () => {
  serve({ subscription: sub(), plans: null });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Your plan");
  noCodeOnThePage();
});

test("an account read as having no plan, and nothing in force, reads Free", async () => {
  serve({ subscription: null });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Free");
  expect(screen.queryByTestId("subscription-status-pill")).toBeNull();        // the heading says it, once
});

test("an account on the free tier's own row reads Free", async () => {
  serve({ subscription: sub({ plan_tier_code: "free", billing_provider: "manual", manage_through: null }), inForce: false,
    plans: WITH_FREE });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Free");
});

test("behind the paywall, an account with no plan reads No plan yet, not Free", async () => {
  mockUser = { ...mockUser, payment_required: true, barn_plan_required: true };
  serve({ subscription: null });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("No plan yet");
  expect(screen.queryByTestId("subscription-status-pill")).toBeNull();        // no "free" beside "No plan yet"
});

test("a plan in force that the page was given no row for is Your plan, never Free", async () => {
  serve({ subscription: null, inForce: true, plans: WITH_FREE });     // never the free tier's catalog name either
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Your plan");
  expect(screen.queryByTestId("subscription-status-pill")).toBeNull();        // nor beside "Your plan"
});

test("with no row and nothing in force, an account whose limits are a paid plan's is not called Free", async () => {
  // The account's row and its limits can disagree for a moment (a pointer cleared before the limits follow). The
  // page goes on naming the plan the limits are from, as it did; it does not call the account Free.
  serve({ subscription: null, usageTier: "starter_barn" });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Starter Barn");
});

// The lead's review of 4172fc93 (17 Nov): the page's limits read can be refused or fail (an account held for review
// reads /subscriptions but not /billing). Limits that were not read say nothing, so they are not read as "free".
test("with no row and the limits not read, the account is not called Free", async () => {
  serve({ subscription: null, usageRead: false, plans: WITH_FREE });  // nor by the free tier's catalog name
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Your plan");
  expect(screen.queryByText("Free")).toBeNull();
});

test("behind the paywall, with no row and the limits not read, the account reads No plan yet", async () => {
  mockUser = { ...mockUser, payment_required: true, barn_plan_required: true };
  serve({ subscription: null, usageRead: false });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("No plan yet");
});

test("behind the paywall, with no row, limits that are a paid plan's are not No plan yet", async () => {
  mockUser = { ...mockUser, payment_required: true, barn_plan_required: true };
  serve({ subscription: null, usageTier: "starter_barn" });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Starter Barn");
});

test("No plan yet is said only of an account with no row: behind the paywall the free tier's own row reads Free", async () => {
  mockUser = { ...mockUser, payment_required: true, barn_plan_required: true };
  serve({ subscription: sub({ plan_tier_code: "free", billing_provider: "manual", manage_through: null }), inForce: false });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Free");
});


// The same review: "Available after your first subscription checkout." sits where Manage in Stripe would be. It is
// true of an account read as having no plan and nothing in force, and of no other.
test("an account with no plan and nothing in force is told Manage in Stripe comes after its first checkout", async () => {
  serve({ subscription: null });
  render(view());
  await screen.findByTestId("subscription-plan-tier");
  expect(screen.getByText("Available after your first subscription checkout.")).toBeInTheDocument();
});

test("a plan in force that the page was given no row for is not told to check out first", async () => {
  serve({ subscription: null, inForce: true });
  render(view());
  await screen.findByTestId("subscription-plan-tier");
  expect(screen.queryByText("Available after your first subscription checkout.")).toBeNull();
});
