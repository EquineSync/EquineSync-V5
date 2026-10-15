// P01-G (ADM-009): a metric the server could not read is shown as "unavailable", never as 0.
import React from "react";
import { render, screen } from "@testing-library/react";
import AdminKpiCards from "./AdminKpiCards";

const FULL = {
  users_total: 12, users_new_7d: 2, facilities_total: 3, facilities_new_7d: 0, horses_total: 40, horses_new_7d: 5,
  subs_active: 3, subs_trialing: 1, subs_past_due: 0, approvals_pending: 2, mrr_cents: 4497,
  mrr_definition: "booked", _partial: false, _unavailable: [], _coverage: { observed: 11, expected: 11 },
  _data_through: "2026-10-15T01:00:00+00:00", _generated_at: "2026-10-15T01:00:00+00:00",
};

test("a full result shows every number and no partial notice", () => {
  render(<AdminKpiCards kpis={FULL} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-users-value")).toHaveTextContent("12");
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("$44.97");
  expect(screen.queryByTestId("admin-kpi-partial")).toBeNull();
  // R-417-04: coverage is shown for a complete result too, from the response
  expect(screen.getByTestId("admin-kpi-freshness")).toHaveTextContent("Coverage 11/11");
  expect(screen.getByTestId("admin-kpi-freshness")).toHaveTextContent("data through");
  expect(screen.getByTestId("admin-kpi-freshness")).not.toHaveTextContent("unknown");
});

test("when no read succeeded, data through is unknown rather than now", () => {
  const none = { ...FULL, users_total: null, users_new_7d: null, facilities_total: null, facilities_new_7d: null,
                 horses_total: null, horses_new_7d: null, subs_active: null, subs_trialing: null, subs_past_due: null,
                 approvals_pending: null, mrr_cents: null, _partial: true,
                 _unavailable: ["approvals_pending", "facilities_new_7d", "facilities_total", "horses_new_7d", "horses_total", "mrr_cents", "subs_active", "subs_past_due", "subs_trialing", "users_new_7d", "users_total"],
                 _coverage: { observed: 0, expected: 11 }, _data_through: null };
  render(<AdminKpiCards kpis={none} loading={false} error={null} />);
  expect(screen.getByTestId("admin-kpi-freshness")).toHaveTextContent("Coverage 0/11");
  expect(screen.getByTestId("admin-kpi-freshness")).toHaveTextContent("unknown (no valid observation)");
  expect(screen.getByTestId("admin-kpi-partial")).toHaveTextContent("11 of 11 metrics unavailable");
  expect(screen.getByTestId("admin-kpi-partial")).toHaveTextContent("unknown (no valid observation)");
});

test("a null metric reads unavailable, is marked, and the notice names it with coverage", () => {
  const partial = { ...FULL, horses_total: null, horses_new_7d: null, mrr_cents: null, _partial: true,
                    _unavailable: ["horses_new_7d", "horses_total", "mrr_cents"], _coverage: { observed: 8, expected: 11 } };
  render(<AdminKpiCards kpis={partial} loading={false} error={null} />);
  const horses = screen.getByTestId("admin-kpi-horses-value");
  expect(horses).toHaveTextContent("unavailable");
  expect(horses).toHaveAttribute("data-unavailable", "true");
  expect(screen.getByTestId("admin-kpi-mrr-value")).toHaveTextContent("unavailable");
  expect(screen.getByTestId("admin-kpi-users-value")).toHaveTextContent("12");
  const notice = screen.getByTestId("admin-kpi-partial");
  expect(notice).toHaveTextContent("3 of 11 metrics unavailable");
  expect(notice).toHaveTextContent("horses_new_7d, horses_total, mrr_cents");
  expect(notice).toHaveTextContent("Coverage 8/11");
  expect(notice).toHaveTextContent("Unavailable is not zero");
  expect(screen.getByTestId("admin-kpi-freshness")).toHaveTextContent("Coverage 8/11");
  // the horses card shows no "+unavailable last 7 days" trend line
  expect(screen.getByTestId("admin-kpi-horses")).not.toHaveTextContent("last 7 days");
});

test("a genuine zero is still a zero", () => {
  render(<AdminKpiCards kpis={{ ...FULL, subs_past_due: 0 }} loading={false} error={null} />);
  const v = screen.getByTestId("admin-kpi-past_due-value");
  expect(v).toHaveTextContent("0");
  expect(v).not.toHaveAttribute("data-unavailable");
});
