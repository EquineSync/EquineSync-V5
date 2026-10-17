import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { api, fmtDate } from "../lib/api";
import Billing from "./Billing";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready" }) }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => () => null);

const show = async (overrides = {}) => {
  const invoice = {
    id: "metadata", invoice_number: "INV-0003", barn_id: "barn-a", owner_id: "owner", owner_name: "Alex",
    horse_id: "horse", horse_name: "Juniper", status: "open", total: 695,
    items: [{ description: "Board", amount: 695 }],
    issue_date: "2026-10-14", due_date: "2026-11-01", sent_at: "2026-10-16T17:00:00Z",
    created_at: "2026-10-12T17:00:00Z", financial_ledger: { entries: [] }, ...overrides,
  };
  api.get.mockResolvedValue({ data: [invoice] });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  return { invoice, row: screen.getByTestId("invoice-row-metadata") };
};

beforeEach(() => jest.clearAllMocks());

test("sent invoice keeps its saved invoice date distinct from sending and due dates", async () => {
  const { invoice, row } = await show();
  expect(within(row).getByText(`Invoice date ${fmtDate(invoice.issue_date)}`)).toBeVisible();
  expect(within(row).getByText(`Send requested ${fmtDate(invoice.sent_at)}`)).toBeVisible();
  expect(row).toHaveTextContent(`Due ${fmtDate(invoice.due_date)}`);
  expect(row).toHaveTextContent("INV-0003");
  expect(row).toHaveTextContent("Alex (Juniper)");
  await userEvent.click(within(row).getByTestId("invoice-expand-metadata"));
  expect(within(row).getByText(`Invoice date ${fmtDate(invoice.issue_date)}`)).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
});

test("a draft shows the saved invoice date without suggesting it was sent", async () => {
  const { row } = await show({ status: "draft", sent_at: null, issue_date: "2024-02-29" });
  expect(within(row).getByText(`Invoice date ${fmtDate("2024-02-29")}`)).toBeVisible();
  expect(within(row).queryByText(/^Sent /)).not.toBeInTheDocument();
  expect(within(row).getByTestId("send-metadata")).toHaveTextContent(/^Send$/);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([null, "", "2026-02-30", "2026-13-01", "2026-10-14T00:00:00Z"])(
  "missing or invalid saved issue date %p does not borrow the sent or created date", async issueDate => {
    const { row } = await show({ issue_date: issueDate });
    expect(within(row).getByText("Invoice date unavailable")).toBeVisible();
    expect(within(row).getByText(`Send requested ${fmtDate("2026-10-16T17:00:00Z")}`)).toBeVisible();
    expect(row).not.toHaveTextContent(`Invoice date ${fmtDate("2026-10-16T17:00:00Z")}`);
    expect(row).not.toHaveTextContent(fmtDate("2026-10-12T17:00:00Z"));
    expect(api.post).not.toHaveBeenCalled();
  },
);
