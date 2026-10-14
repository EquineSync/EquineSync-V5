// FD-2026-09-28-39: an owner pays a barn invoice from the billing card. The
// chooser shows the barn's total, the fee and what the owner pays before
// Checkout opens; the rail goes with the checkout call.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import OwnerBillingCard from "./OwnerBillingCard";

const invoice = { financial_projection: { version: "invoice-financial-projection-v1", invoice_id: "inv-1", issuer_kind: "facility", issuer_id: "primary", remaining_service_amount_cents: 80000, state: "payable", collectable: true, currency: "USD", quote: { proceeds_cents: 80000, buyer_price_cents: 84000, platform_service_fee_cents: 4000 } }, id: "inv-1", total: 800, status: "open", due_date: "2026-10-05", items: [], subtotal: 800, discount: 0, tax_rate: 0, tax_amount: 0 };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/billing/my-invoices") return Promise.resolve({ data: [invoice] });
    if (url === "/invoices/payment-options") return Promise.resolve({ data: { rails: [
      { rail: "card", label: "Card", discount_bps: 0 },
      { rail: "bank_transfer", label: "Bank transfer", discount_bps: 200, settlement_business_days: 4, returned_payment_fee_cents: 2500 },
    ] } });
    if (url === "/invoices/inv-1/fee-preview") return Promise.resolve({ data: { amount_cents: 80000, fee_cents: 4000, buyer_price_cents: 84000, ach_discount_cents: 1680, ach_price_cents: 82320, collectable: true } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
  delete window.location;
  window.location = { assign: jest.fn(), href: "http://localhost/" };
});

test("Pay shows the breakdown and both prices, then sends the chosen rail to checkout", async () => {
  api.post.mockResolvedValue({ data: { url: "https://checkout.stripe.test/s/inv" } });
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  const breakdown = await screen.findByTestId("rail-chooser-breakdown-inv-1");
  expect(breakdown).toHaveTextContent("Barn invoice$800.00");
  expect(breakdown).toHaveTextContent("EquineSync platform service fee$40.00");
  expect(breakdown).toHaveTextContent("You pay$840.00");
  expect(screen.getByTestId("rail-bank-inv-1")).toHaveTextContent("save $16.80");
  expect(screen.getByTestId("rail-bank-inv-1")).toHaveTextContent("$823.20");
  expect(screen.getByTestId("rail-bank-inv-1")).toHaveTextContent("$25.00 returned-payment fee");
  expect(api.post).not.toHaveBeenCalled();

  await userEvent.click(screen.getByTestId("rail-bank-inv-1").querySelector("input"));
  await userEvent.click(screen.getByTestId("rail-continue-inv-1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices/inv-1/checkout", { payment_rail: "bank_transfer" }, { _expectedUser: undefined, _expectedBarn: undefined }));
  await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://checkout.stripe.test/s/inv"));
});

test("a refusal from the API is shown and nothing navigates", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This barn has not completed payment onboarding yet." } } });
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  await userEvent.click(await screen.findByTestId("rail-continue-inv-1"));
  expect(await screen.findByTestId("owner-invoice-notice-inv-1")).toHaveTextContent("has not completed payment onboarding");
  expect(window.location.assign).not.toHaveBeenCalled();
});

test("a paid invoice and one awaiting a bank transfer have no Pay control", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/billing/my-invoices") return Promise.resolve({ data: [
      { ...invoice, id: "inv-paid", status: "paid" },
      { ...invoice, id: "inv-ach", payment_rail: "bank_transfer", settlement_status: "processing" },
    ] });
    return Promise.resolve({ data: { rails: [{ rail: "card" }] } });
  });
  render(<OwnerBillingCard />);
  await screen.findByTestId("owner-invoice-inv-paid");
  expect(screen.queryByTestId("owner-invoice-pay-inv-paid")).toBeNull();
  expect(screen.queryByTestId("owner-invoice-pay-inv-ach")).toBeNull();
  expect(screen.getByTestId("owner-invoice-inv-ach")).toHaveTextContent("awaiting bank transfer");
});
