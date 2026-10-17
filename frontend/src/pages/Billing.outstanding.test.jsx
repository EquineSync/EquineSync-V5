import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import Billing from "./Billing";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready" }) }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => () => null);

const aging = (due_date, state = "current") => ({ version: "facility-invoice-aging-v1", basis: "issuance_snapshot", issuer_timezone: "America/Chicago", due_date, state });
const invoice = (id = "partial", overrides = {}) => ({
  id, barn_id: "barn-a", owner_id: "owner", owner_name: "Alex", horse_id: "horse", horse_name: "Juniper",
  aging_projection: aging("2026-11-01"), status: "open", currency: "USD", total: 695, subtotal: 695, issue_date: "2026-10-14", due_date: "2026-11-01",
  items: [{ description: "Board", quantity: 1, unit_amount: 600, amount: 600 }, { description: "Feed", quantity: 2, unit_amount: 25, amount: 50 }, { description: "Manual", quantity: 1, unit_amount: 45, amount: 45 }],
  financial_ledger: { entries: [{ kind: "external_payment", amount_cents: 10000 }] },
  financial_projection: {
    version: "invoice-financial-projection-v1", invoice_id: id, issuer_kind: "facility", issuer_id: "barn-a", currency: "USD",
    state: "payable", collectable: true, collection_hold: null, payment_basis: "issuer_reviewed_allocation_ledger",
    issued_amount_cents: 69500, recorded_payment_cents: 10000, recorded_credit_cents: 0, recorded_return_cents: 0,
    recorded_refund_cents: 0, returned_payment_fee_due_cents: 0, remaining_service_amount_cents: 59500,
    quote: { proceeds_cents: 59500, platform_service_fee_cents: 2975, buyer_price_cents: 62475 },
  }, ...overrides,
});
const show = async rows => {
  api.get.mockResolvedValue({ data: rows });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await screen.findByTestId("invoice-group-toggle-owner");
};
beforeEach(() => jest.clearAllMocks());

