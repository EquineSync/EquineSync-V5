// Barn service catalogue and monthly charges on the staff Billing page
// (approved 27 Sep 2026).
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), put: jest.fn(), delete: jest.fn() } };
});
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
import useProtectedDraft from "../hooks/useProtectedDraft";
const readyRecovery = () => ({ status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), update: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() });
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import Billing from "./Billing";

let catalog = [];
let charges = [];

beforeEach(() => {
  useProtectedDraft.mockImplementation(readyRecovery);
  catalog = [
    { id: "c1", description: "Blanketing", unit_amount: 25, billing_kind: "recurring", active: true, price_history: [] },
    { id: "c2", description: "Extra flake", unit_amount: 3, billing_kind: "per_occurrence", active: true, price_history: [] },
  ];
  charges = [];
  api.get.mockImplementation((url) => {
    if (url.startsWith("/billing/catalog")) return Promise.resolve({ data: catalog });
    if (url === "/invoices/quick-items") return Promise.resolve({ data: catalog });
    if (url === "/recurring-charges") return Promise.resolve({ data: charges });
    if (url === "/billing/settings") return Promise.resolve({ data: { auto_generate_monthly: false, last_auto_run: null } });
    if (url === "/invoices/payers") return Promise.resolve({ data: [{ id: "owner-1", full_name: "Olive Owner", role: "horse_owner" }, { id: "parent-1", full_name: "Pat Parent", role: "parent" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Bella", owner_id: "owner-1" }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset(); api.post.mockResolvedValue({ data: {} });
  api.patch.mockReset(); api.patch.mockResolvedValue({ data: {} });
  api.put.mockReset(); api.put.mockResolvedValue({ data: { auto_generate_monthly: true, last_auto_run: null } });
  toast.success.mockReset(); toast.error.mockReset();
});

test("the catalogue lists items by kind and adds a new monthly item", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const row = await screen.findByTestId("catalog-row-c1");
  expect(row).toHaveTextContent("Blanketing");
  expect(row).toHaveTextContent("Monthly");
  expect(screen.getByTestId("catalog-row-c2")).toHaveTextContent("Per occurrence");

  await userEvent.type(screen.getByTestId("catalog-add-name"), "Stall board");
  await userEvent.type(screen.getByTestId("catalog-add-price"), "650");
  await userEvent.click(screen.getByTestId("catalog-add-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/billing/catalog", { description: "Stall board", unit_amount: 650, billing_kind: "recurring" }));
});

test("changing a price says it applies to invoices generated from now on", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("catalog-price-edit-c1"));
  const input = screen.getByTestId("catalog-price-input-c1");
  await userEvent.clear(input);
  await userEvent.type(input, "30");
  await userEvent.click(screen.getByTestId("catalog-price-save-c1"));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/billing/catalog/c1", { unit_amount: 30 }));
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("from now on"));
});

test("a monthly charge is built from monthly catalogue items and carries their references", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("recurring-toggle"));
  const owner = await screen.findByTestId("recurring-owner");
  expect(within(owner).getByText("Pat Parent (parent)")).toBeInTheDocument();  // FD-2026-10-02-41
  await userEvent.selectOptions(owner, "owner-1");
  await userEvent.selectOptions(screen.getByTestId("recurring-horse"), "h1");
  expect(screen.queryByTestId("recurring-item-c2")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("recurring-item-c1"));
  await userEvent.click(screen.getByTestId("recurring-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/recurring-charges", expect.objectContaining({
    owner_id: "owner-1", horse_id: "h1", description: "Blanketing", day_of_month: 1, due_days: 7,
    items: [{ description: "Blanketing", quantity: 1, unit_amount: 25, catalog_item_id: "c1" }],
  })));
});

