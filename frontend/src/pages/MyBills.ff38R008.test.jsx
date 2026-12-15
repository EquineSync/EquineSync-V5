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
// hold. Keeping the issuer's evidence (an attachment on another draft) out of
// the payer's read is the server's boundary, financial_evidence.payer_invoice,
// tested in backend/tests/test_invoice_evidence_access.py; this test does not
// repeat it.
const payer = { id: "qa-payer", role: "horse_owner", barn_id: "qa-barn", minor_status: "adult" };
// The hold text core/billing_projection.project_invoice gives an open invoice with a checkout session on it.
const attemptHold = "A payment attempt needs confirmation before another payment.";
const invoice = {
  id: "qa-24",
  invoice_number: "QA-24",
  owner_id: payer.id,
  barn_id: payer.barn_id,
  status: "open",
  sent_at: null,
  currency: "USD",
  total: 24,
  // The shape project_invoice returns for that hold (pending_confirmation).
  financial_projection: {
    version: "invoice-financial-projection-v1",
    invoice_id: "qa-24",
    issuer_kind: "facility",
    issuer_id: payer.barn_id,
    currency: "USD",
    issued_amount_cents: 2400,
    remaining_service_amount_cents: null,
    quote: null,
    state: "pending_confirmation",
    collectable: false,
    collection_hold: attemptHold,
    payment_basis: "invoice_record",
    settlement_status: null,
  },
};

test("the payer can review the issued amount and unconfirmed attempt from their own invoice", async () => {
  useAuth.mockReturnValue({ user: payer });
  const personalInvoices = "/billing/my-invoices";
  const responses = new Map([
    [personalInvoices, [invoice]],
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
  expect(within(summary).getByText("$24 issued")).toBeInTheDocument();
  expect(within(summary).getByText("Confirmation pending")).toBeInTheDocument();
  expect(within(row).getByTestId("owner-invoice-hold-qa-24")).toHaveTextContent(attemptHold);
  expect(within(row).queryByTestId("owner-invoice-pay-qa-24")).toBeNull();
  expect(api.get).toHaveBeenCalledWith(personalInvoices, expect.objectContaining({
    _expectedUser: payer.id, _expectedBarn: payer.barn_id,
  }));

  // The $26 quote was never submitted. The $120 invoice and its $126 gross
  // charge belong to a different, confirmed example. Neither explains QA-24.
  // textContent joins adjacent elements without a space ("payment receivedNo
  // itemized…"), so the phrases carry no word boundaries, and an amount is ended
  // by "not followed by a digit" rather than \b.
  expect(row).not.toHaveTextContent(/\$(?:26|120|126)(?!\d)|paid in full|payment received/i);
  expect(row).not.toHaveTextContent(/you owe|you (?:are responsible|agreed to pay)|failed (?:card|payment)|insufficient funds/i);
  // Nothing priced or started a payment for it.
  expect(api.get.mock.calls.map(([path]) => path).filter((path) => path.endsWith("/fee-preview"))).toEqual([]);
  expect(api.post.mock.calls.map(([path]) => path).filter((path) => path.endsWith("/checkout"))).toEqual([]);
  expect(api.get.mock.calls.map(([path]) => path).filter((path) => !responses.has(path))).toEqual([]);
});
