import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import BarnLocations from "./BarnLocations";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
const mockUser = { id: "o1", role: "horse_owner", barn_id: "b" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
const mockCapture = () => () => true;
jest.mock("../hooks/useOperationalRecovery", () => () => ({ capture: mockCapture, requestConfig: undefined, busy: false, recovery: {} }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

test("a planned turnout is shown beside the stall, not as where the horse is", async () => {
  api.get.mockResolvedValue({ data: {
    share: { enabled: true, title: "Board" }, share_state: { state: "published" }, stalls: [], pastures: [], stats: {},
    horse_locations: [{ horse_name: "Valentino", location_type: "stall", stall_id: "A-01", barn_area: "Main", status: "occupied",
      planned_turnout: { pasture: "North", start_time: "09:00", end_time: "11:00", status: "planned" } }],
  } });
  render(<MemoryRouter><BarnLocations /></MemoryRouter>);
  expect(await screen.findByTestId("barn-location-planned-Valentino")).toHaveTextContent("Planned turnout: North");
  expect(screen.getByText(/A-01/)).toBeInTheDocument();
  expect(screen.queryByText("Current list")).not.toBeInTheDocument();
});

test("refresh retains a placement draft, its exact retry key and the confirmed receipt in the same context", async () => {
  mockUser.role = "trainer";
  const response = {data: {
    share: {enabled: true}, stats: {}, stalls: [], pastures: [], horse_locations: [],
    planned_occupancy: {at: "2026-12-08T12:00:00Z", locations: [], placements: [],
      horses: [{id: "h", name: "Star"}], places: [{id: "p", name: "Hill"}]},
  }};
  api.get.mockResolvedValue(response);
  api.post.mockRejectedValueOnce(new Error("lost")).mockResolvedValueOnce({data: {state: "approved"}});
  const page = <MemoryRouter><BarnLocations /></MemoryRouter>;
  const view = render(page);
  await screen.findByText("Save placement");
  for (const [label, value] of [["Horse", "h"], ["Location", "p"], ["Start with time zone", "2026-12-08T07:00:00Z"], ["End with time zone", "2026-12-08T12:00:00Z"]]) {
    fireEvent.change(screen.getByLabelText(label), {target: {value}});
  }
  fireEvent.click(screen.getByText("Save placement"));
  expect(await screen.findByText(/Save unconfirmed/)).toBeInTheDocument();
  let finish;
  api.get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  fireEvent.click(screen.getByTestId("barn-locations-refresh"));
  expect(screen.getByLabelText("Horse")).toHaveValue("h");
  await act(async () => finish(response));
  api.get.mockRejectedValueOnce(new Error("unavailable"));
  fireEvent.click(screen.getByTestId("barn-locations-refresh"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Refresh failed");
  expect(screen.getByLabelText("Horse")).toHaveValue("h");
  fireEvent.click(screen.getByText("Save placement"));
  await screen.findByText("Placement approved.");
  await waitFor(() => expect(screen.getByText("Save placement")).toBeEnabled());
  expect(api.post.mock.calls[0]).toEqual(api.post.mock.calls[1]);
  expect(api.post.mock.calls[0][1].request_id).toEqual(expect.any(String));
  mockUser.id = "o2";
  view.rerender(<MemoryRouter><BarnLocations /></MemoryRouter>);
  expect(screen.queryByText("Placement approved.")).toBeNull();
  mockUser.id = "o1";
  mockUser.role = "horse_owner";
  api.get.mockRejectedValueOnce({response: {status: 403, data: {detail: "Access changed"}}});
  fireEvent.click(screen.getByTestId("barn-locations-refresh"));
  await screen.findByText("Access changed");
  expect(screen.queryByText("Save placement")).toBeNull();
});
