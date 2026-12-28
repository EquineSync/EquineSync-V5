import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";
import { presentStorePaywall, restoreStorePurchases } from "../native/storeBilling";
import { toast } from "sonner";

// 13 Nov 2026 (lead's ruling): anyone who pays through Stripe for a plan on their own account manages it from this
// page, and only that plan. A trainer, provider or rider used to get the Forbidden page here and 403 from the portal.
// The server decides which account each read returns (account.scope); this page words it truthfully.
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

const PLANS = [
  { tier_code: "starter_barn", name: "Starter Barn", monthly_price_cents: 9900, has_monthly: true },
  { tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program", monthly_price_cents: 2900, has_monthly: true },
  { tier_code: "service_provider_premium", name: "Provider", monthly_price_cents: 1900, has_monthly: true },
  { tier_code: "individual_owner", name: "Individual Horse Owner", monthly_price_cents: 1500, has_monthly: true },
];
const stripePlan = (tier, extra = {}) => ({ plan_tier_code: tier, status: "active", billing_provider: "stripe", billing_cycle: "monthly",
  current_period_end: "2026-12-13", ...extra });
const OWN = { scope: "own", in_barn: false, plan_awaiting_payment: null };
// What the server says of an account with a paid Stripe plan in force when every tier this person can press bills
// that account (anyone but a manager): the account is in force, and every tier is refused.
const IN_FORCE = { stripe_plan_in_force: true, plan_in_force_tiers: PLANS.map((plan) => plan.tier_code) };

// What the server answers: `mine` for the caller's default account, `own` for ?scope=own (a manager's own account).
// billingReads "refused": /billing/usage and /billing/plans answer 403, as they do for an account held for review.
const HELD = { response: { status: 403, data: { detail: "Your account is awaiting review. You will be able to use this once it is approved." } } };
function serve({ mine, own = null, billingReads = "ok" }) {
  api.get.mockImplementation((path, config) => {
    if (path === "/billing/plans") return billingReads === "ok" ? Promise.resolve({ data: PLANS }) : Promise.reject(HELD);
    if (path === "/billing/usage") {
      return billingReads === "ok"
        ? Promise.resolve({ data: { plan_tier_code: mine.subscription?.plan_tier_code || "free", usage: {}, limits: {} } })
        : Promise.reject(HELD);
    }
    if (path === "/subscriptions/me") {
      if (config?.params?.scope === "own") return own ? Promise.resolve({ data: own }) : Promise.reject({ response: { status: 500 } });
      return Promise.resolve({ data: mine });
    }
    return Promise.reject(new Error(`unexpected read ${path}`));
  });
}

// The loading state carries the page's test id too, so wait for what only the loaded page draws. The page stops
// loading only after every read has settled, a manager's own-account read included.
const show = async () => {
  render(<MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>);
  await waitFor(() => expect(
    screen.queryByTestId("subscription-status-card") || screen.queryByTestId("subscription-own-no-plan")).toBeInTheDocument());
};
const person = (role, extra = {}) => ({ id: `u-${role}`, role, barn_id: "barn-a", barn_name: "Willow Barn", minor_status: "adult", ...extra });

beforeEach(() => {
  jest.clearAllMocks();
  mockNative = false;
  mockStoreBilling = false;
  api.post.mockResolvedValue({ data: { url: "https://stripe.test/portal" } });
  delete window.location;
  window.location = { origin: "http://localhost", assign: jest.fn() };
});

test.each([
  ["trainer", "trainer_no_lesson", "Trainer - No Lesson Program"],
  ["service_provider", "service_provider_premium", "Provider"],
  ["farrier", "service_provider_premium", "Provider"],
  ["veterinarian", "service_provider_premium", "Provider"],
  ["rider", "individual_owner", "Individual Horse Owner"],
])("a %s with a plan of their own sees it and manages it in Stripe, with no barn usage and no plan grid", async (role, tier, shown) => {
  mockUser = person(role);
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan(tier), account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-plan-tier")).toHaveTextContent(shown);
  expect(screen.getByTestId("subscription-status-pill")).toHaveTextContent("Active");   // a label in words, not colour alone
  expect(screen.queryByTestId("subscription-usage-grid")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-plan-grid")).not.toBeInTheDocument();
  expect(screen.queryByTestId("addon-catalog")).not.toBeInTheDocument();
  expect(screen.queryByText("Why This Matters")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-own-plan-card")).not.toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-manage-stripe-btn")); });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/subscriptions/customer-portal");
  expect(api.post.mock.calls[0][1]).toEqual({ origin_url: "http://localhost" });       // no scope: the server picks their own
  expect(window.location.assign).toHaveBeenCalledWith("https://stripe.test/portal");
  // Only management asks for a second, "own" account.
  expect(api.get.mock.calls.filter(([path]) => path === "/subscriptions/me")).toHaveLength(1);
});

test.each([
  ["in a barn, with no plan of their own", { ...OWN, in_barn: true }, "You don't have a plan of your own. Your access here comes from Willow Barn."],
  ["in no barn, with no plan", OWN, "You don't have a plan of your own."],
])("a trainer %s is told so, with nothing to manage", async (_name, account, words) => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: null, account } });
  await show();
  expect(screen.getByTestId("subscription-own-no-plan-words").textContent).toBe(words);
  expect(screen.queryByTestId("subscription-own-awaiting-payment")).not.toBeInTheDocument();
  for (const absent of ["subscription-manage-stripe-btn", "subscription-status-card", "subscription-usage-grid", "subscription-plan-grid"]) {
    expect(screen.queryByTestId(absent)).not.toBeInTheDocument();
  }
  expect(api.post).not.toHaveBeenCalled();
});

test("with no barn name on record the barn sentence says \"your barn\"", async () => {
  mockUser = person("rider", { barn_name: undefined });
  serve({ mine: { barn_id: "acct_owner_x", subscription: null, account: { ...OWN, in_barn: true } } });
  await show();
  expect(screen.getByTestId("subscription-own-no-plan-words").textContent)
    .toBe("You don't have a plan of your own. Your access here comes from your barn.");
});

test.each([[true], [false]])("a plan chosen at sign-up and not paid for is called not active yet (in a barn: %p)", async (in_barn) => {
  mockUser = person("service_provider");
  serve({ mine: { barn_id: "acct_owner_x", subscription: null,
    account: { scope: "own", in_barn, plan_awaiting_payment: "service_provider_premium" } } });
  await show();
  const card = screen.getByTestId("subscription-own-no-plan");
  expect(screen.getByTestId("subscription-own-awaiting-payment").textContent).toBe("Provider is not active yet");
  expect(card).toHaveTextContent("You chose this plan when you signed up. It has not been paid for, so it is not active.");
  expect(card).not.toHaveTextContent("You don't have a plan of your own");
  expect(screen.queryByTestId("subscription-manage-stripe-btn")).not.toBeInTheDocument();
  // The way to pay for it is on the card (its words and request are tested below, in their own block).
  expect(screen.getByRole("button", { name: "Continue to Monthly Payment" })).toBeInTheDocument();
});

