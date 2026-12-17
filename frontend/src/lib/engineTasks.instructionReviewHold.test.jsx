import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
import { sealRecovery } from "./recoveryLifecycle";
import Feed from "../pages/Feed";
import Medications from "../pages/Medications";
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
    if (url === "/horses/comet/feed") return Promise.resolve({ data: { horse_id: "comet", feed_plan: "Morning ration", meals: [] } });
    if (url === "/tasks/today") return Promise.resolve({ data: { groups: {} } });
    if (url === "/task-templates?category=medication&active=true") return Promise.resolve({ data: { items: [] } });
    if (url.startsWith("/tasks?category=feed")) return Promise.resolve({ data: { items: [{ ...rehabTask, category: "feed", id: "meal", title: "Morning meal", payload: {} }] } });
    if (url.startsWith("/tasks?category=medication")) return Promise.resolve({ data: { items: [{ ...rehabTask, category: "medication", id: "dose", title: "Morning dose", payload: {} }] } });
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

// #1782 supersedes the old Rehab-only expectation that an unreadable response clears a hold.
const screens = [
  { name: "Feed", Page: Feed, control: "feed-complete-meal" },
  { name: "Medications", Page: Medications, control: "med-give-dose" },
  { name: "Rehab", Page: Rehab, control: "rehab-complete-walk" },
  { name: "Turnout", Page: Turnout, control: "turnout-complete-out" },
];

const failedCheck = "Held instructions could not be checked.";
const readAgainOnFocus = () => act(async () => { window.dispatchEvent(new Event("focus")); });

describe.each(screens)("$name instruction review", ({ name, Page, control }) => {
  async function openPage() {
    await act(async () => { render(<MemoryRouter><Page /></MemoryRouter>); });
    if (name === "Feed") {
      const reviewed = screen.getByRole("button", { name: "I reviewed the current feed instructions" });
      expect(reviewed).toBeEnabled();
      fireEvent.click(reviewed);
    }
  }

  async function assertHeld() {
    expect(screen.queryByTestId("task-instruction-review-comet")?.textContent ?? "").toContain("Urgent");
    if (name === "Turnout") {
      expect(screen.getByTestId(control)).toBeDisabled();
      expect(screen.getByTestId("turnout-skip-out")).toBeEnabled();
    } else {
      expect(screen.getByTestId(control)).toBeEnabled();
      await act(async () => { fireEvent.click(screen.getByTestId(control)); });
      expect(toast.error).toHaveBeenCalledWith("Care instructions for Comet changed urgently. Review the change before marking this task done.");
    }
    expect(enqueueComplete).not.toHaveBeenCalled();
  }

  test.each([
    ["an unreadable answer", () => Promise.resolve({ data: {} })],
    ["a refused refresh", () => Promise.reject({ response: { status: 403 } })],
    ["a failed refresh", () => Promise.reject({ response: { status: 500 } })],
  ])("%s retains the known hold and offers a retry that applies the newest answer", async (_reason, fail) => {
    await openPage();
    expect(screen.queryByText(failedCheck)).toBeNull();
    mine = fail;
    await readAgainOnFocus();
    expect(reads()).toBe(2);
    await assertHeld();
    expect(screen.queryByText(failedCheck)).toBeTruthy();

    let answerRetry;
    mine = () => new Promise(resolve => { answerRetry = resolve; });
    const alert = screen.getByText(failedCheck).closest('[role="alert"]');
    await act(async () => { fireEvent.click(within(alert).getByRole("button", { name: "Try again" })); });
    expect(reads()).toBe(3);
    const busy = within(alert).getByRole("button", { name: "Trying again…" });
    expect(busy).toBeDisabled();
    expect(busy).toHaveAttribute("aria-busy", "true");
    await readAgainOnFocus();
    expect(reads()).toBe(3);
    await assertHeld();
    await act(async () => { answerRetry({ data: { items: [] } }); });
    expect(screen.queryByText(failedCheck)).toBeNull();
    expect(screen.queryByTestId("task-instruction-review-comet")).toBeNull();
    expect(screen.getByTestId(control)).toBeEnabled();
    if (name !== "Turnout") {
      await act(async () => { fireEvent.click(screen.getByTestId(control)); });
      expect(enqueueComplete).toHaveBeenCalledTimes(1);
    }
  });

  test("an absent route clears the previous hold without showing a failed-check notice", async () => {
    await openPage();
    expect(screen.queryByTestId("task-instruction-review-comet")?.textContent ?? "").toContain("Urgent");
    mine = () => Promise.reject({ response: { status: 404 } });
    await readAgainOnFocus();
    expect(screen.queryByText(failedCheck)).toBeNull();
    expect(screen.queryByTestId("task-instruction-review-comet")).toBeNull();
    expect(screen.getByTestId(control)).toBeEnabled();
  });

  test("a failed first check explains the gap without inventing a hold", async () => {
    mine = () => Promise.reject(new Error("offline"));
    await openPage();
    expect(screen.queryByTestId("task-instruction-review-comet")).toBeNull();
    expect(screen.queryByText(failedCheck)).toBeTruthy();
    expect(screen.getByTestId(control)).toBeEnabled();
  });

  test("a sealed page ignores an outstanding review read and performs no further checks", async () => {
    await openPage();
    let answer;
    mine = () => new Promise(resolve => { answer = resolve; });
    await readAgainOnFocus();
    await act(async () => { await sealRecovery(); answer({ data: {} }); });
    expect(screen.queryByText(failedCheck)).toBeNull();
    expect(screen.queryByTestId("task-instruction-review-comet")).toBeNull();
    await readAgainOnFocus();
    expect(reads()).toBe(2);
  });
});

