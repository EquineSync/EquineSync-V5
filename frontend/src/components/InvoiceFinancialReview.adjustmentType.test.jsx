// FF-34-R001: the adjustment type is chosen explicitly, and its monetary and nonmonetary
// effect is shown before it can be confirmed.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InvoiceFinancialReview from "./InvoiceFinancialReview";
import { api } from "../lib/api";

const mockExecute = jest.fn(), mockSetError = jest.fn();
const mockCapture = () => () => true, mockRequestConfig = { _expectedUser: "issuer" };
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
let mockOptions;
jest.mock("../hooks/useFinanceEditor", () => ({ __esModule: true, default: options => {
  if (options.adapter === "financial_reconciliation") mockOptions = options;
  return { locked: false, disabled: false, capture: mockCapture, requestConfig: mockRequestConfig, execute: mockExecute, setError: mockSetError };
} }));
jest.mock("./FinanceRecovery", () => () => null);
jest.mock("./InvoiceFinancialEvidence", () => () => null);

const invoice = { id: "inv", owner_id: "owner", status: "open" };
const ledger = { has_ledger: true, projection: { issued_amount_cents: 10000, remaining_service_amount_cents: 10000, currency: "USD" },
  entries: [{ id: "pay-1", kind: "external_payment", amount_cents: 4000, currency: "USD", evidence_reference: "check-40" }] };
const creditEffect = cents => ({ kind: "credit", amount_cents: cents, currency: "USD", moves_money: false, preview_token: `token-${cents}`,
  effect: "Applies a credit, reducing what the payer owes. It is not cash received.",
  external_funds: "EquineSync moves no money. This is a bookkeeping credit.", status_before: "open", status_after: cents === 6000 ? "paid" : "open",
  before: { remaining_service_cents: 6000, returned_fee_due_cents: 0 }, after: { remaining_service_cents: 6000 - cents, returned_fee_due_cents: 0 } });

let previews;
beforeEach(() => {
  jest.clearAllMocks();
  previews = [];
  api.get.mockImplementation(async (url, config) => {
    if (url.endsWith("historical-disclosures")) return { data: [] };
    if (url.endsWith("financial-adjustment-preview")) {
      previews.push(config.params);
      if (config.params.amount_cents === "999999") throw { response: { status: 409, data: { detail: "Allocations exceed the issued obligation or available fee." } } };
      return { data: creditEffect(Number(config.params.amount_cents)) };
    }
    return { data: ledger };
  });
});
const form = () => within(screen.getByLabelText("Adjustment type").closest("form"));
const confirm = () => screen.getByLabelText("I reviewed this amount and its exact supporting record.");

test("no adjustment type is preselected, and nothing can be recorded until one is chosen", async () => {
  render(<InvoiceFinancialReview invoice={invoice} />);
  expect(await screen.findByLabelText("Adjustment type")).toHaveValue("");
  expect(screen.queryByLabelText("Payment method")).toBeNull();
  expect(confirm()).toBeDisabled();
  expect(form().getByRole("button", { name: "Record adjustment" })).toBeDisabled();
  fireEvent.submit(screen.getByLabelText("Adjustment type").closest("form"));
  expect(mockSetError).toHaveBeenCalledWith("Choose the adjustment type.");
  expect(previews).toEqual([]);
  expect(mockExecute).not.toHaveBeenCalled();
});

