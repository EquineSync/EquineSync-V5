// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// This card's own read is GET /lessons for the barn's day. A 403 and a 500 are in TodaysLessonsCard.test.jsx ("a refused
// lessons read hides the card", "a failed lessons read shows when it was tried, and keeps it while trying again"). The
// barn's day read (GET /tasks/today, hooks/useBarnToday) is in TodayForYou.signedOut.test.jsx.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../../lib/api";
import TodayForYou from "./TodayForYou";
import TodaysLessonsCard from "./TodaysLessonsCard";

const DAY = { timezone: "America/Denver", local_date: "2026-11-23", groups: {} };
const settle = async () => { await act(async () => {}); };
const show = () => render(<MemoryRouter><TodayForYou /></MemoryRouter>);
const card = () => screen.getByTestId("todays-lessons-card");
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
let lessonsAnswer;
beforeEach(() => {
  jest.clearAllMocks();
  lessonsAnswer = () => Promise.resolve({ data: [] });
  api.get.mockImplementation((path) => (path === "/tasks/today" ? Promise.resolve({ data: DAY }) : path === "/lessons" ? lessonsAnswer()
    : path === "/messages/unread-summary" ? new Promise(() => {}) : Promise.reject(new Error(`unexpected ${path}`))));
});
const lessonsReads = () => api.get.mock.calls.filter(([path]) => path === "/lessons").length;

test("a 401 on the lessons read clears what the card showed (its failure line, its 'Checked' time, its button) and says to sign in again", async () => {
  const retry = held();
  let calls = 0;
  lessonsAnswer = () => (++calls === 1 ? Promise.reject({ response: { status: 500 } }) : retry.promise);
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  // Just before the 401: the failed read's line, the time it was tried and its button are all on the card.
  expect(within(card()).getByRole("alert")).toHaveTextContent("Today's lessons could not be loaded.");
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeInTheDocument();
  expect(screen.queryByTestId("todays-lessons-read-signed-out")).toBeNull();
  expect(lessonsReads()).toBe(2);

  await act(async () => { retry.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("todays-lessons-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(within(card()).queryByRole("alert")).toBeNull();
  expect(card()).not.toHaveTextContent("could not be loaded");
  expect(card()).not.toHaveTextContent("No lessons today");
  expect(screen.queryByTestId("todays-lessons-as-of")).toBeNull();
  expect(within(card()).queryByRole("button")).toBeNull();
  expect(card().querySelectorAll("[data-testid^='todays-lesson-']")).toHaveLength(0);
  // The card's own heading and link stay, and no further read is started.
  expect(within(card()).getByRole("link", { name: /Open Lessons/ })).toHaveAttribute("href", "/lessons");
  expect(lessonsReads()).toBe(2);
});

test("a first lessons read that answers 401 says to sign in again in place of 'Checking today's lessons…'", async () => {
  const first = held();
  lessonsAnswer = () => first.promise;
  show();
  await settle();
  expect(card()).toHaveTextContent("Checking today's lessons…");

  await act(async () => { first.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("todays-lessons-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(card()).not.toHaveTextContent("Checking today's lessons…");
  expect(card()).not.toHaveTextContent("No lessons today");
  expect(within(card()).queryByRole("alert")).toBeNull();
  expect(screen.queryByTestId("todays-lessons-as-of")).toBeNull();
  expect(lessonsReads()).toBe(1);
});

// The sign-in line belongs to a day's lessons read. Without the barn's day, the day read's own state stands for the
// card, as it does for a failed lessons read: a plain failure of the day read is said exactly as before.
test("after a lessons 401, a barn's day read that then fails says the day's failure line alone, never both lines", async () => {
  lessonsAnswer = () => Promise.reject({ response: { status: 401 } });
  const answered = { status: "answered", data: DAY, at: "2026-11-23T15:00:00Z" };
  const at = (today) => <MemoryRouter><TodaysLessonsCard today={today} onRetryDay={() => {}} /></MemoryRouter>;
  const view = render(at(answered));
  await settle();
  expect(screen.getByTestId("todays-lessons-read-signed-out")).toBeInTheDocument();
  expect(within(card()).queryByRole("alert")).toBeNull();

  view.rerender(at({ status: "failed", at: "2026-11-23T15:05:00Z" }));   // the barn's day is read again and fails plainly
  await settle();
  expect(within(card()).getByRole("alert")).toHaveTextContent("Today's lessons could not be loaded.");
  expect(within(card()).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.queryByTestId("todays-lessons-read-signed-out")).toBeNull();
  // Without a day no lessons are asked for.
  expect(lessonsReads()).toBe(1);
});

// Unchanged.
test("a 404 on the lessons read still hides the card, as a 403 does", async () => {
  lessonsAnswer = () => Promise.reject({ response: { status: 404 } });
  show();
  await settle();
  expect(screen.queryByTestId("todays-lessons-card")).toBeNull();
  expect(screen.queryByTestId("todays-lessons-read-signed-out")).toBeNull();
});

test("no response on the lessons read is still 'could not be loaded' with Try again and the time it was tried, never the sign-in line", async () => {
  lessonsAnswer = () => Promise.reject(new Error("Network Error"));
  show();
  await settle();
  expect(within(card()).getByRole("alert")).toHaveTextContent(
    "Today's lessons could not be loaded. Check your connection before assuming there are none.");
  expect(within(card()).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
  expect(screen.queryByTestId("todays-lessons-read-signed-out")).toBeNull();
});
