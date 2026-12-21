// Barn staff create, save and send invoices from the Billing page (B4 prep,
// rewritten to the founder's 30 Sep 2026 notes).
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } };
});
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
import useProtectedDraft from "../hooks/useProtectedDraft";
const readyRecovery = () => ({ status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), update: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() });
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import Billing from "./Billing";

const today = new Intl.DateTimeFormat("sv-SE").format(new Date());
let invoices = [];
let quickItems = [];

beforeEach(() => {
  useProtectedDraft.mockImplementation(readyRecovery);
  invoices = [];
  quickItems = [];
  api.get.mockImplementation((url) => {
    if (url === "/invoices") return Promise.resolve({ data: invoices });
    if (url === "/billing/aging-basis") return Promise.resolve({ data: { version: "facility-invoice-aging-v1", basis: "current_facility_setting", basis_version: "d".repeat(64), status: "ready", issuer_timezone: "America/Chicago" } });
    if (url === "/invoices/payers") return Promise.resolve({ data: [{ id: "owner-1", full_name: "Olive Owner", email: "owner@example.com", role: "horse_owner" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Bella", owner_id: "owner-1" }, { id: "h2", name: "Other", owner_id: "owner-2" }] });
    if (url === "/invoices/quick-items") return Promise.resolve({ data: quickItems });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
  api.post.mockImplementation((url, body) => {
    if (url === "/invoices") return Promise.resolve({ data: { ...body, id: "inv-new", invoice_number: "INV-0007" } });
    if (url.endsWith("/send")) return Promise.resolve({ data: { id: "inv-new", invoice_number: "INV-0007", status: "open", sent_at: today,
      delivery: { inbox: true, email: { status: "provider_accepted", provider_accepted: 1, delivered: 0 } } } });
    return Promise.resolve({ data: {} });
  });
  api.delete.mockReset();
  toast.success.mockReset();
  toast.error.mockReset();
  toast.warning.mockReset();
});

const reviewAging = async (id = "inv-new") => {
  await userEvent.click(await screen.findByRole("checkbox", { name: "I reviewed the invoice due date and facility timezone" }));
  await userEvent.click(screen.getByTestId(`send-date-keep-${id}`));
};

const openForm = async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("new-invoice-owner"), "owner-1");
  await userEvent.selectOptions(screen.getByTestId("new-invoice-horse"), "h1");
  await userEvent.type(screen.getByTestId("new-invoice-due"), "2026-10-15");
};

test("saves a draft with the invoice date defaulting to today, without sending", async () => {
  await openForm();
  expect(screen.getByTestId("new-invoice-issue")).toHaveValue(today);
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board, October");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "800");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    owner_id: "owner-1", horse_id: "h1", due_date: "2026-10-15", issue_date: today, status: "draft",
    items: [{ description: "Board, October", quantity: 1, unit_amount: 800 }],
  })));
  expect(api.post).not.toHaveBeenCalledWith(expect.stringContaining("/send"), expect.anything());
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("Draft INV-0007 saved"));
});

test("Send creates the invoice, sends it and confirms who it went to", async () => {
  await openForm();
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board, October");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "800");
  await userEvent.click(screen.getByTestId("new-invoice-send"));
  await reviewAging();
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/inv-new/send", { request_id: expect.any(String), aging_basis_version: "d".repeat(64) }));
  expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({ status: "draft" }));
  expect(toast.success).toHaveBeenCalledWith("Invoice INV-0007 issued to Olive Owner. In-app notice created. Email accepted by the provider; delivery is not confirmed.");
});

test("quick add puts several picked items on the invoice at once", async () => {
  quickItems = [{ id: "q1", description: "Daily Stall Board", unit_amount: 25 }, { id: "q2", description: "Farrier visit", unit_amount: 120 }, { id: "q3", description: "Blanketing", unit_amount: 15 }];
  await openForm();
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.click(await screen.findByTestId("quick-item-q1"));
  await userEvent.click(screen.getByTestId("quick-item-q3"));
  await userEvent.click(screen.getByTestId("quick-add-selected"));
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Daily Stall Board");
  expect(screen.getByTestId("new-invoice-line-amount-0")).toHaveValue("25");
  expect(screen.getByTestId("new-invoice-line-desc-1")).toHaveValue("Blanketing");
  expect(screen.queryByTestId("new-invoice-line-desc-2")).not.toBeInTheDocument();
});

