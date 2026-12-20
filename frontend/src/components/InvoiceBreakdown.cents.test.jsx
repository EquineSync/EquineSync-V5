// FF-32-R001 (m): an invoice's breakdown and line items, shared by the manager's Billing page and the owner's card,
// print every amount with cents, as the owner's card already prints the bill's issued total ("$26.50 issued").
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { InvoiceBreakdown } from "./InvoiceBreakdown";
import { InvoiceLineItems } from "./InvoiceLineItems";

test("the breakdown prints each amount with cents", () => {
  render(<InvoiceBreakdown invoiceId="inv" subtotal={26.5} discount={1.5} taxRate={8} taxAmount={2} total={27} totalLabel="Original invoice total" />);
  const breakdown = screen.getByTestId("invoice-breakdown-inv");
  expect(breakdown).toHaveTextContent("Subtotal$26.50");
  expect(breakdown).toHaveTextContent("Discount− $1.50");
  expect(breakdown).toHaveTextContent("Tax (8%)$2.00");
  expect(screen.getByTestId("invoice-total-inv")).toHaveTextContent(/^\$27\.00$/);
});

test("the line items print the unit price and the line amount with cents", () => {
  render(<InvoiceLineItems invoiceId="inv" lines={[{ label: "Hand walk", quantity: 2, unitAmount: 12.5, amount: 25 }]} />);
  const row = screen.getByTestId("invoice-line-inv-0");
  expect(row).toHaveTextContent("Hand walk");
  expect(within(row).getByText("$12.50")).toBeInTheDocument();
  expect(within(row).getByText("$25.00")).toBeInTheDocument();
});
