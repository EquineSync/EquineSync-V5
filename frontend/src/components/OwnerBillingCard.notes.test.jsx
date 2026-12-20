// FF-32-R001 (l): the manager's invoice form asks for "Notes to the owner (optional)", and the payer's read of
// /billing/my-invoices carries them (PAYER_INVOICE_FIELDS in backend/core/financial_evidence.py). An opened bill on the
// owner's card shows them; a bill with no notes shows no notes box.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

const bill = (id, notes) => ({ id, status: "open", total: 26.5, subtotal: 26.5, due_date: "2026-12-31", notes,
  items: [{ description: "Hand walk", quantity: 1, unit_amount: 26.5, amount: 26.5 }] });

beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "payer", barn_id: "primary", role: "horse_owner" } });
  api.post.mockResolvedValue({ data: {} });
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices"
    ? [bill("noted", "Farrier moved to Friday.\nPay by the 5th, please."), bill("plain", null)] : {} }));
});

test("an opened bill shows the notes its sender wrote to the owner", async () => {
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("invoice-expand-noted"));
  const notes = screen.getByTestId("owner-invoice-notes-noted");
  expect(notes).toHaveTextContent("Invoice Notes");
  expect(notes).toHaveTextContent("Farrier moved to Friday. Pay by the 5th, please.");
});

test("an opened bill with no notes shows no notes box", async () => {
  render(<OwnerBillingCard />);
  await userEvent.click(await screen.findByTestId("invoice-expand-plain"));
  expect(screen.getByTestId("owner-invoice-detail-plain")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-invoice-notes-plain")).toBeNull();
});
