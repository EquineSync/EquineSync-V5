import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Inventory from "./Inventory";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } }));

const ITEM = { id: "item-1", category: "hay", name: "Timothy", unit: "bales", quantity: 40, reorder_at: 10, count_version: 2, location: "Loft" };

function serve({ items = [ITEM], counts = true, fail = false } = {}) {
  api.get.mockImplementation((url) => {
    if (url === "/inventory/capabilities") return Promise.resolve({ data: { counts, unavailable: { lots_and_expiry: "Lots and expiry dates are not tracked yet." } } });
    if (url === "/inventory") return fail ? Promise.reject({ response: { status: 500 } }) : Promise.resolve({ data: items });
    return Promise.reject(new Error(url));
  });
}

beforeEach(() => jest.clearAllMocks());

test("a failed read says so instead of claiming the barn has no inventory", async () => {
  serve({ fail: true });
  render(<MemoryRouter><Inventory /></MemoryRouter>);
  expect(await screen.findByTestId("inventory-load-error")).toBeInTheDocument();
  expect(screen.queryByText("No inventory yet")).not.toBeInTheDocument();
});

test("where an item is stored and what is not built are shown", async () => {
  serve();
  render(<MemoryRouter><Inventory /></MemoryRouter>);
  expect(await screen.findByText(/Stored: Loft/)).toBeInTheDocument();
  expect(screen.getByTestId("inventory-unavailable")).toHaveTextContent("Lots and expiry");
  expect(screen.getByLabelText("Archive item")).toBeInTheDocument();
});

test("recording a count sends the version read, the reason and an unknown when chosen", async () => {
  serve();
  api.post.mockResolvedValue({ data: { item: ITEM } });
  render(<MemoryRouter><Inventory /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("inventory-count-item-1"));
  fireEvent.click(screen.getByLabelText(/record as unknown/));
  fireEvent.change(screen.getByLabelText("Counted at"), { target: { value: "2026-10-25T07:00" } });
  fireEvent.change(screen.getByLabelText("Why the number changed"), { target: { value: "Bales mixed" } });
  fireEvent.click(screen.getByText("Save count"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/inventory/item-1/count");
  expect(body).toMatchObject({ count_version: 2, quantity: null, reason: "Bales mixed" });
  expect(body.request_id).toMatch(/.{6,}/);
});

test("without the switch there is no count control", async () => {
  serve({ counts: false });
  render(<MemoryRouter><Inventory /></MemoryRouter>);
  await screen.findByTestId("inventory-row-item-1");
  expect(screen.queryByTestId("inventory-count-item-1")).not.toBeInTheDocument();
});

test("after someone else counts first, the form keeps its values and the next send names the new version", async () => {
  let version = 2;
  api.get.mockImplementation((url) => {
    if (url === "/inventory/capabilities") return Promise.resolve({ data: { counts: true, unavailable: {} } });
    if (url === "/inventory") return Promise.resolve({ data: [{ ...ITEM, count_version: version }] });
    return Promise.reject(new Error(url));
  });
  api.post.mockImplementationOnce(() => { version = 3; return Promise.reject({ response: { status: 409, data: { detail: { code: "count_changed", message: "Someone recorded a newer count. Review it first." } } } }); })
    .mockResolvedValueOnce({ data: { item: ITEM } });
  render(<MemoryRouter><Inventory /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("inventory-count-item-1"));
  fireEvent.change(screen.getByLabelText(/Counted quantity/), { target: { value: "31" } });
  fireEvent.change(screen.getByLabelText("Counted at"), { target: { value: "2026-10-25T07:00" } });
  fireEvent.change(screen.getByLabelText("Why the number changed"), { target: { value: "Weekly" } });
  fireEvent.click(screen.getByText("Save count"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Someone recorded a newer count");
  await waitFor(() => expect(api.get.mock.calls.filter(([u]) => u === "/inventory").length).toBe(2));
  expect(screen.getByLabelText(/Counted quantity/)).toHaveValue(31);
  fireEvent.click(screen.getByText("Save count"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((c) => c[1]);
  expect(first.count_version).toBe(2);
  expect(second.count_version).toBe(3);
  expect(second.request_id).not.toBe(first.request_id);
});
