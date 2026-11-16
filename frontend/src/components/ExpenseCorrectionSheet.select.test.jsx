import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import ExpenseCorrectionSheet from "./ExpenseCorrectionSheet";

// Radix Select can fire onValueChange("") on its own mount. This stand-in does exactly that, then offers a real choice.
jest.mock("./onboarding/FormPrimitives", () => {
  const React = require("react");
  return {
    Select: ({ value, onChange, testid }) => {
      React.useEffect(() => { onChange(""); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
      return <button type="button" data-testid={testid} data-value={value} onClick={() => onChange("tack")}>{value}</button>;
    },
  };
});

const FIELDS = [
  { key: "category", label: "Category", kind: "select", opts: ["feed", "tack"] },
  { key: "amount", label: "Amount", type: "number" },
];
const record = { id: "e1", updated_at: "2026-11-10T09:00:00+00:00", data: { category: "feed", amount: 25 } };

test("a blank from the category select on mount is ignored, so only the amount is sent", async () => {
  const onSubmit = jest.fn().mockResolvedValue(undefined);
  render(<ExpenseCorrectionSheet record={record} fields={FIELDS} onSubmit={onSubmit} onClose={() => {}} onReload={() => {}} />);
  expect(screen.getByTestId("expense-correct-category")).toHaveAttribute("data-value", "feed");
  fireEvent.change(screen.getByTestId("expense-correct-amount"), { target: { value: "30" } });
  fireEvent.change(screen.getByTestId("expense-correct-reason"), { target: { value: "receipt" } });
  await act(async () => { fireEvent.click(screen.getByTestId("expense-correct-submit")); });
  expect(onSubmit).toHaveBeenCalledWith({ data: { amount: 30 }, reason: "receipt", seen_updated_at: record.updated_at });
});

test("a real category choice is still sent", async () => {
  const onSubmit = jest.fn().mockResolvedValue(undefined);
  render(<ExpenseCorrectionSheet record={record} fields={FIELDS} onSubmit={onSubmit} onClose={() => {}} onReload={() => {}} />);
  fireEvent.click(screen.getByTestId("expense-correct-category"));
  fireEvent.change(screen.getByTestId("expense-correct-reason"), { target: { value: "wrong category" } });
  await act(async () => { fireEvent.click(screen.getByTestId("expense-correct-submit")); });
  expect(onSubmit).toHaveBeenCalledWith({ data: { category: "tack" }, reason: "wrong category", seen_updated_at: record.updated_at });
});
