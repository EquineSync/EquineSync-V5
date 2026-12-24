// FD-2026-09-28-39: an owner pays a barn invoice from the billing card. The
// chooser shows the barn's total, the fee and what the owner pays before
// Checkout opens; the rail goes with the checkout call.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import OwnerBillingCard from "./OwnerBillingCard";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
import { useAuth } from "../context/AuthContext";

const invoice = { financial_projection: { version: "invoice-financial-projection-v1", invoice_id: "inv-1", issuer_kind: "facility", issuer_id: "primary", remaining_service_amount_cents: 80000, state: "payable", collectable: true, currency: "USD", quote: { proceeds_cents: 80000, buyer_price_cents: 84000, platform_service_fee_cents: 4000 } }, id: "inv-1", total: 800, status: "open", due_date: "2026-10-05", items: [], subtotal: 800, discount: 0, tax_rate: 0, tax_amount: 0 };
const rails = [
  { rail: "card", label: "Card", discount_bps: 0 },
  { rail: "bank_transfer", label: "Bank transfer", discount_bps: 200, settlement_business_days: 4, returned_payment_fee_cents: 2500 },
];
const quote = () => ({ invoice_id: "inv-1", currency: "USD", merchant: { id: "primary", display_name: "Cedar Training Barn" }, payment_options: { status: "ready", rails }, amount_cents: 80000, fee_cents: 4000, buyer_price_cents: 84000, ach_discount_cents: 1680, ach_price_cents: 82320, collectable: true });

beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue(undefined);
  api.get.mockImplementation((url) => {
    if (url === "/billing/my-invoices") return Promise.resolve({ data: [invoice] });
    if (url === "/invoices/payment-options") return Promise.resolve({ data: { rails: [
      { rail: "card", label: "Card", discount_bps: 0 },
      { rail: "bank_transfer", label: "Bank transfer", discount_bps: 200, settlement_business_days: 4, returned_payment_fee_cents: 2500 },
    ] } });
    if (url === "/invoices/inv-1/fee-preview") return Promise.resolve({ data: quote() });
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
  expect(screen.getByTestId("owner-invoice-merchant-inv-1")).toHaveTextContent("Paying Cedar Training Barn");
  expect(breakdown).toHaveTextContent("Remaining invoice amount$800.00");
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

test.each([
  { payment_options: undefined },
  { payment_options: { status: "unavailable", rails } },
  { payment_options: { status: "ready", rails: [] } },
  { payment_options: { status: "ready", rails: [{ rail: "card", enabled: false }, { rail: "invented" }] } },
  { merchant: { id: "different-barn", display_name: "Other barn" } },
  { merchant: { id: "primary", display_name: "" } },
  { invoice_id: "other-invoice" }, { currency: "EUR" },
  { buyer_price_cents: 84000.5 }, { fee_cents: undefined }, { collectable: undefined },
])("an unavailable or mismatched invoice quote cannot invent a Card option: %j", async (change) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? [invoice] : { ...quote(), ...change } }));
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  expect(await screen.findByTestId("owner-invoice-notice-inv-1")).toHaveTextContent("Payment options are unavailable");
  expect(screen.queryByTestId("rail-continue-inv-1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("failed invoice review shows an unavailable message without consulting a global Card default", async () => {
  api.get.mockImplementation((url) => url === "/billing/my-invoices" ? Promise.resolve({ data: [invoice] }) : Promise.reject(new Error("unavailable")));
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  expect(await screen.findByTestId("owner-invoice-notice-inv-1")).toHaveTextContent("Could not price this invoice");
  expect(screen.queryByTestId("rail-continue-inv-1")).not.toBeInTheDocument();
  expect(api.get.mock.calls.some(([url]) => url === "/invoices/payment-options")).toBe(false);
  expect(api.post).not.toHaveBeenCalled();
});

test("a current collection hold has no chooser or provider action", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? [invoice] : { ...quote(), collectable: false, collection_hold: "The issuer has not completed payment setup." } }));
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  expect(await screen.findByTestId("owner-invoice-notice-inv-1")).toHaveTextContent("issuer has not completed payment setup");
  expect(screen.queryByTestId("rail-continue-inv-1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("the invoice-specific enabled set offers Card but withholds a disabled bank method", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? [invoice] : { ...quote(), payment_options: { status: "ready", rails: [rails[0], { ...rails[1], enabled: false }] } } }));
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  expect(await screen.findByTestId("rail-card-inv-1")).toHaveTextContent("$840.00");
  expect(screen.queryByTestId("rail-bank-inv-1")).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-invoice-merchant-inv-1")).toHaveTextContent("Cedar Training Barn");
  expect(api.post).not.toHaveBeenCalled();
});

test("switching payer and facility before a late fee quote returns cannot disclose the old merchant or enable checkout", async () => {
  let resolveQuote;
  useAuth.mockReturnValue({ user: { id: "old-payer", barn_id: "primary", role: "horse_owner" } });
  api.get.mockImplementation((url) => url === "/billing/my-invoices" ? Promise.resolve({ data: [invoice] }) : new Promise((resolve) => { resolveQuote = resolve; }));
  const view = render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  useAuth.mockReturnValue({ user: { id: "new-payer", barn_id: "new-barn", role: "horse_owner" } });
  api.get.mockResolvedValue({ data: [] });
  view.rerender(<OwnerBillingCard />);
  await act(async () => resolveQuote({ data: quote() }));
  expect(screen.queryByText(/Cedar Training Barn/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("rail-continue-inv-1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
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

// A payment whose record couldn't be saved before Stripe was called (the lead on #1670, 7799748398): the server answers
// 503 payment_not_recorded with its words, which the card shows as they are, never an object or another fallback.
const NOT_STARTED = "Your payment didn't start, because we couldn't save a record of it. You haven't been charged. Wait a minute, refresh your bills and try again. If it happens again, contact whoever sent the bill.";
const HELD = "You haven't been charged. This bill is on hold while its record is checked. Contact whoever sent the bill.";
const notRecorded = (held) => ({ response: { status: 503, data: { detail: { code: "payment_not_recorded", message: held ? HELD : NOT_STARTED, held } } } });

test.each([[false, NOT_STARTED], [true, HELD]])("a payment whose record couldn't be saved says so in the server's words (held %s)", async (held, said) => {
  api.post.mockRejectedValue(notRecorded(held));
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
  await userEvent.click(await screen.findByTestId("rail-continue-inv-1"));
  expect(await screen.findByTestId("owner-invoice-notice-inv-1")).toHaveTextContent(said);
  expect(screen.getByTestId("owner-invoice-notice-inv-1").textContent).toBe(said);
  expect(window.location.assign).not.toHaveBeenCalled();
});
