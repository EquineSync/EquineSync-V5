// FF-34-R004 PR 2 (item 6 on #1670): Billing mounts the payer's barn credit panel in an issued invoice's row, and
// never in a draft's. The panel itself is tested in components/InvoiceBarnCredit.test.jsx.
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
jest.mock("../components/InvoiceBarnCredit", () => ({ invoice }) => <p data-testid={`barn-credit-panel-${invoice.id}`}>Barn credit for {invoice.id}</p>);

const aging = (due_date, state = "current") => ({ version: "facility-invoice-aging-v1", basis: "issuance_snapshot", issuer_timezone: "America/Chicago", due_date, state });
const invoice = (id = "partial", overrides = {}) => ({
  id, barn_id: "barn-a", owner_id: "owner", owner_name: "Alex", horse_id: "horse", horse_name: "Juniper",
  aging_projection: aging("2026-11-01"), status: "open", currency: "USD", total: 695, subtotal: 695, issue_date: "2026-10-14", due_date: "2026-11-01",
  items: [{ description: "Board", quantity: 1, unit_amount: 600, amount: 600 }, { description: "Feed", quantity: 2, unit_amount: 25, amount: 50 }, { description: "Manual", quantity: 1, unit_amount: 45, amount: 45 }],
  financial_ledger: { entries: [{ kind: "external_payment", amount_cents: 10000 }] },
  financial_projection: {
    version: "invoice-financial-projection-v1", invoice_id: id, issuer_kind: "facility", issuer_id: "barn-a", currency: "USD",
    state: "payable", collectable: true, collection_hold: null, payment_basis: "issuer_reviewed_allocation_ledger",
    issued_amount_cents: 69500, recorded_payment_cents: 10000, recorded_credit_cents: 0, recorded_return_cents: 0,
    recorded_refund_cents: 0, returned_payment_fee_due_cents: 0, remaining_service_amount_cents: 59500,
    quote: { proceeds_cents: 59500, platform_service_fee_cents: 2975, buyer_price_cents: 62475 },
  }, ...overrides,
});
const show = async rows => {
  api.get.mockResolvedValue({ data: rows });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await screen.findByTestId("invoice-group-toggle-owner");
  await userEvent.click(screen.getByTestId("invoice-group-toggle-owner"));
};
beforeEach(() => jest.clearAllMocks());

test("an issued invoice's open row holds the payer's barn credit panel, for that invoice", async () => {
  await show([invoice("issued")]);
  expect(screen.queryByTestId("barn-credit-panel-issued")).not.toBeInTheDocument();   // only once the row is open
  await userEvent.click(screen.getByTestId("invoice-expand-issued"));
  expect(screen.getByTestId("barn-credit-panel-issued")).toHaveTextContent("Barn credit for issued");
});

test("a draft's row has no barn credit panel", async () => {
  await show([invoice("draft-1", { status: "draft" })]);
  await userEvent.click(screen.getByTestId("invoice-expand-draft-1"));
  expect(screen.queryByTestId("barn-credit-panel-draft-1")).not.toBeInTheDocument();
});
