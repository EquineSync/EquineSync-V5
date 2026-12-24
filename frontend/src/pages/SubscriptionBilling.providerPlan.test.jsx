import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";
import { presentStorePaywall } from "../native/storeBilling";
import { toast } from "sonner";

// #1618 (lead's ruling, 9 Dec 2026): a provider on their own account with no paid plan sees the Provider plan on
// My Membership and a button that starts Checkout through POST /subscriptions/checkout, as sign-up does. One Provider plan
// (FD-2026-09-28-38); the server keeps the trial rule (an invited provider has none), so the page promises no trial.
let mockUser;
let mockNative;
let mockStoreBilling;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), message: jest.fn(), success: jest.fn() } }));
jest.mock("../components/AddOnCatalogCard", () => () => <div data-testid="addon-catalog" />);
jest.mock("../components/BusinessReadinessPanel", () => () => null);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative, storeManagedNote: (through) => `Managed through ${through}`,
  NATIVE_BILLING_NOTE: "Managed outside the app", STORE_BILLING_UNAVAILABLE_NOTE: "Unavailable" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(["apple", "google"]), storeBillingAvailable: () => mockStoreBilling,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(),
  waitForStoreSubscription: jest.fn() }));

const PROVIDER = { tier_code: "service_provider_premium", name: "Provider", monthly_price_cents: 1500, annual_price_cents: 17999,
  has_monthly: true, has_annual: true };
