// FF-10-R007 slice 2: on Today, a rehab session with limits in force shows them and asks what was done before it is
// recorded, as the Rehab page does. With no limits (or the lane off) a tap or a swipe records it as before.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
const mockFiles = { ready: true, busy: false, files: [], preserve: () => {}, reference: () => {} };
const mockRecovery = { flush: () => Promise.resolve(), complete: () => Promise.resolve() };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "worker", role: "groom", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../../hooks/useCareEditor", () => () => ({ locked: false, busy: false, pending: false, capture: () => () => true, recovery: mockRecovery }));
jest.mock("../../hooks/usePrivateAttachments", () => () => mockFiles);
jest.mock("../CareEditorStatus", () => () => null);
jest.mock("../CareWatch", () => ({ restrictionText: (r) => `hand walk ${r.hand_walk_minutes} min/day` }));
import TaskCard from "./TaskCard";

const base = { id: "walk", category: "rehab", title: "Hand walk", status: "due", scheduled_at: "2026-11-03T12:00:00Z",
  linked_horse_ids: ["h1"] };
const limits = { task: { minutes: 10 }, stall_rest: [
  { horse_id: "h1", order_id: "sro1", version: 2, restrictions: { turnout: "hand_walk", hand_walk_minutes: 15 } }] };
const horses = { h1: { id: "h1", name: "Comet" } };
const card = (task, complete) => render(<TaskCard task={task} horses={horses} onComplete={complete} onSkip={jest.fn()}
  syncStateForTask={() => null} />);

test("with the lane off a rehab session records in one tap and shows no limits", async () => {
  const complete = jest.fn(async () => true);
  card(base, complete);
  expect(screen.queryByTestId("task-limits-walk")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("complete-btn-walk"));
  await waitFor(() => expect(complete).toHaveBeenCalledWith(base, { evidence_attachments: [] }));
  expect(screen.queryByTestId("task-observe-walk")).not.toBeInTheDocument();
});

test("with limits in force the tap asks what was done, then records it with the version shown", async () => {
  const task = { ...base, current_limits: limits };
  const complete = jest.fn(async () => true);
  card(task, complete);
  const lines = screen.getByTestId("task-limits-walk");
  expect(lines).toHaveTextContent("Session limits: up to 10 min");
  expect(lines).toHaveTextContent("Stall rest (Comet): hand walk 15 min/day");
  await userEvent.click(screen.getByTestId("complete-btn-walk"));
  expect(complete).not.toHaveBeenCalled();
  expect(screen.getByTestId("task-observe-minutes-walk")).toHaveFocus();
  await userEvent.type(screen.getByTestId("task-observe-minutes-walk"), "25");
  await userEvent.type(screen.getByTestId("task-observe-surface-walk"), "Field");
  await userEvent.click(screen.getByTestId("task-observe-save-walk"));
  await waitFor(() => expect(complete).toHaveBeenCalledWith(task, { evidence_attachments: [],
    payload_actual: { observed: { minutes: 25, surface: "Field" }, limits_version: { sro1: 2 } } }));
  await waitFor(() => expect(screen.queryByTestId("task-observe-walk")).not.toBeInTheDocument());
});

test("a refused record keeps the form open with what was typed", async () => {
  const complete = jest.fn(async () => false);
  card({ ...base, current_limits: limits }, complete);
  await userEvent.click(screen.getByTestId("complete-btn-walk"));
  await userEvent.type(screen.getByTestId("task-observe-minutes-walk"), "12");
  await userEvent.click(screen.getByTestId("task-observe-save-walk"));
  await waitFor(() => expect(complete).toHaveBeenCalled());
  expect(screen.getByTestId("task-observe-minutes-walk")).toHaveValue("12");
});

test("a swipe on a session with limits opens the same question", async () => {
  jest.useFakeTimers();
  try {
    const complete = jest.fn(async () => true);
    card({ ...base, current_limits: limits }, complete);
    const row = screen.getByTestId("task-row-walk").firstElementChild.nextElementSibling || screen.getByTestId("task-row-walk").lastElementChild;
    fireEvent.touchStart(row, { touches: [{ clientX: 0 }] });
    fireEvent.touchMove(row, { touches: [{ clientX: 120 }] });
    fireEvent.touchEnd(row);
    jest.advanceTimersByTime(200);
  } finally { jest.useRealTimers(); }
  expect(await screen.findByTestId("task-observe-walk")).toBeInTheDocument();
});

test("a turnout task shows the stall-rest limits but records as before", async () => {
  const task = { ...base, id: "out", category: "turnout_out", current_limits: { task: null, stall_rest: limits.stall_rest } };
  const complete = jest.fn(async () => true);
  card(task, complete);
  expect(screen.getByTestId("task-limits-out")).toHaveTextContent("Stall rest (Comet)");
  await userEvent.click(screen.getByTestId("complete-btn-out"));
  await waitFor(() => expect(complete).toHaveBeenCalledWith(task, { evidence_attachments: [] }));
});
