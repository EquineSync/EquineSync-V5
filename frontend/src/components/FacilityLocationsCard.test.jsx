// FF-18-R002/R008: locations with kind, parent, capacity and status; a status change says why.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import FacilityLocationsCard from "./FacilityLocationsCard";

const caps = { enabled: true, can_list: true, can_manage: true, kinds: ["wing", "stall"], statuses: ["active", "unavailable"], unlinked_stalls: ["Overflow"] };
const rows = [
  { id: "w", name: "North Wing", kind: "wing", parent_id: null, capacity: null, status: "active", version: 1 },
  { id: "a1", name: "A1", kind: "stall", parent_id: "w", capacity: 1, status: "unavailable", status_reason: "Broken latch", version: 2 },
];

beforeEach(() => jest.resetAllMocks());

test("renders nothing with the switch off", () => {
  const { container } = render(<FacilityLocationsCard caps={{ enabled: false }} canManage />);
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalled();
});

test("lists places with their parent, capacity, status and reason", async () => {
  api.get.mockResolvedValue({ data: rows });
  render(<FacilityLocationsCard caps={caps} canManage={false} />);
  expect(await screen.findByTestId("location-A1")).toHaveTextContent("stall in North Wing · holds 1");
  expect(screen.getByTestId("location-A1")).toHaveTextContent("Broken latch");
  expect(screen.getByTestId("locations-unlinked")).toHaveTextContent("Overflow");
  expect(screen.queryByTestId("location-add")).toBeNull();
});

test("a status change sends the version read and the reason", async () => {
  api.get.mockResolvedValue({ data: rows });
  api.patch.mockResolvedValue({ data: { name: "A1", status: "active", notified: 3 } });
  render(<FacilityLocationsCard caps={{ ...caps, statuses: ["active", "unavailable"] }} canManage />);
  await screen.findByTestId("location-A1");
  fireEvent.change(screen.getByLabelText("Location"), { target: { value: "a1" } });
  fireEvent.change(screen.getByLabelText("Status"), { target: { value: "active" } });
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "Latch fixed" } });
  fireEvent.click(screen.getByText("Change status"));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/facility-locations/a1", { version: 2, status: "active", reason: "Latch fixed" }));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("A1 is active. 3 staff told."));
});
