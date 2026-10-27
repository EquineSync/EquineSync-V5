import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Inventory from "./Inventory";
import { api } from "../lib/api";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);
// The page's other cards make their own reads; they are not under test here, and under CI load
// their extra renders pushed the row past findBy's wait. Stub them so the row depends on one read.
jest.mock("../components/RestockRequestsCard", () => () => null);
jest.mock("../components/InventoryOperationsCard", () => () => null);
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));
beforeEach(() => { jest.clearAllMocks(); });
async function show(data) {
  const rows = [{ id: "item-1", category: "hay", name: "Reviewed hay", unit: "bales", ...data }];
  // Answer each read by its URL: the rows only for /inventory, capabilities off for the rest.
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/inventory" ? rows : {} }));
  render(<MemoryRouter><Inventory /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/inventory"));
  return within(await screen.findByTestId("inventory-row-item-1"));
}
test.each([["missing", {}], ["null", { quantity: null }], ["empty", { quantity: "" }], ["whitespace", { quantity: " " }], ["invalid", { quantity: "unknown" }], ["boolean", { quantity: false }], ["array", { quantity: [] }], ["hex", { quantity: "0x10" }], ["binary", { quantity: "0b10" }], ["octal", { quantity: "0o10" }], ["underscore", { quantity: "1_000" }], ["unicode digits", { quantity: "١٢" }]])("%s current quantity remains unknown without a low-stock claim", async (_label, data) => {
  const row = await show({ low_stock: true, reorder_at: 3, ...data });
  expect(row.getByText("Unknown", { exact: true })).toBeInTheDocument();
  expect(row.queryByText("low stock", { exact: true })).not.toBeInTheDocument();
  expect(screen.queryByTestId("inventory-low-stock-badge")).not.toBeInTheDocument();
  expect(screen.getByTestId("inventory-unknown-stock-badge")).toHaveTextContent("1 quantity unknown");
  expect(api.post).not.toHaveBeenCalled(); expect(api.delete).not.toHaveBeenCalled();
});
test.each([[0, true], [2, true], ["8", false]])("known quantity %s preserves its value and low-stock evidence", async (quantity, lowStock) => {
  const row = await show({ quantity, low_stock: lowStock, reorder_at: 3 });
  expect(row.getByText(String(quantity), { exact: true })).toBeInTheDocument();
  expect(row.queryByText("Unknown", { exact: true })).not.toBeInTheDocument();
  expect(Boolean(row.queryByText("low stock", { exact: true }))).toBe(lowStock);
});
