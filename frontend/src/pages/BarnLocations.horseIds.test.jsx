// FF-18-R003 (FACILITY_FEATURES=location_ids): the board names each row's horse by id. Two horses of one name are two
// rows, and a row whose name more than one horse goes by tells staff it isn't linked to either and owners don't see it.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import BarnLocations from "./BarnLocations";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "m1", role: "barn_manager", barn_id: "b" } }) }));
jest.mock("../components/onboarding/OperationalRecoveryStatus", () => () => null);
const mockCapture = () => () => true;
jest.mock("../hooks/useOperationalRecovery", () => () => ({ capture: mockCapture, requestConfig: undefined, busy: false, recovery: {} }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));

const stallRow = (id, stall, extra = {}) => ({ id, horse_name: "Star", location_type: "stall", stall_id: stall, barn_area: "Main",
  status: "occupied", row: 1, column: 1, ...extra });

test("two horses of one name are two rows, and an unlinked row says why owners don't see it", async () => {
  const errors = jest.spyOn(console, "error").mockImplementation(() => {});
  api.get.mockResolvedValue({ data: {
    share: { enabled: true, title: "Board" }, share_state: { state: "published" }, pastures: [], stats: {},
    stalls: [stallRow("r1", "A1", { horse_id: "star_a" }), stallRow("r2", "B1", { horse_id: "star_b" }),
             stallRow("r3", "C1", { horse_id: null, name_shared: true })],
    horse_locations: [stallRow("r1", "A1", { horse_id: "star_a" }), stallRow("r2", "B1", { horse_id: "star_b" })],
  } });
  render(<MemoryRouter><BarnLocations /></MemoryRouter>);
  const list = await screen.findByTestId("barn-location-horse-list");
  expect(list).toHaveTextContent("A1 · Main");
  expect(list).toHaveTextContent("B1 · Main");
  expect(screen.queryByTestId("barn-location-name-shared")).toBeNull();
  const notes = screen.getAllByTestId("barn-location-stall-name-shared");
  expect(notes).toHaveLength(1);
  expect(notes[0]).toHaveTextContent("More than one horse in this barn is named Star, so this row isn't linked to any of them and their owners don't see it.");
  expect(errors.mock.calls.filter(([msg]) => String(msg).includes("same key"))).toEqual([]);
  errors.mockRestore();
});

test("a horse-list entry says a row for the name is unlinked, since the row it shows may be linked", async () => {
  api.get.mockResolvedValue({ data: {
    share: { enabled: true, title: "Board" }, share_state: { state: "published" }, pastures: [], stats: {}, stalls: [],
    horse_locations: [stallRow("r3", "C1", { horse_id: null, name_shared: true })],
  } });
  render(<MemoryRouter><BarnLocations /></MemoryRouter>);
  const note = await screen.findByTestId("barn-location-name-shared");
  expect(note).toHaveTextContent("More than one horse in this barn is named Star, and a row for Star isn't linked to any of them, so their owners don't see it. Use a barn name only one of them goes by.");
});
