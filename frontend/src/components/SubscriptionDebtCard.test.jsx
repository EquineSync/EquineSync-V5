import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "../pages/SubscriptionBilling";
import { api } from "../lib/api";

let mockUser;
let mockNative;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("./AddOnCatalogCard", () => () => null);
jest.mock("./BusinessReadinessPanel", () => () => null);
jest.mock("../lib/nativeShell", () => ({
  isNativeShell: () => mockNative,
  storeManagedNote: () => "Store managed",
  NATIVE_BALANCE_NOTE: "Your account has a balance to settle.",
}));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(["apple"]), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(), waitForStoreSubscription: jest.fn() }));

const PLANS = [{ tier_code: "starter_barn", name: "Starter", monthly_price_cents: 9900, has_monthly: true },
  { tier_code: "advanced_barn", name: "Advanced", monthly_price_cents: 19900, has_monthly: true }];
const LIVE = { plan_tier_code: "starter_barn", status: "active", billing_provider: "stripe", billing_cycle: "monthly" };

const answer = (debt, subscription = LIVE) => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans" ? PLANS
    : path === "/subscriptions/me" ? { subscription, ...(debt ? { debt } : {}) }
      : { plan_tier_code: "starter_barn", usage: {}, limits: {} } }));
};
const view = (entry = "/billing/subscription") => render(<MemoryRouter initialEntries={[entry]}><SubscriptionBilling /></MemoryRouter>);

beforeEach(() => {
  jest.clearAllMocks();
  mockNative = false;
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
});

test("a barn keeping its plan pays the fee on a button that says so, and no plan button stands in for it", async () => {
  const location = window.location;
  delete window.location;
  window.location = { ...location, origin: "http://localhost", assign: jest.fn() };
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true });
  api.post.mockResolvedValue({ data: { url: "https://provider.invalid/fee" } });
  try {
    view();
    const pay = await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" });
    expect(screen.queryByRole("button", { name: /Switch to/ })).not.toBeInTheDocument();
    for (const button of screen.getAllByRole("button", { name: "Settle your balance first" })) expect(button).toBeDisabled();
    await userEvent.click(pay);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[0][0]).toBe("/subscriptions/reinstatement-fee/checkout");
    await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://provider.invalid/fee"));
  } finally {
    window.location = location;
  }
});

test("what is left of an undercharged fee is the amount on the button", async () => {
  answer({ fee_cents: 2500, fee_next_cents: 2500, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByRole("button", { name: "Pay the $25 reinstatement fee" })).toBeEnabled();
});

test("two ended plans: the button is what this payment covers, and what remains is said", async () => {
  answer({ fee_cents: 10000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" })).toBeEnabled();
  expect(screen.getByTestId("subscription-debt-fee-remaining")).toHaveTextContent("Another $50 in fees remains after it");
});

test("an amount Stripe couldn't confirm isn't stated: the button names the fee and the page says checkout shows it", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, fee_confirmed: false, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByRole("button", { name: "Pay the reinstatement fee" })).toBeEnabled();
  const card = screen.getByTestId("subscription-debt-card");
  expect(card).toHaveTextContent("The exact amount shows at checkout");
  expect(card.textContent).not.toMatch(/\$/);
});

test("with no plan and an unconfirmed amount, the plan buttons' fee isn't stated either", async () => {
  answer({ fee_cents: 10000, fee_next_cents: 5000, fee_confirmed: false, balance_cents: 0, invoice_urls: [], fee_only: false }, null);
  view();
  expect(await screen.findByTestId("subscription-debt-fee-on-plan")).toHaveTextContent("The exact amount shows at checkout");
  expect(screen.getByTestId("subscription-debt-card").textContent).not.toMatch(/\$/);
  expect(screen.queryByTestId("subscription-debt-fee-remaining")).not.toBeInTheDocument();
});

test("with tax added at checkout, the page says the amount is before it", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, fee_confirmed: true, tax_at_checkout: true, balance_cents: 0, invoice_urls: [], fee_only: true });
  view();
  expect(await screen.findByTestId("subscription-debt-fee")).toHaveTextContent("Any tax is added at checkout.");
});

