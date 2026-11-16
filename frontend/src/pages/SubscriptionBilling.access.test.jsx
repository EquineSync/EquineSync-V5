import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

const view = () => <MemoryRouter initialEntries={["/billing/subscription?store_tier=starter"]}><SubscriptionBilling /></MemoryRouter>;
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
});

test.each(["under_13", "minor_13_to_17", "unknown", " UNKNOWN "])("direct subscription route with %s never reads or offers financial actions", (minor_status) => {
  mockUser = { ...mockUser, minor_status };
  render(view());
  expect(screen.getByRole("status")).toHaveTextContent("Billing is not available");
  expect(screen.queryByTestId("subscription-billing-page")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});

test("minor status transition removes the adult workspace and rejects its delayed subscription reply", async () => {
  const replies = [];
  api.get.mockImplementation((path) => new Promise((resolve) => replies.push({ path, resolve })));
  const { rerender } = render(view());
  expect(api.get).toHaveBeenCalledWith("/subscriptions/me", { _expectedUser: "adult-a", _expectedBarn: "barn-a" });
  mockUser = { ...mockUser, minor_status: "minor_13_to_17" };
  rerender(view());
  await act(async () => replies.forEach(({ path, resolve }) => resolve({ data: path === "/billing/plans" ? [] : { subscription: { plan_tier_code: "secret-old-tier" } } })));
  expect(screen.getByRole("status")).toHaveTextContent("Billing is not available");
  expect(screen.queryByText(/secret-old-tier/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-billing-page")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["portal", "checkout"])("delayed %s response cannot navigate after the account becomes a minor", async (kind) => {
  const location = window.location;
  delete window.location;
  window.location = { ...location, origin: "http://localhost", assign: jest.fn() };
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans"
    ? [{ tier_code: "starter_barn", name: "Starter", monthly_price_cents: 9900, has_monthly: true }, { tier_code: "advanced_barn", name: "Advanced", monthly_price_cents: 19900, has_monthly: true }]
    // The portal case needs a plan in force (Manage in Stripe). The checkout case needs the plan grid, which the
    // page no longer offers beside a plan in force (14 Nov 2026), so there the plan has ended.
    : path === "/subscriptions/me" ? { subscription: { plan_tier_code: "starter_barn", status: kind === "portal" ? "active" : "canceled", billing_provider: "stripe", billing_cycle: "monthly" } }
      : { plan_tier_code: "starter_barn", usage: {}, limits: {} } }));
  try {
    const { rerender } = render(view());
    const target = kind === "portal" ? await screen.findByTestId("subscription-manage-stripe-btn") : await screen.findByRole("button", { name: "Switch to Advanced" });
    await userEvent.click(target);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[0][2]).toEqual({ _expectedUser: "adult-a", _expectedBarn: "barn-a" });
    mockUser = { ...mockUser, minor_status: "minor_13_to_17" };
    rerender(view());
    await act(async () => finish({ data: { url: "https://provider.invalid/old-account" } }));
    expect(window.location.assign).not.toHaveBeenCalled();
    expect(screen.getByRole("status")).toHaveTextContent("Billing is not available");
    expect(api.post).toHaveBeenCalledTimes(1);
  } finally {
    window.location = location;
  }
});

test("a different adult account starts a fresh workspace instead of displaying the former account reply", async () => {
  const replies = [];
  api.get.mockImplementation((path) => new Promise((resolve) => replies.push({ path, resolve })));
  const { rerender } = render(view());
  const former = replies.slice();
  mockUser = { ...mockUser, id: "adult-b", barn_id: "barn-b" };
  rerender(view());
  expect(api.get).toHaveBeenCalledTimes(6);
  await act(async () => former.forEach(({ path, resolve }) => resolve({ data: path === "/billing/plans" ? [] : { subscription: { plan_tier_code: "secret-old-tier" } } })));
  expect(screen.getByText("Loading your subscription…")).toBeInTheDocument();
  expect(screen.queryByText(/secret-old-tier/)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