test("refuses to submit without a payer, a due date and a line", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.click(await screen.findByTestId("new-invoice-submit"));
  expect(await screen.findByTestId("new-invoice-error")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("the list groups by owner or horse with names, numbers and sent/viewed states", async () => {
  invoices = [
    { id: "a", invoice_number: "INV-0001", owner_id: "owner-1", owner_name: "Rian Ray", horse_id: "h1", horse_name: "Valencia", items: [{ description: "Daily Board", amount: 25 }], total: 25, status: "open", issue_date: "2026-09-30", sent_at: "2026-09-30T10:00:00Z", viewed_at: null, due_date: "2026-10-02", delivery_state: "sent" },
    { id: "b", invoice_number: "INV-0002", owner_id: "owner-1", owner_name: "Rian Ray", horse_id: "h2", horse_name: "Other", items: [{ description: "Lesson", amount: 60 }], total: 60, status: "paid", issue_date: "2026-09-20", sent_at: "2026-09-20T10:00:00Z", viewed_at: "2026-09-21T10:00:00Z", due_date: "2026-09-25", delivery_state: "paid" },
    { id: "c", invoice_number: "INV-0003", owner_id: "owner-2", owner_name: "Sam Smith", horse_id: null, items: [{ description: "Board", amount: 400 }], total: 400, status: "draft", issue_date: "2026-09-01", sent_at: null, viewed_at: null, due_date: "2026-10-10", delivery_state: "draft" },
  ];
  invoices[0].financial_projection = {
    version: "invoice-financial-projection-v1", invoice_id: "a", issuer_kind: "facility", issuer_id: "primary", currency: "USD",
    state: "payable", collectable: true, collection_hold: null, issued_amount_cents: 2500, remaining_service_amount_cents: 2500,
    payment_basis: "invoice_record", quote: { proceeds_cents: 2500, platform_service_fee_cents: 200, buyer_price_cents: 2700 },
  };
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const rian = await screen.findByTestId("invoice-group-toggle-owner-1");
  expect(rian).toHaveTextContent("Rian Ray");
  expect(rian).toHaveTextContent("2 invoices");
  expect(rian).toHaveTextContent("$25");
  await userEvent.click(rian);
  const rowA = screen.getByTestId("invoice-row-a");
  expect(within(rowA).getByTestId("invoice-number-a")).toHaveTextContent("INV-0001");
  expect(rowA).toHaveTextContent("Daily Board to Rian Ray (Valencia)");
  expect(rowA).toHaveTextContent("Sent, not viewed");
  expect(screen.getByTestId("invoice-row-b")).toHaveTextContent("Paid");

  await userEvent.click(screen.getByTestId("group-by-horse"));
  expect(await screen.findByTestId("invoice-group-toggle-h1")).toHaveTextContent("Valencia");
  expect(screen.getByTestId("invoice-group-toggle-none")).toHaveTextContent("No horse");
});

test("sending an old draft asks whether to move the invoice date to today", async () => {
  invoices = [{ id: "c", invoice_number: "INV-0003", owner_id: "owner-2", owner_name: "Sam Smith", items: [{ description: "Board", amount: 400 }], total: 400, status: "draft", issue_date: "2026-09-01", sent_at: null, viewed_at: null, due_date: "2026-10-10", delivery_state: "draft" }];
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner-2"));
  await userEvent.click(screen.getByTestId("send-c"));
  expect(await screen.findByTestId("send-date-prompt-c")).toHaveTextContent("Change the invoice date to today");
  await userEvent.click(await screen.findByRole("checkbox", { name: "I reviewed the invoice due date and facility timezone" }));
  await userEvent.click(screen.getByTestId("send-date-today-c"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/c/send", { issue_date: today, request_id: expect.any(String), aging_basis_version: "d".repeat(64) }));
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("issued to Sam Smith"));
});

test("a draft may retain its lines without a due date, but Send requires a date", async () => {
  await openForm();
  await userEvent.clear(screen.getByTestId("new-invoice-due"));
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "800");
  await userEvent.click(screen.getByTestId("new-invoice-send"));
  expect(await screen.findByTestId("new-invoice-error")).toHaveTextContent("due date is required before sending");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Board");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({ status: "draft", due_date: "" })));
});

test.each([null, "2026-02-30"])("sending a saved draft with invalid due date %s prompts for an explicit date", async (dueDate) => {
  invoices = [{ id: "date-missing", invoice_number: "INV-0010", owner_id: "owner-1", status: "draft", issue_date: today, due_date: dueDate, items: [], total: 25 }];
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner-1"));
  await userEvent.click(screen.getByTestId("send-date-missing"));
  expect(screen.getByTestId("send-date-keep-date-missing")).toBeDisabled();
  await userEvent.type(screen.getByLabelText("Required invoice due date"), "2026-11-01");
  await reviewAging("date-missing");
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/date-missing/send", { due_date: "2026-11-01", request_id: expect.any(String), aging_basis_version: "d".repeat(64) }));
});

test.each([
  ["disabled", "Email not sent: email sending is disabled."],
  ["sandbox", "Email not sent: restricted by the email sandbox."],
  ["failed", "Email failed."],
  ["unknown", "Email outcome unknown."],
])("shows the %s email outcome without a sent success toast", async (status, text) => {
  await openForm();
  api.post.mockImplementation((url, body) => Promise.resolve({ data: url === "/invoices" ? { ...body, id: "inv-new", invoice_number: "INV-0007" } :
    { id: "inv-new", invoice_number: "INV-0007", delivery: { inbox: true, email: { status } } } }));
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "800");
  await userEvent.click(screen.getByTestId("new-invoice-send"));
  await reviewAging();
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(expect.stringContaining(text)));
  expect(toast.success).not.toHaveBeenCalled();
});