const PLANS = [
  { tier_code: "starter_barn", name: "Starter Barn", monthly_price_cents: 9900, has_monthly: true },
  { tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program", monthly_price_cents: 2900, has_monthly: true },
  PROVIDER,
  { tier_code: "service_provider_free", name: "Provider invited access", monthly_price_cents: 0 },
];
const OWN = { scope: "own", in_barn: false, plan_awaiting_payment: null };
const PENDING_REFUSAL = "Your account is awaiting review. You will be able to use this once it is approved.";
const freeRow = { plan_tier_code: "service_provider_free", status: "active", billing_provider: "manual", purchase_platform: "admin" };
const paidRow = (tier, extra = {}) => ({ plan_tier_code: tier, status: "active", billing_provider: "stripe", billing_cycle: "monthly", ...extra });

function serve(mine, { plans = PLANS, plansRead = "ok" } = {}) {
  api.get.mockImplementation((path, config) => {
    if (path === "/billing/plans") {
      if (plansRead === "ok") return Promise.resolve({ data: plans });
      // An account held for review may read /subscriptions but not /billing/plans (core/auth.py).
      if (plansRead === "pending") return Promise.reject({ response: { status: 403, data: { detail: PENDING_REFUSAL } } });
      return Promise.reject({ response: { status: 500 } });
    }
    if (path === "/billing/usage") return Promise.resolve({ data: { plan_tier_code: mine.subscription?.plan_tier_code || "free", usage: {} } });
    if (path === "/subscriptions/me") {
      if (config?.params?.scope === "own") return Promise.reject({ response: { status: 500 } });
      return Promise.resolve({ data: mine });
    }
    return Promise.reject(new Error(`unexpected read ${path}`));
  });
}
const show = async () => {
  render(<MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>);
  await waitFor(() => expect(screen.queryByTestId("subscription-status-card") || screen.queryByTestId("subscription-own-no-plan")
    || screen.queryByTestId("subscription-own-plan-in-force")).toBeInTheDocument());
};
const person = (role, extra = {}) => ({ id: `u-${role}`, role, barn_id: "acct_x", minor_status: "adult", ...extra });
// `checkout_open`: POST /subscriptions/checkout would open a web Checkout (a test key, or a live key with the switch on).
const noPlan = (extra = {}) => ({ barn_id: "acct_x", subscription: null, account: OWN, stripe_plan_in_force: false, plan_in_force_tiers: [],
  checkout_open: true, ...extra });

beforeEach(() => {
  jest.clearAllMocks();
  mockNative = false;
  mockStoreBilling = false;
  api.post.mockResolvedValue({ data: { url: "https://checkout.stripe.test/c/1" } });
  delete window.location;
  window.location = { origin: "http://localhost", assign: jest.fn() };
});

describe("nothing is offered where Checkout would refuse or the reader is not a provider", () => {
  test.each([
    ["a trainer with no plan", person("trainer"), noPlan()],
    ["a rider with no plan", person("rider"), noPlan()],
    ["a provider who already has the Provider plan", person("veterinarian"), noPlan({ subscription: paidRow("service_provider_premium") })],
    ["a provider whose Provider plan has ended", person("farrier"), noPlan({ subscription: paidRow("service_provider_premium", { status: "canceled" }) })],
    ["a provider with a Stripe plan in force the account no longer points at", person("veterinarian"), noPlan({ stripe_plan_in_force: true })],
    ["a provider for whom the server refuses the Provider plan", person("service_provider"), noPlan({ plan_in_force_tiers: ["service_provider_premium"] })],
    ["a provider who owes a fee paid on its own card first", person("veterinarian"),
      noPlan({ debt: { fee_cents: 5000, fee_next_cents: 5000, fee_only: true } })],
    ["a provider whose sign-up plan awaits payment", person("veterinarian"),
      noPlan({ account: { ...OWN, plan_awaiting_payment: "service_provider_premium", awaiting_trial_days: 0 } })],
    ["a rejected provider", person("service_provider", { role_status: "rejected" }), noPlan()],
  ])("%s", async (_name, user, mine) => {
    mockUser = user;
    serve(mine);
    await show();
    expect(screen.queryByTestId("subscription-provider-plan")).not.toBeInTheDocument();
  });

  test("a plan list that does not list the Provider plan offers nothing", async () => {
    mockUser = person("veterinarian");
    serve(noPlan(), { plans: PLANS.filter((plan) => plan.tier_code !== "service_provider_premium") });
    await show();
    expect(screen.queryByTestId("subscription-provider-plan")).not.toBeInTheDocument();
  });

  test("a barn manager's page is unchanged", async () => {
    mockUser = person("barn_manager");
    serve({ barn_id: "barn-a", subscription: null, account: { scope: "barn" }, stripe_plan_in_force: false, plan_in_force_tiers: [] });
    await show();
    expect(screen.queryByTestId("subscription-provider-plan")).not.toBeInTheDocument();
  });
});

describe.each(["veterinarian", "farrier", "service_provider"])("a %s with no paid plan", (role) => {
  test("sees the Provider plan under their own card, with a button per cycle, its price and the renewal terms", async () => {
    mockUser = person(role);
    serve(noPlan());
    await show();
    expect(screen.getByTestId("subscription-own-no-plan-words").textContent).toBe("You don't have a plan of your own.");
    const offer = screen.getByTestId("subscription-provider-plan");
    expect(within(offer).getByTestId("subscription-provider-plan-name").textContent).toBe("Provider");
    expect(offer).toHaveTextContent("Choosing it starts a Stripe Checkout. Checkout shows what you pay today before you confirm.");
    expect(within(offer).getByRole("button", { name: /Continue to Monthly Payment/ })).toBeInTheDocument();
    expect(within(offer).getByRole("button", { name: /Continue to Annual Payment/ })).toBeInTheDocument();
    expect(within(offer).getByTestId("subscription-provider-plan-price-monthly").textContent).toBe("$15 / mo");
    expect(within(offer).getByTestId("subscription-provider-plan-price-annual").textContent).toBe("$179.99 / yr");
    expect(within(offer).getByTestId("subscription-provider-plan-terms-monthly"))
      .toHaveTextContent("This plan renews automatically every month until you cancel. Cancel any time with Manage in Stripe on this page.");
    // One Provider plan: the free invited access is never offered as a plan to choose.
    expect(offer).not.toHaveTextContent("invited access");
    // The page is not told whether a trial applies (an invited provider has none), so it promises neither.
    expect(offer).not.toHaveTextContent(/trial|not charged|charged today/i);
  });

  test("the monthly button starts Checkout for the Provider plan, as sign-up does, and opens it", async () => {
    mockUser = person(role);
    serve(noPlan());
    await show();
    await act(async () => { fireEvent.click(screen.getByTestId("subscription-provider-plan-btn-monthly")); });
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[0][0]).toBe("/subscriptions/checkout");
    // No expected_trial_days: the page told the person nothing about a trial.
    expect(api.post.mock.calls[0][1]).toEqual({ plan_tier_code: "service_provider_premium", billing_cycle: "monthly", origin_url: "http://localhost" });
    expect(window.location.assign).toHaveBeenCalledWith("https://checkout.stripe.test/c/1");
  });
});

