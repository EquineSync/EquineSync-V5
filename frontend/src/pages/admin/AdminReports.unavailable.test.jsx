// P01-G (ADM-009): a report value the server could not read is shown as "unavailable", never 0 or an empty chart.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (iso) => new Date(iso) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "es-platform", role: "horse_owner", platform_role: "platform_admin", email: "p@equinesync.test" }, loading: false }) }));
import { api } from "../../lib/api";
import AdminReports from "./AdminReports";

const META_OK = { _partial: false, _unavailable: [], _coverage: { observed: 6, expected: 6 },
                  _data_through: "2026-10-15T01:00:00+00:00", _generated_at: "2026-10-15T01:00:00+00:00" };

test("null report values read unavailable and each card carries its own partial notice", async () => {
  api.get.mockImplementation((url) => {
    if (url.includes("/reports/usage")) return Promise.resolve({ data: {
      window: "30d", window_days: 30, new_users: 1, new_facilities: 0, new_horses: 2, audit_events: null, denied_events: null,
      new_support_tickets: 1, ...META_OK, _partial: true, _unavailable: ["audit_events", "denied_events"],
      _coverage: { observed: 4, expected: 6 } } });
    if (url.includes("/reports/subscriptions")) return Promise.resolve({ data: {
      window: "30d", window_days: 30, total: 1, new_in_window: 1, by_status: null, by_tier: null, ...META_OK,
      _partial: true, _unavailable: ["by_status", "by_tier"], _coverage: { observed: 2, expected: 4 },
      _data_through: "2026-10-15T02:30:00+00:00" } });
    if (url.includes("/reports/facilities")) return Promise.resolve({ data: {
      window: "30d", window_days: 30, total_facilities: 3, new_facilities_in_window: 0, total_horses: 40,
      facilities_by_status: { active: 3 }, horses_summary: { facilities_with_horses: 2, max_horses_at_facility: 30 },
      ...META_OK, _coverage: { observed: 5, expected: 5 }, _data_through: "2026-10-15T03:45:00+00:00" } });
    return Promise.resolve({ data: {} });
  });
  render(<MemoryRouter><AdminReports /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("report-new-users")).toHaveTextContent("1"));
  expect(screen.getByTestId("report-new-facilities")).toHaveTextContent("0");
  expect(screen.getByTestId("admin-reports-usage-partial")).toHaveTextContent("audit_events, denied_events unavailable");
  expect(screen.getByTestId("admin-reports-usage-partial")).toHaveTextContent("Coverage 4/6");
  expect(screen.getByTestId("report-subs-by-status")).toHaveTextContent("unavailable");
  expect(screen.getByTestId("report-subs-by-status")).toHaveAttribute("data-unavailable", "true");
  expect(screen.getByTestId("admin-reports-subs-partial")).toHaveTextContent("by_status, by_tier unavailable");
  expect(screen.queryByTestId("admin-reports-facilities-partial")).toBeNull();
  expect(screen.getByTestId("report-facilities-by-status")).not.toHaveAttribute("data-unavailable");
  // R-417-04: every card states its own coverage and data-through, complete results included
  const fmt = (iso) => new Date(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
  const usageF = screen.getByTestId("admin-reports-usage-freshness");
  const subsF = screen.getByTestId("admin-reports-subs-freshness");
  const facsF = screen.getByTestId("admin-reports-facilities-freshness");
  expect(usageF).toHaveTextContent("Coverage 4/6");
  expect(usageF).toHaveTextContent(`data through ${fmt("2026-10-15T01:00:00+00:00")}`);
  expect(subsF).toHaveTextContent("Coverage 2/4");
  expect(subsF).toHaveTextContent(`data through ${fmt("2026-10-15T02:30:00+00:00")}`);
  expect(facsF).toHaveTextContent("Coverage 5/5");
  expect(facsF).toHaveTextContent(`data through ${fmt("2026-10-15T03:45:00+00:00")}`);
  expect(usageF.textContent).not.toEqual(subsF.textContent);
  expect(screen.queryAllByText(/unknown \(no valid observation\)/)).toHaveLength(0);
});

test("a report whose reads all failed states an unknown data-through, not now", async () => {
  const allFailed = { window: "30d", window_days: 30, new_users: null, new_facilities: null, new_horses: null,
    audit_events: null, denied_events: null, new_support_tickets: null, _partial: true,
    _unavailable: ["audit_events", "denied_events", "new_facilities", "new_horses", "new_support_tickets", "new_users"],
    _coverage: { observed: 0, expected: 6 }, _data_through: null, _generated_at: "2026-10-15T04:00:00+00:00" };
  api.get.mockImplementation((url) => {
    if (url.includes("/reports/usage")) return Promise.resolve({ data: allFailed });
    return Promise.resolve({ data: { window: "30d", window_days: 30, ...META_OK } });
  });
  render(<MemoryRouter><AdminReports /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("admin-reports-usage-freshness")).toBeInTheDocument());
  const f = screen.getByTestId("admin-reports-usage-freshness");
  expect(f).toHaveTextContent("Coverage 0/6");
  expect(f).toHaveTextContent("unknown (no valid observation)");
  expect(f).not.toHaveTextContent("Oct 15, 2026, 4:00");
  expect(screen.getByTestId("report-new-users")).toHaveTextContent("unavailable");
});
