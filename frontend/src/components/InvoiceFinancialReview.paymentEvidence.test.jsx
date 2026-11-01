import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InvoiceFinancialReview from "./InvoiceFinancialReview";
import { api } from "../lib/api";

let mockOptions;
const mockExecute = jest.fn(), mockSetError = jest.fn();
const mockCapture = () => () => true, mockRequestConfig = {};
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("../hooks/useFinanceEditor", () => ({ __esModule: true, default: options => {
  if (options.adapter === "financial_reconciliation") mockOptions = options;
  return { locked: false, disabled: false, capture: mockCapture, requestConfig: mockRequestConfig, execute: mockExecute, setError: mockSetError };
} }));
jest.mock("./FinanceRecovery", () => () => null);
const invoice = { id: "invoice", owner_id: "owner", status: "open" };
const ledger = { has_ledger: true, projection: { issued_amount_cents: 69500, remaining_service_amount_cents: 59500, currency: "USD" }, entries: [] };
// FF-34-R001: the effect of the adjustment is read before it can be confirmed.
const effect = { kind: "external_payment", amount_cents: 10000, currency: "USD", effect: "Records a payment the payer made outside EquineSync.",
  external_funds: "EquineSync moves no money. The payment already happened outside EquineSync.", moves_money: false, status_before: "open", status_after: "open",
  before: { remaining_service_cents: 59500, returned_fee_due_cents: 0 }, after: { remaining_service_cents: 49500, returned_fee_due_cents: 0 } };
beforeEach(() => { jest.clearAllMocks(); api.get.mockImplementation(async url => ({ data: url.endsWith("historical-disclosures") ? [] : url.endsWith("financial-adjustment-preview") ? effect : ledger })); });
const show = async () => { render(<InvoiceFinancialReview invoice={invoice} reviewRequest={1} />); await screen.findByText(/Remaining service amount: 595.00/); };
const fill = async () => {
  await userEvent.selectOptions(screen.getByLabelText("Payment method"), "check");
  fireEvent.change(screen.getByLabelText("Date received"), { target: { value: "2026-10-12" } });
  await userEvent.type(screen.getByLabelText("Amount in cents"), "10000");
  await userEvent.type(screen.getByLabelText("Evidence reference"), "Synthetic receipt 100");
  await userEvent.type(within(screen.getByRole("button", { name: "Record payment" }).closest("form")).getByLabelText("Reason"), "Reviewed synthetic check");
  await screen.findByText(/Remaining service amount: 595.00 → 495.00 USD/);
};

test("payment requires explicit review and sends method and received date with one confirmed command", async () => {
  await show(); await fill();
  expect(mockExecute).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Record payment" })).toBeDisabled();
  await userEvent.click(screen.getByLabelText("I reviewed this amount and its exact supporting record."));
  await userEvent.click(screen.getByRole("button", { name: "Record payment" }));
  expect(mockExecute).toHaveBeenCalledTimes(1);
  expect(mockExecute).toHaveBeenCalledWith("adjust", expect.objectContaining({ target_id: "invoice", payload: expect.objectContaining({ amount_cents: 10000, payment_method: "check", received_date: "2026-10-12", confirmed: true }) }));
});

test("restored input retains evidence fields and clears confirmation; changed input must be reviewed again", async () => {
  await show(); await fill();
  await userEvent.click(screen.getByLabelText("I reviewed this amount and its exact supporting record."));
  const retained = { ...mockOptions.form };
  act(() => { mockOptions.setForm(retained); mockOptions.onRestore(); });
  expect(screen.getByLabelText("Payment method")).toHaveValue("check");
  expect(screen.getByLabelText("Date received")).toHaveValue("2026-10-12");
  expect(screen.getByLabelText("Amount in cents")).toHaveValue("10000");
  expect(screen.getByRole("button", { name: "Record payment" })).toBeDisabled();
  expect(mockExecute).not.toHaveBeenCalled();
});

test("missing method or received date cannot become a payment even on direct form submit", async () => {
  await show(); await fill();
  fireEvent.change(screen.getByLabelText("Date received"), { target: { value: "" } });
  await userEvent.click(screen.getByLabelText("I reviewed this amount and its exact supporting record."));
  fireEvent.submit(screen.getByRole("button", { name: "Record payment" }).closest("form"));
  expect(mockExecute).not.toHaveBeenCalled();
  expect(mockSetError).toHaveBeenCalledWith(expect.stringContaining("actual received date"));
});

test("ledger separates external evidence dates from recording time and preserves missing historic metadata", async () => {
  api.get.mockImplementation(async url => ({ data: url.endsWith("historical-disclosures") ? [] : { ...ledger, entries: [
    { id: "new", kind: "external_payment", amount_cents: 10000, currency: "USD", evidence_reference: "Check 101", payment_method: "check", received_date: "2026-10-12", recorded_at: "2026-10-16T20:00:00Z", recorded_by_name: "Synthetic Manager", payment_basis: "issuer_reviewed_external_evidence" },
    { id: "old", kind: "external_payment", amount_cents: 100, currency: "USD", evidence_reference: "Historic receipt", payment_basis: "issuer_reviewed_historical_evidence" },
  ] } }));
  await show();
  expect(screen.getByText(/Method: Check/)).toHaveTextContent("Date received: 2026-10-12 · Recorded at: 2026-10-16T20:00:00Z · Recorded by: Synthetic Manager");
  expect(screen.getByText(/Method: Not recorded/)).toHaveTextContent("Date received: Not recorded");
  expect(screen.getByText(/Recorded outside EquineSync — issuer-reviewed evidence/)).toHaveTextContent("not provider-confirmed settlement");
  expect(mockExecute).not.toHaveBeenCalled();
});
