// FF-03-R008, the row's next PR (the lead, 8131759562): the three invoice Pay buttons need a connection. While the
// browser reports none, an owner's barn bill, a provider bill and a trainer bill each turn Pay and its Continue off and
// say why; a payment that left with no connection says it wasn't sent, and one whose answer was lost online keeps the
// card's own words (it may have been charged).
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "payer", barn_id: "barn" } }) }));
const mockScope = { capture: () => 1, current: () => true, config: {}, locked: false };
jest.mock("../hooks/useSetupPageScope", () => ({ __esModule: true, default: () => mockScope }));
import { api } from "../lib/api";
import OwnerBillingCard from "./OwnerBillingCard";
import OwnerProviderInvoicesCard from "./OwnerProviderInvoicesCard";
import TrainerPayerInvoices from "./TrainerPayerInvoices";

const NOTE = "This needs a connection. It is turned off until you are connected.";
const NOT_SENT = "This needs a connection, so it was not sent. Press it again once you are connected.";
let onLine = true;
beforeAll(() => { Object.defineProperty(window.navigator, "onLine", { configurable: true, get: () => onLine }); });
beforeEach(() => {
  jest.clearAllMocks();
  onLine = true;
  delete window.location;
  window.location = { assign: jest.fn(), href: "http://localhost/" };
});
const goOffline = () => { onLine = false; act(() => { window.dispatchEvent(new Event("offline")); }); };
const goOnline = () => { onLine = true; act(() => { window.dispatchEvent(new Event("online")); }); };
const leftOffline = { config: { _leftOffline: true } };
const lostOnline = { config: { _leftOffline: false } };

// An owner's barn bill (OwnerBillingCard).
const barnBill = { financial_projection: { version: "invoice-financial-projection-v1", invoice_id: "inv-1", issuer_kind: "facility",
  issuer_id: "primary", remaining_service_amount_cents: 80000, state: "payable", collectable: true, currency: "USD",
  quote: { proceeds_cents: 80000, buyer_price_cents: 84000, platform_service_fee_cents: 4000 } },
  id: "inv-1", total: 800, status: "open", due_date: "2026-10-05", items: [], subtotal: 800, discount: 0, tax_rate: 0, tax_amount: 0 };
const barnQuote = { invoice_id: "inv-1", currency: "USD", merchant: { id: "primary", display_name: "Cedar Training Barn" },
  payment_options: { status: "ready", rails: [{ rail: "card", label: "Card", discount_bps: 0 }] }, amount_cents: 80000,
  fee_cents: 4000, buyer_price_cents: 84000, ach_discount_cents: 0, ach_price_cents: 84000, collectable: true };
const serveBarn = () => api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? [barnBill]
  : url === "/invoices/inv-1/fee-preview" ? barnQuote : [] }));

test("a barn bill's Pay and Continue are turned off with the reason while offline", async () => {
  serveBarn();
  render(<OwnerBillingCard />);
  const pay = await screen.findByTestId("owner-invoice-pay-inv-1");
  expect(pay).toBeEnabled();
  goOffline();
  expect(pay).toBeDisabled();
  expect(screen.getByTestId("owner-invoice-online-required-inv-1")).toHaveTextContent(NOTE);
  goOnline();
  await userEvent.click(pay);
  const next = await screen.findByTestId("rail-continue-inv-1");
  goOffline();
  expect(next).toBeDisabled();
  expect(screen.getByTestId("owner-invoice-online-required-inv-1")).toBeInTheDocument();
  goOnline();
  expect(next).toBeEnabled();
  expect(screen.queryByTestId("owner-invoice-online-required-inv-1")).not.toBeInTheDocument();
});

test.each([[leftOffline, NOT_SENT], [lostOnline, "Payment status is unavailable. Refresh your bills before trying again."]])(
  "a barn bill's payment that got no answer says what is true (%#)", async (failure, words) => {
    serveBarn();
    api.post.mockRejectedValue(failure);
    render(<OwnerBillingCard />);
    await userEvent.click(await screen.findByTestId("owner-invoice-pay-inv-1"));
    await userEvent.click(await screen.findByTestId("rail-continue-inv-1"));
    expect(await screen.findByTestId("owner-invoice-notice-inv-1")).toHaveTextContent(words);
  });

