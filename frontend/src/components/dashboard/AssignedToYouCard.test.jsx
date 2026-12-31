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
import TodayForYou from "./TodayForYou";

const task = (id, status, extra = {}) => ({ id, title: `Task ${id}`, status, scheduled_at: "2026-11-23T17:00:00Z",
  assignee_user_id: "me", ...extra });
const today = (groups, extra = {}) => ({ anchor_date: "2026-11-23", timezone: "America/Denver", local_date: "2026-11-23",
  groups: { overdue_critical: [], due_now: [], upcoming_next_4h: [], later_today: [], completed_today: [], informational: [], ...groups },
  counts: {}, ...extra });
const settle = async () => { await act(async () => {}); };
// The card renders in the operating center's "for you" row, which reads the barn's day once.
const show = () => render(<MemoryRouter><TodayForYou /></MemoryRouter>);
const answer = (dayRead) => api.get.mockImplementation((path) => {
  if (path === "/lessons") return Promise.resolve({ data: [] });
  if (path === "/tasks/today") return typeof dayRead === "function" ? dayRead() : Promise.resolve({ data: dayRead });
  return Promise.reject(new Error(`unexpected ${path}`));
});
const card = () => screen.getByTestId("assigned-to-you-card");
const rowIds = () => [...card().querySelectorAll("[data-testid^='assigned-task-']")].map((row) => row.dataset.testid.replace("assigned-task-", ""));

beforeEach(() => { jest.clearAllMocks(); mockUser = ME; });

test("the viewer's own open tasks, action needed first, each with its derived status in words", async () => {
  answer(today({
    overdue_critical: [task("late", "overdue", { scheduled_at: "2026-11-23T14:00:00Z" })],
    due_now: [task("now", "due", { scheduled_at: "2026-11-23T16:00:00Z" }), task("theirs", "due", { assignee_user_id: "someone" })],
    upcoming_next_4h: [task("soon", "scheduled", { scheduled_at: "2026-11-23T18:00:00Z" }), task("gone", "cancelled")],
    completed_today: [task("done", "completed")],
    later_today: [task("hand", "in_progress", { scheduled_at: "2026-11-23T20:00:00Z" })],
  }));
  show();
  await settle();
  expect(api.get).toHaveBeenCalledWith("/tasks/today", expect.anything());
  expect(api.get.mock.calls.filter(([path]) => path === "/tasks/today")).toHaveLength(1);   // the barn's day, read once
  expect(rowIds()).toEqual(["late", "now", "hand", "soon"]);
  expect(within(screen.getByTestId("assigned-task-late")).getByText("Overdue · needs action")).toBeInTheDocument();
  expect(screen.getByTestId("assigned-task-now")).toHaveTextContent("Due now");
  expect(screen.getByTestId("assigned-task-hand")).toHaveTextContent("In progress");
  expect(screen.getByTestId("assigned-task-soon")).toHaveTextContent("Upcoming");
  expect(card()).not.toHaveTextContent("Task theirs");
});

test("a time is the barn's own, from the read, with its zone", async () => {
  answer(today({ due_now: [task("now", "due", { scheduled_at: "2026-11-23T17:00:00Z" })] }));
  show();
  await settle();
  expect(screen.getByTestId("assigned-task-now")).toHaveTextContent(/10:00\sAM/);
  expect(screen.getByTestId("assigned-task-now")).toHaveTextContent(/MT|MST|GMT-7/);
});

test("a task overdue from an earlier day names its date, and the check time is the barn's", async () => {
  // 06:30Z on the 24th is 23:30 on the 23rd in Denver: still today at the barn, whatever the browser's own date is.
  answer(today({ overdue_critical: [task("old", "overdue", { scheduled_at: "2026-11-21T17:00:00Z" })],
    due_now: [task("now", "due", { scheduled_at: "2026-11-23T17:00:00Z" })],
    later_today: [task("late_tonight", "scheduled", { scheduled_at: "2026-11-24T06:30:00Z" })] }));
  show();
  await settle();
  expect(screen.getByTestId("assigned-task-old")).toHaveTextContent(/Nov 21/);
  expect(screen.getByTestId("assigned-task-now")).not.toHaveTextContent(/Nov/);
  expect(screen.getByTestId("assigned-task-late_tonight")).not.toHaveTextContent(/Nov/);
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/MT|MST|GMT-7/);
});

test("five are shown, and the rest are counted from the same read", async () => {
  const many = Array.from({ length: 7 }, (_, n) => task(`t${n}`, "scheduled", { scheduled_at: `2026-11-23T1${n}:00:00Z` }));
  answer(today({ later_today: many }));
  show();
  await settle();
  expect(rowIds()).toHaveLength(5);
  expect(screen.getByTestId("assigned-more")).toHaveTextContent("and 2 more assigned to you");
});

test("with nothing assigned, it says so with the time it checked", async () => {
  answer(today({ due_now: [task("theirs", "due", { assignee_user_id: "someone" })] }));
  show();
  await settle();
  expect(card()).toHaveTextContent("Nothing assigned to you today.");
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked/);
});

test.each([[[]], [{ groups: [] }], [{ groups: { due_now: {} } }], [{ groups: { due_now: [null] } }]])(
  "an answer in the wrong shape %p is a failed read, never 'nothing assigned'", async (data) => {
    answer(data);
    show();
    await settle();
    expect(within(card()).getByRole("alert")).toHaveTextContent(
      "Your tasks could not be loaded. Check your connection before assuming there are none.");
    expect(card()).not.toHaveTextContent("Nothing assigned");
  });

