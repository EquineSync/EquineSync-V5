import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
const payable = { id: "good", status: "open", total: 100, due_date: "2026-10-14", items: [],
  financial_projection: { version: "invoice-financial-projection-v1", invoice_id: "good", issuer_kind: "facility", issuer_id: "primary", remaining_service_amount_cents: 10000, state: "payable", currency: "USD", collectable: true,
    quote: { proceeds_cents: 10000, buyer_price_cents: 10500, platform_service_fee_cents: 500 } } };

beforeEach(() => { jest.clearAllMocks(); useAuth.mockReturnValue({ user: { id: "payer", barn_id: "primary", role: "horse_owner" } }); api.post.mockResolvedValue({ data: {} }); });
function show(rows) {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? rows : {} }));
  render(<OwnerBillingCard />);
}

test("list and expanded detail keep original charges while showing the authoritative fee-inclusive amount", async () => {
  show([payable]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("$105.00");
  expect(screen.getByTestId("owner-invoice-good")).toHaveTextContent("$105.00 due");
  expect(screen.getByTestId("owner-invoice-good")).toHaveTextContent("Includes $5.00 service fee");
  await userEvent.click(screen.getByTestId("invoice-expand-good"));
  expect(screen.getByTestId("invoice-total-good")).toHaveTextContent("$100");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["pending_settlement", "returned_payment", "refund_review", "review_required"])("%s is not counted as a payable or zero balance", async (state) => {
  show([payable, { ...payable, id: "held", financial_projection: { ...payable.financial_projection, invoice_id: "held",
    state, currency: "USD", collectable: false, quote: null, collection_hold: "Issuer reconciliation is needed." } }]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("Needs review");
  expect(screen.getByTestId("owner-balance")).not.toHaveTextContent("$105.00");
  expect(screen.getByTestId("owner-next-due")).toHaveTextContent("—");
  expect(screen.getByTestId("owner-invoice-hold-held")).toHaveTextContent("Issuer reconciliation");
  expect(screen.queryByTestId("owner-invoice-pay-held")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a missing projection does not fall back to adding raw issued totals", async () => {
  show([{ ...payable, financial_projection: undefined }]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("Needs review");
  expect(screen.queryByTestId("owner-invoice-pay-good")).not.toBeInTheDocument();
});

test.each([
  { quote: null }, { invoice_id: "different" }, { version: "unknown" },
  { currency: "EUR" }, { issuer_id: "another-facility" },
  { quote: { proceeds_cents: 10000, buyer_price_cents: 10500.5, platform_service_fee_cents: 500 } },
])("a malformed or mismatched projection is held without a render failure: %j", async (change) => {
  show([{ ...payable, financial_projection: { ...payable.financial_projection, ...change } }]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("Needs review");
  expect(screen.queryByTestId("owner-invoice-pay-good")).not.toBeInTheDocument();
});

test("same-endpoint context change hides prior amounts immediately and ignores a late previous-account response", async () => {
  let oldResponse;
  api.get.mockImplementation((url) => url === "/billing/my-invoices"
    ? new Promise((resolve) => { oldResponse = resolve; }) : Promise.resolve({ data: {} }));
  const view = render(<OwnerBillingCard />);
  useAuth.mockReturnValue({ user: { id: "other", barn_id: "other-barn", role: "horse_owner" } });
  api.get.mockResolvedValue({ data: [] });
  view.rerender(<OwnerBillingCard />);
  expect(await screen.findByTestId("owner-billing-empty")).toBeInTheDocument();
  await act(async () => { oldResponse({ data: [{ ...payable, sent_at: "2026-10-14" }] }); });
  expect(screen.queryByTestId("owner-invoice-good")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