test("a chosen credit shows what it records, that no money moves, and the balance before and after, before it can be confirmed", async () => {
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "credit");
  expect(confirm()).toBeDisabled();  // nothing previewed yet
  await userEvent.type(form().getByLabelText("Amount in cents"), "2500");
  const effect = await screen.findByTestId("adjustment-effect-inv");
  expect(effect).toHaveTextContent("Applies a credit, reducing what the payer owes. It is not cash received. EquineSync moves no money.");
  expect(effect).toHaveTextContent("Remaining service amount: 60.00 → 35.00 USD");
  expect(previews.at(-1)).toEqual({ kind: "credit", amount_cents: "2500", related_entry_id: undefined, credit_note_id: undefined, evidence_reference: undefined });
  await userEvent.type(form().getByLabelText("Evidence reference"), "credit-memo-7");
  await userEvent.type(form().getByLabelText("Reason"), "Agreed goodwill credit");
  await userEvent.click(confirm());
  await userEvent.click(form().getByRole("button", { name: "Record adjustment" }));
  expect(mockExecute).toHaveBeenCalledWith("adjust", expect.objectContaining({ target_id: "inv",
    payload: expect.objectContaining({ kind: "credit", amount_cents: 2500, preview_token: "token-2500", confirmed: true }) }));
});

test("a change after the preview clears the confirmation, and the new amount is previewed with its status change", async () => {
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "credit");
  await userEvent.type(form().getByLabelText("Amount in cents"), "2500");
  await screen.findByText(/60.00 → 35.00/);
  await userEvent.click(confirm());
  expect(confirm()).toBeChecked();
  fireEvent.change(form().getByLabelText("Amount in cents"), { target: { value: "6000" } });
  expect(confirm()).not.toBeChecked();
  expect(await screen.findByTestId("adjustment-effect-inv")).toHaveTextContent("60.00 → 0.00 USD · Invoice becomes paid");
  expect(previews.at(-1).amount_cents).toBe("6000");
});

test("an adjustment the API would refuse shows why and cannot be confirmed", async () => {
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "credit");
  await userEvent.type(form().getByLabelText("Amount in cents"), "999999");
  expect(await screen.findByRole("alert")).toHaveTextContent("Allocations exceed the issued obligation or available fee.");
  expect(screen.queryByTestId("adjustment-effect-inv")).toBeNull();
  expect(confirm()).toBeDisabled();
});

test("a refund is previewed only once its original payment is chosen", async () => {
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "external_refund");
  await userEvent.type(form().getByLabelText("Amount in cents"), "1000");
  expect(screen.getByText("Enter the amount and the original payment to see this adjustment's effect.")).toBeInTheDocument();
  expect(previews).toEqual([]);
  await userEvent.selectOptions(form().getByLabelText("Original payment allocation"), "pay-1");
  await waitFor(() => expect(previews.at(-1)).toEqual(expect.objectContaining({ kind: "external_refund", amount_cents: "1000", related_entry_id: "pay-1" })));
});


test("after a rejection or reviewed current values, the effect is read again for the same inputs", async () => {
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "credit");
  await userEvent.type(form().getByLabelText("Amount in cents"), "2500");
  await screen.findByTestId("adjustment-effect-inv");
  const before = previews.length;
  const { act } = require("@testing-library/react");
  act(() => { mockOptions.onRestore({ form: mockOptions.form }); });  // what onRejected and acceptReviewedSource do
  await waitFor(() => expect(previews.length).toBe(before + 1));
  expect(await screen.findByTestId("adjustment-effect-inv")).toBeInTheDocument();
  expect(confirm()).toBeEnabled();
});

test("choosing another type drops a credit note chosen for a credit", async () => {
  api.get.mockImplementation(async (url, config) => {
    if (url.endsWith("historical-disclosures")) return { data: [] };
    if (url.endsWith("financial-adjustment-preview")) { previews.push(config.params); return { data: creditEffect(Number(config.params.amount_cents)) }; }
    return { data: { ...ledger, credit_notes: [{ id: "cn-1", total: 10, currency: "USD" }] } };
  });
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "credit");
  await userEvent.selectOptions(form().getByLabelText("Existing credit note (optional)"), "cn-1");
  await userEvent.selectOptions(screen.getByLabelText("Adjustment type"), "returned_fee_payment");
  await userEvent.type(form().getByLabelText("Amount in cents"), "100");
  await waitFor(() => expect(previews.at(-1)).toEqual(expect.objectContaining({ kind: "returned_fee_payment", credit_note_id: undefined })));
});