test("a provider on free invited access sees the Provider plan below the plan card, and the annual button bills annually", async () => {
  mockUser = person("veterinarian");
  serve(noPlan({ subscription: freeRow }));
  await show();
  expect(screen.getByTestId("subscription-status-card")).toBeInTheDocument();
  expect(screen.getByTestId("subscription-manual-access-note")).toBeInTheDocument();
  const offer = screen.getByTestId("subscription-provider-plan");
  await act(async () => { fireEvent.click(within(offer).getByTestId("subscription-provider-plan-btn-annual")); });
  expect(api.post.mock.calls[0][1]).toEqual({ plan_tier_code: "service_provider_premium", billing_cycle: "annual", origin_url: "http://localhost" });
});

test("a refusal from Checkout is shown in the server's words and nothing opens", async () => {
  mockUser = person("farrier");
  serve(noPlan());
  api.post.mockRejectedValue({ response: { status: 503, data: { detail: "We couldn't prepare your checkout. Nothing was charged; please try again in a moment." } } });
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-provider-plan-btn-monthly")); });
  expect(toast.error).toHaveBeenCalledWith("We couldn't prepare your checkout. Nothing was charged; please try again in a moment.");
  expect(window.location.assign).not.toHaveBeenCalled();
  expect(screen.getByTestId("subscription-provider-plan-btn-monthly")).not.toBeDisabled();
});

test("a plan with no cycle on sale says it can't be paid for online", async () => {
  mockUser = person("veterinarian");
  serve(noPlan(), { plans: [{ ...PROVIDER, has_monthly: false, has_annual: false }] });
  await show();
  expect(screen.getByTestId("subscription-provider-plan-unavailable")).toHaveTextContent("can't be paid for online yet");
  expect(screen.queryByTestId("subscription-provider-plan-btn-monthly")).not.toBeInTheDocument();
});

test("with the plan list unread the card says so and offers no button", async () => {
  mockUser = person("veterinarian");
  serve(noPlan(), { plansRead: "failed" });
  await show();
  expect(screen.getByTestId("subscription-provider-plan-unread").textContent).toBe("The Provider plan could not be loaded. Refresh to try again.");
  expect(screen.queryByTestId("subscription-provider-plan-btn-monthly")).not.toBeInTheDocument();
});

