// FF-32-R001 (m): the manager's invoice row prints its original total with cents, as the owner's card prints the
// same bill, so both read "$26.50" for one bill.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import Billing from "./Billing";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready" }) }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => () => null);

const invoice = { id: "half", barn_id: "barn-a", owner_id: "owner", owner_name: "Alex", horse_id: "horse", horse_name: "Juniper",
  aging_projection: { version: "facility-invoice-aging-v1", basis: "issuance_snapshot", issuer_timezone: "America/Chicago", due_date: "2026-12-31", state: "current" },
  status: "open", currency: "USD", total: 26.5, subtotal: 26.5, issue_date: "2026-12-01", due_date: "2026-12-31",
  items: [{ description: "Hand walk", quantity: 1, unit_amount: 26.5, amount: 26.5 }] };

test("an invoice row prints its original total with cents", async () => {
  api.get.mockResolvedValue({ data: [invoice] });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  expect(screen.getByTestId("invoice-original-amount-half")).toHaveTextContent(/^Original invoice total\$26\.50$/);
});