test("a ledger-less invoice saves its historical reconciliation with its own confirmation, though it cannot be previewed", async () => {
  api.get.mockImplementation(async url => {
    if (url.endsWith("historical-disclosures")) return { data: [] };
    if (url.endsWith("financial-adjustment-preview")) throw { response: { status: 409, data: { detail: "This legacy balance needs explicit source reconciliation before allocation." } } };
    return { data: { has_ledger: false, projection: { issued_amount_cents: 10000, remaining_service_amount_cents: 0, currency: "USD" }, entries: [] } };
  });
  render(<InvoiceFinancialReview invoice={{ ...invoice, status: "paid" }} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "external_payment");
  await userEvent.type(form().getByLabelText("Amount in cents"), "10000");
  await userEvent.type(form().getByLabelText("Evidence reference"), "historic-check-1");
  await userEvent.type(form().getByLabelText("Reason"), "Reconcile the paid legacy invoice");
  expect(await screen.findByRole("alert")).toHaveTextContent("needs explicit source reconciliation");
  expect(confirm()).toBeDisabled();  // a single adjustment still needs its preview
  await userEvent.click(screen.getByText("Reconcile historical allocations"));
  await userEvent.click(screen.getByRole("button", { name: "Add to historical allocations" }));
  const legacy = screen.getByLabelText("I reviewed these historical allocations and their exact supporting records.");
  await userEvent.click(legacy);
  await userEvent.click(screen.getByRole("button", { name: "Save reviewed historical ledger" }));
  expect(mockExecute).toHaveBeenCalledWith("reconcile_legacy", expect.objectContaining({ target_id: "inv",
    payload: expect.objectContaining({ entries: [expect.objectContaining({ kind: "external_payment", amount_cents: 10000 })], confirmed: true }) }));
});

// FF-34-R001 slice B (lead, 1 Nov): discount and reversal; waiver and write-off wait for FF-34-R002.
test("waiver and write-off are listed but cannot be chosen until a second approver exists", async () => {
  render(<InvoiceFinancialReview invoice={invoice} />);
  const select = await screen.findByLabelText("Adjustment type");
  for (const name of ["Waiver (needs a second approver; not available yet)", "Write-off (needs a second approver; not available yet)"]) {
    expect(within(select).getByRole("option", { name })).toBeDisabled();
  }
  expect(within(select).getByRole("option", { name: "Discount" })).toBeEnabled();
});

