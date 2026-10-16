import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import CompactBillingCard from "./CompactBillingCard";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => v }));
const payload = (extra = {}) => ({ barn_id: "barn", facility_name: "Test barn", status: "ready", has_invoices: true,
  groups: [{ issuer_name: "Test barn", issuer_kind: "facility", currency: "USD", invoice_count: 2,
    amount_due_cents: 12700, service_amount_cents: 12000, platform_fee_cents: 700, overdue_cents: 10500, next_due_date: "2026-10-12" }], ...extra });
const view = () => <MemoryRouter><CompactBillingCard /></MemoryRouter>;
beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "payer", barn_id: "barn", role: "horse_owner" }; });

test("compact amount/dates/issuer link to full bills without a viewed or payment mutation", async () => {
  api.get.mockResolvedValue({ data: payload() });
  render(view());
  expect(screen.getByRole("status")).toHaveTextContent("Loading your balance");
  expect(await screen.findByText("$127.00")).toBeInTheDocument();
  expect(screen.getByText("Overdue: $105.00")).toBeInTheDocument();
  expect(screen.getByText("Next due: 2026-10-12")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "View bills" })).toHaveAttribute("href", "/my-bills");
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls[0][0]).toBe("/billing/my-summary");
  expect(api.post).not.toHaveBeenCalled();
});

test("error and malformed results never say zero; retry can recover", async () => {
  api.get.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({ data: payload({ groups: [], has_invoices: false }) });
  render(view());
  expect(await screen.findByRole("alert")).toHaveTextContent("balance is unavailable");
  expect(screen.queryByText("No amount due")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("No invoices on file")).toBeInTheDocument();
});

test("an old account response never appears in a new context", async () => {
  let finish;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; })).mockResolvedValue({ data: payload({ barn_id: "other", groups: [], has_invoices: true }) });
  const { rerender } = render(view());
  mockUser = { id: "second", barn_id: "other", role: "parent" };
  rerender(view());
  expect(await screen.findByText("No amount due")).toBeInTheDocument();
  await act(async () => finish({ data: payload() }));
  expect(screen.queryByText("$127.00")).not.toBeInTheDocument();
});

test.each(["rider", "trainer", "groom"])("%s does not inherit payer access", (role) => {
  mockUser.role = role;
  render(view());
  expect(screen.queryByTestId("compact-billing-card")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test.each(["minor_13_to_17", "under_13", "unknown"])("%s hides financial data and makes no request", (minor_status) => {
  mockUser.minor_status = minor_status;
  render(view());
  expect(screen.queryByTestId("compact-billing-card")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("reconciliation state retains a bills link without inventing a balance", async () => {
  api.get.mockResolvedValue({ data: payload({ status: "review_required", groups: [] }) });
  render(view());
  expect(await screen.findByText(/Some bills need review/)).toBeInTheDocument();
  expect(screen.queryByText("No amount due")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "View bills" })).toBeInTheDocument();
});

test("removing current financial authority clears already displayed content immediately", async () => {
  api.get.mockResolvedValue({ data: payload() });
  const { rerender } = render(view());
  await screen.findByText("$127.00");
  mockUser = { ...mockUser, minor_status: "unknown" };
  rerender(view());
  expect(screen.queryByText("$127.00")).not.toBeInTheDocument();
});


test("mixed staff with current personal authority uses only the personal summary", async () => {
  mockUser = { ...mockUser, role: "barn_manager", minor_status: "adult", billing_capabilities: { my_bills: true, manage_invoices: true } };
  api.get.mockResolvedValue({ data: payload() });
  render(view());
  await screen.findByText("$127.00");
  expect(api.get.mock.calls.map((call) => call[0])).toEqual(["/billing/my-summary"]);
  expect(screen.getByRole("link", { name: "View bills" })).toHaveAttribute("href", "/my-bills");
});
