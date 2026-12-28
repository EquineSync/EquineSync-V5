// FF-03-R008: My Membership's two checkouts need a connection: choosing or resuming a plan (a Stripe Checkout) and
// paying the reinstatement fee. While the browser reports none, each is turned off and the page says why; a checkout
// that left with no connection says it wasn't sent. Inside the app a plan is bought through the store, unchanged.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";
import { toast } from "sonner";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), message: jest.fn(), success: jest.fn() } }));
jest.mock("../components/AddOnCatalogCard", () => () => null);
jest.mock("../components/BusinessReadinessPanel", () => () => null);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false, storeManagedNote: (through) => `Managed through ${through}`,
  NATIVE_BILLING_NOTE: "Managed outside the app", STORE_BILLING_UNAVAILABLE_NOTE: "Unavailable" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(["apple", "google"]), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(),
  waitForStoreSubscription: jest.fn() }));

const PLANS = [{ tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program", monthly_price_cents: 2900,
  has_monthly: true }];
const AWAITING = { barn_id: "acct_owner_x", subscription: null,
  account: { scope: "own", in_barn: false, plan_awaiting_payment: "trainer_no_lesson", awaiting_trial_days: 0 } };
const FEE = { fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true };
const LIVE = { plan_tier_code: "trainer_no_lesson", status: "active", billing_provider: "stripe", billing_cycle: "monthly" };

const serve = (mine) => api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans" ? PLANS
  : path === "/subscriptions/me" ? mine : { plan_tier_code: "free", usage: {}, limits: {} } }));
const view = () => render(<MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>);
const note = () => screen.queryByTestId("subscription-online-required");

let onLine = true;
beforeAll(() => { Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => onLine }); });
beforeEach(() => {
  jest.clearAllMocks();
  onLine = true;
  mockUser = { id: "u-trainer", role: "trainer", barn_id: "barn-a", barn_name: "Willow Barn", minor_status: "adult" };
  delete window.location;
  window.location = { origin: "http://localhost", assign: jest.fn() };
});
const goOffline = () => { onLine = false; act(() => { window.dispatchEvent(new Event("offline")); }); };
const goOnline = () => { onLine = true; act(() => { window.dispatchEvent(new Event("online")); }); };

test("a plan's checkout is turned off with the reason while offline, and back on when the connection returns", async () => {
  serve(AWAITING);
  view();
  const pay = await screen.findByTestId("subscription-own-pay-btn-monthly");
  expect(pay).toBeEnabled();
  expect(note()).not.toBeInTheDocument();
  goOffline();
  expect(pay).toBeDisabled();
  expect(note()).toHaveTextContent("Online required");
  expect(note()).toHaveTextContent("This needs a connection. It is turned off until you are connected.");
  goOnline();
  expect(pay).toBeEnabled();
  expect(note()).not.toBeInTheDocument();
});

test("a checkout that left with no connection says it wasn't sent", async () => {
  serve(AWAITING);
  api.post.mockRejectedValue({ config: { _leftOffline: true } });
  view();
  const pay = await screen.findByTestId("subscription-own-pay-btn-monthly");
  await act(async () => { fireEvent.click(pay); });
  expect(toast.error).toHaveBeenCalledWith("This needs a connection, so it was not sent. Press it again once you are connected.");
  expect(window.location.assign).not.toHaveBeenCalled();
});

test("the reinstatement fee is turned off with the reason while offline", async () => {
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
  serve({ subscription: LIVE, debt: FEE });
  view();
  const fee = await screen.findByRole("button", { name: "Pay the $50 Reinstatement Fee" });
  expect(fee).toBeEnabled();
  goOffline();
  expect(fee).toBeDisabled();
  expect(note()).toBeInTheDocument();
});

test("a fee payment that left with no connection says it wasn't sent", async () => {
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
  serve({ subscription: LIVE, debt: FEE });
  api.post.mockRejectedValue({ config: { _leftOffline: true } });
  view();
  const fee = await screen.findByRole("button", { name: "Pay the $50 Reinstatement Fee" });
  await act(async () => { fireEvent.click(fee); });
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "This needs a connection, so it was not sent. Press it again once you are connected."));
});
