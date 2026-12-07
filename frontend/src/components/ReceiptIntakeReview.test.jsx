import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { api } from "../lib/api";
import ReceiptIntakeReview from "./ReceiptIntakeReview";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
test("review shows both source references, can cancel, and sends the displayed choice only on confirmation", async () => {
  const choice = { barn_id: "barn-a", candidate_type: "invoice", destination_id: "draft_extraction", version: "abc", manual_source_id: "manual-1" };
  api.get.mockResolvedValue({ data: { choice, barn_name: "Synthetic Hay Barn", comparison: "exact_bytes",
    sources: [{ id: "gmail-1", origin: "gmail" }, { id: "manual-1", origin: "manual" }] } });
  api.post.mockResolvedValue({ data: choice }); const confirmed = jest.fn();
  render(<ReceiptIntakeReview sourceId="gmail-1" sourceType="invoice" onConfirmed={confirmed} />);
  fireEvent.click(screen.getByText("Review receipt destination"));
  expect(await screen.findByText(/identical content/)).toBeVisible();
  for (const label of [/Synthetic Hay Barn/, /Gmail attachment · gmail-1/, /Manual upload · manual-1/, /Private AI drafts/, /Supplier invoice or receipt/])
    expect(screen.getByText(label)).toBeVisible();
  fireEvent.click(screen.getByText("Cancel receipt review")); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Review receipt destination")); fireEvent.click(await screen.findByText("Confirm receipt destination"));
  await waitFor(() => expect(confirmed).toHaveBeenCalledWith(choice));
  expect(api.post.mock.calls).toEqual([["/ai/receipt-intake/gmail-1/confirm",choice]]);
});
