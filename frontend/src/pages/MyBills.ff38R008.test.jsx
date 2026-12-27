import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import MyBills from "./MyBills";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn() },
}));
// As in MyBills.test.jsx: the age-confirmation form's draft journal needs Web Crypto, which jsdom lacks.
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true),
}) }));

// #1820, staging a42952fc. All identifiers here are synthetic test aliases.
// The payer's own invoice has a payment attempt that is not confirmed yet. The
// card shows only what the payer projection says: the issued amount and the
// hold. Keeping the issuer's private draft and its files out of the payer's
// read is the server's boundary (financial_evidence.payer_invoice), tested in
// backend/tests/test_invoice_attachments.py
// (test_ready_private_bytes_save_draft_explicit_review_send_and_current_payer_read);
// this test does not repeat it.
const payer = { id: "qa-payer", role: "horse_owner", barn_id: "qa-barn", minor_status: "adult" };
// Every key core/billing_projection.project_invoice returns for a facility invoice, as it starts them.
const projection = (id, fields) => ({
  version: "invoice-financial-projection-v1", invoice_id: id, issuer_kind: "facility", issuer_id: payer.barn_id,
  currency: "USD", issued_amount_cents: null, remaining_service_amount_cents: null, quote: null,
  state: "review_required", collectable: false, collection_hold: null, payment_basis: "invoice_record",
  settlement_status: null, recorded_refund_cents: null, confirmed_refund_cents: null, recorded_payment_cents: null,
  recorded_credit_cents: null, recorded_discount_cents: null, recorded_return_cents: null,
  returned_payment_fee_due_cents: null, ...fields,
});
// A checkout keeps its claim on the invoice until Stripe's final webhook for its session
// (routes/billing.py: financial_commands.finish(..., release=False)). project_invoice reads that claim before the
// session, so the hold is core/invoice_financial_commands.BUSY, in state pending_confirmation.
const claimHold = "Another payment or adjustment needs confirmation. Refresh this bill; do not submit another payment.";
const invoice = {
  id: "qa-24",
  invoice_number: "QA-24",
  owner_id: payer.id,
  barn_id: payer.barn_id,
  status: "open",
  sent_at: null,
  currency: "USD",
  total: 24,
  // The checkout that made the session stored its $26 quote on the invoice: the $24 and the $2 minimum service fee
  // (routes/billing.checkout_session_record). The payer's read carries these fields (PAYER_INVOICE_FIELDS).
  payment_rail: "card",
  settlement_status: null,
  buyer_price_cents: 2600,
  platform_service_fee_cents: 200,
  amount_charged_cents: 2600,
  discount_cents: 0,
  financial_projection: projection("qa-24", {
    issued_amount_cents: 2400, state: "pending_confirmation", collection_hold: claimHold,
  }),
};
// A different, confirmed example on the same page: $120 paid by card, $126 with its $6 service fee.
const paid = {
  id: "qa-120",
  invoice_number: "QA-120",
  owner_id: payer.id,
  barn_id: payer.barn_id,
  status: "paid",
  sent_at: null,
  currency: "USD",
  total: 120,
  paid_via: "stripe_connect",
  payment_rail: "card",
  settlement_status: null,
  buyer_price_cents: 12600,
  platform_service_fee_cents: 600,
  amount_charged_cents: 12600,
  discount_cents: 0,
  financial_projection: projection("qa-120", {
    issued_amount_cents: 12000, state: "history", remaining_service_amount_cents: 0,
    payment_basis: "processor_record", recorded_refund_cents: 0,
  }),
};

test("the payer can review the issued amount and unconfirmed attempt from their own invoice", async () => {
  useAuth.mockReturnValue({ user: payer });
  const personalInvoices = "/billing/my-invoices";
  const responses = new Map([
    [personalInvoices, [invoice, paid]],
    ["/billing/capabilities", { my_bills: true }],
    ["/billing/age-eligibility", {
      status: "eligible", eligible: true, can_confirm: false,
      evidence_method: "self_declared", policy_id: "billing-age-self-declaration-v1",
    }],
    ["/billing/my-provider-invoices", []],
    ["/provider-invoices/payment-options", { rails: [] }],
    // The payer's own dispute list (FF-27-R008, useDisputes), read by the provider-bills card. None here.
    ["/disputes", { items: [] }],
    ["/billing/my-package-purchases", []],
    // The payer's barn credit (FF-34-R004 PR 1, BarnCreditCard): nothing held and nothing waiting, so the card is empty.
    ["/billing/my-barn-credit", { barn_id: payer.barn_id, balance_cents: 0, entries: [], other_barns: [] }],
    ["/billing/barn-credit-transfers", { transfers: [] }],
  ]);
  api.get.mockImplementation(async (path) => {
    if (!responses.has(path)) throw new Error("Unexpected payer read: " + path);
    return { data: responses.get(path) };
  });

  render(<MemoryRouter initialEntries={["/my-bills?invoice_id=qa-24"]}><MyBills /></MemoryRouter>);
  const row = await screen.findByTestId("owner-invoice-qa-24");
  // ?invoice_id opens the row; its summary carries the reference, the issued amount and the status.
  const summary = within(row).getByRole("button", { expanded: true });
  expect(summary).toHaveTextContent("Invoice QA-24");
  expect(within(summary).getByText("$24.00 issued")).toBeInTheDocument();
  expect(within(summary).getByText("Confirmation pending")).toBeInTheDocument();
  expect(within(row).getByTestId("owner-invoice-hold-qa-24")).toHaveTextContent(claimHold);
  expect(within(row).queryByTestId("owner-invoice-pay-qa-24")).toBeNull();
  expect(api.get).toHaveBeenCalledWith(personalInvoices, expect.objectContaining({
    _expectedUser: payer.id, _expectedBarn: payer.barn_id,
  }));

  // The confirmed $120 invoice is on the page too, in its own row.
  expect(await screen.findByTestId("owner-invoice-qa-120")).toHaveTextContent("Invoice QA-120");

  // QA-24's stored $26 quote is not confirmed as paid, and the $120 invoice and its $126 charge are another example.
  // None of them explains QA-24, so its row shows none of them. textContent joins adjacent elements without a
  // space ("payment receivedNo itemized…"), so the phrases carry no word boundaries, and an amount ends with
  // "not followed by a digit" rather than \b.
  expect(row).not.toHaveTextContent(/\$(?:26|120|126)(?!\d)|paid in full|payment received/i);
  expect(row).not.toHaveTextContent(/you owe|you (?:are responsible|agreed to pay)|failed (?:card|payment)|insufficient funds/i);
  expect(api.get.mock.calls.map(([path]) => path).filter((path) => !responses.has(path))).toEqual([]);
});