test("send response loss preserves the saved invoice and reuses the same command on retry", async () => {
  await openForm();
  let attempts = 0;
  api.post.mockImplementation((url, body) => {
    if (url === "/invoices") {
      const draft = { id: "inv-retry", invoice_number: "INV-0020", owner_id: "owner-1", status: "draft", issue_date: today, due_date: "2026-10-15", total: 800, items: [] };
      invoices = [draft];
      return Promise.resolve({ data: draft });
    }
    attempts += 1;
    if (attempts === 1) return Promise.reject(new Error("lost response"));
    return Promise.resolve({ data: { id: "inv-retry", invoice_number: "INV-0020", delivery: { inbox: true, email: { status: "provider_accepted" } } } });
  });
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "800");
  await userEvent.click(screen.getByTestId("new-invoice-send"));
  await reviewAging("inv-retry");
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("invoice is saved")));
  expect(screen.queryByTestId("new-invoice-form")).not.toBeInTheDocument();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner-1"));
  await userEvent.click(screen.getByRole("button", { name: "Retry original Send" }));
  await waitFor(() => expect(toast.success).toHaveBeenCalled());
  const sends = api.post.mock.calls.filter(([url]) => url.endsWith("/send"));
  expect(sends).toHaveLength(2);
  expect(sends[1][1]).toEqual(sends[0][1]);
  expect(api.post.mock.calls.filter(([url]) => url === "/invoices")).toHaveLength(1);
});

test("quantity edits update a saved-item line and subtotal without changing its unit price", async () => {
  quickItems = [{ id: "q1", description: "Blanketing", unit_amount: 25 }];
  await openForm();
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.click(await screen.findByTestId("quick-item-q1"));
  await userEvent.click(screen.getByTestId("quick-add-selected"));
  const quantity = screen.getByRole("textbox", { name: "Line 1 quantity" });
  expect(quantity).toHaveValue("1");
  await userEvent.clear(quantity);
  await userEvent.type(quantity, "2");
  expect(screen.getByTestId("new-invoice-line-amount-0")).toHaveValue("25");
  expect(screen.getByTestId("new-invoice-line-total-0")).toHaveTextContent(/^\$50\.00$/);
  await userEvent.click(screen.getByTestId("new-invoice-add-line"));
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-1"), "Manual service");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-1"), "45");
  expect(screen.getByTestId("new-invoice-subtotal")).toHaveTextContent(/^Line subtotal \$95\.00$/);
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({ items: [
    { description: "Blanketing", quantity: 2, unit_amount: 25, catalog_item_id: "q1" },
    { description: "Manual service", quantity: 1, unit_amount: 45 },
  ] })));
});

