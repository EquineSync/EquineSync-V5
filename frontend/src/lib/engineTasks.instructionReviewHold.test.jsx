import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
// FF-08-R005 / C65 on the engine task pages: the shared hook (useEngineTasksToday) flags a horse with changed
// instructions, holds "done" for an unreviewed urgent change, and never leaves a refused record reading as recorded.
let mockQueueListener;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "groom", role: "groom", barn_id: "barn" } }) }));
jest.mock("./api", () => ({ ...jest.requireActual("./api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("./taskSync", () => ({
  enqueueComplete: jest.fn(async () => "queued-complete"), enqueueSkip: jest.fn(async () => "queued-skip"),
  getPendingForTask: jest.fn(() => []), reconcileTurnoutForTask: jest.fn(), newClientCompletionId: jest.fn(() => "turnout-key"),
  subscribeSyncState: (fn) => { mockQueueListener = fn; fn([]); return () => {}; },
}));
jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
import { api } from "./api";
import { enqueueComplete, enqueueSkip, getPendingForTask } from "./taskSync";
import { toast } from "sonner";
import useProtectedDraft from "../hooks/useProtectedDraft";
import Rehab from "../pages/Rehab";
import Turnout from "../pages/Turnout";

const rehabTask = { id: "walk", category: "rehab", title: "Hand walk", status: "scheduled",
  scheduled_at: "2026-11-03T09:00:00Z", linked_horse_ids: ["comet"], payload: { activity: "Walk", duration_min: 10 } };
const turnoutTask = { id: "out", category: "turnout_out", title: "Morning turnout", status: "planned",
  scheduled_at: "2026-11-03T08:00:00Z", linked_horse_ids: ["comet"], turnout_source_version: "a".repeat(64), payload: {} };
let mine;
const reads = () => api.get.mock.calls.filter(([url]) => url === "/care/instruction-reviews/mine").length;
const urgent = (urgentFlag = true) => () => Promise.resolve({ data: { items: [
  { horse_id: "comet", horse_name: "Comet", version: 2, urgent: urgentFlag, changes: [] }] } });

beforeEach(() => {
  jest.clearAllMocks();
  // CRA's jest resets mock implementations before each test: set them here.
  enqueueComplete.mockImplementation(async () => "queued-complete");
  enqueueSkip.mockImplementation(async () => "queued-skip");
  getPendingForTask.mockImplementation(() => []);
  mine = urgent(true);
  useProtectedDraft.mockImplementation(() => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true),
    complete: jest.fn().mockResolvedValue(true), guardLocalLeave: jest.fn(), flush: jest.fn().mockResolvedValue(true) }));
  api.get.mockImplementation((url) => {
    if (url === "/care/instruction-reviews/mine") return mine();
    if (url === "/horses") return Promise.resolve({ data: [{ id: "comet", name: "Comet" }] });
    if (url.startsWith("/tasks?category=rehab")) return Promise.resolve({ data: { items: [rehabTask] } });
    if (url.startsWith("/tasks?category=turnout_out")) return Promise.resolve({ data: { items: [turnoutTask] } });
    if (url.startsWith("/tasks?")) return Promise.resolve({ data: { items: [] } });
    return Promise.reject({ response: { status: 404 } });
  });
});

const rehab = async () => { await act(async () => { render(<MemoryRouter><Rehab /></MemoryRouter>); }); };

test("an unreviewed urgent change flags the task and holds done; skipping still records", async () => {
  await rehab();
  expect(await screen.findByTestId("task-instruction-review-comet")).toHaveTextContent("Urgent");
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Care instructions for Comet changed urgently")));
  expect(enqueueComplete).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("rehab-skip-walk"));
  await waitFor(() => expect(enqueueSkip).toHaveBeenCalledTimes(1));
});

