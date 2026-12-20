// Free period slice 1b's carried fault (#2036; the lead: a fault the customer sees at the moment they pay). A workspace
// read-only after its free period is told so by /auth/me (free_period_read_only), and its banner and the plan page's
// barn-plan note go only once the account is read again. The free period's own row still reads "active" after its end,
// so the paid plan that replaces it arrives as "active" too: both pages that read the plan re-read the account when
// the row changes, on the checkout return's poll and on the plan page's Refresh (the independent review of this fix).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import SubscriptionSuccess from "./SubscriptionSuccess";
import { api } from "../lib/api";

const mockRefreshMe = jest.fn();
const mockUser = { id: "manager-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult",
  payment_required: false, barn_plan_required: true, free_period_read_only: true };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefreshMe }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("../components/AddOnCatalogCard", () => () => null);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false, storeManagedNote: () => "Store managed" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(),
  waitForStoreSubscription: jest.fn() }));

const PLANS = [{ tier_code: "starter_barn", name: "Starter Barn", monthly_price_cents: 4900, billing_cycles: ["monthly"] }];
const ENDED_FREE_PERIOD = { plan_tier_code: "starter_barn", status: "active", created_at: "2026-12-14T12:00:00Z",
  updated_at: "2026-12-14T12:00:00Z" };
const PAID_PLAN = { plan_tier_code: "starter_barn", status: "active", created_at: "2027-03-02T09:00:00Z",
  updated_at: "2027-03-02T09:00:00Z" };

// /subscriptions/me answers the free period's row until ``paid.now`` is set, then the paid plan's.
const reads = (paid) => (path) => {
  if (path === "/billing/plans") return Promise.resolve({ data: PLANS });
  if (path === "/billing/usage") return Promise.resolve({ data: { plan_tier_code: "starter_barn", usage: {} } });
  return Promise.resolve({ data: { barn_id: "barn-a", account: { scope: "barn" }, stripe_plan_in_force: paid.now,
    plan_in_force_tiers: [], subscription: paid.now ? PAID_PLAN : ENDED_FREE_PERIOD } });
};

beforeEach(() => jest.clearAllMocks());
afterEach(() => jest.useRealTimers());

test("the checkout return re-reads the account when its poll shows the paid plan in place of the free period's", async () => {
  jest.useFakeTimers();
  const paid = { now: false };
  api.get.mockImplementation(reads(paid));
  render(<MemoryRouter initialEntries={["/billing/success?session_id=cs_test_1"]}><SubscriptionSuccess /></MemoryRouter>);
  await act(async () => { await Promise.resolve(); });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/subscriptions/me"));
  const before = mockRefreshMe.mock.calls.length;
  await act(async () => { jest.advanceTimersByTime(2000); });   // a poll before the webhook: the same row
  expect(mockRefreshMe).toHaveBeenCalledTimes(before);
  paid.now = true;
  await act(async () => { jest.advanceTimersByTime(2000); });   // the webhook has landed
  await waitFor(() => expect(mockRefreshMe).toHaveBeenCalledTimes(before + 1));
});

test("the plan page re-reads the account when Refresh shows the paid plan in place of the free period's", async () => {
  const paid = { now: false };
  api.get.mockImplementation(reads(paid));
  render(<MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>);
  const refresh = await screen.findByTestId("subscription-refresh-btn");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/subscriptions/me", expect.anything()));
  const before = mockRefreshMe.mock.calls.length;
  paid.now = true;   // paid in another tab, or the webhook landed after the page opened
  fireEvent.click(refresh);
  await waitFor(() => expect(mockRefreshMe).toHaveBeenCalledTimes(before + 1));
});
