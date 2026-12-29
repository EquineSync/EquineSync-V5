// FF-09-R005 piece 1: where the turnout read sends them (CARE_WEATHER_CONTEXT_ENABLED), each horse's own written
// weather and gear instructions from its Care Ledger sit beside its turnout, as written. The app decides nothing.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";
import Turnout from "./Turnout";
let mockActor;
let mockRows;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../lib/taskSync", () => ({
  reconcileTurnoutForTask: jest.fn(), newClientCompletionId: jest.fn(), enqueueComplete: jest.fn(),
  enqueueSkip: jest.fn(), getPendingForTask: jest.fn(() => []),
  subscribeSyncState: fn => { fn([]); return () => {}; },
}));

const task = (overrides = {}) => ({ id: "one", category: "turnout_out", title: "Morning turnout", status: "planned",
  turnout_source_version: "a".repeat(64), execution: null, scheduled_at: "2026-10-19T18:00:00Z",
  linked_horse_ids: ["h1", "h2"], payload: { paddock: "Pasture A", group: "Mares", gear: ["Fly mask"] }, ...overrides });
const view = () => <MemoryRouter><Turnout /></MemoryRouter>;
beforeEach(() => {
  mockActor = { id: "staff", barn_id: "barn", role: "groom" };
  mockRows = [task()]; jest.clearAllMocks();
  useProtectedDraft.mockImplementation(() => ({ ready: true, status: "ready", preserve: jest.fn(), complete: jest.fn(),
    guardLocalLeave: jest.fn(), flush: jest.fn() }));
  const horses = [{ id: "h1", name: "Juniper" }, { id: "h2", name: "Willow" }];
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/horses" ? horses
    : { items: url.includes("category=turnout_out") ? mockRows : [] } }));
});

test("each horse's written weather rules and required apparel show beside its turnout, as written", async () => {
  mockRows = [task({ turnout_written_instructions: [
    { horse_id: "h1", weather_rules: "Fly sheet and fly mask on sunny days.", required_apparel: "Fly mask" },
    { horse_id: "h2", required_apparel: "Sun sheet" }] })];
  render(view());
  const juniper = await screen.findByTestId("turnout-written-one-h1");
  expect(within(juniper).getByText("Juniper's care plan")).toBeInTheDocument();
  expect(within(juniper).getByText("Weather rules: Fly sheet and fly mask on sunny days.")).toBeInTheDocument();
  expect(within(juniper).getByText("Required apparel: Fly mask")).toBeInTheDocument();
  const willow = screen.getByTestId("turnout-written-one-h2");
  expect(within(willow).getByText("Willow's care plan")).toBeInTheDocument();
  expect(within(willow).getByText("Required apparel: Sun sheet")).toBeInTheDocument();
  expect(within(willow).queryByText(/Weather rules/)).not.toBeInTheDocument();   // nothing written, nothing shown
});

test("without the read's field the turnout row is as before", async () => {
  render(view());
  expect(await screen.findByText("Planned gear: Fly mask")).toBeInTheDocument();
  expect(screen.queryByTestId("turnout-written-one-h1")).not.toBeInTheDocument();
  expect(screen.queryByText(/care plan/)).not.toBeInTheDocument();
});

test("a horse whose name isn't loaded is named only as this horse, never by its id", async () => {
  mockRows = [task({ linked_horse_ids: ["h9"], turnout_written_instructions: [
    { horse_id: "h9", weather_rules: "Rug below freezing" }] })];
  render(view());
  const row = await screen.findByTestId("turnout-written-one-h9");
  expect(within(row).getByText("This horse's care plan")).toBeInTheDocument();
  expect(within(row).queryByText(/h9/)).not.toBeInTheDocument();
});
