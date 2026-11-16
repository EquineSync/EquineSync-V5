// R-1b (promotion 78 rehearsal; lead, 16 Nov 2026): the Subscription page showed the plan's stored code with CSS
// capitalize ("Current plan: Starter_barn", "Your Starter_barn plan is ...", and as each plan card's title). It shows
// the plan's name from the catalog. With no name to show it says "Your plan", or "Free" for an account with no plan;
// the code is never on the page.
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
const sub = (extra = {}) => ({ plan_tier_code: "starter_barn", status: "active", billing_cycle: "monthly", billing_provider: "stripe",
  current_period_end: "2026-12-15T00:00:00+00:00", manage_through: "stripe", ...extra });
const serve = ({ subscription, plans = PLANS }) => api.get.mockImplementation((path) => (
  path === "/billing/plans" ? (plans ? Promise.resolve({ data: plans }) : Promise.reject({ response: { status: 403 } }))
    : Promise.resolve({ data: path === "/subscriptions/me"
      ? { barn_id: "barn-a", subscription, account: { scope: "barn" }, stripe_plan_in_force: !!subscription, plan_in_force_tiers: subscription ? ["starter_barn"] : [] }
      : { plan_tier_code: subscription?.plan_tier_code || "free", usage: {}, limits: {} } })));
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

test("an account with no plan reads Free", async () => {
  serve({ subscription: null });
  render(view());
  expect((await screen.findByTestId("subscription-plan-tier")).textContent).toBe("Free");
});
