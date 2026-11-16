// 21g-a (founder's "21g Keep Barn Plan"; lead's words, 15 Nov 2026): when the person who bought a barn's plan has
// deleted their account the plan stays with the barn, and the barn's management reads one sentence. The server
// decides who is told (a mark on the barn's billing view); the page only shows it.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";
import { PLAN_BUYER_GONE_NOTE, SUPPORT_EMAIL } from "../lib/subscriptionBilling";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("../components/AddOnCatalogCard", () => () => null);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false, storeManagedNote: () => "Store managed" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(), waitForStoreSubscription: jest.fn() }));

const PLANS = [{ tier_code: "starter_barn", name: "Starter", monthly_price_cents: 6999, has_monthly: true }];
const SUB = { plan_tier_code: "starter_barn", status: "active", billing_cycle: "monthly", billing_provider: "stripe",
  current_period_end: "2026-12-15T00:00:00+00:00", manage_through: "stripe" };
const answers = (account) => (path) => Promise.resolve({ data: path === "/billing/plans" ? PLANS
  : path === "/subscriptions/me" ? { barn_id: "barn-a", subscription: SUB, account, stripe_plan_in_force: true, plan_in_force_tiers: ["starter_barn"] }
    : { plan_tier_code: "starter_barn", usage: {}, limits: {} } });
const view = () => <MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>;

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
});

test("the sentence is the lead's words, with the page's support address", () => {
  expect(PLAN_BUYER_GONE_NOTE).toBe(
    `The person who set up this plan no longer has an account. Contact support to move the plan to a card of your own: ${SUPPORT_EMAIL}.`);
});

test("a manager whose barn's plan was set up by someone who has left is told so, with the support address as a link", async () => {
  api.get.mockImplementation(answers({ scope: "barn", plan_buyer_gone: true }));
  render(view());
  const note = await screen.findByTestId("subscription-plan-buyer-gone");
  expect(note).toHaveTextContent(PLAN_BUYER_GONE_NOTE);
  expect(note.querySelector("a")).toHaveAttribute("href", `mailto:${SUPPORT_EMAIL}`);
});

test("without the server's mark nothing is said", async () => {
  api.get.mockImplementation(answers({ scope: "barn" }));
  render(view());
  // The barn's plan has been read (its plan-in-force sentence is on the page), and the other sentence is not.
  expect(await screen.findByTestId("subscription-plan-in-force-note")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-plan-buyer-gone")).toBeNull();
});
