// P01-F (D-06 / D-01c; Codex R-461-05/06): the recurring-revenue card shows the
// USD active actual headline and states what it leaves out: estimates, unknown
// facts, every other currency's active and past-due blocks, the value not
// counted because population or live mode is unknown, and population coverage,
// under the provisional label.
import { render, screen } from "@testing-library/react";
import AdminKpiCards from "./AdminKpiCards";

const block = (a = 0, ac = 0, e = 0, ec = 0) => ({ actual_cents: a, actual_count: ac, estimated_cents: e, estimated_count: ec });

const SUMMARY = {
  contract: "D-06", label: "Provisional — derived exclusions; classification incomplete", subscriptions_total: 27,
  currencies: {
    usd: { active: block(65482, 6, 9166, 2), past_due: block(9999, 1, 4166, 1) },
    eur: { active: block(8999, 1), past_due: block() },
  },
  zero: { active: 2, past_due: 0 },
  unknown: { active: 8, past_due: 0, reasons: { discount_unknown: 1, currency_missing: 1, cycle_missing: 1, cycle_unrecognised: 1, plan_unknown: 1, livemode_unknown: 1, population_classified_unknown: 1, population_no_evidence: 1 } },
  conditional_label: "value of rows whose population or live mode is unknown, by currency, bucket and basis; never summed into a subtotal",
  conditional_value: { usd: { active: block(29997, 3), past_due: block() } },
  excluded: { trialing: 1, cancelled: 1, other_status: { unpaid: 1 }, sandbox: 1, test_mode: 0, population: { uat: 1, synthetic: 1 } },
  population: { included: 23, excluded: 2, unknown: 2, not_evaluated: 0, unknown_reasons: { classified_unknown: 1, no_evidence: 1 } },
  live: { live: 25, excluded: 1, unknown: 1 },
};

const FULL = {
  users_total: 10, users_new_7d: 1, facilities_total: 2, facilities_new_7d: 0, horses_total: 5, horses_new_7d: 1,
  subs_active: 22, subs_trialing: 1, subs_past_due: 2, approvals_pending: 0, mrr_cents: 65482,
  mrr_definition: "net recurring value", recurring_revenue: SUMMARY, _partial: false, _unavailable: [],
  _coverage: { observed: 11, expected: 11 }, _data_through: "2026-10-19T04:00:00+00:00", _generated_at: "2026-10-19T04:00:00+00:00",
};