test("a horse owner reading their own account keeps the page they had, with the plan-in-force note where the plan grid was", async () => {
  mockUser = person("horse_owner");
  serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: stripePlan("individual_owner"), account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-manage-stripe-btn")).toBeInTheDocument();
  expect(screen.getByTestId("subscription-usage-grid")).toBeInTheDocument();
  // 14 Nov 2026: with a paid plan in force the grid gives way to the note (a second Checkout would bill both).
  expect(screen.getByTestId("subscription-plan-in-force-note")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-own-no-plan")).not.toBeInTheDocument();
});

test("a manager with a plan of their own sees both, and each Manage button opens its own portal", async () => {
  mockUser = person("barn_manager");
  serve({ mine: { barn_id: "barn-a", subscription: stripePlan("starter_barn"), account: { scope: "barn" } },
    own: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson", { status: "trialing" }), account: { ...OWN, in_barn: true } } });
  await show();
  expect(api.get).toHaveBeenCalledWith("/subscriptions/me", expect.objectContaining({ params: { scope: "own" } }));
  expect(screen.getByTestId("subscription-plan-tier")).toHaveTextContent("Starter Barn");
  expect(screen.getByTestId("subscription-usage-grid")).toBeInTheDocument();
  const own = screen.getByTestId("subscription-own-plan-card");
  expect(screen.getByTestId("subscription-own-plan-tier").textContent).toBe("Trainer - No Lesson Program");
  expect(screen.getByTestId("subscription-own-plan-status")).toHaveTextContent("Free trial");
  expect(own).toHaveTextContent("Separate from the barn's plan above. It bills you, not the barn.");
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-manage-stripe-btn")); });
  expect(api.post.mock.calls[0][1]).toEqual({ origin_url: "http://localhost" });
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-plan-manage-btn")); });
  expect(api.post.mock.calls[1][1]).toEqual({ origin_url: "http://localhost", scope: "own" });
});

test.each([
  ["no plan of their own", { barn_id: "acct_owner_x", subscription: null, account: { ...OWN, in_barn: true } }],
  ["an own-account read that failed", null],
  ["an answer that names no own account (an older server)", { barn_id: "barn-a", subscription: stripePlan("starter_barn") }],
])("a manager with %s sees the barn's page as before and no second card", async (_name, own) => {
  mockUser = person("barn_manager");
  serve({ mine: { ...IN_FORCE, barn_id: "barn-a", subscription: stripePlan("starter_barn"), account: { scope: "barn" } }, own });
  await show();
  expect(screen.getByTestId("subscription-manage-stripe-btn")).toBeInTheDocument();
  // 14 Nov 2026: the barn's plan is in force, so where the plan grid was the page says a second plan cannot be
  // started here. The rest of the barn's page is as before.
  expect(screen.getByTestId("subscription-plan-in-force-note")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-own-plan-card")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-load-error")).not.toBeInTheDocument();
});

test.each([
  ["a plan the App Store sold", stripePlan("trainer_no_lesson", { billing_provider: "apple", manage_through: "the App Store" }), "Managed through the App Store"],
  ["a founder-managed plan", stripePlan("trainer_no_lesson", { billing_provider: "comped" }), null],
  ["a free plan", stripePlan("service_provider_free", { billing_provider: "manual" }), null],
])("a manager's own card offers no Stripe button for %s", async (_name, plan, note) => {
  mockUser = person("barn_manager");
  serve({ mine: { barn_id: "barn-a", subscription: stripePlan("starter_barn"), account: { scope: "barn" } },
    own: { barn_id: "acct_owner_x", subscription: plan, account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-own-plan-card")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-own-plan-manage-btn")).not.toBeInTheDocument();
  if (note) expect(screen.getByTestId("subscription-own-plan-store-note")).toHaveTextContent(note);
});

test.each([
  ["a minor rider", { minor_status: "minor_13_to_17" }],
  ["a rider with no age on record", { minor_status: undefined }],
  ["a rider whose status is unknown", { minor_status: "unknown" }],
  ["a minor trainer", { role: "trainer", minor_status: "under_13" }],
])("%s gets no billing card and nothing is read", (_name, extra) => {
  mockUser = person("rider", extra);
  render(<MemoryRouter><SubscriptionBilling /></MemoryRouter>);
  expect(screen.getByRole("status")).toHaveTextContent("Billing is not available on this account.");
  expect(screen.queryByTestId("subscription-billing-page")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});

test("inside the app a web-bought own plan shows the outside-the-app note, not a Stripe button", async () => {
  mockNative = true;
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson"), account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-native-portal-note")).toHaveTextContent("Managed outside the app");
  expect(screen.queryByTestId("subscription-manage-stripe-btn")).not.toBeInTheDocument();
});

test.each(["trainer", "service_provider", "rider"])("when a %s's own account cannot be read, only the error shows", async (role) => {
  mockUser = person(role);
  api.get.mockRejectedValue({ response: { status: 503, data: { detail: "Service unavailable" } } });
  render(<MemoryRouter><SubscriptionBilling /></MemoryRouter>);
  expect(await screen.findByTestId("subscription-load-error")).toHaveTextContent("Service unavailable");
  for (const absent of ["subscription-status-card", "subscription-usage-grid", "subscription-plan-grid", "subscription-own-no-plan",
    "subscription-manage-stripe-btn"]) {
    expect(screen.queryByTestId(absent)).not.toBeInTheDocument();
  }
  expect(screen.queryByText("Why This Matters")).not.toBeInTheDocument();
});

// Inside the app a plan bought in the store may not have reached the server yet: restore stays reachable there.
test("on the web the no-plan card has no Restore Purchases", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: null, account: { ...OWN, in_barn: true } } });
  await show();
  expect(screen.queryByTestId("subscription-store-restore-btn")).not.toBeInTheDocument();
});

test("inside the app Restore Purchases on the no-plan card runs the store restore and reloads", async () => {
  mockNative = true;
  mockUser = person("trainer");
  restoreStorePurchases.mockResolvedValue({ restored: false });
  serve({ mine: { barn_id: "acct_owner_x", subscription: null, account: { ...OWN, in_barn: true } } });
  await show();
  const reads = api.get.mock.calls.length;
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-store-restore-btn")); });
  expect(restoreStorePurchases).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(reads));
  expect(screen.getByTestId("subscription-own-no-plan")).toBeInTheDocument();
});

