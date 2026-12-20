// FF-32-R001 (l): the manager's invoice form asks for "Notes to the owner (optional)", and the payer's read of
// /billing/my-invoices carries them (PAYER_INVOICE_FIELDS in backend/core/financial_evidence.py). An opened bill on the
// owner's card shows them; a bill with no readable notes shows no notes box.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

const NOTES = "Farrier moved to Friday.\nPay by the 5th, please.";

const bill = (id, notes) => ({ id, status: "open", total: 26.5, subtotal: 26.5, due_date: "2026-12-31", notes,
  items: [{ description: "Hand walk", quantity: 1, unit_amount: 26.5, amount: 26.5 }] });

beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "payer", barn_id: "primary", role: "horse_owner" } });
  api.post.mockResolvedValue({ data: {} });
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices"
    ? [bill("noted", NOTES), bill("plain", null)] : {} }));
});

test("an opened bill shows the notes its sender wrote to the owner, above its lines, with their line breaks", async () => {
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("invoice-expand-noted"));
  const notes = screen.getByTestId("owner-invoice-notes-noted");
  // A heading, as the Attachments section beside it has, so heading navigation finds it.
  expect(within(notes).getByRole("heading", { name: "Invoice Notes" })).toBeInTheDocument();
  const text = within(notes).getByText((_, element) => element.textContent === NOTES);
  expect(text).toHaveClass("whitespace-pre-line");
  expect(notes.compareDocumentPosition(screen.getByTestId("invoice-lines-noted")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test.each([["no notes", null], ["notes of spaces", "   "], ["notes that are not text", { text: "x" }]])(
  "an opened bill with %s shows no notes box", async (_, notes) => {
    api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? [bill("plain", notes)] : {} }));
    render(<OwnerBillingCard />);
    await userEvent.click(await screen.findByTestId("invoice-expand-plain"));
    expect(screen.getByTestId("invoice-lines-plain")).toBeInTheDocument();
    expect(screen.queryByTestId("owner-invoice-notes-plain")).toBeNull();
  });
