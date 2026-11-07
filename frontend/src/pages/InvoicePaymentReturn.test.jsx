// FD-2026-09-28-39: the return page after paying a barn or provider invoice.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn() } };
});
import { api } from "../lib/api";
import InvoicePaymentReturn from "./InvoicePaymentReturn";
import { useAuth } from "../context/AuthContext";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

const owner = { id: "payer", role: "horse_owner", barn_id: "barn", minor_status: "adult" };
beforeEach(() => { jest.clearAllMocks(); useAuth.mockReturnValue({ user: owner }); });

function view(kind, id, query = "?paid=1") {
  const base = kind === "provider" ? "/billing/provider-invoices" : "/billing/invoices";
  return <MemoryRouter initialEntries={[`${base}/${id}${query}`]}>
    <Routes><Route path={`${base}/:invoiceId`} element={<InvoicePaymentReturn kind={kind} />} /></Routes>
  </MemoryRouter>;
}

function show(kind, row, query = "?paid=1") {
  api.get.mockResolvedValue({ data: [row] });
  return render(view(kind, row.id, query));
}

test("a paid barn invoice shows the itemised receipt", async () => {
  show("barn", { id: "inv-1", total: 800, status: "paid", platform_service_fee_cents: 2320, discount_cents: 1680, amount_charged_cents: 82320, payment_rail: "bank_transfer", settlement_status: "settled" });
  const receipt = await screen.findByTestId("invoice-payment-receipt");
  expect(receipt).toHaveTextContent("Invoice total$800.00");
  expect(receipt).toHaveTextContent("EquineSync platform service fee$23.20");
  expect(receipt).toHaveTextContent("Bank transfer discount−$16.80");
  expect(receipt).toHaveTextContent("You paid$823.20");
  expect(api.get).toHaveBeenCalledWith("/billing/my-invoices");
  expect(api.get).not.toHaveBeenCalledWith("/invoices");
  expect(screen.getByRole("link", { name: "Back to My bills" })).toHaveAttribute("href", "/my-bills");
  expect(screen.getByRole("link", { name: "Barn invoice" })).toHaveAttribute("href", "/my-bills");
});

test("a processing bank transfer on a provider invoice explains the wait", async () => {
  show("provider", { id: "pinv-1", provider_name: "Dr. Vet", total: 300, status: "open", payment_rail: "bank_transfer", settlement_status: "processing", platform_service_fee_cents: 1164, discount_cents: 636, amount_charged_cents: 31164 });
  expect(await screen.findByTestId("invoice-payment-awaiting-settlement")).toHaveTextContent("4 business days");
  expect(screen.getByTestId("invoice-payment-pinv-1")).toHaveTextContent("Dr. Vet invoice");
  expect(api.get).toHaveBeenCalledWith("/billing/my-provider-invoices");
  expect(api.get).not.toHaveBeenCalledWith("/provider-invoices");
});

test.each(["rider", "barn_manager", "staff"])("an authorized adult %s receipt uses personal records without a staff-wide fetch", async (role) => {
  useAuth.mockReturnValue({ user: { ...owner, role } });
  show("barn", { id: "inv-1", total: 100, status: "paid" });
  await screen.findByTestId("invoice-payment-inv-1");
  expect(api.get.mock.calls.map(([path]) => path)).toEqual(["/billing/my-invoices"]);
});