test("Refresh on the error view reads again and shows the plan once it loads", async () => {
  mockUser = person("trainer");
  api.get.mockRejectedValue({ response: { status: 503, data: { detail: "Service unavailable" } } });
  render(<MemoryRouter><SubscriptionBilling /></MemoryRouter>);
  await screen.findByTestId("subscription-load-error");
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson"), account: OWN } });
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-refresh-btn")); });
  expect(await screen.findByTestId("subscription-manage-stripe-btn")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-load-error")).not.toBeInTheDocument();
});

test("the no-plan view has Refresh too", async () => {
  mockUser = person("rider");
  serve({ mine: { barn_id: "acct_owner_x", subscription: null, account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-refresh-btn")).toBeInTheDocument();
});

// Lead's review, 13 Nov 2026.
test("a barn owner whose barn is their own workspace sees one plan card, not the same plan twice", async () => {
  mockUser = person("barn_owner", { barn_id: "acct_owner_x" });
  const plan = stripePlan("starter_barn");
  serve({ mine: { barn_id: "acct_owner_x", subscription: plan, account: { scope: "barn" } },
    own: { barn_id: "acct_owner_x", subscription: plan, account: OWN } });       // both reads return the same account
  await show();
  expect(api.get).toHaveBeenCalledWith("/subscriptions/me", expect.objectContaining({ params: { scope: "own" } }));
  expect(screen.getByTestId("subscription-plan-tier")).toHaveTextContent("Starter Barn");
  expect(screen.queryByTestId("subscription-own-plan-card")).not.toBeInTheDocument();
  expect(screen.queryByText(/It bills you, not the barn/)).not.toBeInTheDocument();
});

test.each([
  ["a billing account that needs review", { code: "billing_customer_shared", message: "This billing account needs a review before it can be managed online. Contact EquineSync support." },
    "This billing account needs a review before it can be managed online. Contact EquineSync support."],
  ["a plan the store manages", { code: "subscription_source_conflict", message: "This subscription is managed through the App Store." },
    "This subscription is managed through the App Store."],
  ["a refusal in plain words", "Owner / Barn Manager access required", "Owner / Barn Manager access required"],
  ["a refusal with no words", { code: "something_new" }, "Could not open the Stripe portal."],
])("the portal's refusal (%s) is shown in words, never as an object", async (_name, detail, words) => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson"), account: OWN } });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail } } });
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-manage-stripe-btn")); });
  expect(toast.error).toHaveBeenCalledTimes(1);
  expect(toast.error).toHaveBeenCalledWith(words);
  expect(window.location.assign).not.toHaveBeenCalled();
});

// Founder, 12 Nov 2026: cancelling must work. An account held for review may read /subscriptions but not /billing.
test.each(["trainer", "service_provider"])("a held %s whose usage and plan reads are refused still sees their plan and Manage in Stripe", async (role) => {
  mockUser = person(role);
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson"), account: OWN }, billingReads: "refused" });
  await show();
  expect(screen.getByTestId("subscription-plan-tier").textContent).toBe("Your plan");      // the plan list was refused: no name, and never the code
  expect(screen.queryByTestId("subscription-load-error")).not.toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-manage-stripe-btn")); });
  expect(api.post).toHaveBeenCalledWith("/subscriptions/customer-portal", { origin_url: "http://localhost" }, expect.anything());
});

test("a held provider with no plan still gets the no-plan card, without the plan's name when plans cannot be read", async () => {
  mockUser = person("service_provider");
  serve({ mine: { barn_id: "acct_owner_x", subscription: null, account: { ...OWN, plan_awaiting_payment: "service_provider_premium" } },
    billingReads: "refused" });
  await show();
  expect(screen.getByTestId("subscription-own-awaiting-payment").textContent).toBe("Your plan is not active yet");
});

// CodeRabbit, 13 Nov 2026: the plan read decides the page for everyone. A failed usage or plan-list read is said, and
// its section is left out, but it never takes the plan or Manage in Stripe away.
test.each(["barn_manager", "horse_owner"])("for a %s a refused usage and plan-list read is said, and the plan and Manage in Stripe stay", async (role) => {
  mockUser = person(role);
  serve({ mine: { barn_id: "barn-a", subscription: stripePlan("starter_barn"), account: role === "horse_owner" ? OWN : { scope: "barn" } },
    billingReads: "refused" });
  await show();
  expect(screen.getByTestId("subscription-load-error")).toHaveTextContent("Your account is awaiting review");
  expect(screen.getByTestId("subscription-plan-tier").textContent).toBe("Your plan");
  expect(screen.getByTestId("subscription-manage-stripe-btn")).toBeInTheDocument();
  // No meter shows a zero that was never counted, and there is no empty plan grid.
  expect(screen.queryByTestId("subscription-usage-grid")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-plan-grid")).not.toBeInTheDocument();
});

test("a manager whose usage read is refused still gets their own plan read and its card", async () => {
  mockUser = person("barn_manager");
  serve({ mine: { barn_id: "barn-a", subscription: stripePlan("starter_barn"), account: { scope: "barn" } },
    own: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson"), account: OWN }, billingReads: "refused" });
  await show();
  expect(api.get).toHaveBeenCalledWith("/subscriptions/me", expect.objectContaining({ params: { scope: "own" } }));
  expect(screen.getByTestId("subscription-own-plan-card")).toBeInTheDocument();
  // The plan list was refused, so the card has no name to show: it says so, and never the plan's code (R-1c).
  expect(screen.getByTestId("subscription-own-plan-tier").textContent).toBe("Your plan");
  await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-plan-manage-btn")); });
  expect(api.post.mock.calls[0][1]).toEqual({ origin_url: "http://localhost", scope: "own" });
});

test("when the plan itself cannot be read, a manager sees the error and nothing is offered", async () => {
  mockUser = person("barn_manager");
  api.get.mockImplementation((path) => (path === "/subscriptions/me"
    ? Promise.reject({ response: { status: 503, data: { detail: "Service unavailable" } } })
    : Promise.resolve({ data: path === "/billing/plans" ? PLANS : { plan_tier_code: "free", usage: {}, limits: {} } })));
  render(<MemoryRouter><SubscriptionBilling /></MemoryRouter>);
  expect(await screen.findByTestId("subscription-load-error")).toHaveTextContent("Service unavailable");
  expect(screen.queryByTestId("subscription-manage-stripe-btn")).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([, config]) => config?.params?.scope === "own")).toHaveLength(0);
  // Nothing was read about the plan, so the page does not call it Free (R-1c).
  expect(screen.getByTestId("subscription-plan-tier").textContent).toBe("Your plan");
  expect(screen.queryByTestId("subscription-status-pill")).toBeNull();
});

test("when the plan itself cannot be read, nothing unread is shown as if it had been read", async () => {
  // The lead's review of R-1c (17 Nov 2026). With the account's billing not read, the page showed usage meters at
  // zero, an empty "Change Plan" section, and "Available after your first subscription checkout.": three statements
  // about an account it knew nothing of. It shows the error, and none of them.
  mockUser = person("barn_manager");
  api.get.mockImplementation((path) => (path === "/subscriptions/me"
    ? Promise.reject({ response: { status: 503, data: { detail: "Service unavailable" } } })
    : Promise.resolve({ data: path === "/billing/plans" ? PLANS : { plan_tier_code: "free", usage: {}, limits: {} } })));
  render(<MemoryRouter><SubscriptionBilling /></MemoryRouter>);
  expect(await screen.findByTestId("subscription-load-error")).toHaveTextContent("Service unavailable");
  expect(screen.queryByTestId("subscription-usage-grid")).toBeNull();
  expect(screen.queryByTestId("subscription-plan-grid")).toBeNull();
  expect(screen.queryByText(/change plan/i)).toBeNull();
  expect(screen.queryByText("Available after your first subscription checkout.")).toBeNull();
});

test("behind the paywall, a manager whose plan cannot be read is not told No plan yet", async () => {
  // Nothing was read, so nothing is said of the account: not "Free" (above) and not "No plan yet" either. This is
  // the test that fails if the page stops requiring the read (independent review of 41ccb03a).
  mockUser = { ...person("barn_manager"), payment_required: true, barn_plan_required: true };
  api.get.mockImplementation((path) => (path === "/subscriptions/me"
    ? Promise.reject({ response: { status: 503, data: { detail: "Service unavailable" } } })
    : Promise.resolve({ data: path === "/billing/plans" ? PLANS : { plan_tier_code: "free", usage: {}, limits: {} } })));
  render(<MemoryRouter><SubscriptionBilling /></MemoryRouter>);
  expect(await screen.findByTestId("subscription-load-error")).toHaveTextContent("Service unavailable");
  expect(screen.getByTestId("subscription-plan-tier").textContent).toBe("Your plan");
});

test("with everything read, a manager sees usage and the plan grid and no error", async () => {
  mockUser = person("barn_manager");
  serve({ mine: { ...IN_FORCE, barn_id: "barn-a", subscription: stripePlan("starter_barn"), account: { scope: "barn" } } });
  await show();
  expect(screen.getByTestId("subscription-usage-grid")).toBeInTheDocument();
  expect(screen.getByTestId("subscription-plan-in-force-note")).toBeInTheDocument();   // a plan in force: no grid
  expect(screen.queryByTestId("subscription-load-error")).not.toBeInTheDocument();
});

test("the Resume card on a person's own plan offers only what is there: no change of plan", async () => {
  mockUser = person("trainer");
  // A plan that resumes by Checkout (an unpaid one). A past-due plan's card is the test further down.
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson", { status: "unpaid" }), account: OWN } });
  await show();
  const card = screen.getByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("Pick a cycle to restart the same plan.");
  expect(card).not.toHaveTextContent("change plans");
});

test("the Resume card on a barn's plan keeps its words", async () => {
  mockUser = person("barn_manager");
  serve({ mine: { barn_id: "barn-a", subscription: stripePlan("starter_barn", { status: "unpaid" }), account: { scope: "barn" } } });
  await show();
  expect(screen.getByTestId("subscription-resume-card")).toHaveTextContent("or change plans anytime.");
  expect(screen.getByTestId("subscription-plan-grid")).toBeInTheDocument();          // "below" is there to pick from
});

test("when the plan list cannot be read, the Resume card says so and does not claim billing setup is pending", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson", { status: "unpaid" }), account: OWN },
    billingReads: "refused" });
  await show();
  const card = screen.getByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("The options to restart it could not be loaded. Refresh to try again.");
  expect(card).not.toHaveTextContent("Pick a cycle");
  expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-resume-trainer_no_lesson-monthly")).not.toBeInTheDocument();
  expect(screen.getByTestId("subscription-manage-stripe-btn")).toBeInTheDocument();     // the plan can still be managed
});

test.each(["canceled", "unpaid", "incomplete_expired"])("with the plan list read, a person's own %s plan offers its cycles", async (status) => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson", { status }), account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-resume-card")).not.toHaveTextContent("could not be loaded");
  expect(screen.getByTestId("subscription-resume-trainer_no_lesson-monthly")).toBeEnabled();
  expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
});

