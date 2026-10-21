import React from "react";
import { render, screen, fireEvent, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ProviderReportsCard } from "./ServiceProviderDashboard";
import { api } from "../../lib/api";
import { toast } from "sonner";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null }, fmtDate: () => "synthetic" }));
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockRequestConfig = {};
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockRequestConfig }) }));
let click;
beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true;
  api.get.mockResolvedValue({ data: { items: [{ key: "invoices", label: "Invoices", description: "Own invoices" }] } });
  api.post.mockResolvedValue({ data: new Blob(["SYNTHETIC"]), headers: { "x-equinesync-coverage": "partial_due_to_source_cap" } });
  URL.createObjectURL = jest.fn(() => "blob:synthetic"); URL.revokeObjectURL = jest.fn();
  click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});
afterEach(() => click.mockRestore());
test("provider's supported date range and partial coverage stay explicit", async () => {
  render(<ProviderReportsCard state="granted" />);
  fireEvent.change(screen.getByLabelText("Report start date"), { target: { value: "2026-01-01" } });
  fireEvent.change(screen.getByLabelText("Report end date"), { target: { value: "2026-01-31" } });
  await userEvent.click(await screen.findByRole("button", { name: "Excel file" }));
  expect(api.post.mock.calls[0][1]).toEqual({ format: "xlsx", filters: { start_date: "2026-01-01", end_date: "2026-01-31" } });
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("Partial report"));
  expect(screen.getByText(/horse roster is not date filtered/)).toBeInTheDocument();
  expect(click).toHaveBeenCalledTimes(1); expect(api.post).toHaveBeenCalledTimes(1);
});
test("locked provider gains no export button or date control", async () => {
  await act(async () => render(<ProviderReportsCard state="locked" />));
  expect(screen.queryByRole("button", { name: "Excel file" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Report start date")).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});
test("late changed context cannot deliver a prepared provider file", async () => {
  let resolve; api.post.mockImplementation(() => new Promise((r) => { resolve = r; }));
  render(<ProviderReportsCard state="granted" />);
  await userEvent.click(await screen.findByRole("button", { name: "Excel file" }));
  mockCurrent = false;
  await act(async () => resolve({ data: new Blob(["OLD"]), headers: {} }));
  expect(click).not.toHaveBeenCalled(); expect(toast.success).not.toHaveBeenCalled();
});
