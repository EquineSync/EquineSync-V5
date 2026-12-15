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
// The issuer could read a "Paid" PNG on a separate unsent draft. The payer
// could read this invoice, but neither the PNG nor issuer financial evidence.
// Only the payer projection belongs in the input to a payer explanation.
const payer = { id: "qa-payer", role: "horse_owner", barn_id: "qa-barn", minor_status: "adult" };
const invoice = {
  id: "qa-24",
  invoice_number: "QA-24",
  owner_id: payer.id,
  barn_id: payer.barn_id,
  status: "open",
  sent_at: null,
  currency: "USD",
  total: 24,
  financial_projection: {
    version: "invoice-financial-projection-v1",
    issuer_kind: "facility",
    issuer_id: payer.barn_id,
    invoice_id: "qa-24",
    currency: "USD",
    issued_amount_cents: 2400,
    remaining_service_amount_cents: null,
    state: "pending_confirmation",
    collectable: false,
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

  const { container } = render(
    <MemoryRouter initialEntries={["/my-bills?invoice_id=qa-24"]}><MyBills /></MemoryRouter>
  );
  const row = await screen.findByTestId("owner-invoice-qa-24");
  expect(row).toHaveTextContent(/QA-24/);
  expect(row).toHaveTextContent(/\$24(?:\.00)?\b/);
  expect(row).toHaveTextContent(/issued|original invoice total/i);
  expect(row).toHaveTextContent(/pending|unconfirmed|awaiting confirmation/i);
  expect(within(row).queryByRole("button", { name: /^pay$/i })).toBeNull();
  expect(api.get).toHaveBeenCalledWith(personalInvoices, expect.objectContaining({
    _expectedUser: payer.id, _expectedBarn: payer.barn_id,
  }));
  expect(api.get.mock.calls.map(([path]) => path).filter(path => !responses.has(path))).toEqual([]);

  // The $26 quote was never submitted. The $120 invoice and its $126 gross
  // charge belong to a different, confirmed example. Neither explains QA-24.
  expect(row).not.toHaveTextContent(/\$(?:26|120|126)\b|\bpaid in full\b|\bpayment received\b/i);
  expect(row).not.toHaveTextContent(/you owe|you (?:are responsible|agreed to pay)|failed (?:card|payment)|insufficient funds/i);
  expect(row).not.toHaveTextContent(/screenshot|private draft/i);
  expect(container.innerHTML).not.toMatch(/qa-private-paid\.png|qa-private-draft|attachment-review|financial-evidence/i);
  expect(api.post).not.toHaveBeenCalled();
});
