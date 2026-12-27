// FF-24-R002/R003/R004/R005/R007 (founder, 27 Oct, final): expiry and holds, purchasing and receiving, usage and forecast.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import InventoryOperationsCard from "./InventoryOperationsCard";

beforeEach(() => jest.resetAllMocks());
const CAPS = { enabled: true, usage: true, purchasing: true, expiry: true, can_record: true, can_purchase: true, can_hold: true, unavailable: {} };
const ITEMS = [{ id: "inv1", name: "Grain", unit: "bag", quantity: 2, expiry: "expiring", expires_on: "2026-11-01",
  hold: { kind: "recall", reason: "Maker recall" },
  forecast: { shown: true, average_daily_use: 0.5, days_of_supply: 4, note: "" } }];
const ORDER = { id: "po1", vendor: { name: "Feed Co" }, status: "receiving", version: 4, currency: "usd", total: null,
  lines: [{ id: "l1", label: "Grain", item_id: "inv1", quantity: 5, received: 3 }],
  discrepancies: [{ id: "d1", label: "Grain", kind: "damaged", quantity: 1, state: "open" }] };
const reply = (extra = {}) => (url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { ...CAPS, ...extra.caps }
  : url.endsWith("/items") ? ITEMS : url.endsWith("/vendors") ? [{ id: "v1", name: "Feed Co" }] : (extra.orders || [ORDER]) });

test("renders nothing with every lane off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = render(<InventoryOperationsCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("shows holds, expiry warnings and the forecast as an estimate, and records a use", async () => {
  api.get.mockImplementation(reply());
  api.post.mockResolvedValue({ data: {} });
  render(<InventoryOperationsCard />);
  const row = await screen.findByTestId("stock-item-inv1");
  expect(row).toHaveTextContent("held: recall · Maker recall");
  expect(row).toHaveTextContent("expiring soon 2026-11-01");
  expect(row).toHaveTextContent("roughly 4 days left (estimate)");
  fireEvent.change(screen.getAllByLabelText("Item")[0], { target: { value: "inv1" } });
  fireEvent.change(screen.getByLabelText("Amount used"), { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("What it was used for"), { target: { value: "Feed" } });
  fireEvent.click(screen.getByText("Record Use"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/usage", expect.objectContaining({ item_id: "inv1", quantity: 1 })));
});

test("a purchaser resolves a discrepancy; the order is marked received only by them", async () => {
  api.get.mockImplementation(reply());
  api.post.mockResolvedValue({ data: {} });
  window.prompt = jest.fn(() => "Credit note");
  render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("po-discrepancy-d1")).toHaveTextContent("damaged 1 · waiting for the purchaser");
  fireEvent.click(screen.getByText("Resolve"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/purchase-orders/po1/discrepancies",
    { version: 4, discrepancy_id: "d1", resolution: "Credit note" }));
  fireEvent.click(screen.getByText("Mark Received"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/purchase-orders/po1/actions", { action: "mark_received", version: 4 }));
});

test("records a delivery with good, damaged and wrong quantities", async () => {
  api.get.mockImplementation(reply({ caps: { can_purchase: false } }));
  api.post.mockResolvedValue({ data: {} });
  render(<InventoryOperationsCard />);
  fireEvent.click(await screen.findByText("Record Delivery"));
  fireEvent.change(screen.getByLabelText("quantity l1"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("damaged l1"), { target: { value: "1" } });
  fireEvent.click(screen.getAllByText("Record Delivery").at(-1));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/purchase-orders/po1/receive", expect.objectContaining({
    version: 4, final: false, lines: [{ line_id: "l1", quantity: 2, damaged: 1, wrong: 0 }] })));
  expect(screen.queryByText("Mark Received")).toBeNull();  // only purchasers
});

const PEOPLE = [{ id: "g1", name: "Gus", role: "groom" }, { id: "t1", name: "Tess", role: "trainer" }];
const purchasing = (list) => (url) => (url.endsWith("/purchasers") ? (list instanceof Error ? Promise.reject(list) : Promise.resolve({ data: list })) : reply({ caps: { can_designate: true } })(url));

test("management names purchasers from whom the server offers, carrying the version", async () => {
  api.get.mockImplementation(purchasing({ user_ids: ["g1"], version: 3, people: PEOPLE }));
  api.put.mockResolvedValue({ data: {} });
  render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("inventory-purchaser-g1")).toBeChecked();
  expect(screen.getByTestId("inventory-purchasers-save")).toBeDisabled();
  fireEvent.click(screen.getByTestId("inventory-purchaser-t1"));
  fireEvent.click(screen.getByTestId("inventory-purchasers-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/inventory-operations/purchasers", { user_ids: ["g1", "t1"], version: 3 }));
});

