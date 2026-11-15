// 21m (lead, 15 Nov 2026): an account the barn rule refuses is on this page because the BARN needs a plan. It is
// told to choose one, and shown the barn's plans, whatever its role in the barn; it is not told how to leave.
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
// What the server answers for the barn: no plan. For the barn's creator it answers this whatever their role there.
const barnWithNoPlan = (path) => Promise.resolve({ data: path === "/billing/plans" ? PLANS
  : path === "/subscriptions/me" ? { barn_id: "barn-a", subscription: null, account: { scope: "barn" }, stripe_plan_in_force: false, plan_in_force_tiers: [] }
    : { plan_tier_code: "free", usage: {}, limits: {} } });
const view = () => <MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>;
const NOTE = "This barn needs its own barn plan. Choose one below to keep using it.";

beforeEach(() => { jest.clearAllMocks(); api.get.mockImplementation(barnWithNoPlan); });

test.each([
  ["a manager", "barn_manager"],
  ["the barn's creator, now staff", "groom"],
])("%s whom the barn rule refuses is told to choose a barn plan and is shown the barn's plans", async (_who, role) => {
  mockUser = { id: "adult-a", barn_id: "barn-a", role, minor_status: "adult", payment_required: true, barn_plan_required: true };
  render(view());
  expect(await screen.findByTestId("subscription-barn-plan-note")).toHaveTextContent(NOTE);
  expect(screen.queryByTestId("subscription-leave-note")).toBeNull();
  expect(await screen.findByTestId("subscription-plan-grid")).toBeInTheDocument();
  expect(screen.getAllByText("Starter").length).toBeGreaterThan(0);
});

test("an account asked to pay for a plan of its own is still told how to leave, and nothing about a barn", async () => {
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult", payment_required: true, barn_plan_required: false };
  render(view());
  expect(await screen.findByTestId("subscription-leave-note")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-barn-plan-note")).toBeNull();
});

test("an account that is not asked to pay sees neither note", async () => {
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
  render(view());
  await screen.findByTestId("subscription-plan-grid");
  expect(screen.queryByTestId("subscription-leave-note")).toBeNull();
  expect(screen.queryByTestId("subscription-barn-plan-note")).toBeNull();
});
