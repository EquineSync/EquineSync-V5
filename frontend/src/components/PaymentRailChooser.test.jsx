import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import PaymentRailChooser from "./PaymentRailChooser";

const pricing = { proceeds_cents: 10000, platform_service_fee_cents: 500, buyer_price_cents: 10500, ach_discount_cents: 210, ach_price_cents: 10290 };
const card = { rail: "card" };
const bank = { rail: "bank_transfer", settlement_business_days: 4, returned_payment_fee_cents: 2500 };

test.each([undefined, [], [{ rail: "card", enabled: false }], [{ rail: "unknown" }]])("missing, disabled or unknown methods never create a Card fallback: %j", async (rails) => {
  const confirm = jest.fn();
  render(<PaymentRailChooser id="invoice" pricing={pricing} rails={rails} onConfirm={confirm} />);
  expect(screen.getByRole("status")).toHaveTextContent("Payment options are unavailable");
  expect(screen.getByTestId("rail-continue-invoice")).toBeDisabled();
  expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("rail-continue-invoice"));
  expect(confirm).not.toHaveBeenCalled();
});

test.each([{ buyer_price_cents: null }, { buyer_price_cents: 10500.5 }, { platform_service_fee_cents: "500" }, { proceeds_cents: 10001 }, { collectable: false }])("malformed quote or current hold does not display an invented zero payment: %j", (change) => {
  render(<PaymentRailChooser id="invoice" pricing={{ ...pricing, ...change }} rails={[card]} onConfirm={jest.fn()} />);
  expect(screen.queryByTestId("rail-chooser-breakdown-invoice")).not.toBeInTheDocument();
  expect(screen.getByTestId("rail-continue-invoice")).toBeDisabled();
});

test("bank-only configuration shows the authorized bank price without inventing Card", async () => {
  const confirm = jest.fn();
  render(<PaymentRailChooser id="invoice" pricing={pricing} rails={[bank]} onConfirm={confirm} />);
  expect(screen.queryByTestId("rail-card-invoice")).not.toBeInTheDocument();
  expect(screen.getByTestId("rail-bank-invoice")).toHaveTextContent("$102.90");
  await userEvent.click(screen.getByTestId("rail-continue-invoice"));
  expect(confirm).toHaveBeenCalledWith("bank_transfer");
});

test("removed selected method requires another explicit choice instead of silently changing payment method", async () => {
  const confirm = jest.fn();
  const view = render(<PaymentRailChooser id="invoice" pricing={pricing} rails={[card, bank]} onConfirm={confirm} />);
  await userEvent.click(screen.getByTestId("rail-bank-invoice").querySelector("input"));
  view.rerender(<PaymentRailChooser id="invoice" pricing={pricing} rails={[card]} onConfirm={confirm} />);
  expect(screen.getByTestId("rail-continue-invoice")).toBeDisabled();
  await userEvent.click(screen.getByTestId("rail-card-invoice").querySelector("input"));
  await userEvent.click(screen.getByTestId("rail-continue-invoice"));
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(confirm).toHaveBeenCalledWith("card");
});

test("incomplete bank terms or inconsistent discount do not expose that method", () => {
  const view = render(<PaymentRailChooser id="invoice" pricing={pricing} rails={[card, { rail: "bank_transfer" }]} onConfirm={jest.fn()} />);
  expect(screen.queryByTestId("rail-bank-invoice")).not.toBeInTheDocument();
  view.rerender(<PaymentRailChooser id="invoice" pricing={{ ...pricing, ach_price_cents: 1 }} rails={[card, bank]} onConfirm={jest.fn()} />);
  expect(screen.queryByTestId("rail-bank-invoice")).not.toBeInTheDocument();
});
