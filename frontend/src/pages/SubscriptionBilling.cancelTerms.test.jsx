import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";

// Founder, 12 Nov 2026: "No refund to be issues for early cancelation, but they will not be billed for the next
// subscription cycle." The Billing screen says so under Manage in Stripe, only where it is true.
let mockUser;
let mockNative;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => `D(${v})` }));
jest.mock("../components/AddOnCatalogCard", () => () => null);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative, storeManagedNote: () => "Store managed",
  NATIVE_BILLING_NOTE: "Managed outside the app", STORE_BILLING_UNAVAILABLE_NOTE: "Unavailable" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(["app_store"]), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(),
  waitForStoreSubscription: jest.fn() }));

const NOT_SCHEDULED = (until) =>
  `Cancelling stops renewal: you keep your plan until ${until}, you won't be billed again, and there is no refund for the time left.`;
const SCHEDULED = (until) =>
  `Your plan won't renew. You keep it until ${until}, you won't be billed again, and there is no refund for the time left.`;

function serve(subscription) {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans"
    ? [{ tier_code: "starter_barn", name: "Starter", monthly_price_cents: 9900, has_monthly: true }]
    : path === "/subscriptions/me" ? { subscription }
      : { plan_tier_code: "starter_barn", usage: {}, limits: {} } }));
}

const view = () => <MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>;
const card = { plan_tier_code: "starter_barn", billing_provider: "stripe", billing_cycle: "monthly" };

beforeEach(() => {
  jest.clearAllMocks();
  mockNative = false;
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
});

test.each([
  ["an active plan, with its period end", { status: "active", current_period_end: "2026-12-12" }, NOT_SCHEDULED("D(2026-12-12)")],
  ["a trial, with its period end", { status: "trialing", current_period_end: "2026-11-26" }, NOT_SCHEDULED("D(2026-11-26)")],
  ["an active plan with no period end recorded", { status: "active" }, NOT_SCHEDULED("the end of the period you've paid for")],
  ["a plan set to end on a cancel_at date", { status: "active", cancel_at_period_end: true, cancel_at: "2026-12-01",
    current_period_end: "2026-12-12" }, SCHEDULED("D(2026-12-01)")],
  ["a plan set to end at its period end", { status: "active", cancel_at_period_end: true,
    current_period_end: "2026-12-12" }, SCHEDULED("D(2026-12-12)")],
  ["a plan set to end with no date recorded", { status: "active", cancel_at_period_end: true },
    SCHEDULED("the end of the period you've paid for")],
])("%s says cancelling ends at the period's close, with no further bill and no refund", async (_name, fields, words) => {
  serve({ ...card, ...fields });
  render(view());
  await screen.findByTestId("subscription-manage-stripe-btn");
  expect(screen.getByTestId("subscription-cancel-terms").textContent).toBe(words);
});

test.each([
  ["a past-due plan, whose unpaid invoice is still retried", { ...card, status: "past_due", current_period_end: "2026-12-12" }],
  ["a cancelled plan", { ...card, status: "canceled", current_period_end: "2026-12-12" }],
  ["a founder-managed plan", { ...card, billing_provider: "comped", status: "active", current_period_end: "2026-12-12" }],
])("%s shows no cancel terms", async (_name, subscription) => {
  serve(subscription);
  render(view());
  await screen.findByTestId("subscription-billing-page");
  await screen.findAllByText(/Starter/);
  expect(screen.queryByTestId("subscription-cancel-terms")).not.toBeInTheDocument();
});

test("a store-bought plan shows the store's note, not the card plan's cancel terms", async () => {
  serve({ ...card, billing_provider: "app_store", status: "active", current_period_end: "2026-12-12" });
  render(view());
  await screen.findByTestId("subscription-store-managed-note");
  expect(screen.queryByTestId("subscription-cancel-terms")).not.toBeInTheDocument();
});

test("inside the app shell a web-bought plan shows no cancel terms (it is managed outside the app)", async () => {
  mockNative = true;
  serve({ ...card, status: "active", current_period_end: "2026-12-12" });
  render(view());
  await screen.findByTestId("subscription-native-portal-note");
  expect(screen.queryByTestId("subscription-cancel-terms")).not.toBeInTheDocument();
});
