import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { InvoiceLineItems } from "../components/InvoiceLineItems";
import { normalizeInvoiceForDisplay } from "../lib/invoices";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));

let restored;
let currentRecovery;
const preserve = jest.fn();
const ready = { status: "ready", ready: true, preserve, complete: jest.fn().mockResolvedValue(true), update: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() };

beforeEach(() => {
  restored = null; currentRecovery = null; preserve.mockReset().mockResolvedValue(true);
  useProtectedDraft.mockImplementation((options) => {
    const once = React.useRef(false);
    if (options.adapter === "invoice_composer") currentRecovery = options;
    React.useEffect(() => {
      if (options.adapter === "invoice_composer" && restored && !once.current) { once.current = true; options.onRestore(restored); }
    }, [options]);
    return ready;
  });
  api.get.mockReset().mockImplementation((path) => Promise.resolve({ data: path === "/invoices/payers" ? [{ id: "payer", full_name: "Synthetic Payer" }] : [] }));
  api.post.mockReset().mockImplementation((path, body) => Promise.resolve({ data: { ...body, id: "saved", invoice_number: "SYN-1" } }));
});

const change = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const openForm = async () => {
  const view = render(<MemoryRouter><Billing /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await screen.findByRole("option", { name: "Synthetic Payer" });
  change("new-invoice-owner", "payer"); change("new-invoice-due", "2026-11-02");
  change("new-invoice-line-desc-0", "Board"); change("new-invoice-line-amount-0", "600");
  return view;
};

test("submits explicit invoice defaults and one-day line override without changing amounts or issue/due dates", async () => {
  await openForm(); change("new-invoice-issue", "2026-10-17");
  change("new-invoice-service_from", "2026-09-01"); change("new-invoice-service_through", "2026-09-30");
  expect(screen.getByTestId("new-invoice-line-service-period-0")).toHaveTextContent("2026-09-01 to 2026-09-30");
  fireEvent.click(screen.getByTestId("new-invoice-add-line"));
  change("new-invoice-line-desc-1", "Lesson"); change("new-invoice-line-amount-1", "50");
  change("new-invoice-line-service_from-1", "2026-09-18");
  fireEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    issue_date: "2026-10-17", due_date: "2026-11-02", service_from: "2026-09-01", service_through: "2026-09-30",
    items: [{ description: "Board", quantity: 1, unit_amount: 600 }, { description: "Lesson", quantity: 1, unit_amount: 50, service_from: "2026-09-18", service_through: "2026-09-18" }],
  })));
  expect(api.post.mock.calls).toHaveLength(1);
});

test("blank new service fields are absent from the legacy-shaped request", async () => {
  await openForm(); fireEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const body = api.post.mock.calls[0][1];
  expect(body).not.toHaveProperty("service_from"); expect(body).not.toHaveProperty("service_through");
  expect(body.items[0]).toEqual({ description: "Board", quantity: 1, unit_amount: 600 });
});

test.each([
  ["new-invoice-submit", "", "2026-10-01"], ["new-invoice-send", "", "2026-10-01"],
  ["new-invoice-submit", "2026-02-30", ""], ["new-invoice-send", "2026-02-30", ""],
  ["new-invoice-submit", "2026-10-04", "2026-10-01"], ["new-invoice-send", "2026-10-04", "2026-10-01"],
  ["new-invoice-submit", "2026-10-", ""], ["new-invoice-send", "2026-10-", ""],
])("%s preserves invalid service dates %s / %s before any request", async (button, from, through) => {
  await openForm(); change("new-invoice-service_from", from); change("new-invoice-service_through", through);
  fireEvent.click(screen.getByTestId(button));
  expect(await screen.findByTestId("new-invoice-error")).toHaveTextContent("Correct the service dates");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("new-invoice-service_from")).toHaveValue(from);
  expect(screen.getByTestId("new-invoice-service_through")).toHaveValue(through);
  expect(screen.getByTestId("new-invoice-subtotal")).toHaveTextContent("600");
  expect(currentRecovery.value.form).toEqual(expect.objectContaining({ service_from: from, service_through: through }));
});

test("an incomplete line override cannot borrow the invoice start date", async () => {
  await openForm(); change("new-invoice-service_from", "2026-09-01"); change("new-invoice-service_through", "2026-09-30");
  change("new-invoice-line-service_through-0", "2026-09-12");
  fireEvent.click(screen.getByTestId("new-invoice-send"));
  expect(screen.getByTestId("new-invoice-line-service_from-0")).toHaveAttribute("aria-invalid", "true");
  expect(api.post).not.toHaveBeenCalled();
  expect(currentRecovery.value.lines[0].service_through).toBe("2026-09-12");
});

test("raw interrupted service values restore visibly without submitting", async () => {
  restored = { form: { owner_id: "payer", horse_id: "", issue_date: "2026-10-17", due_date: "", notes: "", service_from: "2026-09-", service_through: "" },
    lines: [{ id: "raw", description: "Board", quantity: "1", unit_amount: "600", service_from: "", service_through: "2026-09-1" }], open: true };
  render(<MemoryRouter><Billing /></MemoryRouter>);
  expect(await screen.findByTestId("new-invoice-service_from")).toHaveValue("2026-09-");
  expect(screen.getByTestId("new-invoice-line-service_through-0")).toHaveValue("2026-09-1");
  expect(api.post).not.toHaveBeenCalled();
});

test("unknown creation and restored pending request use GET-only reconciliation with exact original dates and ID", async () => {
  api.post.mockRejectedValueOnce(new Error("response lost"));
  const view = await openForm(); change("new-invoice-service_from", "2026-09-01"); change("new-invoice-service_through", "2026-09-30");
  fireEvent.click(screen.getByTestId("new-invoice-submit"));
  await screen.findByRole("button", { name: "Check invoice creation" });
  await waitFor(() => expect(preserve).toHaveBeenCalled());
  const original = api.post.mock.calls[0][1]; restored = preserve.mock.calls.at(-1)[0];
  expect(restored.pendingCreate.body.service_from).toBe("2026-09-01");
  view.unmount(); render(<MemoryRouter><Billing /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Check invoice creation" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(`/invoices/create-receipts/${encodeURIComponent(original.request_id)}`));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(currentRecovery.value.pendingCreate.body).toEqual(restored.pendingCreate.body);
  expect(screen.getByTestId("new-invoice-service_from")).toBeDisabled();
});

test("shared staff/payer line readback shows actual coverage and unknown coverage, never substitutes due date", () => {
  const invoice = { id: "read", issue_date: "2026-10-17", due_date: "2026-11-02", service_from: "2026-09-01", service_through: "2026-09-30",
    items: [{ description: "Board", amount: 600 }, { description: "Lesson", amount: 50, service_from: "2026-09-18" }] };
  const view = render(<InvoiceLineItems invoiceId={invoice.id} lines={normalizeInvoiceForDisplay(invoice).lines} />);
  expect(screen.getByTestId("invoice-line-read-0")).toHaveTextContent("Service dates: 2026-09-01 to 2026-09-30");
  expect(screen.getByTestId("invoice-line-read-1")).toHaveTextContent("Service date: 2026-09-18");
  view.rerender(<InvoiceLineItems invoiceId="unknown" lines={normalizeInvoiceForDisplay({ issue_date: "2026-10-17", due_date: "2026-11-02", period_key: "2026-10", items: [{ description: "Legacy board", amount: 600 }] }).lines} />);
  expect(screen.getByTestId("invoice-line-unknown-0")).toHaveTextContent("Service dates not provided");
  expect(screen.getByTestId("invoice-line-unknown-0")).not.toHaveTextContent("2026-10-17");
});
