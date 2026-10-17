import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
const readyRecovery = () => ({
  status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true),
  guardLeave: (action) => action(),
});
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));

const owner = { id: "owner-1", full_name: "Olive Owner", role: "horse_owner" };
let payerResponse;
let quickItems;
const deferred = () => { let resolve; const promise = new Promise((done) => { resolve = done; }); return { promise, resolve }; };
const openForm = async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
};
const picker = () => screen.getByRole("combobox", { name: "Bill to" });
const expectSubmissionBlocked = () => {
  expect(screen.getByTestId("new-invoice-submit")).toBeDisabled();
  expect(screen.getByTestId("new-invoice-send")).toBeDisabled();
  fireEvent.submit(screen.getByTestId("new-invoice-form"));
  expect(api.post).not.toHaveBeenCalled();
};

beforeEach(() => {
  useProtectedDraft.mockImplementation(readyRecovery);
  payerResponse = () => Promise.resolve({ data: [owner] });
  quickItems = [];
  api.get.mockReset(); api.post.mockReset();
  api.get.mockImplementation((url) => {
    if (url === "/invoices/payers") return payerResponse();
    if (url === "/horses") return Promise.resolve({ data: [{ id: "horse-1", name: "Bella", owner_id: owner.id }] });
    if (url === "/invoices/quick-items") return Promise.resolve({ data: quickItems });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: { id: "invoice-1", invoice_number: "INV-1" } });
});

test("loading disables the payer picker and submission while invoice fields remain editable", async () => {
  const pending = deferred(); payerResponse = () => pending.promise;
  await openForm();
  expect(picker()).toBeDisabled();
  expect(picker()).toHaveAttribute("aria-busy", "true");
  expect(screen.getByText("Loading eligible payers. You can keep editing this invoice.")).toBeInTheDocument();
  await userEvent.type(screen.getByTestId("new-invoice-notes"), "Keep working while loading");
  expectSubmissionBlocked();
  await act(async () => pending.resolve({ data: [owner] }));
  expect(picker()).toBeEnabled();
  expect(picker()).toHaveValue("");
  expect(screen.getByTestId("new-invoice-notes")).toHaveValue("Keep working while loading");
  expect(within(picker()).getByRole("option", { name: "Olive Owner" })).toBeInTheDocument();
});

test.each([
  ["request failure", () => Promise.reject(new Error("unavailable"))],
  ["non-array", () => Promise.resolve({ data: { payers: [] } })],
  ["null row", () => Promise.resolve({ data: [null] })],
  ["missing identity", () => Promise.resolve({ data: [{ full_name: "Unknown" }] })],
  ["invalid display value", () => Promise.resolve({ data: [{ ...owner, full_name: {} }] })],
  ["duplicate identity", () => Promise.resolve({ data: [owner, owner] })],
  ["incomplete assignment", () => Promise.resolve({ data: [{ ...owner, payer_assignment_id: "assignment-1" }] })],
])("%s is unavailable, not a genuine empty eligible list", async (_, response) => {
  payerResponse = response;
  await openForm();
  expect(await screen.findByText(/Could not load eligible payers/)).toBeInTheDocument();
  expect(picker()).toBeDisabled();
  expect(screen.queryByText(/No eligible payers are available in this facility/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Retry payer list" })).toBeEnabled();
  expectSubmissionBlocked();
  expect(api.get.mock.calls.every(([url]) => !url.includes("users") && !url.includes("owners"))).toBe(true);
});

test("a successful empty list explains existing eligibility requirements and can be retried", async () => {
  payerResponse = () => Promise.resolve({ data: [] });
  await openForm();
  expect(await screen.findByText(/No eligible payers are available in this facility/)).toHaveTextContent("adult billing eligibility requirements and have access to this facility");
  expect(screen.getByText(/No eligible payers are available/)).toHaveTextContent("other payers need an accepted billing responsibility");
  expect(screen.queryByText(/Could not load eligible payers/)).not.toBeInTheDocument();
  expect(picker()).toBeDisabled(); expectSubmissionBlocked();
  payerResponse = () => Promise.resolve({ data: [owner] });
  await userEvent.click(screen.getByRole("button", { name: "Retry payer list" }));
  await waitFor(() => expect(picker()).toBeEnabled());
  expect(picker()).toHaveValue("");
  expect(screen.queryByRole("button", { name: "Retry payer list" })).not.toBeInTheDocument();
});

test("refresh failure and retry preserve the selected payer, horse, raw line, dates and notes", async () => {
  quickItems = [{ id: "catalog-board", description: "Catalogue board", unit_amount: 600 }];
  await openForm();
  await userEvent.selectOptions(picker(), owner.id);
  await userEvent.selectOptions(screen.getByTestId("new-invoice-horse"), "horse-1");
  fireEvent.change(screen.getByTestId("new-invoice-issue"), { target: { value: "2026-10-16" } });
  fireEvent.change(screen.getByTestId("new-invoice-due"), { target: { value: "2026-11-02" } });
  fireEvent.change(screen.getByTestId("new-invoice-line-quantity-0"), { target: { value: "1." } });
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "12.");
  await userEvent.type(screen.getByTestId("new-invoice-notes"), "Retain this draft");
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  payerResponse = () => Promise.reject(new Error("offline"));
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  await screen.findByText(/Could not load eligible payers/);
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.click(await screen.findByTestId("quick-item-catalog-board"));
  const assertRetained = () => {
    expect(picker()).toHaveValue(owner.id);
    expect(screen.getByTestId("new-invoice-horse")).toHaveValue("horse-1");
    expect(screen.getByTestId("new-invoice-issue")).toHaveValue("2026-10-16");
    expect(screen.getByTestId("new-invoice-due")).toHaveValue("2026-11-02");
    expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Board");
    expect(screen.getByTestId("new-invoice-line-quantity-0")).toHaveValue("1.");
    expect(screen.getByTestId("new-invoice-line-amount-0")).toHaveValue("12.");
    expect(screen.getByTestId("new-invoice-notes")).toHaveValue("Retain this draft");
    expect(screen.getByTestId("quick-item-catalog-board")).toBeChecked();
  };
  assertRetained(); expectSubmissionBlocked();
  expect(within(picker()).getByRole("option", { name: "Saved payer selection (not currently available)" })).toBeDisabled();
  const retry = deferred(); payerResponse = () => retry.promise;
  const optionReads = () => api.get.mock.calls.filter(([url]) => ["/horses", "/invoices/quick-items"].includes(url)).length;
  const readsBeforeRetry = optionReads();
  await userEvent.click(screen.getByRole("button", { name: "Retry payer list" }));
  expect(picker()).toBeDisabled(); assertRetained();
  await act(async () => retry.resolve({ data: [owner] }));
  assertRetained(); expect(picker()).toBeEnabled();
  expect(optionReads()).toBe(readsBeforeRetry);
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    owner_id: owner.id, horse_id: "horse-1", issue_date: "2026-10-16", due_date: "2026-11-02", notes: "Retain this draft",
    items: [{ description: "Board", quantity: 1, unit_amount: 12 }],
  })));
});

