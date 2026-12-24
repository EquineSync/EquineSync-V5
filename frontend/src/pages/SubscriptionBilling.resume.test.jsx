import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SubscriptionBilling from "./SubscriptionBilling";
import { api } from "../lib/api";
import { RESUMABLE_STATUSES } from "../lib/subscriptionBilling";

// A card plan that has ended or fell behind (canceled, past_due, incomplete_expired, unpaid) opens Billing with a way
// back: a Resume button per cycle the plan sells, or, when none can be bought, "Billing setup pending". Since #105 the
// page read two names that no longer existed and threw for exactly these people.
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
jest.mock("../components/AddOnCatalogCard", () => () => null);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false, storeManagedNote: () => "Store managed",
  NATIVE_BILLING_NOTE: "Managed outside the app", STORE_BILLING_UNAVAILABLE_NOTE: "Unavailable" }));
jest.mock("../native/storeBilling", () => ({ STORE_PROVIDERS: new Set(), storeBillingAvailable: () => false,
  presentStorePaywall: jest.fn(), restoreStorePurchases: jest.fn(), openStoreCustomerCenter: jest.fn(),
  waitForStoreSubscription: jest.fn() }));

const SOLD = { tier_code: "individual_owner", name: "Individual Horse Owner", has_monthly: true, monthly_price_cents: 1499,
  has_annual: true, annual_price_cents: 14999 };
const NOT_SOLD = { tier_code: "individual_owner", name: "Individual Horse Owner", monthly_price_cents: 1499 };

// inForce: the server's answer that a paid Stripe plan is in force on the account (stripe_plan_in_force).
function serve(plan, status, tier = "individual_owner", inForce = false) {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans" ? (plan ? [plan] : [])
    : path === "/subscriptions/me"
      ? { stripe_plan_in_force: inForce, plan_in_force_tiers: inForce ? [tier] : [], subscription: { plan_tier_code: tier, status, billing_provider: "stripe", billing_cycle: "monthly" } }
      : { plan_tier_code: tier, usage: {}, limits: {} } }));
}

const view = () => <MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>;

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "owner", minor_status: "adult" };
});

// Every status the page treats as resumable, read from the page's own list, so a status added later is rendered too.
// Pinned, so removing a status is a reviewed change; the renders below read the list itself, so an added one is
// rendered too.
test("the resumable statuses are the four the webhook lifecycle takes off paid access", () => {
  expect([...RESUMABLE_STATUSES].sort()).toEqual(["canceled", "incomplete_expired", "past_due", "unpaid"]);
});

// 14 Nov 2026: past due is still in force, and checkout starts no second plan beside a plan in force. So a past-due
// plan's card offers no Checkout (its own test is below); the statuses that resume by Checkout are the other three.
const RESUMED_BY_CHECKOUT = [...RESUMABLE_STATUSES].filter((status) => status !== "past_due");

test.each(RESUMED_BY_CHECKOUT)(
  "a %s card plan opens Billing with a Resume button for each cycle the plan sells", async (status) => {
    serve(SOLD, status);
    render(view());
    const monthly = await screen.findByTestId("subscription-resume-individual_owner-monthly");
    const annual = screen.getByTestId("subscription-resume-individual_owner-annual");
    expect(monthly).toBeEnabled();
    expect(annual).toBeEnabled();
    expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
  });