test("a reversal picks the entry recorded in error, takes its whole amount, and is previewed before it is confirmed", async () => {
  const entries = [
    { id: "pay-1", kind: "external_payment", amount_cents: 4000, currency: "USD", evidence_reference: "check-40" },
    { id: "proc-1", kind: "processor_payment", amount_cents: 2000, currency: "USD", evidence_reference: "pi_1", payment_basis: "verified_processor_terminal_event" },
    { id: "cr-1", kind: "credit", amount_cents: 500, currency: "USD", evidence_reference: "memo" },
    { id: "rev-1", kind: "reversal", amount_cents: 500, currency: "USD", evidence_reference: "undo-memo", related_entry_id: "cr-1" },
    { id: "cr-note", kind: "credit", amount_cents: 700, currency: "USD", evidence_reference: "note", credit_note_id: "note-1" },
  ];
  api.get.mockImplementation(async (url, config) => {
    if (url.endsWith("historical-disclosures")) return { data: [] };
    if (url.endsWith("financial-adjustment-preview")) {
      previews.push(config.params);
      return { data: { kind: "reversal", amount_cents: 4000, currency: "USD", preview_token: "token-rev", moves_money: false,
        effect: "Undoes one entry recorded in error, as if it had not been recorded. The original stays in the history.",
        external_funds: "EquineSync moves no money. This is a bookkeeping correction.", status_before: "open", status_after: "open",
        before: { remaining_service_cents: 6000, returned_fee_due_cents: 0 }, after: { remaining_service_cents: 10000, returned_fee_due_cents: 0 } } };
    }
    return { data: { ...ledger, entries } };
  });
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "reversal");
  expect(screen.queryByLabelText("Original payment allocation")).toBeNull();
  const target = screen.getByLabelText("Entry to reverse");
  // Processor-confirmed entries, reversals, entries already reversed and note-backed credits are not offered.
  expect(within(target).getAllByRole("option").map(o => o.value)).toEqual(["", "pay-1"]);
  expect(previews).toEqual([]);
  await userEvent.selectOptions(target, "pay-1");
  expect(form().getByLabelText("Amount in cents (the whole entry)")).toHaveValue("4000");
  expect(await screen.findByTestId("adjustment-effect-inv")).toHaveTextContent("Remaining service amount: 60.00 → 100.00 USD");
  expect(previews.at(-1)).toEqual(expect.objectContaining({ kind: "reversal", amount_cents: "4000", related_entry_id: "pay-1" }));
  // Leaving reversal clears the entry and its amount; coming back starts again.
  await userEvent.selectOptions(screen.getByLabelText("Adjustment type"), "credit");
  expect(form().getByLabelText("Amount in cents")).toHaveValue("");
  await userEvent.selectOptions(screen.getByLabelText("Adjustment type"), "reversal");
  expect(screen.getByLabelText("Entry to reverse")).toHaveValue("");
  await userEvent.selectOptions(screen.getByLabelText("Entry to reverse"), "pay-1");
  await screen.findByTestId("adjustment-effect-inv");
  await userEvent.type(form().getByLabelText("Evidence reference"), "wrong-invoice-note");
  await userEvent.type(form().getByLabelText("Reason"), "Recorded against the wrong invoice");
  await userEvent.click(confirm());
  await userEvent.click(form().getByRole("button", { name: "Record adjustment" }));
  expect(mockExecute).toHaveBeenCalledWith("adjust", expect.objectContaining({ payload: expect.objectContaining({
    kind: "reversal", amount_cents: 4000, related_entry_id: "pay-1", preview_token: "token-rev", confirmed: true }) }));
});

test("a returned-payment fee names the return it was charged for, and another type drops the chosen entry (FU-FIN-03)", async () => {
  const returned = { ...ledger, entries: [...ledger.entries,
    { id: "ret-1", kind: "payment_returned", amount_cents: 4000, currency: "USD", evidence_reference: "bank-return-1", related_entry_id: "pay-1" }] };
  api.get.mockImplementation(async (url, config) => {
    if (url.endsWith("historical-disclosures")) return { data: [] };
    if (url.endsWith("financial-adjustment-preview")) { previews.push(config.params); return { data: creditEffect(Number(config.params.amount_cents)) }; }
    return { data: returned };
  });
  render(<InvoiceFinancialReview invoice={invoice} />);
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "returned_fee");
  await userEvent.type(form().getByLabelText("Amount in cents"), "2500");
  await waitFor(() => expect(form().getByLabelText("Returned payment this fee is for")).toBeInTheDocument());
  expect(previews).toEqual([]);  // not previewed until its return is chosen
  await userEvent.selectOptions(form().getByLabelText("Returned payment this fee is for"), "ret-1");
  await waitFor(() => expect(previews.at(-1)).toEqual(expect.objectContaining({ kind: "returned_fee", related_entry_id: "ret-1" })));
  await userEvent.selectOptions(screen.getByLabelText("Adjustment type"), "returned_fee_payment");
  await userEvent.type(form().getByLabelText("Amount in cents"), "0");
  await waitFor(() => expect(previews.at(-1)).toEqual(expect.objectContaining({ kind: "returned_fee_payment", related_entry_id: undefined })));
});
