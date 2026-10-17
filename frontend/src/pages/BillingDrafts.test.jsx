import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import BillingDrafts from "./BillingDrafts";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

let mockUser;
let mockRecovery;
let mockRecoveryOptions;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), warning: jest.fn(), error: jest.fn() } }));
const options = { payers: [{ id: "payer", full_name: "Adult payer", role: "horse_owner" }], horses: [{ id: "horse", name: "Juniper", owner_id: "payer" }], quick_items: [{ id: "catalog", description: "Board", unit_amount: 25 }] };
const view = () => <MemoryRouter><BillingDrafts /></MemoryRouter>;
const open = async () => {
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await waitFor(() => expect(screen.getByTestId("new-invoice-owner")).not.toBeDisabled());
  await userEvent.selectOptions(screen.getByTestId("new-invoice-owner"), "payer");
};
const fill = () => {
  fireEvent.change(screen.getByTestId("new-invoice-line-desc-0"), { target: { value: "Manual care" } });
  fireEvent.change(screen.getByTestId("new-invoice-line-amount-0"), { target: { value: "25" } });
};
beforeEach(() => {
  localStorage.clear();
  mockUser = { id: "staff", barn_id: "barn", role: "groom", minor_status: "adult", billing_capabilities: { draft_invoices: true, manage_invoices: false } };
  mockRecovery = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() };
  useProtectedDraft.mockImplementation((value) => { mockRecoveryOptions = value; return mockRecovery; });
  api.get.mockReset(); api.post.mockReset(); api.delete.mockReset();
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/drafts/options" ? options : [] }));
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { ...body, id: "draft", invoice_number: "INV0001", status: "draft" } }));
});

test("only a current explicit adult draft capability opens the private workspace", () => {
  mockUser.billing_capabilities.draft_invoices = false;
  const result = render(view());
  expect(screen.getByRole("alert")).toHaveTextContent("not available");
  expect(api.get).not.toHaveBeenCalled();
  mockUser = { ...mockUser, minor_status: "minor_13_to_17", billing_capabilities: { draft_invoices: true } };
  result.rerender(view());
  expect(screen.queryByTestId("new-invoice-toggle")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("normal composer Enter creates only a draft using safe options and no other finance surfaces", async () => {
  render(view()); await open(); fill();
  expect(screen.queryByTestId("new-invoice-send")).not.toBeInTheDocument();
  expect(screen.queryByTestId("quick-add-toggle")).not.toBeInTheDocument();
  expect(screen.queryByTestId("quick-item-create")).not.toBeInTheDocument();
  expect(screen.queryByText(/Add attachment/i)).not.toBeInTheDocument();
  fireEvent.submit(screen.getByTestId("new-invoice-form"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({ owner_id: "payer", status: "draft", request_id: expect.any(String), items: [{ description: "Manual care", quantity: 1, unit_amount: 25 }] }), { _expectedUser: "staff", _expectedBarn: "barn" });
  expect(mockRecovery.preserve).toHaveBeenCalledWith(expect.objectContaining({ pendingCreate: expect.objectContaining({ body: expect.objectContaining({ status: "draft" }) }) }));
  expect(api.get.mock.calls.every(([url]) => ["/billing/drafts", "/billing/drafts/options"].includes(url))).toBe(true);
  expect(api.delete).not.toHaveBeenCalled();
});

test("read-only catalogue selection preserves its source without creation or deletion controls", async () => {
  render(view()); await open();
  await userEvent.click(screen.getByRole("button", { name: /Add Board/ }));
  expect(screen.getByTestId("new-invoice-line-0")).toHaveTextContent("Catalogue item");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].items[0]).toEqual(expect.objectContaining({ catalog_item_id: "catalog" }));
  expect(api.delete).not.toHaveBeenCalled();
});

test("unknown create holds the original key and checks only its receipt", async () => {
  api.post.mockRejectedValueOnce(new Error("response lost"));
  render(view()); await open(); fill();
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await screen.findByRole("button", { name: "Check invoice creation" });
  const body = api.post.mock.calls[0][1];
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Manual care");
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith(body.request_id) ? { state: "complete", invoice: { id: "draft", invoice_number: "INV0001", status: "draft" } } : [] }));
  await userEvent.click(screen.getByRole("button", { name: "Check invoice creation" }));
  await waitFor(() => expect(mockRecovery.complete).toHaveBeenCalled());
  expect(api.get).toHaveBeenCalledWith(`/invoices/create-receipts/${body.request_id}`, { _expectedUser: "staff", _expectedBarn: "barn" });
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("restored pending input checks its same request and never automatically posts", async () => {
  render(view()); await screen.findByTestId("new-invoice-toggle");
  act(() => mockRecoveryOptions.onRestore({ form: { owner_id: "payer", issue_date: "2026-10-17", due_date: "", notes: "Retained" }, lines: [{ id: "row", description: "Retained", quantity: "1", unit_amount: "25" }], pendingCreate: { request_id: "retained-request-123", body: { status: "draft" }, mode: "send" } }));
  expect(api.post).not.toHaveBeenCalled();
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("create-receipts") ? { state: "pending" } : options }));
  await userEvent.click(screen.getByRole("button", { name: "Check invoice creation" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invoices/create-receipts/retained-request-123", expect.any(Object)));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Retained");
});

test("retained attachment input is held without attaching or silently removing it", async () => {
  render(view()); await screen.findByTestId("new-invoice-toggle");
  act(() => mockRecoveryOptions.onRestore({ form: { owner_id: "payer", issue_date: "2026-10-17", due_date: "", notes: "", attachment_refs: [{ private_draft_id: "private", private_attachment_id: "file" }] }, lines: [{ id: "row", description: "Care", quantity: "1", unit_amount: "25" }] }));
  await waitFor(() => expect(screen.getByTestId("new-invoice-owner")).not.toBeDisabled());
  fireEvent.submit(screen.getByTestId("new-invoice-form"));
  expect(await screen.findByTestId("new-invoice-error")).toHaveTextContent("attachments that draft preparation cannot share");
  expect(api.post).not.toHaveBeenCalled();
  expect(mockRecoveryOptions.value.form.attachment_refs).toHaveLength(1);
});

test("revoked capability immediately removes private content and fences late reads", async () => {
  let resolve;
  api.get.mockImplementation(() => new Promise((done) => { resolve = done; }));
  const result = render(view());
  mockUser = { ...mockUser, billing_capabilities: { draft_invoices: false } };
  result.rerender(view());
  await act(async () => resolve({ data: [{ id: "late", status: "draft", invoice_number: "Private late invoice" }] }));
  expect(screen.queryByText(/Private late/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("new-invoice-toggle")).not.toBeInTheDocument();
});

test("current authority refusal locks the workspace without widening to full Billing", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  render(view());
  expect(await screen.findByRole("alert")).toHaveTextContent("workspace is locked");
  expect(screen.queryByTestId("new-invoice-toggle")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("late saved response after account change does not publish or complete another context", async () => {
  let resolve;
  api.post.mockImplementation(() => new Promise((done) => { resolve = done; }));
  const result = render(view()); await open(); fill();
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  mockUser = { ...mockUser, id: "other", barn_id: "other-barn" };
  result.rerender(view());
  await act(async () => resolve({ data: { id: "private", invoice_number: "OLD_PRIVATE" } }));
  expect(mockRecovery.complete).not.toHaveBeenCalled();
  expect(screen.queryByText(/OLD_PRIVATE/)).not.toBeInTheDocument();
});
