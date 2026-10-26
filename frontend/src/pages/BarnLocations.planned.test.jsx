import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import BarnLocations from "./BarnLocations";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner", barn_id: "b" } }) }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
jest.mock("../hooks/useOperationalRecovery", () => () => ({ capture: () => () => true, requestConfig: undefined, busy: false, recovery: {} }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));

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
