// FF-25-R001/R003: setups with any number of items; riders see names and locations only.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { SharedTackSetupsCard, TackSetupsCard } from "./TackSetupsCard";

beforeEach(() => jest.resetAllMocks());

test("renders nothing with the switch off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = render(<TackSetupsCard horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("saves a setup with several items and where each is kept", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url.endsWith("/riders") ? [] : [{ id: "s1", name: "Show jumping", activity: "show jumping", version: 1,
      items: [{ id: "i1", label: "Jump saddle", storage: "Saddle rack 3" }, { id: "i2", label: "Half pad", storage: null }] }] }));
  api.post.mockResolvedValue({ data: {} });
  render(<TackSetupsCard horseId="h1" />);
  expect(await screen.findByTestId("tack-setup-s1")).toHaveTextContent("Half pad — location not recorded");
  fireEvent.change(screen.getByLabelText("Setup name"), { target: { value: "Dressage" } });
  fireEvent.change(screen.getByLabelText("Item 1"), { target: { value: "Dressage saddle" } });
  fireEvent.change(screen.getByLabelText("Where item 1 is kept"), { target: { value: "Rack 1" } });
  fireEvent.click(screen.getByText("Add item"));
  fireEvent.change(screen.getByLabelText("Item 2"), { target: { value: "Bridle" } });
  fireEvent.click(screen.getByText("Save setup"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-setups", expect.objectContaining({ horse_id: "h1", name: "Dressage",
    items: [{ label: "Dressage saddle", storage: "Rack 1", adjustment_notes: null }, { label: "Bridle", storage: null, adjustment_notes: null }] })));
});

test("a rider sees the setups shared with them", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : [{ id: "s1", horse_name: "Comet", name: "Schooling", items: [{ label: "Bridle", storage: "Hook 7" }] }] }));
  render(<SharedTackSetupsCard />);
  expect(await screen.findByTestId("shared-tack-setups")).toHaveTextContent("Comet: Schooling");
  expect(screen.getByTestId("shared-tack-setups")).toHaveTextContent("Bridle — Hook 7");
});

test("a linked item shows the equipment record's current name and owner (B7)", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url.endsWith("/riders") ? [] : [{ id: "s1", name: "Hacking", activity: "hacking", version: 1,
      items: [{ id: "i1", label: "My saddle", storage: "Rack 2", equipment_item_id: "eq1",
        equipment: { name: "Close-contact saddle", owner_kind: "barn", owner_label: "Barn property", archived: false } }] }] }));
  render(<TackSetupsCard horseId="h1" />);
  expect(await screen.findByTestId("tack-setup-s1")).toHaveTextContent("My saddle — Rack 2 · linked to Close-contact saddle, Barn property");
});