test("the issuer sees595 outstanding after100 recorded, while original invoice stays695", async () => {
  await show([invoice()]);
  const group = screen.getByTestId("invoice-group-toggle-owner");
  // This existing visible control reproduced the original695 aggregation bug.
  expect(group).toHaveTextContent("$595.00");
  expect(group).not.toHaveTextContent("$695.00");
  expect(screen.getByTestId("billing-open-balance")).toHaveTextContent("$595.00");
  expect(screen.getByTestId("billing-open-balance")).not.toHaveTextContent("$624.75");
  await userEvent.click(group);
  const original = screen.getByTestId("invoice-original-amount-partial");
  expect(original).toHaveTextContent("Original invoice total");
  expect(original).toHaveTextContent("Original invoice total$695");
  await userEvent.click(screen.getByTestId("invoice-expand-partial"));
  expect(within(screen.getByTestId("invoice-detail-partial")).getByText("Original invoice total")).toBeInTheDocument();
  expect(screen.getByTestId("invoice-total-partial")).toHaveTextContent(/^\$695(?:\.00)?$/);
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["missing", "held", "pending", "wrong issuer", "wrong currency", "inconsistent allocation"])("%s projection is review-required, never an original-total or zero fallback", async variant => {
  const row = invoice();
  if (variant === "missing") delete row.financial_projection;
  if (variant === "held") Object.assign(row.financial_projection, { state: "review_required", collection_hold: "Review the allocation", collectable: false, remaining_service_amount_cents: null });
  if (variant === "pending") Object.assign(row.financial_projection, { state: "pending_confirmation", collection_hold: "Confirmation pending", collectable: false });
  if (variant === "wrong issuer") row.financial_projection.issuer_id = "barn-b";
  if (variant === "wrong currency") row.financial_projection.currency = "EUR";
  if (variant === "inconsistent allocation") row.financial_projection.remaining_service_amount_cents = 1;
  await show([row]);
  for (const target of [screen.getByTestId("billing-open-balance"), screen.getByTestId("invoice-group-balance-owner")]) {
    expect(target).toHaveTextContent("Needs review");
    expect(target).toHaveTextContent("1 invoice needs review");
    expect(target).not.toHaveTextContent(/\$(?:0|595|695)\.00/);
  }
});

test("mixed verified and held balances show a qualified subtotal and regroup by horse", async () => {
  const held = invoice("held", { financial_projection: null });
  await show([invoice(), held]);
  expect(screen.getByTestId("billing-open-balance")).toHaveTextContent("Needs review1 invoice needs review · Verified remaining $595.00");
  expect(screen.getByTestId("invoice-group-balance-owner")).not.toHaveTextContent("$1,390");
  await userEvent.click(screen.getByTestId("group-by-horse"));
  expect(screen.getByTestId("invoice-group-balance-horse")).toHaveTextContent("Verified remaining $595.00");
  expect(screen.getByTestId("invoice-group-balance-horse")).toHaveTextContent("Needs review");
});

test("overdue sums only authoritative remaining and excludes paid or draft original totals", async () => {
  const overdue = invoice("overdue", { status: "overdue", aging_projection: aging("2026-11-01", "past_due") });
  const paid = invoice("paid", { status: "paid", financial_projection: null });
  const draft = invoice("draft", { status: "draft", financial_projection: null });
  await show([overdue, paid, draft]);
  expect(screen.getByTestId("billing-overdue-balance")).toHaveTextContent("$595.00");
  expect(screen.getByTestId("billing-open-balance")).toHaveTextContent("$595.00");
  expect(screen.getByTestId("invoice-group-balance-owner")).toHaveTextContent("$595.00");
});

test("a valid server-confirmed zero balance remains zero", async () => {
  const row = invoice();
  Object.assign(row.financial_projection, { state: "zero_balance", collectable: false, quote: null, recorded_payment_cents: 69500, remaining_service_amount_cents: 0 });
  await show([row]);
  expect(screen.getByTestId("invoice-group-balance-owner")).toHaveTextContent("$0.00");
  expect(screen.getByTestId("invoice-group-balance-owner")).not.toHaveTextContent("Needs review");
});

describe("calendar-overdue service balances", () => {
  beforeEach(() => { jest.useFakeTimers(); jest.setSystemTime(new Date("2026-10-15T12:00:00Z")); });
  afterEach(() => jest.useRealTimers());

  test("open past-due invoices count remaining service only; due-today and future invoices stay out", async () => {
    await show([
      invoice("past", { aging_projection: aging("2026-10-14", "past_due"), due_date: "2026-10-14" }),
      invoice("today", { aging_projection: aging("2026-10-15", "due"), due_date: "2026-10-15" }),
      invoice("future", { aging_projection: aging("2026-10-16", "current"), due_date: "2026-10-16" }),
      invoice("paid", { status: "paid", due_date: "2026-10-13", financial_projection: null }),
      invoice("draft", { status: "draft", due_date: "2026-10-13", financial_projection: null }),
      invoice("void", { status: "void", due_date: "2026-10-13", financial_projection: null }),
    ]);
    expect(screen.getByTestId("billing-overdue-balance")).toHaveTextContent(/^\$595\.00$/);
    expect(screen.getByTestId("billing-overdue-balance")).not.toHaveTextContent(/695|624\.75/);
    // Open continues to mean all open balances, including its overdue subset.
    expect(screen.getByTestId("billing-open-balance")).toHaveTextContent(/^\$1,785\.00$/);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a past-due held balance is review-required, not an issued-total or zero fallback", async () => {
    const held = invoice("held", { aging_projection: aging("2026-10-14", "past_due"), due_date: "2026-10-14", financial_projection: null });
    await show([invoice("valid", { aging_projection: aging("2026-10-14", "past_due"), due_date: "2026-10-14" }), held]);
    expect(screen.getByTestId("billing-overdue-balance")).toHaveTextContent("Needs review1 invoice needs review · Verified remaining $595.00");
  });

  test.each([null, "not-a-date", "2026-02-30"])("unknown calendar date %s cannot become a zero overdue total", async due_date => {
    await show([invoice("unknown-date", { due_date })]);
    expect(screen.getByTestId("billing-overdue-balance")).toHaveTextContent("Overdue status unavailable");
    expect(screen.getByTestId("billing-overdue-balance")).not.toHaveTextContent(/\$0\.00|\$595\.00/);
  });

  test("a past-due zero contributes zero; a legacy overdue flag does not override current server aging", async () => {
    const zero = invoice("zero", { aging_projection: aging("2026-10-14", "past_due"), due_date: "2026-10-14" });
    Object.assign(zero.financial_projection, { state: "zero_balance", collectable: false, quote: null, recorded_payment_cents: 69500, remaining_service_amount_cents: 0 });
    await show([zero, invoice("explicit", { status: "overdue", due_date: "2026-11-01" })]);
    expect(screen.getByTestId("billing-overdue-balance")).toHaveTextContent(/^\$0\.00$/);
    expect(screen.getByTestId("billing-open-balance")).toHaveTextContent(/^\$595\.00$/);
  });
});

test("Record payment expands the evidence review instead of silently marking an invoice paid", async () => {
  await show([invoice("legacy", { financial_ledger: null })]);
  await userEvent.click(screen.getByTestId("invoice-group-toggle-owner"));
  expect(screen.queryByTestId("invoice-detail-legacy")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("pay-legacy"));
  expect(screen.getByTestId("invoice-detail-legacy")).toBeInTheDocument();
  expect(screen.getByTestId("pay-legacy")).toHaveTextContent("Record payment");
  expect(api.post).not.toHaveBeenCalled();
});
