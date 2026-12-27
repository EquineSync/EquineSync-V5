// FF-37-R003 (capacity report: "Unknown denominator is not 0%"): a place's capacity can be set or cleared after it was
// added, by the version read, through the edit the server already takes (PATCH /facility-locations/{id}). Without it a
// place added with no capacity kept its kind's usable capacity unknown for good.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import FacilityLocationsCard from "./FacilityLocationsCard";

const caps = { enabled: true, can_list: true, can_manage: true, kinds: ["pasture", "stall"], statuses: ["active", "unavailable"] };
const rows = [
  { id: "p", name: "Back Pasture", kind: "pasture", parent_id: null, capacity: null, status: "active", version: 4 },
  { id: "a1", name: "A1", kind: "stall", parent_id: null, capacity: 1, status: "active", version: 2 },
];

beforeEach(() => jest.resetAllMocks());

async function choose(id) {
  render(<FacilityLocationsCard caps={caps} canManage />);
  await screen.findByTestId("location-A1");
  fireEvent.change(screen.getByLabelText("Set capacity for"), { target: { value: id } });
}

test("a place added with no capacity gets one, by the version read", async () => {
  api.get.mockResolvedValue({ data: rows });
  api.patch.mockResolvedValue({ data: { ...rows[0], capacity: 6, version: 5 } });
  await choose("p");
  expect(screen.getByLabelText("It holds")).toHaveValue(null);
  fireEvent.change(screen.getByLabelText("It holds"), { target: { value: "6" } });
  fireEvent.click(screen.getByText("Change Capacity"));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/facility-locations/p", { version: 4, capacity: 6 }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Back Pasture holds 6."));
  expect(api.get).toHaveBeenCalledTimes(2);   // the list is read again
});

test("choosing a place shows what it holds now, and clearing it sends no capacity", async () => {
  api.get.mockResolvedValue({ data: rows });
  api.patch.mockResolvedValue({ data: { ...rows[1], capacity: null, version: 3 } });
  await choose("a1");
  expect(screen.getByLabelText("It holds")).toHaveValue(1);
  fireEvent.change(screen.getByLabelText("It holds"), { target: { value: "" } });
  fireEvent.click(screen.getByText("Change Capacity"));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/facility-locations/a1", { version: 2, capacity: null }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("A1 has no capacity set."));
});

test("a refused change says why in the server's words, and the list is read again", async () => {
  api.get.mockResolvedValue({ data: rows });
  api.patch.mockRejectedValue({ response: { status: 409, data: { detail: { code: "location_full", message: "A1 has 2 horses; it can't hold fewer." } } } });
  await choose("a1");
  fireEvent.change(screen.getByLabelText("It holds"), { target: { value: "1" } });
  fireEvent.click(screen.getByText("Change Capacity"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("A1 has 2 horses; it can't hold fewer."));
  expect(toast.success).not.toHaveBeenCalled();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("someone who can't manage places sees no capacity change", async () => {
  api.get.mockResolvedValue({ data: rows });
  render(<FacilityLocationsCard caps={caps} canManage={false} />);
  await screen.findByTestId("location-A1");
  expect(screen.queryByTestId("location-capacity")).toBeNull();
  expect(api.patch).not.toHaveBeenCalled();
});