test("an expired checkout on a person's own account offers a new checkout for the same plan, and no other plan", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson", { status: "incomplete_expired" }), account: OWN } });
  await show();
  const card = screen.getByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("Your Checkout Expired");
  expect(card).toHaveTextContent("Pick a cycle to start a new checkout for the same plan.");
  expect(card.textContent).not.toMatch(/another plan|resume|membership/i);
});

test("when the plan list cannot be read, an expired checkout's card says the options could not be loaded", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson", { status: "incomplete_expired" }), account: OWN },
    billingReads: "refused" });
  await show();
  const card = screen.getByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("The options to start a new checkout could not be loaded. Refresh to try again.");
  expect(card.textContent).not.toMatch(/Pick a cycle|restart it/);
});

// Independent review, 14 Nov 2026. Past due is still in force, and checkout now refuses a second plan beside a plan in
// force. This card offered "Resume" Checkout buttons for it all the same: every press was refused, under words that
// said to pick a cycle. (Until this change the test above pinned that button, for past due.)
test("a past-due Stripe plan is sent to its payment method, with no Checkout button that would be refused", async () => {
  mockUser = person("trainer");
  serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: stripePlan("trainer_no_lesson", { status: "past_due" }), account: OWN } });
  await show();
  const card = screen.getByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("Your subscription payment is past due.");
  expect(screen.getByTestId("subscription-resume-words").textContent).toBe(
    "Your Trainer - No Lesson Program plan is Payment past due. Update your payment method in Manage in Stripe on this page. "
    + "A new checkout cannot be started while this plan is in force.");
  expect(screen.queryByTestId("subscription-resume-trainer_no_lesson-monthly")).not.toBeInTheDocument();
  expect(card).not.toHaveTextContent(/pick a cycle|change plans/i);
  expect(screen.getByTestId("subscription-manage-stripe-btn")).toBeInTheDocument();
  expect(screen.queryByTestId("subscription-plan-grid")).not.toBeInTheDocument();
});

