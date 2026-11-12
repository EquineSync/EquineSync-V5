// FF-10-R007 slice 2: a rehab step shows the limits in force and logging it records what was done. Where the lane is
// off (no current_limits) a step logs in one tap, as before.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
const mockComplete = jest.fn(() => Promise.resolve(true));
let mockTasks = [];
jest.mock("../lib/engineTasks", () => ({
  useEngineTasksToday: () => ({ tasks: mockTasks, horses: { h1: { id: "h1", name: "Comet" } }, loading: false,
    complete: mockComplete, skip: jest.fn(), syncStateForTask: () => undefined, instructionReviews: {} }),
  horseLabel: () => "Comet",
}));
jest.mock("../components/InstructionReviewNotice", () => ({ InstructionReviewNotices: () => null }));
jest.mock("../components/CareWatch", () => ({ restrictionText: (r) => `hand walk ${r.hand_walk_minutes} min/day` }));
jest.mock("../lib/api", () => ({ fmtTime: () => "09:00" }));
import Rehab from "./Rehab";

const base = { id: "t1", title: "Hand walk", scheduled_at: "2026-11-03T09:00:00Z", status: "scheduled",
  category: "rehab", linked_horse_ids: ["h1"], payload: {} };
const view = () => render(<MemoryRouter><Rehab /></MemoryRouter>);

beforeEach(() => { mockComplete.mockClear(); });

test("with the lane off a step logs in one tap and shows no limits", async () => {
  mockTasks = [base];
  view();
  expect(screen.queryByTestId("rehab-limits-t1")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("rehab-complete-t1"));
  expect(mockComplete).toHaveBeenCalledWith(base);
  expect(screen.queryByTestId("rehab-observe-t1")).not.toBeInTheDocument();
});

test("with limits in force logging records what was done against the version shown", async () => {
  const task = { ...base, current_limits: { task: { minutes: 10 }, stall_rest: [
    { horse_id: "h1", order_id: "sro1", version: 2, restrictions: { turnout: "hand_walk", hand_walk_minutes: 15 } }] } };
  mockTasks = [task];
  view();
  const limits = screen.getByTestId("rehab-limits-t1");
  expect(limits).toHaveTextContent("Session limits: up to 10 min");
  expect(limits).toHaveTextContent("Stall rest (Comet): hand walk 15 min/day");
  await userEvent.click(screen.getByTestId("rehab-complete-t1"));
  expect(mockComplete).not.toHaveBeenCalled();   // asks first
  expect(screen.getByTestId("rehab-observe-minutes-t1")).toHaveFocus();
  await userEvent.type(screen.getByTestId("rehab-observe-minutes-t1"), "25");
  await userEvent.type(screen.getByTestId("rehab-observe-surface-t1"), "Field");
  await userEvent.click(screen.getByTestId("rehab-observe-save-t1"));
  await waitFor(() => expect(mockComplete).toHaveBeenCalledWith(task, {
    payload_actual: { observed: { minutes: 25, surface: "Field" }, limits_version: { sro1: 2 } } }));
  await waitFor(() => expect(screen.queryByTestId("rehab-observe-t1")).not.toBeInTheDocument());
});

test("a session on two horses sends the version of each order it showed", async () => {
  const task = { ...base, linked_horse_ids: ["h1", "h2"], current_limits: { task: null, stall_rest: [
    { horse_id: "h1", order_id: "sro1", version: 2, restrictions: { turnout: "hand_walk", hand_walk_minutes: 15 } },
    { horse_id: "h2", order_id: "sro2", version: 1, restrictions: { turnout: "hand_walk", hand_walk_minutes: 10 } }] } };
  mockTasks = [task];
  view();
  await userEvent.click(screen.getByTestId("rehab-complete-t1"));
  await userEvent.type(screen.getByTestId("rehab-observe-minutes-t1"), "12");
  await userEvent.click(screen.getByTestId("rehab-observe-save-t1"));
  await waitFor(() => expect(mockComplete).toHaveBeenCalledWith(task, {
    payload_actual: { observed: { minutes: 12 }, limits_version: { sro1: 2, sro2: 1 } } }));
});

test("another Log while the form is open keeps what was typed", async () => {
  mockTasks = [{ ...base, current_limits: { task: { minutes: 10 }, stall_rest: [] } }];
  view();
  await userEvent.click(screen.getByTestId("rehab-complete-t1"));
  await userEvent.type(screen.getByTestId("rehab-observe-minutes-t1"), "25");
  await userEvent.click(screen.getByTestId("rehab-complete-t1"));
  expect(screen.getByTestId("rehab-observe-minutes-t1")).toHaveValue("25");
  expect(mockComplete).not.toHaveBeenCalled();
});
