import React from "react";
import { act, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import Billing from "./Billing";
import fixtures from "./__fixtures__/billingRecordedPayments.json";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready" }) }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => ({ onChanged }) => <button onClick={onChanged}>Refresh recorded evidence</button>);

const clone = value => JSON.parse(JSON.stringify(value));
const panel = () => screen.getByTestId("billing-recorded-payments");
const mount = () => render(<MemoryRouter><Billing /></MemoryRouter>);
beforeEach(() => jest.clearAllMocks());
const show = async rows => {
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/invoices" ? rows : [] }));
  mount();
  await waitFor(() => expect(panel()).not.toHaveTextContent("Loading…"));
};

test("a100 check on an open695 invoice remains100 recorded after a5 credit", async () => {
  await show([fixtures.partial_credit]);
  expect(screen.getByText("Recorded payments (USD)")).toBeVisible();
  expect(panel()).toHaveTextContent("$100.00");
  expect(panel()).not.toHaveTextContent(/\$0\.00|\$695|\$105/);
  expect(panel()).toHaveTextContent("Credits are excluded");
  expect(panel()).toHaveTextContent("not a processor settlement or net revenue report");
  expect(screen.queryByText("Paid (lifetime)")).not.toBeInTheDocument();
  expect(screen.getByTestId("billing-open-balance")).toHaveTextContent("$590.00");
  expect(api.post).not.toHaveBeenCalled();
});

test("paid status with595 in credit still contributes only100 payment", async () => {
  await show([fixtures.credit_paid]);
  expect(panel()).toHaveTextContent("$100.00");
  expect(panel()).not.toHaveTextContent(/\$595|\$695/);
});

test("refunds and returned payments are separate from gross recorded payments", async () => {
  await show([fixtures.refund_return]);
  expect(within(panel()).getByText("$100.00")).toBeVisible();
  expect(panel()).toHaveTextContent("Recorded refunds $20.00");
  expect(panel()).toHaveTextContent("Recorded returned payments $10.00");
  expect(panel()).not.toHaveTextContent("$70.00");
});

test("legacy paid state without an allocation is unavailable, not original amount or zero", async () => {
  await show([fixtures.legacy_paid]);
  expect(panel()).toHaveTextContent("Unavailable1 invoice needs payment review");
  expect(panel()).not.toHaveTextContent(/\$0|\$695/);
});

test("known partial payment plus unknown legacy history is a qualified subtotal", async () => {
  await show([fixtures.partial_credit, fixtures.legacy_paid]);
  expect(panel()).toHaveTextContent("Needs review1 invoice needs payment review · Known recorded payments $100.00");
  expect(panel()).not.toHaveTextContent("$795");
});

test.each(["missing", "held", "pending", "wrong issuer", "wrong currency", "inconsistent allocation", "invalid refund"])("%s payment evidence does not become cash", async variant => {
  const row = clone(fixtures.partial_credit);
  if (variant === "missing") delete row.financial_projection;
  if (variant === "held") row.financial_projection.collection_hold = "Reconcile";
  if (variant === "pending") row.financial_projection.state = "pending_confirmation";
  if (variant === "wrong issuer") row.financial_projection.issuer_id = "other";
  if (variant === "wrong currency") row.financial_projection.currency = "EUR";
  if (variant === "inconsistent allocation") row.financial_projection.remaining_service_amount_cents = 1;
  if (variant === "invalid refund") row.financial_projection.recorded_refund_cents = 10001;
  await show([row]);
  expect(panel()).toHaveTextContent("Unavailable");
  expect(panel()).not.toHaveTextContent(/\$100|\$695|\$0\.00/);
});

test("duplicate invoice identity cannot double a recorded payment", async () => {
  await show([fixtures.partial_credit, fixtures.partial_credit]);
  expect(panel()).toHaveTextContent("Unavailable2 invoices need payment review");
  expect(panel()).not.toHaveTextContent(/\$100|\$200/);
});

test("unissued drafts and standalone credits cannot count as payments", async () => {
  const draft = { ...fixtures.partial_credit, id: "draft", status: "draft", total: 999 };
  const credit = { ...fixtures.partial_credit, id: "credit", status: "credit", total: -500 };
  await show([fixtures.partial_credit, draft, credit]);
  expect(panel()).toHaveTextContent("$100.00");
  expect(panel()).not.toHaveTextContent("review");
});

test("server-confirmed empty allocation ledger can show zero", async () => {
  await show([fixtures.zero_ledger]);
  expect(panel()).toHaveTextContent("$0.00");
  expect(panel()).not.toHaveTextContent("Unavailable");
});

test("unsafe combined totals are unavailable instead of rounded", async () => {
  const big = id => {
    const row = clone(fixtures.credit_paid); row.id = id;
    Object.assign(row.financial_projection, { invoice_id: id, issued_amount_cents: Number.MAX_SAFE_INTEGER,
      recorded_payment_cents: Number.MAX_SAFE_INTEGER, recorded_credit_cents: 0 });
    return row;
  };
  await show([big("a"), big("b")]);
  expect(panel()).toHaveTextContent("Unavailable");
  expect(panel()).toHaveTextContent("exceed the supported summary range");
  expect(panel()).not.toHaveTextContent("$");
});

test("loading and a failed request never claim zero payments", async () => {
  let reject;
  api.get.mockImplementation(() => new Promise((_, no) => { reject = no; }));
  mount();
  expect(panel()).toHaveTextContent("Loading…");
  expect(panel()).not.toHaveTextContent("$0");
  await act(async () => reject(new Error("offline")));
  expect(panel()).toHaveTextContent("UnavailableCould not refresh payment totals");
  expect(panel()).not.toHaveTextContent("$0");
});

test("a malformed list is unavailable; a completed empty list is zero", async () => {
  await show({ unexpected: "payload" });
  expect(panel()).toHaveTextContent("Unavailable");
});

test("a completed empty list has no recorded payments", async () => {
  await show([]);
  expect(panel()).toHaveTextContent("$0.00");
});

test("normal evidence refresh updates the card from server amounts without a write", async () => {
  await show([fixtures.zero_ledger]);
  await userEvent.click(screen.getByTestId("invoice-group-toggle-owner"));
  await userEvent.click(screen.getByTestId("invoice-expand-zero-ledger"));
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/invoices" ? [fixtures.partial_credit] : [] }));
  await userEvent.click(screen.getByRole("button", { name: "Refresh recorded evidence" }));
  await waitFor(() => expect(panel()).toHaveTextContent("$100.00"));
  expect(api.post).not.toHaveBeenCalled();
});