// Lead, 13 Nov 2026 (founder item 21m): a plan chosen at sign-up and never paid for said "not active yet" and offered
// no way to pay. It now has one, and what the button's Checkout does today is said beside it.
describe("a plan chosen at sign-up and never paid for", () => {
  const awaiting = (tier, trialDays, extra = {}) => ({ barn_id: "acct_owner_x", subscription: null,
    account: { ...OWN, plan_awaiting_payment: tier, awaiting_trial_days: trialDays }, ...extra });

  test("with a trial: the button opens Checkout for that plan, and the words say today is free", async () => {
    mockUser = person("trainer");
    api.post.mockResolvedValue({ data: { url: "https://stripe.test/checkout" } });
    serve({ mine: awaiting("trainer_no_lesson", 14) });
    await show();
    expect(screen.getByTestId("subscription-own-awaiting-payment")).toHaveTextContent("Trainer - No Lesson Program is not active yet");
    expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent)
      .toBe("14-day free trial, then $29 / mo. You are not charged today.");
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue to Monthly Payment" })); });
    expect(api.post).toHaveBeenCalledTimes(1);
    // The button sends the trial its words stated, so checkout can refuse if that is no longer so.
    expect(api.post).toHaveBeenCalledWith("/subscriptions/checkout",
      { plan_tier_code: "trainer_no_lesson", billing_cycle: "monthly", origin_url: "http://localhost", expected_trial_days: 14 }, expect.anything());
    await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://stripe.test/checkout"));
  });

  // Lead, 14 Nov 2026. The words are true when the page loads. With Billing open in two tabs, a trial Checkout
  // completed in one leaves the other saying "You are not charged today" over a button that would charge today.
  test.each(["checkout_terms_changed", "plan_already_in_force", "checkout_plan_just_confirmed"])(
    "a button whose words are out of date is refused (%s), and the page reads again", async (code) => {
    mockUser = person("trainer");
    serve({ mine: awaiting("trainer_no_lesson", 14) });
    await show();
    const reads = () => api.get.mock.calls.filter(([path, config]) => path === "/subscriptions/me" && !config?.params?.scope).length;
    const before = reads();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code,
      message: "What you pay today for this plan has changed since this page loaded. The page now shows what applies. Check it and press again." } } } });
    serve({ mine: awaiting("trainer_no_lesson", 0) });               // what the server says now
    await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-pay-btn-monthly")); });
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("has changed since this page loaded"));
    expect(window.location.assign).not.toHaveBeenCalled();
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
    await waitFor(() => expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent)
      .toBe("You are charged $29 today, then $29 / mo."));
  });

  test("a refusal that says nothing about the page being out of date does not read it again", async () => {
    mockUser = person("trainer");
    serve({ mine: awaiting("trainer_no_lesson", 14) });
    await show();
    const reads = () => api.get.mock.calls.filter(([path, config]) => path === "/subscriptions/me" && !config?.params?.scope).length;
    const before = reads();
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "checkout_being_confirmed", message: "Your checkout is being confirmed." } } } });
    await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-pay-btn-monthly")); });
    expect(toast.error).toHaveBeenCalledWith("Your checkout is being confirmed.");
    expect(reads()).toBe(before);
  });

  test.each([[0, { expected_trial_days: 0 }], [null, {}], [undefined, {}]])(
    "the trial the button sends is the one it was told (%p), and nothing when it was told none", async (told, sent) => {
      mockUser = person("trainer");
      api.post.mockResolvedValue({ data: { url: "https://stripe.test/checkout" } });
      serve({ mine: awaiting("trainer_no_lesson", told) });
      await show();
      await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-pay-btn-monthly")); });
      expect(api.post).toHaveBeenCalledWith("/subscriptions/checkout",
        { plan_tier_code: "trainer_no_lesson", billing_cycle: "monthly", origin_url: "http://localhost", ...sent }, expect.anything());
    });

  test("with no trial: the words say today is charged, and promise no free days", async () => {
    mockUser = person("service_provider");
    serve({ mine: awaiting("service_provider_premium", 0) });
    await show();
    const words = screen.getByTestId("subscription-own-pay-words-monthly").textContent;
    expect(words).toBe("You are charged $19 today, then $19 / mo.");
    expect(words).not.toMatch(/free|trial/i);
  });

  test("with no tax at checkout the words say nothing about tax", async () => {
    mockUser = person("service_provider");
    serve({ mine: awaiting("service_provider_premium", 0) });
    await show();
    expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent).not.toMatch(/tax/i);
  });

  test.each([[0, "You are charged $19 today, then $19 / mo. Any tax is added at checkout."],
    [14, "14-day free trial, then $19 / mo. You are not charged today. Any tax is added at checkout."]])(
    "with tax at checkout and a trial of %p days the words are: %s", async (days, words) => {
      mockUser = person("service_provider");
      const mine = awaiting("service_provider_premium", days);
      mine.account.awaiting_tax_at_checkout = true;
      serve({ mine });
      await show();
      expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent).toBe(words);
    });

  test("when the trial could not be worked out, nothing is promised either way", async () => {
    mockUser = person("service_provider");
    serve({ mine: awaiting("service_provider_premium", null) });
    await show();
    expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent)
      .toBe("Checkout shows what you pay today before you confirm.");
  });

  test("a plan sold on two cycles gets a button for each, with its own price", async () => {
    mockUser = person("trainer");
    api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans"
      ? [{ tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program", monthly_price_cents: 2900, annual_price_cents: 29000, has_monthly: true, has_annual: true }]
      : path === "/subscriptions/me" ? awaiting("trainer_no_lesson", 14) : { plan_tier_code: "free", usage: {}, limits: {} } }));
    await show();
    expect(screen.getByTestId("subscription-own-pay-words-annual").textContent)
      .toBe("14-day free trial, then $290 / yr. You are not charged today.");
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue to Annual Payment" })); });
    expect(api.post.mock.calls[0][1]).toMatchObject({ plan_tier_code: "trainer_no_lesson", billing_cycle: "annual" });
  });

  // Changed with the lead's review of 13 Nov 2026. This test used to stand for an account held for review, which is
  // refused /billing/plans; such an account is now offered no button at all (the tests below). What it pins now is
  // the plan list failing to load for someone who may pay.
  test("with the plan list unread there is still a way to pay, and no price is made up", async () => {
    mockUser = person("service_provider");
    serve({ mine: awaiting("service_provider_premium", 14), billingReads: "refused" });
    await show();
    expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent).toBe("14-day free trial. You are not charged today.");
    await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-pay-btn-monthly")); });
    expect(api.post.mock.calls[0][1]).toMatchObject({ plan_tier_code: "service_provider_premium", billing_cycle: "monthly" });
  });

  test("with the plan list unread and no trial, the words say today is charged and name no amount", async () => {
    mockUser = person("service_provider");
    serve({ mine: awaiting("service_provider_premium", 0), billingReads: "refused" });
    await show();
    expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent).toBe("You are charged today.");
  });

  test("when the server says nothing about a trial at all, nothing is promised either way", async () => {
    mockUser = person("service_provider");
    const mine = awaiting("service_provider_premium", 14);
    delete mine.account.awaiting_trial_days;          // absent, not null: an older server, or a field renamed
    serve({ mine });
    await show();
    expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent)
      .toBe("Checkout shows what you pay today before you confirm.");
  });

  // Lead, 13 Nov 2026: an account awaiting review, or rejected, reaches this page and nothing of the product. Checkout
  // refuses it, so the page offers no button: a trial would run and a card be charged for a product it cannot open.
  test.each([["on the web", false], ["inside the app", true]])(
    "an account awaiting review is offered no pay button %s, and is told when it can pay", async (_where, native) => {
      mockNative = native;
      mockStoreBilling = native;
      mockUser = person("service_provider");
      const mine = awaiting("service_provider_premium", 14);
      mine.account.awaiting_review = true;
      serve({ mine, billingReads: "refused" });
      await show();
      expect(screen.getByTestId("subscription-own-awaiting-payment")).toBeInTheDocument();
      expect(screen.getByTestId("subscription-own-pay-after-review").textContent)
        .toBe("You can pay for this plan once your account has been approved.");
      expect(screen.queryByTestId("subscription-own-pay")).not.toBeInTheDocument();
      expect(screen.queryByTestId("subscription-own-pay-btn-monthly")).not.toBeInTheDocument();
      expect(screen.queryByTestId("subscription-own-pay-store-btn")).not.toBeInTheDocument();
      expect(screen.getByTestId("subscription-own-no-plan").textContent).not.toMatch(/free trial|charged/i);
      expect(api.post).not.toHaveBeenCalled();
    });

  test("on the web a second press while Checkout is opening starts nothing, on either cycle's button", async () => {
    mockUser = person("trainer");
    api.post.mockReturnValue(new Promise(() => {}));        // the first request is still in flight
    api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans"
      ? [{ tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program", monthly_price_cents: 2900, annual_price_cents: 29000, has_monthly: true, has_annual: true }]
      : path === "/subscriptions/me" ? awaiting("trainer_no_lesson", 14) : { plan_tier_code: "free", usage: {}, limits: {} } }));
    await show();
    await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-pay-btn-monthly")); });
    expect(screen.getByTestId("subscription-own-pay-btn-monthly")).toBeDisabled();
    expect(screen.getByTestId("subscription-own-pay-btn-annual")).toBeDisabled();
    fireEvent.click(screen.getByTestId("subscription-own-pay-btn-annual"));
    fireEvent.click(screen.getByTestId("subscription-own-pay-btn-monthly"));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a plan that cannot be bought online yet has no button that would fail, and says who to ask", async () => {
    mockUser = person("trainer");
    api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans"
      ? [{ tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program", monthly_price_cents: 2900, has_monthly: false }]
      : path === "/subscriptions/me" ? awaiting("trainer_no_lesson", 14) : { plan_tier_code: "free", usage: {}, limits: {} } }));
    await show();
    expect(screen.getByTestId("subscription-own-pay-unavailable")).toHaveTextContent("Contact EquineSync support");
    expect(screen.queryByTestId("subscription-own-pay")).not.toBeInTheDocument();
  });

  test("a refused Checkout says why and leaves the button usable", async () => {
    mockUser = person("trainer");
    api.post.mockRejectedValue({ response: { status: 503, data: { detail: "Billing is not open yet." } } });
    serve({ mine: awaiting("trainer_no_lesson", 14) });
    await show();
    await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-pay-btn-monthly")); });
    expect(toast.error).toHaveBeenCalledWith("Billing is not open yet.");
    expect(screen.getByTestId("subscription-own-pay-btn-monthly")).not.toBeDisabled();
    expect(window.location.assign).not.toHaveBeenCalled();
  });

  test("inside the app the button opens the store's sheet, never a web checkout, and claims no price or trial", async () => {
    mockNative = true;
    mockStoreBilling = true;
    mockUser = person("trainer");
    presentStorePaywall.mockResolvedValue({ outcome: "cancelled" });
    serve({ mine: awaiting("trainer_no_lesson", 14) });
    await show();
    const card = screen.getByTestId("subscription-own-no-plan");
    expect(card.textContent).not.toMatch(/\$|free trial|charged/i);
    expect(screen.queryByTestId("subscription-own-pay")).not.toBeInTheDocument();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Choose Trainer - No Lesson Program" })); });
    expect(presentStorePaywall).toHaveBeenCalledWith("trainer_no_lesson");
    expect(api.post).not.toHaveBeenCalled();
    expect(window.location.assign).not.toHaveBeenCalled();
  });

  test("inside the app a purchase and a restore cannot run at the same time", async () => {
    mockNative = true;
    mockStoreBilling = true;
    mockUser = person("trainer");
    let closeSheet;
    presentStorePaywall.mockReturnValue(new Promise((resolve) => { closeSheet = resolve; }));
    serve({ mine: awaiting("trainer_no_lesson", 14) });
    await show();
    await act(async () => { fireEvent.click(screen.getByTestId("subscription-own-pay-store-btn")); });
    // The store's sheet is open: neither control can start a second operation.
    expect(screen.getByTestId("subscription-own-pay-store-btn")).toBeDisabled();
    expect(screen.getByTestId("subscription-store-restore-btn")).toBeDisabled();
    fireEvent.click(screen.getByTestId("subscription-store-restore-btn"));
    expect(restoreStorePurchases).not.toHaveBeenCalled();
    await act(async () => { closeSheet({ outcome: "cancelled" }); });
    expect(screen.getByTestId("subscription-own-pay-store-btn")).not.toBeDisabled();
    expect(screen.getByTestId("subscription-store-restore-btn")).not.toBeDisabled();
    expect(presentStorePaywall).toHaveBeenCalledTimes(1);
  });

  test("someone with no plan and nothing chosen is offered no payment", async () => {
    mockUser = person("trainer");
    serve({ mine: { barn_id: "acct_owner_x", subscription: null, account: { ...OWN, in_barn: true } } });
    await show();
    expect(screen.queryByTestId("subscription-own-pay")).not.toBeInTheDocument();
    expect(screen.queryByTestId("subscription-own-pay-store-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("subscription-own-pay-unavailable")).not.toBeInTheDocument();
  });
});


