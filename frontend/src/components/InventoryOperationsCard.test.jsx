// FF-24-R002/R003/R004/R005/R007: lots and review, purchase orders and receiving, usage and forecast.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import InventoryOperationsCard from "./InventoryOperationsCard";

beforeEach(() => jest.resetAllMocks());
const CAPS = { enabled: true, usage: true, purchasing: true, lots: true, can_record: true, can_purchase: true, can_review: true, unavailable: {} };
const ITEMS = [{ id: "inv1", name: "Grain", unit: "bag", quantity: 6,
  forecast: { usage_entries: 2, average_daily_use: 0.1, days_of_supply: 60, note: "" } }];
const ORDER = { id: "po1", vendor: "Feed Co", status: "awaiting_approval", version: 1, discrepancies: [],
  lines: [{ id: "l1", label: "Grain", item_id: "inv1", quantity: 5, received: 0 }] };
const reply = (extra = {}) => (url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { ...CAPS, ...extra.caps }
  : url.endsWith("/items") ? ITEMS : url.endsWith("/purchase-orders") ? (extra.orders || [ORDER]) : (extra.lots || []) });

test("renders nothing with every lane off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = render(<InventoryOperationsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("records a manual use and shows the forecast as an estimate", async () => {
  api.get.mockImplementation(reply());
  api.post.mockResolvedValue({ data: {} });
  render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("usage-item-inv1")).toHaveTextContent("roughly 60 days left (estimate)");
  fireEvent.change(screen.getAllByLabelText("Item")[0], { target: { value: "inv1" } });
  fireEvent.change(screen.getByLabelText("Amount used"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("What it was used for"), { target: { value: "Evening feed" } });
  fireEvent.click(screen.getByText("Record use"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/usage", expect.objectContaining({
    item_id: "inv1", quantity: 2, note: "Evening feed" })));
});

test("the purchaser approves, and a delivery's difference is shown, not adjusted", async () => {
  api.get.mockImplementation(reply({ orders: [ORDER, { ...ORDER, id: "po2", status: "received",
    discrepancies: [{ line_id: "l1", label: "Grain", ordered: 5, received: 4 }] }] }));
  api.post.mockResolvedValue({ data: {} });
  render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("po-discrepancy-po2")).toHaveTextContent("Grain ordered 5, received 4. Nothing was adjusted.");
  fireEvent.click(screen.getByText("Approve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/purchase-orders/po1/actions", { action: "approve", version: 1 }));
});

test("a reviewer marks an expired lot usable", async () => {
  api.get.mockImplementation(reply({ lots: [{ id: "lot1", item_name: "Grain", label: "L-7", expires_on: "2020-01-01", expired: true,
    needs_review: true, usable: null, version: 2 }] }));
  api.post.mockResolvedValue({ data: {} });
  render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("lot-lot1")).toHaveTextContent("expired: review");
  fireEvent.click(screen.getByText("Usable"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/lots/lot1/actions",
    { version: 2, action: "review", outcome: "usable" }));
});
