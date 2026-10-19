// P01-F (D-06 / D-01c): the recurring-revenue card shows the USD actual
// headline and states what it leaves out: estimates, unknown rows, other
// currencies, past-due and population coverage, under the provisional label.
import { render, screen } from "@testing-library/react";
import AdminKpiCards from "./AdminKpiCards";

const SUMMARY = {
  contract: "D-06", label: "Provisional — derived exclusions; classification incomplete", subscriptions_total: 27,
  currencies: {
    usd: { active: { actual_cents: 75481, actual_count: 7, estimated_cents: 9166, estimated_count: 2 },
           past_due: { actual_cents: 9999, actual_count: 1, estimated_cents: 4166, estimated_count: 1 } },
    eur: { active: { actual_cents: 8999, actual_count: 1, estimated_cents: 0, estimated_count: 0 },
           past_due: { actual_cents: 0, actual_count: 0, estimated_cents: 0, estimated_count: 0 } },
  },
  zero: { active: 2, past_due: 0 },
  unknown: { active: 6, past_due: 0, reasons: { discount_unknown: 1, currency_missing: 1, cycle_missing: 1, cycle_unrecognised: 1, plan_unknown: 1, livemode_unknown: 1 } },
  excluded: { trialing: 1, cancelled: 1, other_status: { unpaid: 1 }, sandbox: 1, test_mode: 0, population: { uat: 1, synthetic: 1 } },
  population: { included_classified: 23, included_derived: 1, excluded: 2, unknown: 1, not_evaluated: 0 },
  population_unknown_value: { usd: 9999 },
};

const FULL = {
  users_total: 10, users_new_7d: 1, facilities_total: 2, facilities_new_7d: 0, horses_total: 5, horses_new_7d: 1,
  subs_active: 22, subs_trialing: 1, subs_past_due: 2, approvals_pending: 0, mrr_cents: 75481,
  mrr_definition: "net recurring value", recurring_revenue: SUMMARY, _partial: false, _unavailable: [],
  _coverage: { observed: 11, expected: 11 }, _data_through: "2026-10-19T04:00:00+00:00", _generated_at: "2026-10-19T04:00:00+00:00",
};

test("the headline is the USD actual subtotal and the card states the label", () => {
  render(<AdminKpiCards kpis={FULL} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("$754.81");
  expect(screen.getByTestId("admin-kpi-mrr")).toHaveTextContent("Recurring revenue (active, actual, USD)");
  expect(screen.getByTestId("admin-kpi-mrr-label")).toHaveTextContent("Provisional — derived exclusions; classification incomplete");
});

test("estimates, unknown rows, other currencies, past-due and population are disclosed beside the headline", () => {
  render(<AdminKpiCards kpis={FULL} loading={false} error={null} />);
  const detail = screen.getByTestId("admin-kpi-mrr-detail");
  expect(detail).toHaveTextContent("7 actual; estimated $91.66 (2, catalog list price, not in the headline); 2 at zero;");
  expect(screen.getByTestId("admin-kpi-mrr-unknown")).toHaveTextContent("6 unknown");
  expect(detail).toHaveTextContent("discount_unknown 1");
  expect(detail).toHaveTextContent("Past-due (separate): $99.99 actual (1); estimated $41.66 (1); 0 unknown.");
  expect(screen.getByTestId("admin-kpi-mrr-currencies")).toHaveTextContent("EUR active €89.99 (1)");
  expect(detail).toHaveTextContent("Excluded: trialing 1, cancelled 1, other status 1, sandbox 1, test mode 0, population 2 (uat 1, synthetic 1).");
  expect(screen.getByTestId("admin-kpi-mrr-population")).toHaveTextContent("23 classified, 1 derived, 2 excluded, 1 unknown (unknown-population value $99.99, not in any subtotal)");
});

test("a failed read shows unavailable with no detail line, never 0", () => {
  const partial = { ...FULL, mrr_cents: null, recurring_revenue: null, _partial: true, _unavailable: ["mrr_cents"], _coverage: { observed: 10, expected: 11 } };
  render(<AdminKpiCards kpis={partial} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("unavailable");
  expect(screen.queryByTestId("admin-kpi-mrr-detail")).toBeNull();
});

test("a genuine zero headline still shows its unknown count", () => {
  const zero = { ...FULL, mrr_cents: 0, recurring_revenue: { ...SUMMARY, currencies: {}, unknown: { active: 3, past_due: 0, reasons: { livemode_unknown: 3 } } } };
  render(<AdminKpiCards kpis={zero} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("$0.00");
  expect(screen.getByTestId("admin-kpi-mrr-unknown")).toHaveTextContent("3 unknown");
  expect(screen.queryByTestId("admin-kpi-mrr-currencies")).toBeNull();
});
