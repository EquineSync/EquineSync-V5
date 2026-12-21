// FD-2026-09-28-39: the owner pays a provider invoice; the chooser shows the
// provider's total plus the 6% fee before Checkout opens.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import OwnerProviderInvoicesCard from "./OwnerProviderInvoicesCard";

const inv = { id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Bella", total: 300, status: "open", due_date: "2026-10-01" };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/provider-invoices") return Promise.resolve({ data: [inv, { ...inv, id: "pinv-ret", settlement_status: "returned" }] });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    if (url === "/provider-invoices/pinv-1/pricing") return Promise.resolve({ data: { proceeds_cents: 30000, platform_service_fee_cents: 1800, buyer_price_cents: 31800, ach_discount_cents: 636, ach_price_cents: 31164 } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
  delete window.location;
  window.location = { assign: jest.fn(), href: "http://localhost/" };
});

test("card-only: the breakdown shows and checkout is called with card", async () => {
  api.post.mockResolvedValue({ data: { url: "https://checkout.stripe.test/s/pinv" } });
  render(<OwnerProviderInvoicesCard />);
  await userEvent.click(await screen.findByTestId("owner-provider-invoice-pay-pinv-1"));
  const breakdown = await screen.findByTestId("rail-chooser-breakdown-pinv-1");
  expect(breakdown).toHaveTextContent("Dr. Vet invoice$300.00");
  expect(breakdown).toHaveTextContent("EquineSync platform service fee$18.00");
  expect(breakdown).toHaveTextContent("You pay$318.00");
  expect(screen.queryByTestId("rail-bank-pinv-1")).toBeNull();
  await userEvent.click(screen.getByTestId("rail-continue-pinv-1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/provider-invoices/pinv-1/checkout", { payment_rail: "card" }));
  await waitFor(() => expect(window.location.assign).toHaveBeenCalledWith("https://checkout.stripe.test/s/pinv"));
});

// G-044: the row prints the bill's total as its payment breakdown does, cents included.
test("G-044: an invoice's row prints its total with cents, as its breakdown does", async () => {
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("owner-provider-invoice-pinv-1")).toHaveTextContent("Dr. Vet · Bella$300.00 · Due");
  await userEvent.click(screen.getByTestId("owner-provider-invoice-pay-pinv-1"));
  expect(await screen.findByTestId("rail-chooser-breakdown-pinv-1")).toHaveTextContent("Dr. Vet invoice$300.00");
});

test("a returned bank transfer is explained and the invoice stays payable", async () => {
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("owner-provider-invoice-returned-pinv-ret")).toHaveTextContent("$25.00 returned-payment fee");
  expect(screen.getByTestId("owner-provider-invoice-pinv-ret")).toHaveTextContent("payment returned");
  expect(screen.getByTestId("owner-provider-invoice-pay-pinv-ret")).toBeInTheDocument();
});

// A payment whose record couldn't be saved before Stripe was called (the lead on #1670, 7799748398): the server answers
// 503 payment_not_recorded with its words, which the card shows as they are, never an object or another fallback.
const NOT_STARTED = "Your payment didn't start, because we couldn't save a record of it. You haven't been charged. Wait a minute, refresh your bills and try again. If it happens again, contact whoever sent the bill.";
const HELD = "You haven't been charged. This bill is on hold while its record is checked. Contact whoever sent the bill.";
const notRecorded = (held) => ({ response: { status: 503, data: { detail: { code: "payment_not_recorded", message: held ? HELD : NOT_STARTED, held } } } });

test.each([[false, NOT_STARTED], [true, HELD]])("a provider payment whose record couldn't be saved says so in the server's words (held %s)", async (held, said) => {
  api.post.mockRejectedValue(notRecorded(held));
  render(<OwnerProviderInvoicesCard />);
  await userEvent.click(await screen.findByTestId("owner-provider-invoice-pay-pinv-1"));
  await userEvent.click(await screen.findByTestId("rail-continue-pinv-1"));
  expect(await screen.findByText(said)).toBeInTheDocument();
  expect(screen.queryByText(/payment result is unconfirmed/)).toBeNull();
  expect(window.location.assign).not.toHaveBeenCalled();
});