test("someone no longer staff here is said, saves nothing by themselves, and isn't sent back", async () => {
  api.get.mockImplementation(purchasing({ user_ids: ["gone", "g1"], version: 1, people: PEOPLE }));
  api.put.mockResolvedValue({ data: {} });
  render(<InventoryOperationsCard />);
  const box = await screen.findByTestId("inventory-purchaser-t1");
  expect(screen.getByTestId("inventory-purchasers-away")).toHaveTextContent("One person on this list isn't current staff here.");
  expect(screen.getByTestId("inventory-purchasers-save")).toBeDisabled();
  fireEvent.click(box);
  fireEvent.click(screen.getByTestId("inventory-purchasers-save"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/inventory-operations/purchasers", { user_ids: ["g1", "t1"], version: 1 }));
});

test("a refused save says why and rereads the list", async () => {
  api.get.mockImplementation(purchasing({ user_ids: [], version: 2, people: PEOPLE }));
  api.put.mockRejectedValue({ response: { data: { detail: { message: "The purchaser list changed. Review it first." } } } });
  render(<InventoryOperationsCard />);
  fireEvent.click(await screen.findByTestId("inventory-purchaser-g1"));
  fireEvent.click(screen.getByTestId("inventory-purchasers-save"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("The purchaser list changed. Review it first."));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.endsWith("/purchasers"))).toHaveLength(2));
});

test("nobody to choose, or a list that can't be read, says so", async () => {
  api.get.mockImplementation(purchasing({ user_ids: [], version: 0, people: [] }));
  const first = render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("inventory-purchasers-none")).toBeInTheDocument();
  first.unmount();
  api.get.mockImplementation(purchasing(new Error("offline")));
  render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("inventory-purchasers-failed")).toBeInTheDocument();
});

test("without the right to designate, the list isn't read", async () => {
  api.get.mockImplementation(reply());
  render(<InventoryOperationsCard />);
  await screen.findByTestId("inventory-purchase-orders");
  expect(screen.queryByTestId("inventory-purchasers")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalledWith("/inventory-operations/purchasers");
});

// FF-24-R003 (24 Dec walk): the reason is asked on the page, not in a browser window, and a cancelled order shows it.
const OPEN_ORDER = { ...ORDER, status: "approved", discrepancies: [] };

test("a purchaser cancels an order with a reason typed on the page", async () => {
  api.get.mockImplementation(reply({ orders: [OPEN_ORDER] }));
  api.post.mockResolvedValue({ data: {} });
  window.prompt = jest.fn();
  render(<InventoryOperationsCard />);
  await screen.findByTestId("po-po1");
  fireEvent.click(screen.getByText("Cancel"));
  const form = screen.getByTestId("po-cancel-po1");
  expect(screen.getByText("Cancel Order")).toBeDisabled();   // no reason, nothing to send
  fireEvent.change(screen.getByLabelText("Why is this order cancelled?"), { target: { value: "  Vendor out of stock " } });
  fireEvent.click(screen.getByText("Cancel Order"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/inventory-operations/purchase-orders/po1/actions",
    { action: "cancel", version: 4, reason: "Vendor out of stock" }));
  await waitFor(() => expect(form).not.toBeInTheDocument());
  expect(window.prompt).not.toHaveBeenCalled();
});

test("Keep Order closes the reason and sends nothing", async () => {
  api.get.mockImplementation(reply({ orders: [OPEN_ORDER] }));
  render(<InventoryOperationsCard />);
  await screen.findByTestId("po-po1");
  fireEvent.click(screen.getByText("Cancel"));
  fireEvent.change(screen.getByLabelText("Why is this order cancelled?"), { target: { value: "Wrong vendor" } });
  fireEvent.click(screen.getByText("Keep Order"));
  expect(screen.queryByTestId("po-cancel-po1")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a refused cancel keeps the reason that was typed", async () => {
  api.get.mockImplementation(reply({ orders: [OPEN_ORDER] }));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { message: "This order changed. Review it first." } } } });
  render(<InventoryOperationsCard />);
  await screen.findByTestId("po-po1");
  fireEvent.click(screen.getByText("Cancel"));
  fireEvent.change(screen.getByLabelText("Why is this order cancelled?"), { target: { value: "Wrong vendor" } });
  fireEvent.click(screen.getByText("Cancel Order"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This order changed. Review it first."));
  expect(screen.getByLabelText("Why is this order cancelled?")).toHaveValue("Wrong vendor");
});

test("a cancelled order shows why it was cancelled", async () => {
  const cancelled = { ...OPEN_ORDER, status: "cancelled", history: [{ action: "created" }, { action: "approve" },
    { action: "cancel", reason: "Vendor out of stock" }] };
  api.get.mockImplementation(reply({ orders: [cancelled] }));
  render(<InventoryOperationsCard />);
  expect(await screen.findByTestId("po-cancel-reason-po1")).toHaveTextContent("Reason for cancelling: Vendor out of stock");
  expect(screen.queryByText("Cancel")).not.toBeInTheDocument();
});
