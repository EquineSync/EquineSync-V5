import React from "react";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

const bill = (id, changes = {}) => ({
  id, invoice_number: `INV-${id}`, status: "open", total: 695,
  issue_date: "2026-10-14", due_date: "2026-11-01", horse_id: "horse-id", horse_name: "Juniper",
  items: [{ description: "Board", quantity: 1, unit_amount: 695, amount: 695 }],
  financial_projection: {
    version: "invoice-financial-projection-v1", invoice_id: id, issuer_kind: "facility", issuer_id: "barn-a",
    state: "payable", currency: "USD", collectable: true, remaining_service_amount_cents: 69500,
    quote: { proceeds_cents: 69500, platform_service_fee_cents: 3475, buyer_price_cents: 72975 },
  },
  ...changes,
});
const owner = { id: "payer-a", barn_id: "barn-a", role: "horse_owner" };
beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: owner });
  api.post.mockResolvedValue({ data: {} });
});
function show(rows) {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? rows : {} }));
  return render(<OwnerBillingCard />);
}

test("payer can identify equal-price bills by their authorized reference, issue date and subject before expanding", async () => {
  show([bill("0003"), bill("0004", { issue_date: "2026-10-15", horse_name: "Valencia", rider_name: "Zoe" })]);
  const first = await screen.findByTestId("owner-invoice-0003");
  const second = screen.getByTestId("owner-invoice-0004");
  expect(first).toHaveTextContent("Invoice INV-0003");
  expect(first).toHaveTextContent("Issued Oct 14, 2026");
  expect(first).toHaveTextContent("Horse: Juniper");
  expect(first).toHaveTextContent("Due Nov 1, 2026");
  expect(first).not.toHaveTextContent("Valencia");
  expect(second).toHaveTextContent("Invoice INV-0004");
  expect(second).toHaveTextContent("Issued Oct 15, 2026");
  expect(second).toHaveTextContent("Horse: Valencia");
  expect(second).toHaveTextContent("Rider: Zoe");
  expect(within(first).getByRole("button", { name: /Invoice INV-0003/ })).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(within(first).getByRole("button", { name: /Invoice INV-0003/ }));
  expect(screen.getByTestId("owner-invoice-detail-0003")).toHaveTextContent("Board");
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/billing/my-invoices", "/invoices/payment-options"]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([undefined, "", { invalid: "date" }, "2026-02-30"])("missing or malformed issue metadata does not invent a date or expose fallback IDs: %j", async (issue_date) => {
  show([bill("missing", { invoice_number: null, issue_date, created_at: "2026-09-01", sent_at: undefined,
    horse_name: "horse-id", rider_name: { id: "rider-id" }, rider_id: "rider-id" })]);
  const row = await screen.findByTestId("owner-invoice-missing");
  expect(row).toHaveTextContent("Invoice reference unavailable");
  expect(row).toHaveTextContent("Issue date unavailable");
  expect(row).not.toHaveTextContent("Sep 1");
  expect(row).not.toHaveTextContent("horse-id");
  expect(row).not.toHaveTextContent("rider-id");
  expect(row).not.toHaveTextContent("Horse:");
  expect(row).not.toHaveTextContent("Rider:");
});

test("a held invoice keeps its authorized identity visible without enabling payment or inventing a balance", async () => {
  const row = bill("held");
  Object.assign(row.financial_projection, { state: "review_required", collectable: false, quote: null,
    collection_hold: "Issuer reconciliation is required." });
  show([row]);
  const rendered = await screen.findByTestId("owner-invoice-held");
  expect(rendered).toHaveTextContent("Invoice INV-held");
  expect(rendered).toHaveTextContent("Issued Oct 14, 2026");
  expect(rendered).toHaveTextContent("Horse: Juniper");
  expect(rendered).toHaveTextContent("Needs review");
  expect(screen.getByTestId("owner-balance")).toHaveTextContent("Needs review");
  expect(screen.queryByTestId("owner-invoice-pay-held")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("an unavailable list displays an error without invoice identity or guessed empty-success rows", async () => {
  api.get.mockImplementation((url) => url === "/billing/my-invoices" ? Promise.reject(new Error("unavailable")) : Promise.resolve({ data: {} }));
  render(<OwnerBillingCard />);
  expect(await screen.findByTestId("owner-billing-error")).toHaveTextContent("balance is unavailable");
  expect(screen.queryByTestId("owner-billing-empty")).not.toBeInTheDocument();
  expect(screen.queryByText(/Invoice INV-/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Horse:/)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("account switch removes already-visible invoice identity while the new account is still loading", async () => {
  const view = show([bill("visible-old")]);
  expect(await screen.findByText("Horse: Juniper")).toBeInTheDocument();
  useAuth.mockReturnValue({ user: { id: "payer-b", barn_id: "barn-b", role: "horse_owner" } });
  api.get.mockImplementation((url) => url === "/billing/my-invoices" ? new Promise(() => {}) : Promise.resolve({ data: {} }));
  view.rerender(<OwnerBillingCard />);
  expect(screen.getByText("Loading your billing…")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-invoice-visible-old")).not.toBeInTheDocument();
  expect(screen.queryByText(/Juniper/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Oct 14/)).not.toBeInTheDocument();
});

test("account switch ignores a delayed old-account list without exposing its invoice identity", async () => {
  let releaseOld;
  api.get.mockImplementation((url) => url === "/billing/my-invoices"
    ? new Promise((resolve) => { releaseOld = resolve; }) : Promise.resolve({ data: {} }));
  const view = render(<OwnerBillingCard />);
  useAuth.mockReturnValue({ user: { id: "payer-b", barn_id: "barn-b", role: "horse_owner" } });
  api.get.mockResolvedValue({ data: [] });
  view.rerender(<OwnerBillingCard />);
  expect(await screen.findByTestId("owner-billing-empty")).toBeInTheDocument();
  await act(async () => { releaseOld({ data: [bill("private-old")] }); });
  expect(screen.queryByTestId("owner-invoice-private-old")).not.toBeInTheDocument();
  expect(screen.queryByText(/Juniper/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Oct 14/)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
