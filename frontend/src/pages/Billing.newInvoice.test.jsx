// B4 prep: barn staff create an invoice from the Billing page.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import Billing from "./Billing";

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/invoices") return Promise.resolve({ data: [] });
    if (url === "/invoices/payers") return Promise.resolve({ data: [{ id: "owner-1", full_name: "Olive Owner", email: "owner@example.com", role: "horse_owner" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Bella", owner_id: "owner-1" }, { id: "h2", name: "Other", owner_id: "owner-2" }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
  api.post.mockResolvedValue({ data: { id: "inv-new" } });
});

test("creates an invoice for a barn owner with one line", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("new-invoice-owner"), "owner-1");
  await userEvent.selectOptions(screen.getByTestId("new-invoice-horse"), "h1");
  await userEvent.type(screen.getByTestId("new-invoice-due"), "2026-10-15");
  await userEvent.type(screen.getByTestId("new-invoice-line-desc-0"), "Board, October");
  await userEvent.type(screen.getByTestId("new-invoice-line-amount-0"), "800");
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", {
    owner_id: "owner-1", horse_id: "h1", due_date: "2026-10-15", notes: null,
    items: [{ description: "Board, October", quantity: 1, unit_amount: 800, amount: 800 }],
  }));
});

test("refuses to submit without a payer, a due date and a line", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.click(await screen.findByTestId("new-invoice-submit"));
  expect(await screen.findByTestId("new-invoice-error")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
