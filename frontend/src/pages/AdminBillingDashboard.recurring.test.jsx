// P01-F (D-06): the billing dashboard's headline tiles are the USD actual
// subtotals (active; past-due separate) with estimates, zero and unknown
// counts beside them, the provisional label, and a per-row basis in the table
// ("unknown" with its reasons, "(est.)" for a catalog estimate).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => ({
  api: { get: jest.fn() },
  fmtDate: (x) => String(x || ""),
  fmtDateTime: (x) => String(x || ""),
}));
import { api } from "../lib/api";
import AdminBillingDashboard from "./AdminBillingDashboard";

const block = (a = 0, ac = 0, e = 0, ec = 0) => ({ actual_cents: a, actual_count: ac, estimated_cents: e, estimated_count: ec });

const SUMMARY = {
  contract: "D-06", label: "Provisional — derived exclusions; classification incomplete", subscriptions_total: 5,
  currencies: {
    usd: { active: block(17565, 2, 4900, 1), past_due: block(2000, 1) },
    eur: { active: block(8999, 1), past_due: block() },
  },
  zero: { active: 1, past_due: 0 },
  unknown: { active: 2, past_due: 0, reasons: { discount_unknown: 1, livemode_unknown: 1, population_no_evidence: 1 } },
  conditional_label: "value of rows whose population or live mode is unknown, by currency, bucket and basis; never summed into a subtotal",
  conditional_value: { usd: { active: block(4900, 1), past_due: block() } },
  excluded: { trialing: 1, cancelled: 1, other_status: {}, sandbox: 0, test_mode: 0, population: { uat: 1 } },
  population: { included: 3, excluded: 1, unknown: 1, not_evaluated: 0, unknown_reasons: { no_evidence: 1 } },
  live: { live: 4, excluded: 0, unknown: 1 },
};

const OVERVIEW = {
  totals: { subscriptions: 5, by_status: { active: 3, trialing: 1, past_due: 1 }, by_tier: { starter: 5 } },
  mrr: { active_monthly_cents: 17565, past_due_monthly_cents: 2000, currency: "usd", definition: "net recurring value, actual amounts only", label: SUMMARY.label },
  recurring_revenue: SUMMARY,
  trials_ending_7d: 1,
  stuck: { billing_events: 0, subscription_emails: 0, threshold_minutes: 10 },
};

const SUBS = {
  items: [
    { subscription_id: "sub_a", barn_name: "Barn A", plan_tier_code: "starter", status: "active", billing_cycle: "monthly",
      amount_cents: 4900, currency: "usd", monthly_equivalent_cents: 4900, recurring: { basis: "actual", currency: "usd", unknown_reasons: [] }, current_period_end: "2026-11-01" },
    { subscription_id: "sub_b", barn_name: "Barn B", plan_tier_code: "starter", status: "active", billing_cycle: "monthly",
      amount_cents: null, monthly_equivalent_cents: 4900, recurring: { basis: "catalog_estimate", currency: "usd", unknown_reasons: [] }, current_period_end: "2026-11-01" },
    { subscription_id: "sub_c", barn_name: "Barn C", plan_tier_code: "starter", status: "active", billing_cycle: "monthly",
      amount_cents: 4900, monthly_equivalent_cents: null, recurring: { basis: "unknown", currency: "usd", unknown_reasons: ["discount_unknown"] }, current_period_end: "2026-11-01" },
    { subscription_id: "sub_d", barn_name: "Barn D", plan_tier_code: "starter", status: "active", billing_cycle: "monthly",
      amount_cents: 8999, currency: "eur", monthly_equivalent_cents: 8999, recurring: { basis: "actual", currency: "eur", unknown_reasons: [] }, current_period_end: "2026-11-01" },
  ],
  total: 4, page: 1, page_size: 25, pages: 1,
};

beforeEach(() => {
  api.get.mockReset();
  api.get.mockImplementation(async (url) => {
    if (url.startsWith("/admin/billing/overview")) return { data: OVERVIEW };
    if (url.startsWith("/admin/billing/subscriptions")) return { data: SUBS };
    throw new Error(`unexpected ${url}`);
  });
});

function renderPage() {
  return render(<MemoryRouter><AdminBillingDashboard /></MemoryRouter>);
}

