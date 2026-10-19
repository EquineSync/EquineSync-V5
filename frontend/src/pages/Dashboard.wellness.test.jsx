import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn-a", full_name: "Synthetic manager" } }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ eligible: false, usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({ __esModule: true, default: () => null, walkthroughSeen: () => true }));
jest.mock("../components/FacilityReadinessPanel", () => () => null);
jest.mock("../components/dashboard/SetupConciergeCard", () => () => null);
let data;
const projection = (status, changes = {}) => ({ status, total_horses: 1, observed_horses: 1,
  recorded_scores: 0, unrecorded_scores: 1, invalid_scores: 0, roster_complete: true, ...changes });
beforeEach(() => {
  jest.clearAllMocks(); data = { total_horses: 1, avg_wellness: null, wellness_summary: projection("not_recorded") };
  api.get.mockImplementation(async path => ({ data: path === "/dashboard/summary" ? data
    : path === "/onboarding/steps" ? { steps: [] } : path === "/tasks" ? { items: [] } : {} }));
});
const show = () => render(<MemoryRouter><Dashboard /></MemoryRouter>);

test("missing score is explicitly unrecorded, while observed zero stays zero", async () => {
  const view = show();
  expect(await screen.findByTestId("stat-wellness")).toHaveTextContent("Not recorded");
  expect(screen.getByTestId("stat-wellness")).not.toHaveTextContent("0–100 score");
  view.unmount();
  data = { total_horses: 1, avg_wellness: 0, wellness_summary: projection("ready", { recorded_scores: 1, unrecorded_scores: 0 }) };
  show();
  expect(await screen.findByTestId("stat-wellness")).toHaveTextContent("0–100 score");
  expect(within(screen.getByTestId("stat-wellness")).getByText("0", { exact: true })).toBeInTheDocument();
  expect(screen.getByTestId("stat-wellness")).not.toHaveTextContent("Not recorded");
});

test.each([
  { avg_wellness: "85" }, { avg_wellness: Infinity }, { avg_wellness: -1 },
  { wellness_summary: projection("ready", { recorded_scores: 1, unrecorded_scores: 0, roster_complete: false }) },
  { wellness_summary: projection("ready", { recorded_scores: 1, unrecorded_scores: 1 }) },
  { wellness_summary: projection("ready", { recorded_scores: 1, unrecorded_scores: 0, total_horses: 2 }) },
])("invalid ready projection does not imply a verified average: %p", async changes => {
  data = { total_horses: 1, avg_wellness: 85,
    wellness_summary: projection("ready", { recorded_scores: 1, unrecorded_scores: 0 }), ...changes };
  show();
  const tile = await screen.findByTestId("stat-wellness");
  expect(tile).toHaveTextContent("Unavailable");
  expect(tile).not.toHaveTextContent("0–100 score");
});

test("empty facility is not assigned a zero wellness score", async () => {
  data = { total_horses: 0, avg_wellness: null,
    wellness_summary: projection("empty", { total_horses: 0, observed_horses: 0, unrecorded_scores: 0 }) };
  show();
  expect(await screen.findByTestId("stat-wellness")).toHaveTextContent("No horses in this facility");
  expect(screen.getByTestId("stat-wellness")).toHaveTextContent("Not recorded");
});

test.each([["partial", "Incomplete"], ["review_required", "Needs review"], [undefined, "Unavailable"]])("%s has meaningful non-numeric status", async (status, label) => {
  data = { total_horses: 2, avg_wellness: 42, wellness_summary: status ? projection(status, { total_horses: 2, observed_horses: 2, recorded_scores: 1 }) : undefined };
  show();
  const tile = await screen.findByTestId("stat-wellness");
  expect(tile).toHaveTextContent(label);
  expect(tile).not.toHaveTextContent("42");
});

test("failed refresh does not leave a cached numeric wellness average looking verified", async () => {
  data = { total_horses: 1, avg_wellness: 85, wellness_summary: projection("ready", { recorded_scores: 1, unrecorded_scores: 0 }) };
  show(); expect(await screen.findByTestId("stat-wellness")).toHaveTextContent("85");
  api.get.mockImplementation(async path => {
    if (path === "/dashboard/summary") throw Error("unavailable");
    return { data: path === "/onboarding/steps" ? { steps: [] } : {} };
  });
  fireEvent.click(screen.getByRole("button", { name: /Updated just now/ }));
  await waitFor(() => expect(screen.getByTestId("stat-wellness")).toHaveTextContent("Unavailable"));
  expect(screen.getByTestId("stat-wellness")).not.toHaveTextContent("85");
});
