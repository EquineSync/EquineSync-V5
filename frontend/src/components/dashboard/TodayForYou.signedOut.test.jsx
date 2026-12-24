// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// The barn's day (GET /tasks/today) is read once by hooks/useBarnToday for the operating center's "for you" row. Its
// users: "Assigned to you" and "Today's lessons" each say a line for this read, so on a 401 each says to sign in again;
// the messages card only takes the barn's zone from it, and falls back to the viewer's own clock as on a failed read.
// A 403 and a 500 on this read are in AssignedToYouCard.test.jsx ("a refused read hides the card", "a failed tasks read
// shows when it was tried, and keeps it while trying again") and TodaysLessonsCard.test.jsx ("a refused day read hides
// the card", "a failed barn day read shows when it was tried on the lessons card").
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../../lib/api";
import TodayForYou from "./TodayForYou";

const AS_OF = "2026-11-23T17:00:00+00:00";
const task = { id: "now", title: "Task now", status: "due", scheduled_at: "2026-11-23T17:00:00Z", assignee_user_id: "me" };
const groups = { overdue_critical: [], due_now: [task], upcoming_next_4h: [], later_today: [], completed_today: [], informational: [] };
const DAY = { anchor_date: "2026-11-23", timezone: "America/Denver", local_date: "2026-11-23", groups, counts: {} };
const settle = async () => { await act(async () => {}); };
const show = () => render(<MemoryRouter><TodayForYou /></MemoryRouter>);
const assigned = () => screen.getByTestId("assigned-to-you-card");
const lessons = () => screen.getByTestId("todays-lessons-card");
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
let dayAnswer;
let messagesAnswer;
beforeEach(() => {
  jest.clearAllMocks();
  dayAnswer = () => Promise.resolve({ data: DAY });
  messagesAnswer = () => new Promise(() => {});
  api.get.mockImplementation((path) => (path === "/tasks/today" ? dayAnswer() : path === "/lessons" ? Promise.resolve({ data: [] })
    : path === "/messages/unread-summary" ? messagesAnswer() : Promise.reject(new Error(`unexpected ${path}`))));
});
const reads = (wanted) => api.get.mock.calls.filter(([path]) => path === wanted).length;