test("an existing charge shows the current catalogue price, and generating reports creation separately from delivery", async () => {
  charges = [{ id: "rc1", owner_id: "owner-1", horse_id: "h1", active: true, day_of_month: 1, last_run_period: null,
               items: [{ description: "Blanketing", quantity: 1, unit_amount: 20, amount: 20, catalog_item_id: "c1" }] }];
  api.post.mockImplementation((url) => (url === "/admin/recurring-charges/run"
    ? Promise.resolve({ data: { period: "2026-10", generated_count: 1, skipped_count: 0, generated_invoice_ids: ["i1"] } })
    : Promise.resolve({ data: {} })));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const row = await screen.findByTestId("recurring-row-rc1");
  await waitFor(() => expect(row).toHaveTextContent("Olive Owner (Bella)"));
  await waitFor(() => expect(row).toHaveTextContent("$25"));
  await userEvent.click(screen.getByTestId("recurring-generate"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("1 invoice generated for 2026-10. Review delivery status on each invoice."));
});

test("quick add on the invoice form keeps the catalogue reference on the line", async () => {
  api.post.mockImplementation((url) => (url === "/invoices" ? Promise.resolve({ data: { id: "inv-1", invoice_number: "INV-0009" } }) : Promise.resolve({ data: {} })));
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.selectOptions(await screen.findByTestId("new-invoice-owner"), "owner-1");
  await userEvent.type(screen.getByTestId("new-invoice-due"), "2026-10-15");
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.click(await screen.findByTestId("quick-item-c2"));
  await userEvent.click(screen.getByTestId("quick-add-selected"));
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/invoices", expect.objectContaining({
    items: [{ description: "Extra flake", quantity: 1, unit_amount: 3, catalog_item_id: "c2" }],
  })));
});

test("a monthly item can be marked as a board level", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await screen.findByTestId("catalog-row-c1");
  await userEvent.type(screen.getByTestId("catalog-add-name"), "Stall board");
  await userEvent.type(screen.getByTestId("catalog-add-price"), "650");
  await userEvent.click(screen.getByTestId("catalog-add-board"));
  await userEvent.click(screen.getByTestId("catalog-add-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/billing/catalog", { description: "Stall board", unit_amount: 650, billing_kind: "recurring", category: "board" }));
});

test("a board move is previewed, then recorded, and the owner is told", async () => {
  catalog = [
    { id: "b1", description: "Stall board", unit_amount: 650, billing_kind: "recurring", category: "board", active: true, price_history: [] },
    { id: "b2", description: "Pasture board", unit_amount: 400, billing_kind: "recurring", category: "board", active: true, price_history: [] },
    { id: "c1", description: "Blanketing", unit_amount: 25, billing_kind: "recurring", active: true, price_history: [] },
  ];
  const message = "Bella moved from Stall board to Pasture board from 16 Oct. A proration charge of $120.97 will appear on this month's invoice.";
  api.post.mockImplementation((url) => {
    if (url === "/billing/board-moves/preview") return Promise.resolve({ data: { message, proration_cents: 12097, applies_to: "this" } });
    if (url === "/billing/board-moves") return Promise.resolve({ data: { id: "m1", message } });
    return Promise.resolve({ data: {} });
  });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("board-move-toggle"));
  const level = await screen.findByTestId("board-move-level");
  await waitFor(() => expect(within(level).getByText(/Pasture board/)).toBeInTheDocument());
  expect(within(level).queryByText(/Blanketing/)).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByTestId("board-move-horse"), "h1");
  await userEvent.selectOptions(level, "b2");
  expect(screen.queryByTestId("board-move-confirm")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("board-move-preview"));
  expect(await screen.findByTestId("board-move-preview-result")).toHaveTextContent("proration charge of $120.97");
  expect(api.post).toHaveBeenCalledWith("/billing/board-moves/preview", expect.objectContaining({ horse_id: "h1", to_catalog_item_id: "b2" }));
  await userEvent.click(screen.getByTestId("board-move-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/billing/board-moves", expect.objectContaining({ horse_id: "h1", to_catalog_item_id: "b2" })));
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("The owner has been told."));
});

test("automatic monthly generation is an option the barn turns on", async () => {
  render(<MemoryRouter><Billing /></MemoryRouter>);
  const toggle = await screen.findByTestId("recurring-auto-toggle");
  expect(toggle).not.toBeChecked();
  await userEvent.click(toggle);
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/billing/settings", { auto_generate_monthly: true }));
  await waitFor(() => expect(screen.getByTestId("recurring-auto-toggle")).toBeChecked());
  expect(toast.success).toHaveBeenCalledWith(expect.stringContaining("on each charge's bill day"));
});



test("a monthly run reports held responsibility instead of saying everything was sent", async () => {
  api.post.mockResolvedValue({ data: { period: "2026-10", generated_count: 0, held_count: 2 } });
  render(<MemoryRouter><Billing /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("recurring-generate"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("0 invoices generated; 2 charges held for billing responsibility review."));
});
