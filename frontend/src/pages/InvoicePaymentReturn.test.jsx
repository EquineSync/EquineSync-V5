// FD-2026-09-28-39: the return page after paying a barn or provider invoice.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn() } };
});
import { api } from "../lib/api";
import InvoicePaymentReturn from "./InvoicePaymentReturn";

function show(kind, row, query = "?paid=1") {
  api.get.mockResolvedValue({ data: [row] });
  const base = kind === "provider" ? "/billing/provider-invoices" : "/billing/invoices";
  return render(
    <MemoryRouter initialEntries={[`${base}/${row.id}${query}`]}>
      <Routes><Route path={`${base}/:invoiceId`} element={<InvoicePaymentReturn kind={kind} />} /></Routes>
    </MemoryRouter>,
  );
}

test("a paid barn invoice shows the itemised receipt", async () => {
  show("barn", { id: "inv-1", total: 800, status: "paid", platform_service_fee_cents: 2320, discount_cents: 1680, amount_charged_cents: 82320, payment_rail: "bank_transfer", settlement_status: "settled" });
  const receipt = await screen.findByTestId("invoice-payment-receipt");
  expect(receipt).toHaveTextContent("Invoice total$800.00");
  expect(receipt).toHaveTextContent("EquineSync platform service fee$23.20");
  expect(receipt).toHaveTextContent("Bank transfer discount−$16.80");
  expect(receipt).toHaveTextContent("You paid$823.20");
});

test("a processing bank transfer on a provider invoice explains the wait", async () => {
  show("provider", { id: "pinv-1", provider_name: "Dr. Vet", total: 300, status: "open", payment_rail: "bank_transfer", settlement_status: "processing", platform_service_fee_cents: 1164, discount_cents: 636, amount_charged_cents: 31164 });
  expect(await screen.findByTestId("invoice-payment-awaiting-settlement")).toHaveTextContent("4 business days");
  expect(screen.getByTestId("invoice-payment-pinv-1")).toHaveTextContent("Dr. Vet invoice");
});

test("a returned transfer says the invoice is still due", async () => {
  show("barn", { id: "inv-1", total: 800, status: "open", settlement_status: "returned", returned_payment_fee_due_cents: 2500 }, "");
  expect(await screen.findByTestId("invoice-payment-returned")).toHaveTextContent("still due");
  expect(screen.getByTestId("invoice-payment-returned")).toHaveTextContent("$25.00");
});

test("a closed checkout says nothing was charged", async () => {
  show("barn", { id: "inv-1", total: 800, status: "open" }, "");
  expect(await screen.findByTestId("invoice-payment-not-completed")).toHaveTextContent("nothing was charged");
});

test("F-26-6: a paid invoice opened without ?paid=1 still reads as paid", async () => {
  show("barn", { id: "inv-1", total: 800, status: "paid", platform_service_fee_cents: 4000, amount_charged_cents: 84000 }, "");
  await screen.findByTestId("invoice-payment-inv-1");
  expect(screen.getByText("Paid — thank you.")).toBeInTheDocument();
  expect(screen.queryByText("This payment was not completed.")).toBeNull();
});