test("quick add and failed submission retain an incomplete row until explicitly removed", async () => {
  quickItems = [{ id: "q1", description: "Blanketing", unit_amount: 25 }];
  await openForm();
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Unfinished service");
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.click(await screen.findByTestId("quick-item-q1"));
  await userEvent.click(screen.getByTestId("quick-add-selected"));
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Unfinished service");
  expect(screen.getByTestId("new-invoice-line-desc-1")).toHaveValue("Blanketing");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  expect(await screen.findByTestId("new-invoice-error")).toHaveTextContent("No lines have been discarded");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("new-invoice-line-amount-0")).toHaveAttribute("aria-invalid", "true");
  await userEvent.click(screen.getByRole("button", { name: "Remove line 1" }));
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Blanketing");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    items: [{ description: "Blanketing", quantity: 1, unit_amount: 25, catalog_item_id: "q1" }],
  })));
});

test.each(["0", "-1", ""])("quantity %s blocks the save while retaining the row", async (quantity) => {
  await openForm();
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Lesson");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "25");
  await userEvent.clear(screen.getByTestId("new-invoice-line-quantity-0"));
  if (quantity) await userEvent.type(screen.getByTestId("new-invoice-line-quantity-0"), quantity);
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  expect(screen.getByText("Enter a quantity greater than zero.")).toBeInTheDocument();
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Lesson");
  expect(api.post).not.toHaveBeenCalled();
});

test("an exact fractional quantity is supported; a fractional-cent line is held with a visible explanation", async () => {
  await openForm();
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Training hours");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "19.99");
  await userEvent.clear(screen.getByTestId("new-invoice-line-quantity-0"));
  await userEvent.type(screen.getByTestId("new-invoice-line-quantity-0"), "1.25");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  expect(screen.getByText(/fraction of a cent/)).toHaveTextContent("no rounding rule is configured");
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.clear(screen.getByTestId("new-invoice-line-amount-0"));
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "20");
  expect(screen.getByTestId("new-invoice-line-total-0")).toHaveTextContent("$25");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    items: [{ description: "Training hours", quantity: 1.25, unit_amount: 20 }],
  })));
});


test("a lost create response freezes its command and only checks the receipt", async () => {
  await openForm();
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "October board");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "800");
  api.post.mockRejectedValueOnce(new Error("response lost"));
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  const createBody = api.post.mock.calls.find(([url]) => url === "/invoices")[1];
  expect(createBody.request_id).toBeTruthy();
  expect(await screen.findByRole("button", { name: "Check invoice creation" })).toBeEnabled();
  expect(screen.getByTestId("new-invoice-submit")).toBeDisabled();
  const originalGet = api.get.getMockImplementation();
  api.get.mockImplementation((url) => url.startsWith("/invoices/create-receipts/") ? Promise.resolve({ data: { state: "complete", invoice: { id: "recovered", invoice_number: "INV-0008" } } }) : originalGet(url));
  await userEvent.click(screen.getByRole("button", { name: "Check invoice creation" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(`/invoices/create-receipts/${createBody.request_id}`));
  expect(api.post.mock.calls.filter(([url]) => url === "/invoices")).toHaveLength(1);
  expect(api.post.mock.calls.filter(([url]) => url.endsWith("/send"))).toHaveLength(0);
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("INV-0008"));
});

test("designated payer selection preserves accepted version and rider subject", async () => {
  const originalGet = api.get.getMockImplementation();
  api.get.mockImplementation((url) => url === "/invoices/payers" ? Promise.resolve({ data: [{ id: "rider-payer", full_name: "Adult lesson client", payer_assignment_id: "assignment-1", payer_assignment_version: 3, rider_id: "rider-1", billing_agreement_id: "agreement-1", reviewed_terms: "Weekly private lessons" }] }) : originalGet(url));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("new-invoice-owner"), "assignment-1");
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Lessons");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "240");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({ owner_id: "rider-payer", horse_id: null, payer_assignment_id: "assignment-1", payer_assignment_version: 3, rider_id: "rider-1", billing_agreement_id: "agreement-1" })));
});

