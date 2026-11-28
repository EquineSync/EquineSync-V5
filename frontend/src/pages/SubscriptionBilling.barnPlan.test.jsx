// 21m (lead, 15 Nov 2026): a manager the barn rule refuses is on this page because the BARN needs a plan. They
// are told to choose one, above the barn's plans; they are not told how to leave.
import React from "react";
import { render, screen } from "@testing-library/react";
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
  { tier_code: "starter_barn", name: "Starter", monthly_price_cents: 6999, has_monthly: true },
  { tier_code: "advanced_barn", name: "Advanced", monthly_price_cents: 14999, has_monthly: true },
];
// What the server answers for a barn with no plan.
const barnWithNoPlan = (path) => Promise.resolve({ data: path === "/billing/plans" ? PLANS
  : path === "/subscriptions/me" ? { barn_id: "barn-a", subscription: null, account: { scope: "barn" }, stripe_plan_in_force: false, plan_in_force_tiers: [] }
    : { plan_tier_code: "free", usage: {}, limits: {} } });
const view = () => <MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>;
const manager = (over) => ({ id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult", ...over });

beforeEach(() => { jest.clearAllMocks(); api.get.mockImplementation(barnWithNoPlan); });

test("a manager whom the barn rule refuses is told to choose a barn plan, above the barn's plans", async () => {
  mockUser = manager({ payment_required: true, barn_plan_required: true });
  render(view());
  expect(await screen.findByTestId("subscription-barn-plan-note")).toHaveTextContent(
    "This barn needs its own barn plan. Choose one below to keep using it.");
  expect(screen.queryByTestId("subscription-leave-note")).toBeNull();
  const grid = await screen.findByTestId("subscription-plan-grid");
  expect(grid).toHaveTextContent("Starter");
  expect(grid).toHaveTextContent("Advanced");
});

test("an account asked to pay for a plan of its own is still told how to leave, and nothing about a barn", async () => {
  mockUser = manager({ payment_required: true, barn_plan_required: false });
  render(view());
  expect(await screen.findByTestId("subscription-leave-note")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-barn-plan-note")).toBeNull();
});

test("an account that is not asked to pay sees neither note", async () => {
  mockUser = manager({});
  render(view());
  await screen.findByTestId("subscription-plan-grid");
  expect(screen.queryByTestId("subscription-leave-note")).toBeNull();
  expect(screen.queryByTestId("subscription-barn-plan-note")).toBeNull();
});

// Terms 4.8 (#1594, founder's L15, 19 Nov 2026): the plan list says that a plan renews and how to cancel, above the
// cards, before any of them is chosen. Each card has its own cycles, so the words name no one cycle.
test("the plan list says a plan renews and how to cancel, above the plans", async () => {
  mockUser = manager({});
  render(view());
  await screen.findByTestId("subscription-plan-grid");
  const terms = screen.getByTestId("subscription-plan-grid-terms");
  expect(terms.textContent).toBe(
    "A plan renews automatically each billing period until you cancel. Cancel any time with Manage in Stripe on this page. How cancelling works");
  expect(screen.getByRole("link", { name: "How cancelling works" })).toHaveAttribute("href", "/terms#payments");
  // The link to the cancellation terms is dark enough to read (ink, not pale lavender, which measured 2.8:1).
  expect(screen.getByRole("link", { name: "How cancelling works" })).toHaveClass("underline", "text-equine-ink");
  // Above the cards: it is read before a plan is chosen.
  const grid = screen.getByTestId("subscription-plan-grid");
  expect(terms.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});