test("a past_due card plan opens Billing with the card, and no Resume button the server would refuse", async () => {
  serve(SOLD, "past_due", undefined, true);
  render(view());
  const card = await screen.findByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("Your subscription payment is past due.");
  expect(card).toHaveTextContent("Update your payment method in Manage in Stripe on this page.");
  expect(screen.queryByTestId("subscription-resume-individual_owner-monthly")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-resume-individual_owner-annual")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
});

test.each(RESUMED_BY_CHECKOUT)("a %s plan whose tier sells no cycle says billing setup is pending", async (status) => {
  serve(NOT_SOLD, status);
  render(view());
  // An expired checkout never became a plan, so there is nothing of it to resume (the lead, 17 Nov 2026).
  expect((await screen.findByTestId("subscription-resume-billing-setup-pending")).textContent)
    .toBe(status === "incomplete_expired" ? " Billing setup pending — contact support to start your plan"
      : " Billing setup pending — contact support to resume");
  expect(screen.queryByTestId("subscription-resume-individual_owner-monthly")).not.toBeInTheDocument();
});

// A past-due plan in force is not "pending billing setup" when its tier sells no cycle: nothing is being set up, and
// the way to pay is the plan's payment method (independent review, 15 Nov 2026: no test covered this).
test("a past_due plan in force whose tier sells no cycle shows the past-due card, not the setup-pending note", async () => {
  serve(NOT_SOLD, "past_due", undefined, true);
  render(view());
  const card = await screen.findByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("Your subscription payment is past due.");
  expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-resume-individual_owner-monthly")).not.toBeInTheDocument();
});

test("an active plan shows no resume controls", async () => {
  serve(SOLD, "active");
  render(view());
  await screen.findByTestId("subscription-manage-stripe-btn");
  expect(screen.queryByTestId("subscription-resume-individual_owner-monthly")).not.toBeInTheDocument();
  expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
});

test("a plan that sells one of its priced cycles resumes on that cycle, and the other is shown unavailable", async () => {
  serve({ tier_code: "individual_owner", name: "Individual Horse Owner", has_monthly: true, monthly_price_cents: 1499,
    annual_price_cents: 14999 }, "canceled");
  render(view());
  expect(await screen.findByTestId("subscription-resume-individual_owner-monthly")).toBeEnabled();
  expect(screen.getByTestId("subscription-resume-individual_owner-annual")).toBeDisabled();
  expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
  // #1754: the cycle that starts a Checkout is described by the card's renewal words; the one that cannot keeps its
  // title, which says why it is unavailable, as its description.
  expect(screen.getByTestId("subscription-resume-individual_owner-monthly"))
    .toHaveAccessibleDescription(screen.getByTestId("subscription-resume-terms").textContent);
  expect(screen.getByTestId("subscription-resume-individual_owner-annual"))
    .toHaveAccessibleDescription("Annual cycle is unavailable for this plan");
});

test("a plan sold only on the six-month cycle resumes on it", async () => {
  serve({ tier_code: "advanced_barn", name: "Advanced", has_six_month: true, six_month_price_cents: 99900 }, "canceled",
    "advanced_barn");
  render(view());
  const resume = await screen.findByTestId("subscription-resume-advanced_barn-six_month");
  expect(resume).toBeEnabled();
  expect(resume).toHaveTextContent("Resume Six-Month");
  expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
});

test("a plan missing from the catalog says billing setup is pending", async () => {
  serve(null, "canceled");
  render(view());
  expect((await screen.findByTestId("subscription-resume-billing-setup-pending")).textContent)
    .toBe(" Billing setup pending — contact support to resume");
  expect(screen.queryByTestId("subscription-resume-individual_owner-monthly")).not.toBeInTheDocument();
});

// The lead's ruling on R-1c's follow-up (17 Nov 2026): an expired checkout never became a membership, so the card
// does not offer to "resume" one. It says the checkout expired and no plan started, and offers a new checkout.
test("an expired checkout's card says the checkout expired and offers a new one, never to resume a membership", async () => {
  serve(SOLD, "incomplete_expired");
  render(view());
  const card = await screen.findByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("Your checkout expired");
  expect(screen.getByTestId("subscription-resume-words").textContent).toBe(
    "Your checkout for the Individual Horse Owner plan expired before it was paid, so no plan started. "
    + "Pick a cycle to start a new checkout for the same plan, or choose another plan below.");
  expect(screen.getByTestId("subscription-plan-grid")).toBeInTheDocument();          // "below" is there to choose from
  expect(card.textContent).not.toMatch(/resume|membership|Checkout expired\./i);
  const monthly = screen.getByTestId("subscription-resume-individual_owner-monthly");
  expect(monthly).toHaveTextContent("Start Monthly");
  expect(monthly).toHaveAttribute("title", "Start a new checkout on the monthly cycle");
  expect(screen.getByTestId("subscription-resume-individual_owner-annual")).toHaveTextContent("Start Annual");
});

test("an expired checkout for a plan that sells no cycle offers no cycle to pick", async () => {
  serve(NOT_SOLD, "incomplete_expired");
  render(view());
  await screen.findByTestId("subscription-resume-billing-setup-pending");
  expect(screen.getByTestId("subscription-resume-words").textContent).toBe(
    "Your checkout for the Individual Horse Owner plan expired before it was paid, so no plan started.");
});

test("an expired checkout for a plan the catalog does not list names no plan", async () => {
  serve(null, "incomplete_expired");
  render(view());
  const words = await screen.findByTestId("subscription-resume-words");
  expect(words.textContent).toMatch(/^Your checkout expired before it was paid, so no plan started\./);
  expect(words.textContent).not.toContain("individual_owner");
});

test.each(["canceled", "unpaid"])("a %s plan's card keeps its words: it had a plan to resume", async (status) => {
  serve(SOLD, status);
  render(view());
  const card = await screen.findByTestId("subscription-resume-card");
  expect(card).toHaveTextContent("Resume your membership");
  expect(card).toHaveTextContent("Pick a cycle below to restart with the same tier");
  const monthly = screen.getByTestId("subscription-resume-individual_owner-monthly");
  expect(monthly).toHaveTextContent("Resume Monthly");
  expect(monthly).toHaveAttribute("title", "Resume on the monthly cycle");
});