test("a 401 on the barn's day read clears the tasks shown and says to sign in again on both cards that say a line for it", async () => {
  // The first answer has the tasks but not the barn's date: "Assigned to you" shows its rows, and "Today's lessons"
  // says it could not load, with the Try again that reads the barn's day again. That second read is held open.
  const retry = held();
  let calls = 0;
  dayAnswer = () => (++calls === 1 ? Promise.resolve({ data: { ...DAY, local_date: undefined } }) : retry.promise);
  show();
  await settle();
  fireEvent.click(within(lessons()).getByRole("button", { name: "Try again" }));
  await settle();
  // Just before the 401: the task row and its time are shown, and the lessons card still says its failure line.
  expect(screen.getByTestId("assigned-task-now")).toHaveTextContent("Task now");
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked \d/);
  expect(within(lessons()).getByRole("alert")).toHaveTextContent("Today's lessons could not be loaded.");
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
  expect(within(lessons()).getByRole("button", { name: "Trying again…" })).toBeInTheDocument();
  expect(screen.queryByTestId("assigned-read-signed-out")).toBeNull();
  expect(screen.queryByTestId("todays-lessons-read-signed-out")).toBeNull();
  expect(reads("/tasks/today")).toBe(2);

  await act(async () => { retry.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("assigned-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.queryByTestId("assigned-task-now")).toBeNull();
  expect(screen.queryByTestId("assigned-as-of")).toBeNull();
  expect(screen.queryByTestId("assigned-more")).toBeNull();
  expect(assigned()).not.toHaveTextContent("could not be loaded");
  expect(assigned()).not.toHaveTextContent("Nothing assigned");
  expect(within(assigned()).queryByRole("alert")).toBeNull();
  expect(within(assigned()).queryByRole("button")).toBeNull();
  expect(within(assigned()).getByRole("link", { name: "Open Today's Tasks" })).toHaveAttribute("href", "/today");

  expect(screen.getByTestId("todays-lessons-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(within(lessons()).queryByRole("alert")).toBeNull();
  expect(lessons()).not.toHaveTextContent("could not be loaded");
  expect(lessons()).not.toHaveTextContent("No lessons today");
  expect(screen.queryByTestId("todays-lessons-as-of")).toBeNull();
  expect(within(lessons()).queryByRole("button")).toBeNull();
  expect(within(lessons()).getByRole("link", { name: /Open Lessons/ })).toHaveAttribute("href", "/lessons");

  // No further read is started: the barn's day is not read again, and the lessons are never asked for without a day.
  expect(reads("/tasks/today")).toBe(2);
  expect(reads("/lessons")).toBe(0);
});

test("a first day read that answers 401 says to sign in again on both cards, in place of their 'Checking…' lines", async () => {
  const first = held();
  dayAnswer = () => first.promise;
  show();
  await settle();
  expect(assigned()).toHaveTextContent("Checking your tasks…");
  expect(lessons()).toHaveTextContent("Checking today's lessons…");

  await act(async () => { first.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("assigned-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.getByTestId("todays-lessons-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(assigned()).not.toHaveTextContent("Checking your tasks…");
  expect(lessons()).not.toHaveTextContent("Checking today's lessons…");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Try Again" })).toBeNull();   // the messages card's button
  expect(screen.queryByTestId("assigned-as-of")).toBeNull();
  expect(screen.queryByTestId("todays-lessons-as-of")).toBeNull();
  expect(reads("/tasks/today")).toBe(1);
  expect(reads("/lessons")).toBe(0);
});

test("the messages card only takes the barn's zone from this read: after a 401 it falls back exactly as after a failed read", async () => {
  messagesAnswer = () => Promise.resolve({ data: { count: 1, latest: [], as_of: AS_OF } });
  const asOfWith = async (answer) => {
    dayAnswer = answer;
    const view = show();
    await settle();
    const text = screen.getByTestId("messages-for-you-as-of").textContent;
    view.unmount();
    return text;
  };
  const atTheBarn = await asOfWith(() => Promise.resolve({ data: { ...DAY, timezone: "Pacific/Kiritimati" } }));
  const afterAFailedRead = await asOfWith(() => Promise.reject({ response: { status: 500 } }));
  const afterA401 = await asOfWith(() => Promise.reject({ response: { status: 401 } }));
  expect(atTheBarn).toMatch(/GMT\+14|Kiritimati/);
  expect(afterA401).toBe(afterAFailedRead);
});

// Unchanged.
test("a 404 on the barn's day read still hides both cards, as a 403 does", async () => {
  dayAnswer = () => Promise.reject({ response: { status: 404 } });
  show();
  await settle();
  expect(screen.queryByTestId("assigned-to-you-card")).toBeNull();
  expect(screen.queryByTestId("todays-lessons-card")).toBeNull();
  expect(screen.queryByTestId("assigned-read-signed-out")).toBeNull();
  expect(screen.queryByTestId("todays-lessons-read-signed-out")).toBeNull();
});

test("no response on the barn's day read is still 'could not be loaded' with Try again and the time it was tried on both cards, never the sign-in line", async () => {
  dayAnswer = () => Promise.reject(new Error("Network Error"));
  show();
  await settle();
  expect(within(assigned()).getByRole("alert")).toHaveTextContent(
    "Your tasks could not be loaded. Check your connection before assuming there are none.");
  expect(within(assigned()).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.getByTestId("assigned-as-of")).toHaveTextContent(/Checked \d/);
  expect(within(lessons()).getByRole("alert")).toHaveTextContent(
    "Today's lessons could not be loaded. Check your connection before assuming there are none.");
  expect(within(lessons()).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
  expect(screen.queryByTestId("assigned-read-signed-out")).toBeNull();
  expect(screen.queryByTestId("todays-lessons-read-signed-out")).toBeNull();
});