test("a routine change only flags; where reviews are off nothing changes", async () => {
  mine = urgent(false);
  const view = await act(async () => render(<MemoryRouter><Rehab /></MemoryRouter>));
  expect(await screen.findByTestId("task-instruction-review-comet")).toHaveTextContent("Review version 2");
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
  view.unmount(); enqueueComplete.mockClear();
  mine = () => Promise.reject({ response: { status: 404 } });
  await rehab();
  await screen.findByTestId("rehab-complete-walk");
  await waitFor(() => expect(reads()).toBeGreaterThan(0));
  await act(async () => { await Promise.resolve(); });   // let the 404 answer land before asserting
  expect(screen.queryByTestId("task-instruction-review-comet")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
});

test("a record the server refuses no longer reads as recorded, and the reviews are read again", async () => {
  mine = () => Promise.resolve({ data: { items: [] } });
  await rehab();
  fireEvent.click(await screen.findByTestId("rehab-complete-walk"));
  await waitFor(() => expect(screen.queryByTestId("rehab-complete-walk")).not.toBeInTheDocument());   // shown as logged
  const before = reads();
  mine = urgent(true);
  await act(async () => { mockQueueListener([{ id: "q1", state: "failed", task_id: "walk", kind: "single", action: "complete" }]); });
  expect(await screen.findByTestId("rehab-complete-walk")).toBeInTheDocument();   // back to open, not logged
  await waitFor(() => expect(reads()).toBe(before + 1));
  expect(await screen.findByTestId("task-instruction-review-comet")).toHaveTextContent("Urgent");
  // The refused record stays listed as failed until dismissed; after reviewing, the worker can record the task again.
  getPendingForTask.mockImplementation(() => [{ id: "q1", state: "failed", task_id: "walk" }]);
  mine = () => Promise.resolve({ data: { items: [] } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await waitFor(() => expect(screen.queryByTestId("task-instruction-review-comet")).not.toBeInTheDocument());
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(2));
});

test("a record still on its way blocks another for the same task", async () => {
  mine = () => Promise.resolve({ data: { items: [] } });
  getPendingForTask.mockImplementation(() => [{ id: "q9", state: "queued", task_id: "walk" }]);
  await rehab();
  fireEvent.click(await screen.findByTestId("rehab-complete-walk"));
  await act(async () => { await Promise.resolve(); });
  expect(enqueueComplete).not.toHaveBeenCalled();
});

test("turnout: an urgent change holds the recorded move, and an exception can still be recorded", async () => {
  await act(async () => { render(<MemoryRouter><Turnout /></MemoryRouter>); });
  expect(await screen.findByTestId("task-instruction-review-comet")).toHaveTextContent("Urgent");
  expect(screen.getByTestId("turnout-complete-out")).toBeDisabled();
  expect(screen.getByTestId("turnout-skip-out")).toBeEnabled();
});

test("turnout: a retained move opened from recovery is held too, before anything is preserved", async () => {
  // A restored draft, as recovery opens one.
  useProtectedDraft.mockImplementation(() => ({ ready: true, restored: true, status: "ready", preserve: jest.fn().mockResolvedValue(true),
    complete: jest.fn().mockResolvedValue(true), guardLocalLeave: jest.fn(), flush: jest.fn().mockResolvedValue(true) }));
  api.get.mockImplementation((url) => {
    if (url === "/care/instruction-reviews/mine") return mine();
    if (url === "/horses") return Promise.resolve({ data: [{ id: "comet", name: "Comet" }] });
    if (url.startsWith("/tasks?task_id=")) return Promise.resolve({ data: { items: [turnoutTask] } });
    if (url.startsWith("/tasks?category=turnout_out")) return Promise.resolve({ data: { items: [turnoutTask] } });
    if (url.startsWith("/tasks?")) return Promise.resolve({ data: { items: [] } });
    return Promise.reject({ response: { status: 404 } });
  });
  await act(async () => { render(<MemoryRouter initialEntries={[`/turnout?recoverTask=out&recoverSource=${"a".repeat(64)}`]}><Turnout /></MemoryRouter>); });
  expect(await screen.findByTestId("turnout-recovery-entry")).toBeInTheDocument();
  expect(await screen.findByTestId("turnout-held-out")).toHaveTextContent(
    "An urgent care change you have not reviewed yet covers this task. Review it before you mark the task done. An exception can still be saved.");
});

// FF-01-R006 (R006-1b), the reviewer's check of 406844c2 (a regression against main, under the lead's freeze of 24 Nov
// 2026): an engine task page cannot say the check could not run, so a later answer it cannot read shows no hold there,
// as on main. Today, which does say it, keeps the hold. The server enforces the hold whatever the page shows.
test("a later answer that cannot be read shows no hold on a page that cannot say so, as on main", async () => {
  let calls = 0;
  mine = () => (++calls === 1 ? urgent(true)() : Promise.resolve({ data: {} }));
  await rehab();
  expect(await screen.findByTestId("task-instruction-review-comet")).toHaveTextContent("Urgent");
  await act(async () => { window.dispatchEvent(new Event("focus")); });   // the page reads the reviews again
  await waitFor(() => expect(reads()).toBe(2));
  await waitFor(() => expect(screen.queryByTestId("task-instruction-review-comet")).not.toBeInTheDocument());
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
  expect(toast.error).not.toHaveBeenCalled();
});

// FF-01-R006 (R006-1c-4), the lead's choice B (29 Nov 2026): "the four engine pages keep main's behaviour for a failed
// later read (old hold kept)." Main's behaviour, pinned: Today's separate flag never drops or changes a hold here.
test.each([[500], [403]])("a later read that fails (%s) keeps the hold on a page that cannot say so, as on main", async (status) => {
  let calls = 0;
  mine = () => (++calls === 1 ? urgent(true)() : Promise.reject({ response: { status } }));
  await rehab();
  expect(await screen.findByTestId("task-instruction-review-comet")).toHaveTextContent("Urgent");
  // The page reads the reviews again, and that read fails.
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await waitFor(() => expect(reads()).toBe(2));
  // Let the failure land before asserting.
  await act(async () => { await Promise.resolve(); });
  expect(screen.getByTestId("task-instruction-review-comet")).toHaveTextContent("Urgent");
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "Care instructions for Comet changed urgently. Review the change before marking this task done."));
  expect(enqueueComplete).not.toHaveBeenCalled();
});
