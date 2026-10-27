// FF-22-R003: barn pay rules and the regular and overtime hours they give.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import PayrollRulesCard from "./PayrollRulesCard";

beforeEach(() => jest.resetAllMocks());
const RULES = { breaks: "unpaid", rounding_minutes: 0, overtime_weekly_hours: null, workweek_starts: "monday", version: 2,
  effective_from: "0001-01-01", scheduled: [] };
const caps = (extra) => (url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, can_set: true, unavailable: {}, ...extra } : RULES });

test("renders nothing with the switch off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = render(<PayrollRulesCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("management saves rounding, paid breaks and a weekly overtime threshold", async () => {
  api.get.mockImplementation(caps());
  api.put.mockResolvedValue({ data: {} });
  render(<PayrollRulesCard />);
  // The date first: choosing it shows the rules in force then, which the edits below change.
  fireEvent.change(await screen.findByLabelText("From (start of a workweek)"), { target: { value: "2026-11-02" } });
  fireEvent.change(screen.getByLabelText("Breaks"), { target: { value: "paid" } });
  fireEvent.change(screen.getByLabelText("Rounding"), { target: { value: "15" } });
  fireEvent.change(screen.getByLabelText("Overtime after (hours a week)"), { target: { value: "40" } });
  fireEvent.click(screen.getByText("Save pay rules"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/payroll-rules", { version: 2, breaks: "paid", rounding_minutes: 15,
    overtime_weekly_hours: 40, workweek_starts: "monday", effective_from: "2026-11-02" }));
});

test("shows regular and overtime hours per person per week", async () => {
  api.get.mockImplementation(caps({ can_set: false }));
  api.post.mockResolvedValue({ data: { weeks_cover: { start_date: "2026-10-05", end_date: "2026-10-11" }, timezone: "UTC",
    estimate_label: "Estimate for your payroll provider",
    weeks: [{ staff_user_id: "g1", staff_name: "Gail", week_start: "2026-10-05", regular_hours: 40, overtime_hours: 1.25, recorded_minutes: 2475,
      entries_open: 1, entries_needing_review: 0 }], entries_unattributed: 0, basis_note: "Computed under this barn's pay settings." } });
  render(<PayrollRulesCard />);
  expect(await screen.findByLabelText("Breaks")).toBeDisabled();
  expect(screen.queryByText("Save pay rules")).toBeNull();
  fireEvent.click(screen.getByText("Compute hours"));
  expect(await screen.findByTestId("payroll-week-g1-2026-10-05")).toHaveTextContent("40.00");
  expect(screen.getByTestId("payroll-week-g1-2026-10-05")).toHaveTextContent("1.25");
  expect(screen.getByTestId("payroll-week-g1-2026-10-05")).toHaveTextContent("1 open, 0 need review");
  expect(screen.getByTestId("payroll-week-g1-2026-10-05")).toHaveTextContent("2475");
  expect(screen.getByTestId("payroll-estimate-label")).toHaveTextContent("Estimate for your payroll provider");
});

test("saving needs the date the rules apply from", async () => {
  api.get.mockImplementation(caps());
  render(<PayrollRulesCard />);
  fireEvent.click(await screen.findByText("Save pay rules"));
  expect(api.put).not.toHaveBeenCalled();
});

test("the rule fields open only once the date is chosen, so choosing it never undoes an edit", async () => {
  api.get.mockImplementation(caps());
  render(<PayrollRulesCard />);
  expect(await screen.findByLabelText("Breaks")).toBeDisabled();
  fireEvent.change(screen.getByLabelText("From (start of a workweek)"), { target: { value: "2026-11-02" } });
  expect(screen.getByLabelText("Breaks")).not.toBeDisabled();
});

test("changing the date keeps edits, and a refused save keeps the form", async () => {
  api.get.mockImplementation(caps());
  api.put.mockRejectedValue({ response: { status: 422, data: { detail: "choose a Sunday" } } });
  render(<PayrollRulesCard />);
  fireEvent.change(await screen.findByLabelText("From (start of a workweek)"), { target: { value: "2026-11-02" } });
  fireEvent.change(screen.getByLabelText("Rounding"), { target: { value: "15" } });
  fireEvent.change(screen.getByLabelText("From (start of a workweek)"), { target: { value: "2026-11-09" } });
  expect(screen.getByLabelText("Rounding")).toHaveValue("15");
  fireEvent.click(screen.getByText("Save pay rules"));
  await waitFor(() => expect(api.put).toHaveBeenCalled());
  expect(screen.getByLabelText("Rounding")).toHaveValue("15");
  expect(screen.getByLabelText("From (start of a workweek)")).toHaveValue("2026-11-09");
});
