import React from "react";
import { render, screen } from "@testing-library/react";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

// FF-32-R001: a bill that is not payable printed its total with money(), which drops cents ("$120 issued",
// "$26.5 issued") while the payable rows beside it read "$26.00 due". The row's issued line now has two decimals, as
// the due line and the balance do. The expanded breakdown (InvoiceBreakdown, InvoiceLineItems) is shared with other
// screens and still formats with money().
const history = (id, total) => ({ id, status: "paid", total, due_date: "2026-10-14", items: [],
  financial_projection: { version: "invoice-financial-projection-v1", invoice_id: id, issuer_kind: "facility", issuer_id: "primary",
    remaining_service_amount_cents: 0, state: "history", currency: "USD", collectable: false, quote: null } });

beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "payer", barn_id: "primary", role: "horse_owner" } });
  api.post.mockResolvedValue({ data: {} });
});

test.each([[120, "$120.00 issued"], [26.5, "$26.50 issued"], [1250, "$1,250.00 issued"]])(
  "a paid bill of %p reads %p in its row, with cents like the due line", async (total, text) => {
    api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? [history("paid1", total)] : {} }));
    render(<OwnerBillingCard />);
    expect(await screen.findByTestId("owner-invoice-paid1")).toHaveTextContent(text);
  });

test("a bill with no projection still shows its issued total with cents", async () => {
  const row = { ...history("bare", 45), status: "open", financial_projection: undefined };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? [row] : {} }));
  render(<OwnerBillingCard />);
  expect(await screen.findByTestId("owner-invoice-bare")).toHaveTextContent("$45.00 issued");
});