test("the headline tiles are the actual USD subtotals with their disclosures and the label", async () => {
  renderPage();
  expect(await screen.findByTestId("metric-active-mrr-value")).toHaveTextContent("$175.65");
  expect(screen.getByTestId("metric-active-mrr")).toHaveTextContent("Active recurring (USD, actual)");
  expect(screen.getByTestId("metric-active-mrr")).toHaveTextContent("USD: 2 actual · est. $49 (1, separate). All currencies (subscription rows): 1 zero · 2 unknown");
  expect(screen.getByTestId("metric-past-due-mrr-value")).toHaveTextContent("$20");
  expect(screen.getByTestId("metric-past-due-mrr")).toHaveTextContent("Past-due recurring (USD, actual)");
  expect(screen.queryByTestId("metric-committed-mrr")).toBeNull();
  const detail = screen.getByTestId("admin-billing-recurring-detail");
  expect(screen.getByTestId("admin-billing-recurring-label")).toHaveTextContent("Provisional — derived exclusions; classification incomplete");
  expect(detail).toHaveTextContent("Excluded: trialing 1, cancelled 1, other status 0, sandbox 0, test mode 0, population 1 (uat 1).");
  expect(detail).toHaveTextContent("Unknown facts: discount_unknown 1, livemode_unknown 1, population_no_evidence 1. Live mode: 4 live, 0 excluded, 1 unknown.");
  expect(detail).toHaveTextContent("Population coverage (subscription rows, classified through each row's billing workspace; not a count of workspaces or customers): 3 billed to a classified customer, 1 excluded, 1 unknown (no_evidence 1).");
  expect(detail).toHaveTextContent("Other currencies, counted separately and never added to USD: EUR: active 89.99 EUR actual (1), est. 0.00 EUR (0); past-due 0.00 EUR actual (0), est. 0.00 EUR (0).");
  expect(detail).toHaveTextContent("Not counted (population or live mode unknown), value of rows whose population or live mode is unknown, by currency, bucket and basis; never summed into a subtotal: USD: active 49.00 USD actual (1), est. 0.00 USD (0); past-due 0.00 USD actual (0), est. 0.00 USD (0).");
});

test("an EUR-only past-due subscription and mixed-currency estimates are rendered per bucket (R-461-06)", async () => {
  const eurOnly = { ...SUMMARY, currencies: { eur: { active: block(), past_due: block(12345, 1) } }, conditional_value: {} };
  api.get.mockImplementation(async (url) => {
    if (url.startsWith("/admin/billing/overview")) return { data: { ...OVERVIEW, mrr: { ...OVERVIEW.mrr, active_monthly_cents: 0, past_due_monthly_cents: 0 }, recurring_revenue: eurOnly } };
    if (url.startsWith("/admin/billing/subscriptions")) return { data: SUBS };
    throw new Error(`unexpected ${url}`);
  });
  renderPage();
  expect(await screen.findByTestId("metric-active-mrr-value")).toHaveTextContent("$0");
  const detail = screen.getByTestId("admin-billing-recurring-detail");
  expect(detail).toHaveTextContent("EUR: active 0.00 EUR actual (0), est. 0.00 EUR (0); past-due 123.45 EUR actual (1), est. 0.00 EUR (0).");
  expect(detail).not.toHaveTextContent("Not counted");
});

test("each row shows its basis: actual, estimate, unknown with reasons, other currency", async () => {
  renderPage();
  expect(await screen.findByTestId("admin-billing-recurring-sub_a")).toHaveTextContent("$49");
  expect(screen.getByTestId("admin-billing-recurring-sub_b")).toHaveTextContent("$49 (est.)");
  expect(screen.getByTestId("admin-billing-recurring-sub_c")).toHaveTextContent("unknown (discount_unknown)");
  expect(screen.getByTestId("admin-billing-recurring-sub_d")).toHaveTextContent("89.99 EUR");
});

test("a missing summary leaves the tiles without a disclosure line rather than inventing one", async () => {
  api.get.mockImplementation(async (url) => {
    if (url.startsWith("/admin/billing/overview")) return { data: { ...OVERVIEW, recurring_revenue: undefined, mrr: { active_monthly_cents: null, past_due_monthly_cents: null } } };
    if (url.startsWith("/admin/billing/subscriptions")) return { data: SUBS };
    throw new Error(`unexpected ${url}`);
  });
  renderPage();
  expect(await screen.findByTestId("metric-active-mrr-value")).toHaveTextContent("—");
  expect(screen.queryByTestId("admin-billing-recurring-detail")).toBeNull();
});

test("count labels carry their grain on the billing tiles and detail line (R-461-D03)", async () => {
  const grain = { ...SUMMARY, currencies: { usd: { active: block(9999, 1), past_due: block() } }, zero: { active: 1, past_due: 0 },
    unknown: { active: 2, past_due: 0, reasons: { discount_unknown: 1, currency_missing: 1 } }, conditional_value: {},
    population: { included: 4, excluded: 0, unknown: 0, not_evaluated: 0, unknown_reasons: {} } };
  api.get.mockImplementation(async (url) => {
    if (url.startsWith("/admin/billing/overview")) return { data: { ...OVERVIEW, mrr: { ...OVERVIEW.mrr, active_monthly_cents: 9999, past_due_monthly_cents: 0 }, recurring_revenue: grain } };
    if (url.startsWith("/admin/billing/subscriptions")) return { data: SUBS };
    throw new Error(`unexpected ${url}`);
  });
  renderPage();
  expect(await screen.findByTestId("metric-active-mrr")).toHaveTextContent("USD: 1 actual · est. $0 (0, separate). All currencies (subscription rows): 1 zero · 2 unknown");
  const detail = screen.getByTestId("admin-billing-recurring-detail");
  expect(detail).toHaveTextContent("Population coverage (subscription rows, classified through each row's billing workspace; not a count of workspaces or customers): 4 billed to a classified customer, 0 excluded, 0 unknown.");
  expect(detail).toHaveTextContent("Unknown facts: discount_unknown 1, currency_missing 1.");
});