// Lead, 14 Nov 2026. "Change Plan" opened a second Stripe Checkout beside a plan in force, and both billed. Until the
// founder decides how a change of plan works, the page offers no Checkout button there, and says what can be done.
describe("a paid Stripe plan in force", () => {
  test.each(["active", "trialing", "past_due"])("with a %s plan there is no plan grid, and the note says what can be done", async (status) => {
    mockUser = person("horse_owner");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: stripePlan("individual_owner", { status }), account: OWN } });
    await show();
    expect(screen.queryByTestId("subscription-plan-grid")).not.toBeInTheDocument();
    expect(screen.queryByTestId("plan-cta-trainer_no_lesson")).not.toBeInTheDocument();
    expect(screen.getByTestId("subscription-plan-in-force-note").textContent).toBe(
      "This account already has a plan, so a second one cannot be started here. To cancel it, use Manage in Stripe on the My Membership page. "
      + "If that button is not shown, or to change to a different plan, contact support@equine-sync.com.");
  });

  test("a plan set to end at the period's end is still in force: no grid", async () => {
    mockUser = person("horse_owner");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: stripePlan("individual_owner", { cancel_at_period_end: true }), account: OWN } });
    await show();
    expect(screen.queryByTestId("subscription-plan-grid")).not.toBeInTheDocument();
    expect(screen.getByTestId("subscription-plan-in-force-note")).toBeInTheDocument();
  });

  // Independent review, 15 Nov 2026. The page judged "in force" from the status of the row the account points at; the
  // server reads every row on the account. With the pointed row ended and another row in force, the Resume buttons
  // showed and every press was refused. Now the server says whether a plan is in force, and the page has no rule.
  test("the server's answer decides: an ended plan shown while another plan is in force offers no Checkout at all", async () => {
    mockUser = person("trainer");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x",
      subscription: stripePlan("trainer_no_lesson", { status: "canceled" }), account: OWN } });
    await show();
    expect(screen.queryByTestId("subscription-resume-card")).not.toBeInTheDocument();
    expect(screen.queryByTestId("subscription-resume-trainer_no_lesson-monthly")).not.toBeInTheDocument();
    expect(screen.queryByTestId("subscription-plan-grid")).not.toBeInTheDocument();
    expect(screen.getByTestId("subscription-plan-in-force-note")).toBeInTheDocument();
    expect(screen.getByTestId("subscription-manage-stripe-btn")).toBeInTheDocument();    // the button the note names
  });

  test.each([false, undefined])("a row that reads active is not in force unless the server says so (%s): the grid stays", async (answer) => {
    mockUser = person("horse_owner");
    serve({ mine: { stripe_plan_in_force: answer, barn_id: "acct_owner_x", subscription: stripePlan("individual_owner"), account: OWN } });
    await show();
    expect(screen.getByTestId("subscription-plan-grid")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-plan-in-force-note")).not.toBeInTheDocument();
  });

  // Independent review of the fix, 15 Nov 2026. A manager's grid sells barn plans (billed to the barn) and their own
  // plans (billed to their own account). The server says which tiers a press would be refused for; the grid leaves
  // out exactly those.
  test("a manager whose barn has a plan in force is still offered their own plans, and not a second barn plan", async () => {
    mockUser = person("barn_manager");
    serve({ mine: { stripe_plan_in_force: true, plan_in_force_tiers: ["starter_barn"], barn_id: "barn-a",
      subscription: stripePlan("starter_barn"), account: { scope: "barn" } } });
    await show();
    expect(screen.getByTestId("subscription-plan-grid")).toBeInTheDocument();
    expect(screen.getByTestId("plan-card-trainer_no_lesson")).toBeInTheDocument();
    expect(screen.queryByTestId("plan-card-starter_barn")).not.toBeInTheDocument();
    expect(screen.getAllByTestId("subscription-plan-in-force-note")).toHaveLength(1);   // the barn's plan: said once
  });

  test("a manager whose own plan is in force is offered the barn's plans, and none of their own", async () => {
    mockUser = person("barn_manager");
    serve({ mine: { stripe_plan_in_force: false, plan_in_force_tiers: ["trainer_no_lesson", "service_provider_premium", "individual_owner"],
      barn_id: "barn-a", subscription: null, account: { scope: "barn" } } });
    await show();
    expect(screen.getByTestId("plan-card-starter_barn")).toBeInTheDocument();
    expect(screen.queryByTestId("plan-card-trainer_no_lesson")).not.toBeInTheDocument();
    expect(screen.queryByTestId("plan-card-individual_owner")).not.toBeInTheDocument();
    // The sentence is about the account shown (the barn), which has no plan: it is not said.
    expect(screen.queryByTestId("subscription-plan-in-force-note")).not.toBeInTheDocument();
  });

  // A person reading only their own account, whose account has lost its pointer to a plan that is in force and
  // billed, was told "You don't have a plan of your own".
  test("a person whose account lost its pointer to a plan in force is not told they have no plan", async () => {
    mockUser = person("trainer");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: null, account: OWN } });
    render(<MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>);
    const card = await screen.findByTestId("subscription-own-plan-in-force");
    expect(within(card).getByTestId("subscription-plan-in-force-note")).toHaveTextContent("This account already has a plan");
    expect(screen.queryByTestId("subscription-own-no-plan")).not.toBeInTheDocument();
    expect(screen.queryByText(/You don't have a plan of your own/)).not.toBeInTheDocument();
  });

  // Third review, 15 Nov 2026. The real catalog also lists plans a Checkout does not sell (sold by contact, or the
  // free provider plan). No plan in force refuses those, so with every Checkout plan refused they were all that was
  // left, and the grid showed again over "Choosing a plan starts a Stripe Checkout".
  test("with every plan a Checkout sells refused, plans sold only by contact do not bring the grid back", async () => {
    mockUser = person("horse_owner");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: stripePlan("individual_owner"), account: OWN } });
    const served = api.get.getMockImplementation();
    api.get.mockImplementation((path, config) => (path === "/billing/plans"
      ? Promise.resolve({ data: [...PLANS, { tier_code: "enterprise", name: "Enterprise" }, { tier_code: "service_provider_free", name: "Provider invited access" }] })
      : served(path, config)));
    await show();
    expect(screen.queryByTestId("subscription-plan-grid")).not.toBeInTheDocument();
    expect(screen.queryByTestId("plan-card-enterprise")).not.toBeInTheDocument();
    expect(screen.getAllByTestId("subscription-plan-in-force-note")).toHaveLength(1);
  });

  // CodeRabbit, 15 Nov 2026. Inside the native app the plan section sells through the device's store. A Stripe plan in
  // force is a web-bought plan even when the account has lost its pointer to it: no store purchase is offered beside it.
  test("inside the native app a web plan in force the account no longer points at gets the app's note, not a store plan grid", async () => {
    mockNative = true;
    mockStoreBilling = true;
    mockUser = person("horse_owner");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: null, account: OWN } });
    await show();
    expect(screen.queryByTestId("subscription-store-plan-grid")).not.toBeInTheDocument();
    expect(screen.getByTestId("subscription-native-plan-note")).toHaveTextContent("Managed outside the app");
  });

  test("inside the native app a manager whose own plan is in force is offered only the barn's plans from the store", async () => {
    mockNative = true;
    mockStoreBilling = true;
    mockUser = person("barn_manager");
    serve({ mine: { stripe_plan_in_force: false, plan_in_force_tiers: ["trainer_no_lesson", "service_provider_premium", "individual_owner"],
      barn_id: "barn-a", subscription: null, account: { scope: "barn" } } });
    await show();
    expect(within(screen.getByTestId("subscription-store-plan-grid")).getByTestId("plan-card-starter_barn")).toBeInTheDocument();
    expect(screen.queryByTestId("plan-card-trainer_no_lesson")).not.toBeInTheDocument();
  });

  test("the support address in the note is a link", async () => {
    mockUser = person("horse_owner");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x", subscription: stripePlan("individual_owner"), account: OWN } });
    await show();
    const link = within(screen.getByTestId("subscription-plan-in-force-note")).getByRole("link", { name: "support@equine-sync.com" });
    expect(link).toHaveAttribute("href", "mailto:support@equine-sync.com");
  });

  // Inside the native app a web-bought plan has no Manage in Stripe button (the app's own note stands in its place),
  // so the past-due card must not send the person to one.
  test("inside the native app the past-due card names no button the app does not show", async () => {
    mockNative = true;
    mockUser = person("trainer");
    serve({ mine: { ...IN_FORCE, barn_id: "acct_owner_x",
      subscription: stripePlan("trainer_no_lesson", { status: "past_due" }), account: OWN } });
    await show();
    expect(screen.queryByTestId("subscription-manage-stripe-btn")).not.toBeInTheDocument();
    expect(screen.getByTestId("subscription-resume-card")).toHaveTextContent("Your subscription payment is past due.");
    expect(screen.getByTestId("subscription-resume-words").textContent).toBe(
      "Your Trainer - No Lesson Program plan is Payment past due. A new checkout cannot be started while this plan is in force.");
    expect(screen.queryByTestId("subscription-resume-trainer_no_lesson-monthly")).not.toBeInTheDocument();
  });

  test.each([
    ["an ended plan", stripePlan("individual_owner", { status: "canceled" })],
    ["a comped plan", stripePlan("individual_owner", { billing_provider: "comped" })],
  ])("%s is not a plan in force here: the grid stays", async (_name, subscription) => {
    mockUser = person("horse_owner");
    serve({ mine: { barn_id: "acct_owner_x", subscription, account: OWN } });
    await show();
    expect(screen.queryByTestId("subscription-plan-in-force-note")).not.toBeInTheDocument();
  });
});

