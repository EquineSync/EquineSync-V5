// A free period on the Billing page: the plan reads Free until its end, and Auto-renew reads No.
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";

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

// Free-period slice 2 (the design on #1928, R7, and the lead's answers on #1670, 7881200950, point 4): a comped plan
// with an end reads "Free until <date>" while its end is ahead, in UTC as the set-up email writes it, and its
// Auto-renew reads "No". Display only: comp_row's stored cancel_at_period_end (false) is unchanged, since other readers
// use it. A paid plan shows its real state as before. The ends are far from today, so the tests do not age.
const END = "2099-03-01T17:00:00.000000+00:00";
const comped = (tier, extra = {}) => stripePlan(tier, { billing_provider: "comped", purchase_platform: "admin",
  cancel_at_period_end: false, billing_cycle: null, ...extra });

test("a free period reads Free until its end, and does not renew", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: comped("trainer_no_lesson", { current_period_end: END }), account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-free-until")).toHaveTextContent(/^Free until Mar 1, 2099, 5:00\sPM UTC$/);
  expect(screen.getByTestId("sub-auto-renew")).toHaveTextContent("No");
  expect(screen.getByTestId("sub-auto-renew")).not.toHaveTextContent("On");
  expect(screen.getByTestId("sub-period-end")).toHaveTextContent(END);
});

test("an end early in a UTC day is written as that UTC day and time, as the set-up email writes it", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: comped("trainer_no_lesson", { current_period_end: "2099-03-01T03:00:00Z" }), account: OWN } });
  await show();
  expect(screen.getByTestId("subscription-free-until")).toHaveTextContent(/^Free until Mar 1, 2099, 3:00\sAM UTC$/);
});

test("a free period whose end has passed no longer says Free until, and still does not renew", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: comped("trainer_no_lesson", { current_period_end: "2020-03-01T17:00:00Z" }), account: OWN } });
  await show();
  expect(screen.queryByTestId("subscription-free-until")).not.toBeInTheDocument();
  expect(screen.getByTestId("sub-auto-renew")).toHaveTextContent("No");
});

test("an open-ended comp has no end to read, and is shown as before", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", subscription: comped("trainer_no_lesson", { current_period_end: null }), account: OWN } });
  await show();
  expect(screen.queryByTestId("subscription-free-until")).not.toBeInTheDocument();
  expect(screen.getByTestId("sub-auto-renew")).toHaveTextContent("On");
});

test.each([
  ["renews", false, "On"],
  ["was cancelled", true, "Off · ends 2026-12-13"],
])("a paid plan that %s shows its real auto-renew state and no free period", async (_name, cancelling, words) => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", account: OWN,
    subscription: stripePlan("trainer_no_lesson", { cancel_at_period_end: cancelling }) } });
  await show();
  expect(screen.queryByTestId("subscription-free-until")).not.toBeInTheDocument();
  expect(screen.getByTestId("sub-auto-renew")).toHaveTextContent(words);
});

// PR F (the lead on #2136, 7882733336): what the page says about a free period is the server's answer
// (GET /subscriptions/me's free_period_notice, from the gate and the notice rules), never a date compared here.
const ENDING = "Your free Trainer - No Lesson Program plan ends on Mar 1, 2099, 5:00 PM UTC. Choose a plan on the Billing page before then to keep adding and changing things.";
const ENDED = "Your free period has ended. This workspace is read-only until you choose a plan.";

test("while a notice is due, the page says it in the server's words", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", account: OWN, subscription: comped("trainer_no_lesson", { current_period_end: END }),
    free_period_notice: { state: "ending", message: ENDING } } });
  await show();
  expect(screen.getByTestId("subscription-free-period-ending")).toHaveTextContent(ENDING);
  expect(screen.queryByTestId("subscription-free-period-ended")).not.toBeInTheDocument();
});

// Choose a Plan goes to where this page offers a plan: the plan grid for a barn's management, or the card of the plan a
// person chose at sign-up on their own account (the server's plan_awaiting_payment).
test.each([
  ["a barn's management, to the plan grid", () => person("barn_owner"),
    { barn_id: "barn-a", account: { scope: "barn" }, subscription: comped("starter_barn", { current_period_end: "2020-03-01T17:00:00Z" }) },
    "subscription-plan-choice"],
  ["a barn's management inside the app, to the store's plans", () => { mockNative = true; mockStoreBilling = true; return person("barn_owner"); },
    { barn_id: "barn-a", account: { scope: "barn" }, subscription: comped("starter_barn", { current_period_end: "2020-03-01T17:00:00Z" }) },
    "subscription-plan-choice"],
  ["a person's own account, to the plan they chose", () => person("trainer"),
    { barn_id: "acct_owner_x", account: { ...OWN, plan_awaiting_payment: "trainer_no_lesson" }, subscription: null },
    "subscription-own-no-plan"],
])("once the free period has ended, the gate's words and a Choose a Plan button: %s", async (_name, who, mine, target) => {
  const scrolled = jest.fn();
  Element.prototype.scrollIntoView = scrolled;
  try {
    mockUser = who();
    serve({ mine: { ...mine, free_period_notice: { state: "ended", message: ENDED } } });
    await show();
    const card = screen.getByTestId("subscription-free-period-ended");
    expect(card).toHaveTextContent(ENDED);
    await userEvent.click(within(card).getByRole("button", { name: "Choose a Plan" }));
    expect(scrolled).toHaveBeenCalledTimes(1);
    expect(scrolled.mock.instances[0]).toBe(screen.getByTestId(target));
    expect(screen.queryByTestId("subscription-free-period-ending")).not.toBeInTheDocument();
  } finally {
    delete Element.prototype.scrollIntoView;
  }
});

// PR F (the lead on #2136, 20 Dec 2026): a trainer whose free period has ended is offered the plan they chose, though
// the free period's row is still shown (the server sends plan_awaiting_payment with it only then): the page shows that
// plan's card.
test("a trainer whose free period has ended sees the plan they chose, and Choose a Plan goes to it", async () => {
  const scrolled = jest.fn();
  Element.prototype.scrollIntoView = scrolled;
  try {
    mockUser = person("trainer");
    serve({ mine: { barn_id: "acct_owner_x", subscription: comped("trainer_no_lesson", { current_period_end: "2020-03-01T17:00:00Z" }),
      account: { ...OWN, plan_awaiting_payment: "trainer_no_lesson", awaiting_trial_days: 0 },
      free_period_notice: { state: "ended", message: ENDED } } });
    await show();
    expect(screen.getByTestId("subscription-own-awaiting-payment")).toHaveTextContent("Trainer - No Lesson Program is not active yet");
    await userEvent.click(within(screen.getByTestId("subscription-free-period-ended")).getByRole("button", { name: "Choose a Plan" }));
    expect(scrolled.mock.instances[0]).toBe(screen.getByTestId("subscription-own-no-plan"));
  } finally {
    delete Element.prototype.scrollIntoView;
  }
});

test("with no notice from the server the page says nothing new", async () => {
  mockUser = person("trainer");
  serve({ mine: { barn_id: "acct_owner_x", account: OWN, subscription: comped("trainer_no_lesson", { current_period_end: END }) } });
  await show();
  expect(screen.queryByTestId("subscription-free-period-ending")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-free-period-ended")).not.toBeInTheDocument();
});
