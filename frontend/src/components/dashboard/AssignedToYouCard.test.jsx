// FF-01-R003 (R003-3). The requirement: "Show Today first: action-needed work, schedule, assigned tasks and scoped
// communication, each with actual domain due state." The lead (23 Nov 2026, 06:40Z), SQ1: "Assigned to you" from GET
// /tasks/today, the viewer's own rows with derived status (task_engine._derive_status), no backend change.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

const ME = { id: "me", role: "barn_manager", barn_id: "synthetic-barn" };
let mockUser = ME;
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
import { api } from "../../lib/api";
import AssignedToYouCard from "./AssignedToYouCard";

const task = (id, status, extra = {}) => ({ id, title: `Task ${id}`, status, scheduled_at: "2026-11-23T17:00:00Z",
  assignee_user_id: "me", ...extra });
const today = (groups, extra = {}) => ({ anchor_date: "2026-11-23", timezone: "America/Denver", local_date: "2026-11-23",
  groups: { overdue_critical: [], due_now: [], upcoming_next_4h: [], later_today: [], completed_today: [], informational: [], ...groups },
  counts: {}, ...extra });
const settle = async () => { await act(async () => {}); };
const show = () => render(<MemoryRouter><AssignedToYouCard /></MemoryRouter>);
const card = () => screen.getByTestId("assigned-to-you-card");
const rowIds = () => [...card().querySelectorAll("[data-testid^='assigned-task-']")].map((row) => row.dataset.testid.replace("assigned-task-", ""));

beforeEach(() => { jest.clearAllMocks(); mockUser = ME; });

test("the viewer's own open tasks, action needed first, each with its derived status in words", async () => {
  api.get.mockResolvedValue({ data: today({
    overdue_critical: [task("late", "overdue", { scheduled_at: "2026-11-23T14:00:00Z" })],
    due_now: [task("now", "due", { scheduled_at: "2026-11-23T16:00:00Z" }), task("theirs", "due", { assignee_user_id: "someone" })],
    upcoming_next_4h: [task("soon", "scheduled", { scheduled_at: "2026-11-23T18:00:00Z" }), task("gone", "cancelled")],
    completed_today: [task("done", "completed")],
    later_today: [task("hand", "in_progress", { scheduled_at: "2026-11-23T20:00:00Z" })],
  }) });
  show();
  await settle();
  expect(api.get).toHaveBeenCalledWith("/tasks/today", expect.anything());
  expect(rowIds()).toEqual(["late", "now", "hand", "soon"]);
  expect(within(screen.getByTestId("assigned-task-late")).getByText("Overdue · needs action")).toBeInTheDocument();
  expect(screen.getByTestId("assigned-task-now")).toHaveTextContent("Due now");
  expect(screen.getByTestId("assigned-task-hand")).toHaveTextContent("In progress");
  expect(screen.getByTestId("assigned-task-soon")).toHaveTextContent("Upcoming");
  expect(card()).not.toHaveTextContent("Task theirs");
});

test("a time is the barn's own, from the read, with its zone", async () => {
  api.get.mockResolvedValue({ data: today({ due_now: [task("now", "due", { scheduled_at: "2026-11-23T17:00:00Z" })] }) });
  show();
  await settle();
  expect(screen.getByTestId("assigned-task-now")).toHaveTextContent(/10:00\sAM/);
  expect(screen.getByTestId("assigned-task-now")).toHaveTextContent(/MT|MST|GMT-7/);
});

test("five are shown, and the rest are counted from the same read", async () => {
  const many = Array.from({ length: 7 }, (_, n) => task(`t${n}`, "scheduled", { scheduled_at: `2026-11-23T1${n}:00:00Z` }));
  api.get.mockResolvedValue({ data: today({ later_today: many }) });
  show();
  await settle();
  expect(rowIds()).toHaveLength(5);
  expect(screen.getByTestId("assigned-more")).toHaveTextContent("and 2 more assigned to you");
});

test("with nothing assigned, it says so with the time it checked", async () => {
  api.get.mockResolvedValue({ data: today({ due_now: [task("theirs", "due", { assignee_user_id: "someone" })] }) });
  show();
  await settle();
  expect(card()).toHaveTextContent("Nothing assigned to you today.");
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked/);
});

test.each([[[]], [{ groups: [] }], [{ groups: { due_now: {} } }], [{ groups: { due_now: [null] } }]])(
  "an answer in the wrong shape %p is a failed read, never 'nothing assigned'", async (data) => {
    api.get.mockResolvedValue({ data });
    show();
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("Your tasks could not be loaded. Check your connection before assuming there are none.");
    expect(card()).not.toHaveTextContent("Nothing assigned");
  });

test("a failed read can be tried again, and says so while it is", async () => {
  let answer;
  api.get.mockRejectedValueOnce({ response: { status: 500 } }).mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  show();
  await settle();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await settle();
  expect(screen.getByRole("button", { name: "Trying again…" })).toBeDisabled();
  await act(async () => { answer({ data: today({ due_now: [task("now", "due")] }) }); });
  expect(rowIds()).toEqual(["now"]);
});

test("a refused read hides the card", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  show();
  await settle();
  expect(screen.queryByTestId("assigned-to-you-card")).toBeNull();
});

test("an answer that arrives after the person or barn changed is dropped", async () => {
  let answer;
  api.get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; })).mockReturnValue(new Promise(() => {}));
  const view = show();
  await settle();
  mockUser = { id: "someone-else", role: "barn_manager", barn_id: "another-barn" };
  view.rerender(<MemoryRouter><AssignedToYouCard /></MemoryRouter>);
  await settle();
  await act(async () => { answer({ data: today({ due_now: [task("now", "due")] }) }); });
  expect(card().querySelectorAll("[data-testid^='assigned-task-']")).toHaveLength(0);
});