test("unavailable private storage blocks invoice creation and preserves editable input", async () => {
  useProtectedDraft.mockImplementation(() => ({ ...readyRecovery(), preserve: jest.fn().mockRejectedValue(new Error("Private storage unavailable")) }));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("new-invoice-owner"), "owner-1");
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "240");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await screen.findByText("Private storage unavailable");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Board");
  expect(screen.getByTestId("new-invoice-line-desc-0")).toBeEnabled();
});
test("a reusable item with a lost response is reconciled without creating a second item", async () => {
  api.post.mockRejectedValue(new Error("Response lost"));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.type(screen.getByTestId("quick-item-new-desc"), "Hauling");
  await userEvent.type(screen.getByTestId("quick-item-new-amount"), "50");
  await userEvent.click(screen.getByTestId("quick-item-create"));
  await screen.findByText("Check saved item");
  expect(api.post).toHaveBeenCalledTimes(1);
  const command = api.post.mock.calls[0][1];
  const original = api.get.getMockImplementation();
  api.get.mockImplementation((url) => url.includes("quick-items/create-receipts") ? Promise.resolve({ data: { state: "complete", item: { id: "q1" } } }) : original(url));
  await userEvent.click(screen.getByTestId("quick-item-create"));
  await waitFor(() => expect(screen.getByTestId("quick-item-new-desc")).toHaveValue(""));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith(`/invoices/quick-items/create-receipts/${command.request_id}`);
});