const movedHold = { horse_id: "old-comet", horse_name: "Old Comet", urgent: true, task_ids: ["walk"],
  merged_into: { id: null, name: null } };

test.each([
  ["a null row", null],
  ["an absent horse identity", { urgent: true }],
  ["a blank horse identity", { horse_id: "  ", urgent: true }],
  ["a numeric horse identity", { horse_id: 4, urgent: true }],
  ["an absent urgency", { horse_id: "other" }],
  ["a textual urgency", { horse_id: "other", urgent: "false" }],
  ["a merged row missing its task list", { horse_id: "old-comet", urgent: true, merged_into: { id: null, name: null } }],
  ["a malformed task list", { ...movedHold, task_ids: "walk" }],
  ["a blank moved task identity", { ...movedHold, task_ids: ["  "] }],
  ["a numeric moved task identity", { ...movedHold, task_ids: [3] }],
])("%s in a nonempty answer cannot replace a known moved-task hold", async (_reason, malformed) => {
  mine = () => Promise.resolve({ data: { items: [movedHold] } });
  await rehab();
  expect(screen.queryByTestId("task-instruction-review-old-comet")?.textContent ?? "").toContain("Urgent");
  mine = () => Promise.resolve({ data: { items: [{ horse_id: "comet", urgent: false, version: 3 }, malformed] } });
  await readAgainOnFocus();
  expect(screen.queryByText(failedCheck)).toBeTruthy();
  expect(screen.queryByTestId("task-instruction-review-old-comet")?.textContent ?? "").toContain("Urgent");
  expect(screen.queryByTestId("task-instruction-review-comet")).toBeNull();
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  expect(enqueueComplete).not.toHaveBeenCalled();
});

test("a readable nonempty replacement applies routine and urgent rows with optional metadata omitted", async () => {
  mine = () => Promise.resolve({ data: { items: [movedHold] } });
  await rehab();
  expect(screen.queryByTestId("task-instruction-review-old-comet")?.textContent ?? "").toContain("Urgent");
  mine = () => Promise.resolve({ data: { items: [
    { horse_id: "comet", urgent: false, version: 4 },
    { horse_id: "other", urgent: true },
    { horse_id: "retired", urgent: true, merged_into: { id: null, name: null }, task_ids: [] },
  ] } });
  await readAgainOnFocus();
  expect(screen.queryByText(failedCheck)).toBeNull();
  expect(screen.queryByTestId("task-instruction-review-old-comet")).toBeNull();
  expect(screen.queryByTestId("task-instruction-review-comet")?.textContent ?? "").toContain("Review version 4");
  fireEvent.click(screen.getByTestId("rehab-complete-walk"));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
});

test("sealing an already unchecked page removes its warning and its retry", async () => {
  mine = () => Promise.reject(new Error("offline"));
  await rehab();
  expect(screen.queryByText(failedCheck)).toBeTruthy();
  await act(async () => { await sealRecovery(); });
  expect(screen.queryByText(failedCheck)).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  await readAgainOnFocus();
  expect(reads()).toBe(1);
});
