import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
let mockRecoveryEntries, mockSavedSend;
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: ({ adapter, onRestore }) => {
  const React = require("react"); const restored = React.useRef(false);
  React.useEffect(() => { if (adapter === "invoice_send_attempts" && !restored.current) { restored.current = true; onRestore({ attempts: { combined: mockSavedSend } }); } }, [adapter, onRestore]);
  if (!mockRecoveryEntries[adapter]) mockRecoveryEntries[adapter] = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), update: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: fn => fn() };
  return mockRecoveryEntries[adapter];
} }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), warning: jest.fn(), error: jest.fn() } }));

test("payment rejection cannot clear or rewrite an independently restored timezone-reviewed send", async () => {
  mockRecoveryEntries = {}; mockSavedSend = { request_id: "saved-original-send", issue_date: "2026-10-16", due_date: "2026-11-02", aging_basis_version: "a".repeat(64), attachment_review_hash: "original-attachment-review" };
  useAuth.mockReturnValue({ user: { id: "issuer", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" } });
  const invoice = { id: "combined", invoice_number: "INV-COMBINED", owner_id: "owner", owner_name: "Owner", status: "open", sent_at: "2026-10-16T12:00:00Z", issue_date: "2026-10-16", due_date: "2026-11-02", total: 25, items: [], financial_ledger: { entries: [] } };
  api.get.mockImplementation(async path => {
    if (path === "/invoices") return { data: [invoice] };
    if (path.startsWith("/editor-sources/")) return { data: { source_version: "reviewed-financial-source", review: [] } };
    if (path.endsWith("/financial-ledger")) return { data: { has_ledger: true, projection: { issued_amount_cents: 2500, remaining_service_amount_cents: 2500, currency: "USD" }, entries: [] } };
    if (path.endsWith("/financial-adjustment-preview")) return { data: { kind: "external_payment", currency: "USD", effect: "Records a payment the payer made outside EquineSync.", external_funds: "EquineSync moves no money.", status_before: "open", status_after: "open", before: { remaining_service_cents: 2500, returned_fee_due_cents: 0 }, after: { remaining_service_cents: 1500, returned_fee_due_cents: 0 } } };
    return { data: [] };
  });
  api.post.mockImplementation(async (path, body) => {
    if (path === "/editor-commands/financial_reconciliation/adjust") return { data: { request_id: body.request_id, adapter: "financial_reconciliation", action: "adjust", state: "rejected", rejection_code: "invoice_claim_not_acquired", requires_source_review: true } };
    if (path === "/invoices/combined/send") throw new Error("Synthetic lost send acknowledgement");
    throw new Error("Unexpected mutation");
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  await userEvent.click(screen.getByTestId("invoice-expand-combined"));
  // FF-34-R001: expanding the invoice preselects no adjustment type; the reviewer chooses one.
  await userEvent.selectOptions(await screen.findByLabelText("Adjustment type"), "external_payment");
  const method = await screen.findByLabelText("Payment method");
  await waitFor(() => expect(method).not.toBeDisabled());
  const form = within(method.closest("form"));
  await userEvent.selectOptions(method, "check");
  fireEvent.change(form.getByLabelText("Date received"), { target: { value: "2026-10-16" } });
  fireEvent.change(form.getByLabelText("Amount in cents"), { target: { value: "1000" } });
  fireEvent.change(form.getByLabelText("Evidence reference"), { target: { value: "synthetic-check" } });
  fireEvent.change(form.getByLabelText("Reason"), { target: { value: "Synthetic combined verification" } });
  await screen.findByTestId("adjustment-effect-combined");
  await userEvent.click(form.getByRole("checkbox", { name: "I reviewed this amount and its exact supporting record." }));
  await userEvent.click(form.getByRole("button", { name: "Record payment" }));
  await screen.findByText("This payment was not recorded by this action. Review the current saved information before trying again.");
  expect(form.getByRole("button", { name: "Record payment" })).toBeDisabled();
  expect(form.getByLabelText("Evidence reference")).toHaveValue("synthetic-check");
  expect(mockRecoveryEntries.financial_reconciliation.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ baseVersion: "review-required-after-rejected-payment", pendingCreate: null }));
  expect(mockRecoveryEntries.invoice_send_attempts.complete).not.toHaveBeenCalled();
  expect(screen.getByText(/An invoice notification outcome needs confirmation/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Retry original Send" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/combined/send", mockSavedSend));
  expect(api.post.mock.calls.filter(([path]) => path === "/invoices/combined/send")).toHaveLength(1);
  expect(api.post.mock.calls.filter(([path]) => path.includes("editor-commands"))).toHaveLength(1);
  expect(api.get.mock.calls.some(([path]) => path === "/billing/aging-basis")).toBe(false);
  expect(mockRecoveryEntries.invoice_send_attempts.preserve).toHaveBeenCalledWith({ attempts: { combined: mockSavedSend } });
  expect(mockRecoveryEntries.invoice_send_attempts.complete).not.toHaveBeenCalled();
  expect(mockRecoveryEntries.financial_reconciliation.complete).not.toHaveBeenCalled();
});