test("a fee billed on an invoice has no fee button, only that invoice to pay", async () => {
  answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 17000, invoice_urls: ["https://invoice.invalid/fee"], fee_only: true });
  view();
  expect(await screen.findByRole("link", { name: "Pay invoice" })).toHaveAttribute("href", "https://invoice.invalid/fee");
  expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
});

test("a barn with a store plan pays on the web, beside the store's own note", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: true }, { ...LIVE, billing_provider: "apple" });
  view();
  expect(await screen.findByRole("button", { name: "Pay the $50 reinstatement fee" })).toBeEnabled();
  expect(screen.getByTestId("subscription-store-managed-plan-note")).toBeInTheDocument();
});

test("with no plan, the fee is named before the plan buttons that carry it, and they still work", async () => {
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 0, invoice_urls: [], fee_only: false }, null);
  view();
  expect(await screen.findByTestId("subscription-debt-fee-on-plan")).toHaveTextContent("A $50 reinstatement fee is added when you choose a plan");
  expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Settle your balance first" })).not.toBeInTheDocument();
});

test("an unpaid invoice shows what is owed and a link to pay it", async () => {
  answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 12000, invoice_urls: ["https://invoice.invalid/1"], fee_only: true });
  view();
  expect(await screen.findByTestId("subscription-debt-balance")).toHaveTextContent("$120 in unpaid invoices is still owed");
  expect(screen.getByRole("link", { name: "Pay invoice" })).toHaveAttribute("href", "https://invoice.invalid/1");
  expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
});

test("inside the native shell it is one line of text, with no link, price or button", async () => {
  mockNative = true;
  answer({ fee_cents: 5000, fee_next_cents: 5000, balance_cents: 12000, invoice_urls: ["https://invoice.invalid/1"], fee_only: true });
  view();
  const card = await screen.findByTestId("subscription-debt-card");
  expect(card).toHaveTextContent("Your account has a balance to settle.");
  expect(card.textContent).not.toMatch(/\$/);
  expect(card.querySelector("a, button")).toBeNull();
});

test("the shell's note names no route to paying: store rules bar pointing at another payment method", () => {
  const { NATIVE_BALANCE_NOTE } = jest.requireActual("../lib/nativeShell");
  expect(NATIVE_BALANCE_NOTE).toBe("Your account has a balance to settle.");
  expect(NATIVE_BALANCE_NOTE).not.toMatch(/web|online|site|portal|browser|email|pay|link|\$/i);
});

test("inside the native shell a barn that owes nothing sees no card", async () => {
  mockNative = true;
  answer(null);
  view();
  await screen.findByTestId("subscription-billing-page");
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.queryByTestId("subscription-debt-card")).not.toBeInTheDocument();
});

describe("after paying the fee", () => {
  const PAID = "/billing/subscription?reinstatement=paid";

  test("nothing left: says so", async () => {
    answer(null);
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-settled")).toHaveTextContent("Your reinstatement fee is paid. Nothing more is owed.");
  });

  test("a balance that failed to load never says nothing is owed", async () => {
    api.get.mockRejectedValue({ response: { data: { detail: "down" } } });
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-unread")).toHaveTextContent("couldn't read your balance");
    expect(screen.queryByTestId("subscription-debt-settled")).not.toBeInTheDocument();
  });

  test("paid, with the webhook still to land: says the fee is paid and offers no second payment", async () => {
    answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 0, invoice_urls: [], fee_only: true });
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-fee-paid")).toHaveTextContent("Your reinstatement fee is paid.");
    expect(screen.getByTestId("subscription-debt-finishing")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-pay-fee-btn")).not.toBeInTheDocument();
  });

  test("an invoice left: says the fee is paid and what is still owed", async () => {
    answer({ fee_cents: 0, fee_next_cents: 0, balance_cents: 12000, invoice_urls: [], fee_only: true });
    view(PAID);
    expect(await screen.findByTestId("subscription-debt-fee-paid")).toHaveTextContent("Your reinstatement fee is paid.");
    expect(screen.getByTestId("subscription-debt-balance")).toHaveTextContent("$120");
  });
});