test("quick selections wait for private restoration and then retain both restored and new choices", async () => {
  quickItems = [{ id: "q1", description: "Board", unit_amount: 600 }, { id: "q2", description: "Feed", unit_amount: 25 }];
  let options, ready = false;
  useProtectedDraft.mockImplementation((value) => {
    if (value.adapter !== "invoice_quick_item") return readyRecovery();
    options = value;
    return { ...readyRecovery(), ready, status: ready ? "ready" : "preparing" };
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  const first = await screen.findByTestId("quick-item-q1");
  expect(first).toBeDisabled();
  expect(screen.getByTestId("quick-item-new-desc")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Remove Board" })).toBeDisabled();
  await userEvent.click(first);
  expect(first).not.toBeChecked();
  ready = true;
  act(() => options.onRestore({ description: "", unit_amount: "", picked: ["q1"], pendingCreate: null }));
  expect(first).toBeEnabled(); expect(first).toBeChecked();
  await userEvent.click(screen.getByTestId("quick-item-q2"));
  expect(screen.getByTestId("quick-item-q2")).toBeChecked();
  await userEvent.click(screen.getByTestId("quick-add-selected"));
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("Board");
  expect(screen.getByTestId("new-invoice-line-desc-1")).toHaveValue("Feed");
  expect(api.post).not.toHaveBeenCalled();
});

test("unready reusable-item recovery keeps its existing receipt check available without another create", async () => {
  quickItems = [{ id: "q1", description: "Board", unit_amount: 600 }];
  let options;
  useProtectedDraft.mockImplementation(value => {
    if (value.adapter !== "invoice_quick_item") return readyRecovery();
    options = value; return { ...readyRecovery(), ready: false, status: "error", error: "Mirror interrupted" };
  });
  const original = api.get.getMockImplementation();
  api.get.mockImplementation(url => url.includes("quick-items/create-receipts") ? Promise.resolve({ data: { state: "pending" } }) : original(url));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(screen.getByTestId("new-invoice-toggle")); await userEvent.click(screen.getByTestId("quick-add-toggle"));
  act(() => options.onRestore({ description: "Hauling", unit_amount: "50", picked: ["q1"], pendingCreate: { request_id: "exact-existing-request", body: { description: "Hauling", unit_amount: 50 } } }));
  expect(screen.getByTestId("quick-add-selected")).toBeDisabled();
  expect(screen.getByTestId("quick-item-new-desc")).toBeDisabled();
  expect(screen.getByTestId("quick-item-create")).toBeEnabled();
  await userEvent.click(screen.getByTestId("quick-item-create"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invoices/quick-items/create-receipts/exact-existing-request"));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("quick-item-new-desc")).toHaveValue("Hauling");
  expect(screen.getByTestId("quick-item-create")).toHaveTextContent("Check saved item");
});

test("invoice inputs wait for restoration before accepting new edits", async () => {
  let options, ready = false;
  useProtectedDraft.mockImplementation(value => {
    if (value.adapter !== "invoice_composer") return readyRecovery();
    options = value; return { ...readyRecovery(), ready, status: ready ? "ready" : "preparing" };
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(screen.getByTestId("new-invoice-toggle"));
  for (const id of ["owner", "horse", "issue", "due", "line-desc-0", "line-amount-0", "notes", "add-line", "submit", "send"]) {
    expect(screen.getByTestId(`new-invoice-${id}`)).toBeDisabled();
  }
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "EarlyInput");
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("");
  await act(async () => { expect(await options.onSubmit()).toBe(false); });
  expect(api.post).not.toHaveBeenCalled();
  ready = true;
  act(() => options.onRestore({ form: { owner_id: "owner-1", horse_id: "h1", issue_date: today, due_date: "2026-10-15", notes: "Keep this" },
    lines: [{ id: "restored-line", description: "October board", quantity: "1", unit_amount: "600", placeholder: false }] }));
  expect(screen.getByTestId("new-invoice-line-desc-0")).toBeEnabled();
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("October board");
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), " and hay");
  expect(screen.getByTestId("new-invoice-line-desc-0")).toHaveValue("October board and hay");
  expect(screen.getByTestId("new-invoice-notes")).toHaveValue("Keep this");
  expect(api.post).not.toHaveBeenCalled();
});

test("unready invoice recovery permits exact pending invoice and quick-item receipt checks only", async () => {
  const options = {};
  useProtectedDraft.mockImplementation(value => {
    options[value.adapter] = value;
    return { ...readyRecovery(), ready: false, status: "error", error: "Recovery interrupted" };
  });
  const original = api.get.getMockImplementation();
  api.get.mockImplementation(url => url.includes("create-receipts") ? Promise.resolve({ data: { state: "pending" } }) : original(url));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  act(() => options.invoice_composer.onRestore({ pendingCreate: { request_id: "existing-invoice" } }));
  expect(screen.getByTestId("new-invoice-line-desc-0")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Check invoice creation" })).toBeEnabled();
  await userEvent.click(screen.getByRole("button", { name: "Check invoice creation" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invoices/create-receipts/existing-invoice"));
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  act(() => options.invoice_quick_item.onRestore({ description: "Hauling", unit_amount: "50", pendingCreate: { request_id: "existing-item" } }));
  expect(screen.getByTestId("quick-item-create")).toBeEnabled();
  await userEvent.click(screen.getByTestId("quick-item-create"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invoices/quick-items/create-receipts/existing-item"));
  expect(api.post).not.toHaveBeenCalled();
});


test("restored raw partial decimals stay visible and editable until explicit invoice submission", async () => {
  let options;
  useProtectedDraft.mockImplementation(value => {
    if (value.adapter === "invoice_composer") options = value;
    return readyRecovery();
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await act(async () => options.onRestore({
    form: { owner_id: "", horse_id: "", issue_date: "", due_date: "", notes: "SYNTHETIC unfinished input" },
    lines: [{ id: "retained-raw-line", description: "SYNTHETIC unfinished service", quantity: "1.", unit_amount: "12.", placeholder: false }],
    open: true, pendingCreate: null,
  }));
  const quantity = screen.getByTestId("new-invoice-line-quantity-0");
  const price = screen.getByTestId("new-invoice-line-amount-0");
  expect(quantity).toHaveValue("1."); expect(price).toHaveValue("12.");
  expect(quantity).toHaveAttribute("inputmode", "decimal"); expect(price).toHaveAttribute("inputmode", "decimal");
  expect(screen.getByTestId("new-invoice-subtotal")).toHaveTextContent("Line subtotal $12");
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.type(quantity, "5");
  expect(quantity).toHaveValue("1.5");
  await userEvent.tab(); expect(price).toHaveFocus();
  await userEvent.type(price, "5");
  expect(price).toHaveValue("12.5");
  expect(options.value.lines[0]).toEqual(expect.objectContaining({ quantity: "1.5", unit_amount: "12.5" }));
  await userEvent.selectOptions(screen.getByTestId("new-invoice-owner"), "owner-1");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    status: "draft", items: [{ description: "SYNTHETIC unfinished service", quantity: 1.5, unit_amount: 12.5 }],
  })));
  expect(api.post.mock.calls.filter(([url]) => url === "/invoices")).toHaveLength(1);
  expect(api.post.mock.calls.some(([url]) => url.endsWith("/send"))).toBe(false);
});

test.each([
  ["quantity", "1..2", /quantity greater than zero/],
  ["quantity", "1,2", /quantity greater than zero/],
  ["quantity", "0.123456789012345678901", /more precision than can be saved/],
  ["amount", "12..", /valid unit price/],
  ["amount", "-1", /valid unit price/],
  ["amount", "0.001", /no more than two decimal places/],
])("raw %s value %s remains visible but cannot save an invalid invoice", async (field, raw, explanation) => {
  await openForm();
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Reviewed service");
  fireEvent.change(screen.getByTestId("new-invoice-line-amount-0"), { target: { value: "25" } });
  const input = screen.getByTestId(`new-invoice-line-${field}-0`);
  fireEvent.change(input, { target: { value: raw } });
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  expect(input).toHaveValue(raw); expect(input).toHaveAttribute("aria-invalid", "true");
  expect(screen.getByText(explanation)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("restored quick-item partial price stays visible and is saved only by explicit confirmation", async () => {
  let options;
  const preserve = jest.fn().mockResolvedValue(true);
  useProtectedDraft.mockImplementation(value => {
    if (value.adapter === "invoice_quick_item") { options = value; return { ...readyRecovery(), preserve }; }
    return readyRecovery();
  });
  await openForm(); await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await act(async () => options.onRestore({ description: "Recovered quick service", unit_amount: "12.", picked: [], pendingCreate: null }));
  const price = screen.getByTestId("quick-item-new-amount");
  expect(price).toHaveValue("12."); expect(price).toHaveAttribute("inputmode", "decimal");
  expect(api.post).not.toHaveBeenCalled(); expect(preserve).not.toHaveBeenCalled();
  await userEvent.type(price, "5"); expect(price).toHaveValue("12.5");
  expect(options.value.unit_amount).toBe("12.5");
  await userEvent.click(screen.getByTestId("quick-item-create"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/quick-items", { description: "Recovered quick service", unit_amount: 12.5, request_id: expect.any(String) }));
  expect(preserve).toHaveBeenCalledWith(expect.objectContaining({ unit_amount: "12.5", pendingCreate: expect.objectContaining({ body: { description: "Recovered quick service", unit_amount: 12.5 } }) }));
  expect(api.post.mock.calls.filter(([url]) => url === "/invoices/quick-items")).toHaveLength(1);
  expect(api.post.mock.calls.some(([url]) => url === "/invoices" || url.endsWith("/send"))).toBe(false);
});

test.each([
  ["12..", /valid unit price/], ["0x10", /valid unit price/], ["12,50", /valid unit price/],
  ["0.001", /no more than two decimal places/], ["-1", /valid unit price/], ["0", /price greater than zero/],
])("quick-item raw price %s is preserved and rejected without coercion or rounding", async (raw, explanation) => {
  await openForm(); await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.type(screen.getByTestId("quick-item-new-desc"), "Test service");
  const price = screen.getByTestId("quick-item-new-amount");
  fireEvent.change(price, { target: { value: raw } });
  await userEvent.click(screen.getByTestId("quick-item-create"));
  expect(price).toHaveValue(raw); expect(screen.getByText(explanation)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("restored quick-item receipt remains a read-only check even when raw fields are invalid", async () => {
  let options;
  useProtectedDraft.mockImplementation(value => {
    if (value.adapter === "invoice_quick_item") options = value;
    return readyRecovery();
  });
  const original = api.get.getMockImplementation();
  api.get.mockImplementation(url => url === "/invoices/quick-items/create-receipts/existing-only" ? Promise.resolve({ data: { state: "pending" } }) : original(url));
  await openForm(); await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await act(async () => options.onRestore({ description: "", unit_amount: "unfinished", picked: [],
    pendingCreate: { request_id: "existing-only", body: { description: "Previously submitted", unit_amount: 12 } } }));
  expect(screen.getByTestId("quick-item-new-amount")).toHaveValue("unfinished");
  expect(screen.getByTestId("quick-item-new-amount")).toBeDisabled();
  await userEvent.click(screen.getByTestId("quick-item-create"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/invoices/quick-items/create-receipts/existing-only"));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("quick-item-create")).toHaveTextContent("Check saved item");
  expect(options.value.pendingCreate).toEqual({ request_id: "existing-only", body: { description: "Previously submitted", unit_amount: 12 } });
});