test("a minor cannot initiate a receipt or branding read", () => {
  useAuth.mockReturnValue({ user: { ...owner, minor_status: "minor_13_to_17" } });
  render(view("provider", "pinv-1"));
  expect(screen.getByText("Billing is not available on this account.")).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("a failed personal read is unavailable with retry, not an absent or paid invoice", async () => {
  api.get.mockRejectedValueOnce(new Error("authorization or network unavailable"))
    .mockResolvedValueOnce({ data: [{ id: "inv-1", status: "paid", total: 100 }] });
  render(view("barn", "inv-1"));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not load the current invoice status");
  expect(screen.queryByTestId("invoice-payment-missing")).not.toBeInTheDocument();
  expect(screen.queryByText("Paid — thank you.")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to My bills" })).toHaveAttribute("href", "/my-bills");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Paid — thank you.")).toBeInTheDocument();
});

test("an invoice withheld by current payer authorization exposes no receipt and keeps the personal home link", async () => {
  api.get.mockResolvedValue({ data: [] });
  render(view("barn", "inv-1"));
  await screen.findByTestId("invoice-payment-missing");
  expect(screen.queryByTestId("invoice-payment-inv-1")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to My bills" })).toHaveAttribute("href", "/my-bills");
});

test.each(["barn_id", "primary_barn_id"])("a prior facility response cannot replace the current %s result", async (facilityField) => {
  const contextUser = { ...owner, barn_id: undefined, [facilityField]: "barn" };
  useAuth.mockReturnValue({ user: contextUser });
  let resolveOld;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
    .mockResolvedValueOnce({ data: [] });
  const page = render(view("barn", "inv-1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  useAuth.mockReturnValue({ user: { ...contextUser, [facilityField]: "other-barn" } });
  page.rerender(view("barn", "inv-1"));
  await screen.findByTestId("invoice-payment-missing");
  await act(async () => { resolveOld({ data: [{ id: "inv-1", status: "paid", total: 999 }] }); });
  expect(screen.getByTestId("invoice-payment-missing")).toBeInTheDocument();
  expect(screen.queryByTestId("invoice-payment-inv-1")).not.toBeInTheDocument();
});

test("refresh reads current payment state without creating another payment", async () => {
  show("barn", { id: "inv-1", status: "open", total: 100 }, "");
  await screen.findByTestId("invoice-payment-not-completed");
  api.get.mockResolvedValueOnce({ data: [{ id: "inv-1", status: "paid", total: 100 }] });
  fireEvent.click(screen.getByRole("button", { name: "Refresh status" }));
  expect(await screen.findByText("Paid — thank you.")).toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).toEqual(["/billing/my-invoices", "/billing/my-invoices"]);
});

test("a returned transfer says the invoice is still due", async () => {
  show("barn", { id: "inv-1", total: 800, status: "open", settlement_status: "returned", returned_payment_fee_due_cents: 2500 }, "");
  expect(await screen.findByTestId("invoice-payment-returned")).toHaveTextContent("still due");
  expect(screen.getByTestId("invoice-payment-returned")).toHaveTextContent("$25.00");
  expect(screen.getByTestId("invoice-payment-returned")).toHaveTextContent("before paying again");
  expect(screen.queryByText(/pay it again by card/i)).not.toBeInTheDocument();
});

test("a locally marked refund with unresolved provider evidence does not claim a completed refund or charge", async () => {
  show("barn", { id: "inv-1", status: "partially_refunded", total: 100, platform_service_fee_cents: 500,
    financial_projection: { collection_hold: "Refund confirmation is pending or unsuccessful; the issuer must reconcile it." } });
  expect(await screen.findByText(/Refund confirmation is pending/)).toBeInTheDocument();
  expect(screen.queryByText("Part of this payment was refunded.")).not.toBeInTheDocument();
  expect(screen.queryByTestId("invoice-payment-receipt")).not.toBeInTheDocument();
});

test("a return without a paid flag does not claim nothing was charged", async () => {
  show("barn", { id: "inv-1", total: 800, status: "open" }, "");
  expect(await screen.findByTestId("invoice-payment-not-completed")).toHaveTextContent("A payment may still be in progress");
  expect(screen.queryByText(/nothing was charged/i)).not.toBeInTheDocument();
});

test.each([
  [{ status: "paid" }, "Paid — thank you."],
  [{ status: "refunded" }, "This payment was refunded."],
  [{ status: "partially_refunded" }, "Part of this payment was refunded."],
  [{ status: "void" }, "This invoice was voided."],
  [{ status: "open", settlement_status: "returned" }, "Your bank transfer was returned; the invoice is still due."],
])("the current terminal/returned state is not replaced by pending copy or automatic polling: %j", async (state, expected) => {
  jest.useFakeTimers();
  try {
    show("barn", { id: "inv-1", total: 100, ...state });
    await act(async () => {});
    expect(screen.getByText(expected)).toBeInTheDocument();
    expect(screen.queryByTestId("invoice-payment-pending")).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(6000); });
    expect(api.get.mock.calls.map(([path]) => path)).toEqual(["/billing/my-invoices"]);
  } finally { jest.useRealTimers(); }
});

test("F-26-6: a paid invoice opened without ?paid=1 still reads as paid", async () => {
  show("barn", { id: "inv-1", total: 800, status: "paid", platform_service_fee_cents: 4000, amount_charged_cents: 84000 }, "");
  await screen.findByTestId("invoice-payment-inv-1");
  expect(screen.getByText("Paid — thank you.")).toBeInTheDocument();
  expect(screen.queryByText("This payment was not completed.")).toBeNull();
});

// The solid urgent label follows the server's aging projection, never the stored status alone, and never a payment
// that is already settling or held for review: the payer has nothing left to do there.
const pastDue = { status: "overdue", due_date: "2026-11-01", aging_projection: { version: "facility-invoice-aging-v1", due_date: "2026-11-01", basis: "issuance_snapshot", issuer_timezone: "America/New_York", state: "past_due" } };
test.each([
  ["past due by the server's aging reads as urgent", pastDue, "urgent"],
  ["stored overdue with no aging projection stays warning", { status: "overdue", due_date: "2026-11-01" }, "warning"],
  ["past due while a bank transfer settles stays warning", { ...pastDue, payment_rail: "bank_transfer", settlement_status: "processing" }, "warning"],
  ["past due but held for review stays warning", { ...pastDue, financial_projection: { collection_hold: "This balance needs review." } }, "warning"],
])("%s", async (_, row, tone) => {
  show("barn", { id: "inv-9", total: 100, ...row }, "");
  const card = await screen.findByTestId("invoice-payment-inv-9");
  expect(card.querySelector(".status-label")).toHaveAttribute("data-tone", tone);
});