test("a failed read can be tried again, and says so while it is", async () => {
  let resolveSecond;
  let calls = 0;
  answer(() => (++calls === 1 ? Promise.reject({ response: { status: 500 } }) : new Promise((resolve) => { resolveSecond = resolve; })));
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
  await act(async () => { resolveSecond({ data: today({ due_now: [task("now", "due")] }) }); });
  expect(rowIds()).toEqual(["now"]);
});

test("a refused read hides the card", async () => {
  answer(() => Promise.reject({ response: { status: 403 } }));
  show();
  await settle();
  expect(screen.queryByTestId("assigned-to-you-card")).toBeNull();
});

test("an answer that arrives after the person or barn changed is dropped", async () => {
  let late;
  let calls = 0;
  answer(() => (++calls === 1 ? new Promise((resolve) => { late = resolve; }) : new Promise(() => {})));
  const view = show();
  await settle();
  mockUser = { id: "someone-else", role: "barn_manager", barn_id: "another-barn" };
  view.rerender(<MemoryRouter><TodayForYou /></MemoryRouter>);
  await settle();
  await act(async () => { late({ data: today({ due_now: [task("now", "due")] }) }); });
  expect(card().querySelectorAll("[data-testid^='assigned-task-']")).toHaveLength(0);
});

// CodeRabbit (#1691).
test.each([[[{}]], [[{ id: "x", assignee_user_id: "me" }]], [[{ status: "due", assignee_user_id: "me" }]]])(
  "a task row without its id or status %p is a failed read, never 'nothing assigned' or a guessed state", async (rows) => {
    answer(today({ due_now: rows }));
    show();
    await settle();
    expect(within(card()).getByRole("alert")).toHaveTextContent("Your tasks could not be loaded.");
    expect(card()).not.toHaveTextContent("Nothing assigned");
    expect(rowIds()).toEqual([]);
    expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked \d/);
  });

test("a malformed tasks answer tried again keeps its failed state and its time while the retry is out", async () => {
  let calls = 0;
  answer(() => (++calls === 1 ? Promise.resolve({ data: { groups: [] } }) : new Promise(() => {})));
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked \d/);
});

test("a failed tasks read shows when it was tried, and keeps it while trying again", async () => {
  let calls = 0;
  answer(() => (++calls === 1 ? Promise.reject({ response: { status: 500 } }) : new Promise(() => {})));
  show();
  await settle();
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked \d/);
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked \d/);
});

// G-060: the watch's rule (core/watch_glance.py, FF-48-R004, #682): an informational task is never overdue, due or next.
// Today files it in its own group (task_engine.today_view); here it says so in words and comes after the work.
test("an informational task is for information, never overdue, and comes after the work", async () => {
  answer(today({
    due_now: [task("late", "overdue", { scheduled_at: "2026-11-23T15:00:00Z" })],
    later_today: [task("soon", "scheduled", { scheduled_at: "2026-11-23T22:00:00Z" })],
    informational: [task("farrier", "overdue", { priority: "informational", title: "Farrier visiting",
      scheduled_at: "2026-11-23T14:00:00Z" })],
  }));
  show();
  await settle();
  expect(rowIds()).toEqual(["late", "soon", "farrier"]);
  const note = screen.getByTestId("assigned-task-farrier");
  expect(within(note).getByText("For information")).toBeInTheDocument();
  expect(note).not.toHaveTextContent("Overdue");
  expect(within(screen.getByTestId("assigned-task-late")).getByText("Overdue · needs action")).toBeInTheDocument();
});

// G-062: the card's rows come from the day's read, which past 500 open tasks from earlier days keeps the newest and
// says how many it left out. The card says so in the barn's figure, singular for one; no other answer shows a line.
test.each([
  [3, "3 older open tasks at this barn are not shown here."],
  [1, "1 older open task at this barn is not shown here."],
  [1234, "1,234 older open tasks at this barn are not shown here."],
])("the day's read leaving out %s older open tasks says so on the card", async (count, words) => {
  answer(today({ due_now: [task("now", "due")] }, { earlier_days_not_shown: count }));
  show();
  await settle();
  expect(within(card()).getByTestId("assigned-older-not-shown")).toHaveTextContent(words);
});

test("with nothing of the viewer's listed, the barn's older tasks are still said", async () => {
  answer(today({ due_now: [task("theirs", "due", { assignee_user_id: "someone" })] }, { earlier_days_not_shown: 2 }));
  show();
  await settle();
  expect(card()).toHaveTextContent("Nothing assigned to you today.");
  expect(within(card()).getByTestId("assigned-older-not-shown")).toHaveTextContent("2 older open tasks at this barn are not shown here.");
});

test.each([[0], [undefined], [null], ["3"], [-1], [2.5]])("an answer of %p left out shows no line", async (count) => {
  answer(today({ due_now: [task("now", "due")] }, count === undefined ? {} : { earlier_days_not_shown: count }));
  show();
  await settle();
  expect(rowIds()).toEqual(["now"]);
  expect(within(card()).queryByTestId("assigned-older-not-shown")).toBeNull();
});
