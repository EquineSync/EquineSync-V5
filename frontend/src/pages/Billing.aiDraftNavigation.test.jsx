import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready" }) }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => () => null);
jest.mock("../components/AiInvoiceDraftPanel", () => {
  const React = require("react");
  return ({ onOpenDraft }) => {
    const [error, setError] = React.useState("");
    return <div><button onClick={() => onOpenDraft("created-draft").catch((failure) => setError(failure.message))}>Open prepared INV0042</button>{error && <p role="alert">{error}</p>}</div>;
  };
});
const draft = { id: "created-draft", invoice_number: "INV0042", owner_id: "payer", owner_name: "Synthetic Payer", status: "draft",
  issue_date: "2026-10-17", due_date: "2026-11-01", total: 50, items: [{ description: "Reviewed lesson", quantity: 2, unit_amount: 25 }] };
let scroll;
beforeEach(() => {
  jest.clearAllMocks(); scroll = jest.fn(); HTMLElement.prototype.scrollIntoView = scroll;
  api.get.mockResolvedValue({ data: [] });
});
afterEach(() => { delete HTMLElement.prototype.scrollIntoView; });
test("Open draft reloads the authorized list, expands exact group/details and focuses once without Send", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>); await screen.findByText("No invoices yet.");
  api.get.mockResolvedValueOnce({ data: [draft] }); fireEvent.click(screen.getByText("Open prepared INV0042"));
  const row = await screen.findByTestId("invoice-row-created-draft");
  await screen.findByTestId("invoice-detail-created-draft");
  expect(row).toHaveFocus(); expect(screen.getByTestId("invoice-group-toggle-payer")).toHaveAttribute("aria-expanded", "true");
  expect(scroll).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("invoice-group-toggle-payer")); fireEvent.click(screen.getByTestId("invoice-group-toggle-payer"));
  expect(scroll).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("new-invoice-toggle")).toBeInTheDocument();
});
test("a draft absent from the authorized list is not guessed or opened", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>); await screen.findByText("No invoices yet.");
  api.get.mockResolvedValueOnce({ data: [{ ...draft, id: "another-draft" }] }); fireEvent.click(screen.getByText("Open prepared INV0042"));
  await screen.findByRole("alert"); expect(screen.queryByTestId("invoice-row-created-draft")).not.toBeInTheDocument();
  expect(scroll).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});
test("Open draft uses the current horse grouping without changing manual grouping preference", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>); await screen.findByText("No invoices yet.");
  fireEvent.click(screen.getByTestId("group-by-horse"));
  api.get.mockResolvedValueOnce({ data: [{ ...draft, horse_id: "horse", horse_name: "Juniper" }] });
  fireEvent.click(screen.getByText("Open prepared INV0042"));
  await waitFor(() => expect(screen.getByTestId("invoice-row-created-draft")).toHaveFocus());
  expect(screen.getByTestId("group-by-horse")).toHaveAttribute("aria-checked", "true");
  expect(screen.getByTestId("invoice-group-toggle-horse")).toHaveAttribute("aria-expanded", "true"); expect(api.post).not.toHaveBeenCalled();
});

test("a successful authorized Open draft refresh clears a prior payment-summary load error", async () => {
  let invoiceReads = 0;
  api.get.mockImplementation(async (path) => {
    if (path === "/invoices") {
      invoiceReads += 1;
      if (invoiceReads === 1) throw new Error("Synthetic initial list failure");
      return { data: [draft] };
    }
    return { data: [] };
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await screen.findByText("Could not refresh payment totals.");
  fireEvent.click(screen.getByText("Open prepared INV0042"));
  await waitFor(() => expect(screen.getByTestId("invoice-row-created-draft")).toHaveFocus());
  expect(screen.queryByText("Could not refresh payment totals.")).not.toBeInTheDocument();
  expect(screen.getByTestId("billing-recorded-payments")).toHaveTextContent("$0.00");
  expect(api.post).not.toHaveBeenCalled();
});
