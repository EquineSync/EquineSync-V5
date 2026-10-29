// Founder B7 phase 3: a horse's equipment row shows the owner's linked tack, read through.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import HorseEquipmentLinks from "./HorseEquipmentLinks";

beforeEach(() => jest.resetAllMocks());
const EQ = [{ id: "eq_1", category: "saddle", label: "Jump saddle" }, { id: "eq_2", category: "bridle", label: "Snaffle" }];

test("renders nothing with the switch off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = render(<HorseEquipmentLinks horseId="h1" equipment={EQ} />);
  await act(async () => {});
  expect(container).toBeEmptyDOMElement();
});

test("shows linked tack as it is now and links another row", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url.endsWith("/linkable") ? [{ id: "otk_1", name: "Close-contact saddle" }]
    : [{ equipment_id: "eq_1", owner_tack_item_id: "otk_1", available: true, item: { name: "Close-contact saddle", category: "saddle", condition: "good" } },
       { equipment_id: "eq_2", owner_tack_item_id: "otk_9", available: false, item: null }] }));
  api.put.mockResolvedValue({ data: {} });
  render(<HorseEquipmentLinks horseId="h1" equipment={EQ} />);
  expect(await screen.findByTestId("horse-equipment-link-eq_1")).toHaveTextContent("Close-contact saddle · saddle · good");
  expect(screen.getByTestId("horse-equipment-link-eq_2")).toHaveTextContent("linked item no longer available here");
  fireEvent.change(screen.getByLabelText("Link Snaffle to tack"), { target: { value: "otk_1" } });
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/horse-equipment-links/h1/eq_2", { owner_tack_item_id: "otk_1" }));
});

test("a link to an item no longer listed can still be cleared", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url.endsWith("/linkable") ? [{ id: "otk_1", name: "Close-contact saddle" }]
    : [{ equipment_id: "eq_2", owner_tack_item_id: "otk_9", available: false, item: null }] }));
  api.put.mockResolvedValue({ data: {} });
  render(<HorseEquipmentLinks horseId="h1" equipment={EQ} />);
  const select = await screen.findByLabelText("Link Snaffle to tack");
  expect(select).toHaveValue("otk_9");
  fireEvent.change(select, { target: { value: "" } });
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/horse-equipment-links/h1/eq_2", { owner_tack_item_id: null }));
});

test("a stale link can be cleared even when nothing else is listed", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url.endsWith("/linkable") ? []
    : [{ equipment_id: "eq_1", owner_tack_item_id: "otk_gone", available: false, item: null }] }));
  api.put.mockResolvedValue({ data: {} });
  render(<HorseEquipmentLinks horseId="h1" equipment={EQ} />);
  const select = await screen.findByLabelText("Link Jump saddle to tack");
  fireEvent.change(select, { target: { value: "" } });
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/horse-equipment-links/h1/eq_1", { owner_tack_item_id: null }));
  expect(screen.queryByLabelText("Link Snaffle to tack")).toBeNull();  // no link and nothing to link: no control
});
