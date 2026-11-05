// FF-24-R003: someone named as a purchaser has a screen to approve on, showing each order's total and nothing else about cost.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import PurchaseOrders from "./PurchaseOrders";

const ORDER = { id: "po1", vendor: { name: "Feed Co" }, status: "awaiting_approval", version: 2, currency: "usd", total: 120,
  lines: [{ id: "l1", label: "Grain", quantity: 5, received: 0 }], discrepancies: [] };
const serve = (caps, orders = [ORDER]) => api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? caps : orders }));

beforeEach(() => jest.resetAllMocks());

test("a purchaser approves an order, sees its total, and gets no way to change vendors or record stock", async () => {
  serve({ enabled: true, can_purchase: true, can_record: true });
  api.post.mockResolvedValue({ data: {} });
  render(<PurchaseOrders />);
  const row = await screen.findByTestId("po-po1");
  expect(row).toHaveTextContent("120 USD");
  expect(screen.queryByText("New vendor")).not.toBeInTheDocument();
  expect(screen.queryByText("Ask for approval")).not.toBeInTheDocument();
  expect(screen.queryByText("Record delivery")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/purchase-orders/po1/actions", expect.objectContaining({ action: "approve", version: 2 })));
});

test("someone who isn't a purchaser is told so and no orders are read", async () => {
  serve({ enabled: true, can_purchase: false, can_record: true });
  render(<PurchaseOrders />);
  expect(await screen.findByTestId("purchase-orders-not-yours")).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalledWith("/inventory-operations/purchase-orders");
});

test("orders that can't be read say so, rather than that there are none", async () => {
  api.get.mockImplementation((url) => (url.endsWith("/capabilities") ? Promise.resolve({ data: { enabled: true, can_purchase: true } }) : Promise.reject(new Error("offline"))));
  render(<PurchaseOrders />);
  expect(await screen.findByTestId("purchase-orders-failed")).toBeInTheDocument();
  expect(screen.queryByTestId("purchase-orders-none")).not.toBeInTheDocument();
});

test("nothing to approve, or capabilities that can't be read, says so", async () => {
  serve({ enabled: true, can_purchase: true }, []);
  const first = render(<PurchaseOrders />);
  expect(await screen.findByTestId("purchase-orders-none")).toBeInTheDocument();
  first.unmount();
  api.get.mockRejectedValue(new Error("offline"));
  render(<PurchaseOrders />);
  expect(await screen.findByTestId("purchase-orders-failed")).toBeInTheDocument();
});