// The server refuses the plan list to an account held for review, so the card must not call that a failed read.
test.each([
  ["marked pending", person("service_provider", { role_status: "pending_review" })],
  ["a marketplace sign-up with no status yet", person("service_provider", { signup_source: "marketplace" })],
])("an account awaiting review (%s) is told when it can choose the plan, with no button (Checkout refuses it)", async (_name, user) => {
  mockUser = user;
  serve(noPlan(), { plansRead: "pending" });
  await show();
  expect(screen.getByTestId("subscription-provider-plan-after-review").textContent)
    .toBe("You can choose the Provider plan once your account has been approved.");
  expect(screen.queryByTestId("subscription-provider-plan-unread")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-provider-plan-btn-monthly")).not.toBeInTheDocument();
});

test("an invited vet with no status is not held for review", async () => {
  mockUser = person("veterinarian");
  serve(noPlan());
  await show();
  expect(screen.queryByTestId("subscription-provider-plan-after-review")).not.toBeInTheDocument();
  expect(screen.getByTestId("subscription-provider-plan-btn-monthly")).toBeInTheDocument();
});

// A debt with no live plan goes on the plan's own Checkout (subscriptions.checkout adds the fee line), so the offer
// stays, and the debt card says the fee is added when a plan is chosen.
test.each([
  ["a reinstatement fee", { fee_cents: 5000, fee_next_cents: 5000, fee_only: false }, "subscription-debt-fee-on-plan"],
  ["unpaid invoices", { balance_cents: 3000, fee_only: false }, "subscription-debt-balance"],
])("a provider who owes %s on an ended plan is still offered the Provider plan", async (_name, debt, line) => {
  mockUser = person("farrier");
  serve(noPlan({ debt }));
  await show();
  expect(screen.getByTestId(line)).toBeInTheDocument();
  fireEvent.click(within(screen.getByTestId("subscription-provider-plan")).getByTestId("subscription-provider-plan-btn-monthly"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/subscriptions/checkout",
    expect.objectContaining({ plan_tier_code: "service_provider_premium", billing_cycle: "monthly" }), expect.anything()));
});

test("inside the app without store billing, the card gives the store note and no button", async () => {
  mockNative = true;
  mockStoreBilling = false;
  mockUser = person("veterinarian");
  serve(noPlan());
  await show();
  const offer = screen.getByTestId("subscription-provider-plan");
  expect(within(offer).getByTestId("subscription-provider-plan-store-unavailable").textContent).toBe("Unavailable");
  expect(within(offer).queryByRole("button")).not.toBeInTheDocument();
});

test("inside the app the button opens the store's sheet for the Provider plan, and the card names no price", async () => {
  mockNative = true;
  mockStoreBilling = true;
  presentStorePaywall.mockResolvedValue({ outcome: "cancelled" });
  mockUser = person("veterinarian");
  serve(noPlan());
  await show();
  const offer = screen.getByTestId("subscription-provider-plan");
  expect(offer).not.toHaveTextContent("$15");
  await act(async () => { fireEvent.click(within(offer).getByTestId("subscription-provider-plan-store-btn")); });
  expect(presentStorePaywall).toHaveBeenCalledWith("service_provider_premium");
  expect(api.post).not.toHaveBeenCalled();
});

describe("on the web while Checkout would refuse (GET /subscriptions/me says it is closed, or does not say), nothing new shows", () => {
  test.each([
    ["closed", { checkout_open: false }],
    ["not said", { checkout_open: undefined }],
    ["not said, awaiting review", { checkout_open: undefined }, { role_status: "pending_review" }, "pending"],
    ["closed, with the plan list unread", { checkout_open: false }, {}, "failed"],
  ])("%s", async (_name, extra, userExtra = {}, plansRead = "ok") => {
    mockUser = person("veterinarian", userExtra);
    serve(noPlan(extra), { plansRead });
    await show();
    expect(screen.getByTestId("subscription-own-no-plan-words").textContent).toBe("You don't have a plan of your own.");
    expect(screen.queryByTestId("subscription-provider-plan")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Continue to (monthly|annual) payment/ })).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/coming soon|available soon/i);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("inside the app the store's sheet is still offered: the switch governs the web's Checkout only", async () => {
    mockNative = true;
    mockStoreBilling = true;
    presentStorePaywall.mockResolvedValue({ outcome: "cancelled" });
    mockUser = person("veterinarian");
    serve(noPlan({ checkout_open: false }));
    await show();
    await act(async () => { fireEvent.click(within(screen.getByTestId("subscription-provider-plan")).getByTestId("subscription-provider-plan-store-btn")); });
    expect(presentStorePaywall).toHaveBeenCalledWith("service_provider_premium");
  });
});
