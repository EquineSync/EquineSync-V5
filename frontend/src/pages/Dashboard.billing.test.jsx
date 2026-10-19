import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard";
import { api } from "../lib/api";
import { facilityBillingDisplay } from "../lib/facilityBillingSummary";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_owner", minor_status: "adult", barn_id: "barn-a", full_name: "Synthetic manager" } }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ eligible: false, loading: false, usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({ __esModule: true, default: () => null, walkthroughSeen: () => true }));
jest.mock("../components/FacilityReadinessPanel", () => () => null);
jest.mock("../components/dashboard/SetupConciergeCard", () => () => null);

const ready = (changes = {}) => ({ aging_status: "ready", status: "ready", currency: "USD", outstanding_cents: 205700,
  overdue_cents: 0, outstanding_invoice_count: 5, overdue_invoice_count: 0, ...changes });
const summary = (billing = ready()) => ({ total_horses: 3, feed_pending: 2, lessons_today: 1,
  overdue_amount: 2157, overdue_invoices: 5, billing_summary: billing });
let data;
beforeEach(() => {
  jest.clearAllMocks(); data = summary();
  api.get.mockImplementation(async (path) => ({ data: path === "/dashboard/summary" ? data
    : path === "/onboarding/steps" ? { steps: [] } : path === "/tasks" ? { items: [] } : {} }));
});
const show = () => render(<MemoryRouter initialEntries={["/dashboard/facility"]}><Dashboard /></MemoryRouter>);

test("facility dashboard shows authoritative2057 service balance and zero past due, never gross2157", async () => {
  show();
  expect(await screen.findByTestId("stat-revenue")).toHaveTextContent("$2,057.00");
  expect(screen.getByTestId("stat-revenue")).toHaveTextContent("5 invoice(s) with a remaining service balance");
  expect(screen.getByTestId("alert-billing")).toHaveTextContent("0 invoice(s) past due · $0.00 overdue service balance");
  expect(screen.getByTestId("alert-billing")).toHaveAttribute("href", "/billing");
  expect(screen.queryByText(/\$2,157/)).not.toBeInTheDocument();
  expect(screen.getByTestId("tile-feed")).toHaveTextContent("2");
  expect(api.get).toHaveBeenCalledWith("/dashboard/summary", { _expectedUser: "manager", _expectedBarn: "barn-a" });
});

test("overdue has its own authoritative amount and count", async () => {
  data=summary(ready({ overdue_cents: 59500, overdue_invoice_count: 1 }));show();
  expect(await screen.findByTestId("alert-billing")).toHaveTextContent("1 invoice(s) past due · $595.00 overdue service balance");
  expect(screen.getByTestId("stat-revenue")).toHaveTextContent("$2,057.00");
});

test.each([
  [undefined, "Unavailable"],
  [ready({ status: "review_required", outstanding_cents: null }), "Needs review"],
  [ready({ outstanding_cents: null }), "Unavailable"],
  [ready({ outstanding_cents: "205700" }), "Unavailable"],
  [ready({ outstanding_cents: -1 }), "Unavailable"],
  [ready({ currency: "EUR" }), "Unavailable"],
  [ready({ overdue_cents: 300000 }), "Unavailable"],
])("missing, held or invalid financial data never falls back to zero/gross: %p", async (projection, label) => {
  data={ ...summary(), billing_summary: projection };show();
  expect(await screen.findByTestId("stat-revenue")).toHaveTextContent(label);
  expect(screen.getByTestId("stat-revenue")).not.toHaveTextContent("$0");
  expect(screen.getByTestId("alert-billing")).not.toHaveTextContent("past due");
  expect(screen.getByTestId("alert-billing")).toHaveAttribute("href", "/billing");
});

test("a failed refresh withholds the old financial number instead of presenting it as current", async () => {
  show();expect(await screen.findByTestId("stat-revenue")).toHaveTextContent("$2,057.00");
  api.get.mockImplementation(async (path) => {
    if(path === "/dashboard/summary") throw new Error("unavailable");
    return {data:path === "/onboarding/steps" ? {steps:[]} : {}};
  });
  fireEvent.click(screen.getByRole("button", {name:/Updated just now/}));
  await waitFor(() => expect(screen.getByTestId("stat-revenue")).toHaveTextContent("Unavailable"));
  expect(screen.getByTestId("alert-billing")).not.toHaveTextContent("$2,057");
});

test("denied finance projection hides financial affordances while keeping care", async () => {
  data=summary(ready({status:"not_authorized"}));show();
  await screen.findByTestId("tile-feed");
  expect(screen.queryByTestId("stat-revenue")).not.toBeInTheDocument();
  expect(screen.queryByTestId("alert-billing")).not.toBeInTheDocument();
});

test("verified zero remains distinct from an unavailable balance", () => {
  expect(facilityBillingDisplay(summary(ready({outstanding_cents:0,outstanding_invoice_count:0})))).toMatchObject({value:"$0.00"});
  expect(facilityBillingDisplay(null)).toMatchObject({value:"Unavailable"});
});


test("unknown facility aging leaves the verified outstanding amount available", async () => {
 data=summary(ready({overdue_cents:null,overdue_invoice_count:null,aging_status:"unavailable",aging_review_count:2}));show();
 expect(await screen.findByTestId("stat-revenue")).toHaveTextContent("$2,057.00");
 expect(screen.getByTestId("alert-billing")).toHaveTextContent("Overdue status unavailable");
 expect(screen.getByTestId("alert-billing")).not.toHaveTextContent("$0.00");
});
