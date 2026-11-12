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

function serve(plan, status) {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/billing/plans" ? [plan]
    : path === "/subscriptions/me"
      ? { subscription: { plan_tier_code: "individual_owner", status, billing_provider: "stripe", billing_cycle: "monthly" } }
      : { plan_tier_code: "individual_owner", usage: {}, limits: {} } }));
}

const view = () => <MemoryRouter initialEntries={["/billing/subscription"]}><SubscriptionBilling /></MemoryRouter>;

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "adult-a", barn_id: "barn-a", role: "owner", minor_status: "adult" };
});

// Every status the page treats as resumable, read from the page's own list, so a status added later is rendered too.
test("the page's resumable list is not empty, so the renders below run", () => {
  expect(RESUMABLE_STATUSES.size).toBeGreaterThan(0);
});

test.each([...RESUMABLE_STATUSES])(
  "a %s card plan opens Billing with a Resume button for each cycle the plan sells", async (status) => {
    serve(SOLD, status);
    render(view());
    const monthly = await screen.findByTestId("subscription-resume-individual_owner-monthly");
    const annual = screen.getByTestId("subscription-resume-individual_owner-annual");
    expect(monthly).toBeEnabled();
    expect(annual).toBeEnabled();
    expect(screen.queryByTestId("subscription-resume-billing-setup-pending")).not.toBeInTheDocument();
  });

test.each([...RESUMABLE_STATUSES])("a %s plan whose tier sells no cycle says billing setup is pending", async (status) => {
  serve(NOT_SOLD, status);
  render(view());
  expect((await screen.findByTestId("subscription-resume-billing-setup-pending")).textContent)
    .toBe(" Billing setup pending — contact support to resume");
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
});