// A provider bill (OwnerProviderInvoicesCard).
const providerBill = { id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Bella", total: 300, status: "open", due_date: "2026-10-01" };
const serveProvider = () => api.get.mockImplementation((url) => Promise.resolve({ data: url === "/provider-invoices" ? [providerBill]
  : url === "/provider-invoices/payment-options" ? { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] }
    : url === "/provider-invoices/pinv-1/pricing" ? { proceeds_cents: 30000, platform_service_fee_cents: 1800,
      buyer_price_cents: 31800, ach_discount_cents: 636, ach_price_cents: 31164 } : [] }));

test("a provider bill's Pay and Continue are turned off with the reason while offline", async () => {
  serveProvider();
  render(<OwnerProviderInvoicesCard />);
  const pay = await screen.findByTestId("owner-provider-invoice-pay-pinv-1");
  goOffline();
  expect(pay).toBeDisabled();
  expect(screen.getByTestId("owner-provider-invoice-online-required-pinv-1")).toHaveTextContent(NOTE);
  goOnline();
  await userEvent.click(pay);
  const next = await screen.findByTestId("rail-continue-pinv-1");
  goOffline();
  expect(next).toBeDisabled();
  goOnline();
  expect(screen.queryByTestId("owner-provider-invoice-online-required-pinv-1")).not.toBeInTheDocument();
});

test("a provider bill's payment that left with no connection says it wasn't sent", async () => {
  serveProvider();
  api.post.mockRejectedValue(leftOffline);
  render(<OwnerProviderInvoicesCard />);
  await userEvent.click(await screen.findByTestId("owner-provider-invoice-pay-pinv-1"));
  await userEvent.click(await screen.findByTestId("rail-continue-pinv-1"));
  expect(await screen.findByTestId("owner-provider-invoice-notice-pinv-1")).toHaveTextContent(NOT_SENT);
});

// A trainer bill (TrainerPayerInvoices).
const trainerProjection = { collectable: true, remaining_service_amount_cents: 30000,
  quote: { buyer_price_cents: 32100, proceeds_cents: 30000, platform_service_fee_cents: 2100 } };
const trainerBill = { id: "invoice", owner_id: "payer", total: 300, currency: "USD", status: "open", due_date: "2026-10-15",
  service_from: "2026-10-01", service_through: "2026-10-31", items: [], financial_projection: trainerProjection };
const serveTrainer = () => api.get.mockImplementation((url) => Promise.resolve({ data: String(url).includes("payment-preview")
  ? { invoice_id: "invoice", collectable: true, collection_hold: null, financial_projection: trainerProjection,
    payment_options: { status: "ready", rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } }
  : [trainerBill] }));

test("a trainer bill's Review Payment and Continue are turned off with the reason while offline", async () => {
  serveTrainer();
  render(<TrainerPayerInvoices />);
  const review = await screen.findByRole("button", { name: "Review Payment" });
  goOffline();
  expect(review).toBeDisabled();
  expect(screen.getByTestId("trainer-invoice-online-required-invoice")).toHaveTextContent(NOTE);
  goOnline();
  await userEvent.click(review);
  const next = await screen.findByRole("button", { name: "Continue to Secure Payment" });
  goOffline();
  expect(next).toBeDisabled();
  goOnline();
  expect(next).toBeEnabled();
  expect(screen.queryByTestId("trainer-invoice-online-required-invoice")).not.toBeInTheDocument();
});

test("a trainer bill's payment that left with no connection says it wasn't sent", async () => {
  serveTrainer();
  api.post.mockRejectedValue(leftOffline);
  render(<TrainerPayerInvoices />);
  await userEvent.click(await screen.findByRole("button", { name: "Review Payment" }));
  await userEvent.click(await screen.findByRole("button", { name: "Continue to Secure Payment" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(NOT_SENT));
});