test("the headline is the USD actual subtotal and the card states the label", () => {
  render(<AdminKpiCards kpis={FULL} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("$654.82");
  expect(screen.getByTestId("admin-kpi-mrr")).toHaveTextContent("Recurring revenue (active, actual, USD)");
  expect(screen.getByTestId("admin-kpi-mrr-label")).toHaveTextContent("Provisional — derived exclusions; classification incomplete");
});

test("estimates, unknown facts, other currencies (both buckets), conditional value and population are disclosed", () => {
  render(<AdminKpiCards kpis={FULL} loading={false} error={null} />);
  const detail = screen.getByTestId("admin-kpi-mrr-detail");
  expect(detail).toHaveTextContent("USD active (counted): 6 actual; estimated $91.66 (2, catalog list price, not in the headline).");
  expect(screen.getByTestId("admin-kpi-mrr-all-currencies")).toHaveTextContent("All currencies and rows without a currency (subscription rows): active 2 at zero, 8 unknown; past-due 0 at zero, 0 unknown.");
  expect(screen.getByTestId("admin-kpi-mrr-unknown")).toHaveTextContent("8 unknown");
  expect(detail).toHaveTextContent("USD past-due (separate): $99.99 actual (1); estimated $41.66 (1).");
  expect(screen.getByTestId("admin-kpi-mrr-currencies")).toHaveTextContent("EUR: active €89.99 actual (1), est. €0.00 (0); past-due €0.00 actual (0), est. €0.00 (0)");
  expect(screen.getByTestId("admin-kpi-mrr-unknown-reasons")).toHaveTextContent("Unknown facts (8 across 8 subscriptions): discount_unknown 1, currency_missing 1, cycle_missing 1, cycle_unrecognised 1, plan_unknown 1, livemode_unknown 1, population_classified_unknown 1, population_no_evidence 1. Live mode: 25 live, 1 excluded, 1 unknown.");
  expect(screen.getByTestId("admin-kpi-mrr-conditional")).toHaveTextContent("Not counted (population or live mode unknown), value of rows whose population or live mode is unknown, by currency, bucket and basis; never summed into a subtotal: USD: active $299.97 actual (3), est. $0.00 (0); past-due $0.00 actual (0), est. $0.00 (0).");
  expect(detail).toHaveTextContent("Excluded: trialing 1, cancelled 1, other status 1, sandbox 1, test mode 0, population 2 (uat 1, synthetic 1).");
  expect(screen.getByTestId("admin-kpi-mrr-population")).toHaveTextContent("Population coverage (subscription rows, classified through each row's billing workspace; not a count of workspaces or customers): 23 billed to a classified customer, 2 excluded, 2 unknown (classified_unknown 1, no_evidence 1).");
});

test("an EUR-only past-due subscription is shown even when every USD figure is zero (R-461-06)", () => {
  const eurPastDue = { ...SUMMARY, currencies: { eur: { active: block(), past_due: block(12345, 1) } }, conditional_value: {},
                       unknown: { active: 0, past_due: 0, reasons: {} }, zero: { active: 0, past_due: 0 } };
  render(<AdminKpiCards kpis={{ ...FULL, mrr_cents: 0, recurring_revenue: eurPastDue }} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("$0.00");
  expect(screen.getByTestId("admin-kpi-mrr-currencies")).toHaveTextContent("EUR: active €0.00 actual (0), est. €0.00 (0); past-due €123.45 actual (1), est. €0.00 (0)");
  expect(screen.queryByTestId("admin-kpi-mrr-conditional")).toBeNull();
});

test("mixed USD and EUR with estimates in both buckets and conditional EUR value are each rendered", () => {
  const mixed = { ...SUMMARY,
    currencies: { usd: { active: block(1000, 1, 500, 1), past_due: block(200, 1, 300, 1) }, eur: { active: block(700, 1, 0, 0), past_due: block(0, 0, 400, 1) } },
    conditional_value: { eur: { active: block(0, 0, 999, 1), past_due: block(50, 1) } } };
  render(<AdminKpiCards kpis={{ ...FULL, mrr_cents: 1000, recurring_revenue: mixed }} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-currencies")).toHaveTextContent("EUR: active €7.00 actual (1), est. €0.00 (0); past-due €0.00 actual (0), est. €4.00 (1)");
  expect(screen.getByTestId("admin-kpi-mrr-conditional")).toHaveTextContent("EUR: active €0.00 actual (0), est. €9.99 (1); past-due €0.50 actual (1), est. €0.00 (0)");
  expect(screen.getByTestId("admin-kpi-mrr-detail")).toHaveTextContent("USD past-due (separate): $2.00 actual (1); estimated $3.00 (1)");
});

test("a failed read shows unavailable with no detail line, never 0", () => {
  const partial = { ...FULL, mrr_cents: null, recurring_revenue: null, _partial: true, _unavailable: ["mrr_cents"], _coverage: { observed: 10, expected: 11 } };
  render(<AdminKpiCards kpis={partial} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("unavailable");
  expect(screen.queryByTestId("admin-kpi-mrr-detail")).toBeNull();
});

test("a genuine zero headline still shows its unknown count", () => {
  const zero = { ...FULL, mrr_cents: 0, recurring_revenue: { ...SUMMARY, currencies: {}, conditional_value: {}, unknown: { active: 3, past_due: 0, reasons: { livemode_unknown: 3 } } } };
  render(<AdminKpiCards kpis={zero} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("$0.00");
  expect(screen.getByTestId("admin-kpi-mrr-unknown")).toHaveTextContent("3 unknown");
  expect(screen.queryByTestId("admin-kpi-mrr-currencies")).toBeNull();
});

test("count labels carry their grain: rows per workspace, zero and unknown across all currencies (R-461-D03)", () => {
  // One workspace with two subscriptions; an EUR-only explicit zero; an EUR-only unknown discount; a row without a currency.
  const grain = { ...SUMMARY, count_grain: "subscription rows", currencies: { usd: { active: block(9999, 1), past_due: block() } },
    zero: { active: 1, past_due: 0 }, unknown: { active: 2, past_due: 0, reasons: { discount_unknown: 1, currency_missing: 1 } },
    conditional_value: {}, population: { included: 4, excluded: 0, unknown: 0, not_evaluated: 0, unknown_reasons: {} } };
  render(<AdminKpiCards kpis={{ ...FULL, mrr_cents: 9999, recurring_revenue: grain }} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-mrr-population")).toHaveTextContent("Population coverage (subscription rows, classified through each row's billing workspace; not a count of workspaces or customers): 4 billed to a classified customer");
  expect(screen.getByTestId("admin-kpi-mrr-population")).not.toHaveTextContent("(billing workspaces)");
  expect(screen.getByTestId("admin-kpi-mrr-all-currencies")).toHaveTextContent("All currencies and rows without a currency (subscription rows): active 1 at zero, 2 unknown");
  expect(screen.getByTestId("admin-kpi-mrr-detail")).toHaveTextContent("USD active (counted): 1 actual; estimated $0.00 (0, catalog list price, not in the headline).");
  expect(screen.getByTestId("admin-kpi-mrr-detail")).not.toHaveTextContent("not in the headline); 1 at zero");
  expect(screen.getByTestId("admin-kpi-mrr-unknown-reasons")).toHaveTextContent("discount_unknown 1, currency_missing 1");
});