test("a previously selected payer absent from the refreshed list is retained visibly but cannot be submitted", async () => {
  await openForm(); await userEvent.selectOptions(picker(), owner.id);
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  payerResponse = () => Promise.resolve({ data: [{ id: "parent-1", full_name: "Pat Parent", role: "parent" }] });
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  await screen.findByText(/The saved payer selection is not in the current eligible list/);
  expect(picker()).toHaveValue(owner.id); expect(picker()).toBeEnabled(); expectSubmissionBlocked();
  await userEvent.selectOptions(picker(), "parent-1");
  expect(screen.queryByText(/The saved payer selection is not in/)).not.toBeInTheDocument();
  expect(screen.getByTestId("new-invoice-submit")).toBeEnabled();
});

test("late responses from a closed composer cannot replace the current eligible list", async () => {
  const old = deferred(); payerResponse = () => old.promise;
  await openForm();
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  payerResponse = () => Promise.resolve({ data: [owner] });
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  await waitFor(() => expect(picker()).toBeEnabled());
  await act(async () => old.resolve({ data: [] }));
  expect(within(picker()).getByRole("option", { name: "Olive Owner" })).toBeInTheDocument();
  expect(screen.queryByText(/No eligible payers are available/)).not.toBeInTheDocument();
});

test("a recovered missing payer remains private and editable without an invoice creation", async () => {
  let options;
  useProtectedDraft.mockImplementation((value) => {
    if (value.adapter === "invoice_composer") options = value;
    return readyRecovery();
  });
  payerResponse = () => Promise.resolve({ data: [] });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await act(async () => options.onRestore({
    form: { owner_id: owner.id, horse_id: "horse-1", issue_date: "2026-10-16", due_date: "2026-11-02", notes: "Recovered private input" },
    lines: [{ id: "line-retained", description: "Board", quantity: "1.", unit_amount: "12.", placeholder: false }],
  }));
  await screen.findByText(/No eligible payers are available/);
  expect(picker()).toHaveValue(owner.id);
  expectSubmissionBlocked();
  await userEvent.type(screen.getByTestId("new-invoice-notes"), " and more");
  expect(options.value.form.notes).toBe("Recovered private input and more");
  expect(options.value.lines[0]).toEqual(expect.objectContaining({ quantity: "1.", unit_amount: "12." }));
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  expect(screen.queryByTestId("new-invoice-form")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("an unavailable payer list does not block reconciliation of an existing invoice request", async () => {
  let options;
  useProtectedDraft.mockImplementation((value) => {
    if (value.adapter === "invoice_composer") options = value;
    return readyRecovery();
  });
  payerResponse = () => Promise.reject(new Error("offline"));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await act(async () => options.onRestore({ pendingCreate: { request_id: "already-submitted-request" } }));
  await screen.findByText(/Could not load eligible payers/);
  await userEvent.click(screen.getByRole("button", { name: "Check invoice creation" }));
  expect(api.get).toHaveBeenCalledWith("/invoices/create-receipts/already-submitted-request");
  expect(api.post).not.toHaveBeenCalled();
});