// Terms 4.8 (#1594, founder's L15, 19 Nov 2026): the card that sells a plan says it renews and how to cancel, beside
// each button and before it is pressed. The words about today's charge stay as they were, in their own element.
describe("a plan chosen at sign-up says that it renews and how to cancel", () => {
  const awaiting = (tier, trialDays) => ({ barn_id: "acct_owner_x", subscription: null,
    account: { ...OWN, plan_awaiting_payment: tier, awaiting_trial_days: trialDays } });
  const twoCycles = (path) => Promise.resolve({ data: path === "/billing/plans"
    ? [{ tier_code: "trainer_no_lesson", name: "Trainer - No Lesson Program", monthly_price_cents: 2900, annual_price_cents: 29000, has_monthly: true, has_annual: true }]
    : path === "/subscriptions/me" ? awaiting("trainer_no_lesson", 14) : { plan_tier_code: "free", usage: {}, limits: {} } });

  test("each cycle's button has its own renewal words and the way to cancel", async () => {
    mockUser = person("trainer");
    api.get.mockImplementation(twoCycles);
    await show();
    expect(screen.getByTestId("subscription-own-pay-terms-monthly").textContent).toBe(
      "This plan renews automatically every month until you cancel. Cancel any time with Manage in Stripe on this page. How cancelling works");
    expect(screen.getByTestId("subscription-own-pay-terms-annual").textContent).toBe(
      "This plan renews automatically every year until you cancel. Cancel any time with Manage in Stripe on this page. How cancelling works");
    const links = screen.getAllByRole("link", { name: "How cancelling works" });
    expect(links).toHaveLength(2);
    links.forEach((link) => expect(link).toHaveAttribute("href", "/terms#payments"));
    // Dark enough to read: the pale lavender first used here measured 2.8:1 on white and 2.4:1 on the Resume card
    // (independent review, 28 Nov 2026). Ink is 12:1 or more on both, and still stands out from the muted sentence.
    links.forEach((link) => expect(link).toHaveClass("underline", "text-equine-ink"));
    // What today costs is still said, unchanged, beside it.
    expect(screen.getByTestId("subscription-own-pay-words-monthly").textContent)
      .toBe("14-day free trial, then $29 / mo. You are not charged today.");
  });

  // #1754: the words sit after the button in the page's order, so a keyboard or screen-reader user reaches the button
  // first. The button is described by them: today's charge, then the renewal and the way to cancel.
  test("each cycle's button is described by its own words, so they are heard before it is pressed", async () => {
    mockUser = person("trainer");
    api.get.mockImplementation(twoCycles);
    await show();
    expect(screen.getByTestId("subscription-own-pay-btn-monthly")).toHaveAccessibleDescription(
      "14-day free trial, then $29 / mo. You are not charged today. "
      + "This plan renews automatically every month until you cancel. Cancel any time with Manage in Stripe on this page. How cancelling works");
    expect(screen.getByTestId("subscription-own-pay-btn-annual")).toHaveAccessibleDescription(
      `${screen.getByTestId("subscription-own-pay-words-annual").textContent} `
      + "This plan renews automatically every year until you cancel. Cancel any time with Manage in Stripe on this page. How cancelling works");
  });

  test("with no trial the plan is charged today and still says it renews", async () => {
    mockUser = person("service_provider");
    serve({ mine: awaiting("service_provider_premium", 0) });
    await show();
    expect(screen.getByTestId("subscription-own-pay-terms-monthly")).toHaveTextContent(
      "This plan renews automatically every month until you cancel.");
  });

  test("inside the app the store's own sheet states its terms, so the card adds none", async () => {
    mockNative = true;
    mockUser = person("trainer");
    serve({ mine: awaiting("trainer_no_lesson", 14) });
    await show();
    expect(screen.getByTestId("subscription-own-pay-store-btn")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-own-pay-terms-monthly")).toBeNull();
    expect(screen.queryByRole("link", { name: "How cancelling works" })).toBeNull();
  });
});

// CodeRabbit and the independent review of the merge with main (#1671, 28 Nov 2026): the Resume card's cycle buttons
// start a Checkout for a plan that renews, and a person who sees only their own plan has no plan list on the page, so
// none of its words either. The card says a plan renews and how to cancel, before its buttons, wherever they are.
describe("the Resume card says a plan renews and how to cancel", () => {
  const RENEWS = "A plan renews automatically each billing period until you cancel. "
    + "Cancel any time with Manage in Stripe on this page. How cancelling works";
  const ownPlan = (status, extra = {}) => ({ ...extra, barn_id: "acct_owner_x",
    subscription: stripePlan("trainer_no_lesson", { status }), account: OWN });

  test.each(["canceled", "unpaid", "incomplete_expired"])(
    "a person's own %s plan says it before the cycle buttons, the only place the page says it", async (status) => {
      mockUser = person("trainer");
      serve({ mine: ownPlan(status) });
      await show();
      const terms = screen.getByTestId("subscription-resume-terms");
      expect(terms.textContent).toBe(RENEWS);
      // A person's own plan has no plan list on the page: these are the page's only renewal words.
      expect(screen.queryByTestId("subscription-plan-grid-terms")).toBeNull();
      const links = screen.getAllByRole("link", { name: "How cancelling works" });
      expect(links).toHaveLength(1);
      expect(links[0]).toHaveAttribute("href", "/terms#payments");
      // The link to the cancellation terms is dark enough to read on this tinted card (ink, not pale lavender).
      expect(links[0]).toHaveClass("underline", "text-equine-ink");
      // Before the button: read before it is pressed.
      const button = screen.getByTestId("subscription-resume-trainer_no_lesson-monthly");
      expect(terms.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      // #1754: and the button itself is described by them, for a person who reaches it by keyboard or reader.
      expect(button).toHaveAccessibleDescription(RENEWS);
    });

  test("a barn's plan says it in the Resume card too, above the plan list's own words", async () => {
    mockUser = person("barn_manager");
    serve({ mine: { barn_id: "barn-a", subscription: stripePlan("starter_barn", { status: "unpaid" }), account: { scope: "barn" } } });
    await show();
    const terms = screen.getByTestId("subscription-resume-terms");
    expect(terms.textContent).toBe(RENEWS);
    const listTerms = screen.getByTestId("subscription-plan-grid-terms");
    expect(terms.compareDocumentPosition(listTerms) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test("a past-due plan starts no Checkout, so its Resume card adds no renewal words", async () => {
    mockUser = person("trainer");
    serve({ mine: ownPlan("past_due", IN_FORCE) });
    await show();
    expect(screen.getByTestId("subscription-resume-card")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-resume-terms")).toBeNull();
  });

  test("with the plan list unread there is no cycle button, so the Resume card adds no renewal words", async () => {
    mockUser = person("trainer");
    serve({ mine: ownPlan("unpaid"), billingReads: "refused" });
    await show();
    expect(screen.getByTestId("subscription-resume-card")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-resume-terms")).toBeNull();
  });

  test("inside the app the Resume card starts no Checkout, so it adds no renewal words", async () => {
    mockNative = true;
    mockUser = person("trainer");
    serve({ mine: ownPlan("unpaid") });
    await show();
    expect(screen.getByTestId("subscription-resume-card")).toBeInTheDocument();
    expect(screen.queryByTestId("subscription-resume-terms")).toBeNull();
    expect(screen.queryByRole("link", { name: "How cancelling works" })).toBeNull();
  });
});
