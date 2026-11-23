// FF-01-R003 (R003-3), the lead (23 Nov 2026), SQ2: today's lessons as entries with time and status, from the staff
// GET /lessons (FD-27 fenced) for the barn's local day. The lead's condition: "The card sends the barn's local today,
// never the browser's", from a server-given barn-local date.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager", barn_id: "synthetic-barn" } }) }));
import { api } from "../../lib/api";
import TodayForYou from "./TodayForYou";

const DAY = { timezone: "America/Denver", local_date: "2026-11-23", groups: {} };
const lesson = (id, start_time, extra = {}) => ({ id, start_time, rider_name: `Rider ${id}`, trainer_name: "Coach", ...extra });
const settle = async () => { await act(async () => {}); };
const show = () => render(<MemoryRouter><TodayForYou /></MemoryRouter>);
const card = () => screen.getByTestId("todays-lessons-card");
let lessonsAnswer;
let dayAnswer;
beforeEach(() => {
  jest.clearAllMocks();
  dayAnswer = () => Promise.resolve({ data: DAY });
  lessonsAnswer = () => Promise.resolve({ data: [] });
  api.get.mockImplementation((path) => (path === "/tasks/today" ? dayAnswer() : path === "/lessons" ? lessonsAnswer()
    : Promise.reject(new Error(`unexpected ${path}`))));
});
afterEach(() => { jest.useRealTimers(); });
const lessonsCall = () => api.get.mock.calls.find(([path]) => path === "/lessons");

test("the card asks for the barn's own date, not the browser's, across midnight", async () => {
  // 05:30Z on the 24th: the browser's UTC date is the 24th, while it is still the 23rd in Denver (22:30).
  jest.useFakeTimers();
  jest.setSystemTime(new Date("2026-11-24T05:30:00Z"));
  show();
  await settle();
  expect(lessonsCall()[1].params).toEqual({ day: "2026-11-23" });
});

test("each lesson shows its barn time and its own state, in time order", async () => {
  lessonsAnswer = () => Promise.resolve({ data: [
    lesson("late", "2026-11-23T23:00:00Z", { horse_name: "Bay" }),
    lesson("early", "2026-11-23T16:00:00Z", { outcome: { booking: "completed" } }),
    lesson("gone", "2026-11-23T18:00:00Z", { cancelled: true }),
    lesson("stop", "2026-11-23T19:00:00Z", { outcome: { booking: "stopped" } }),
  ] });
  show();
  await settle();
  const ids = [...card().querySelectorAll("[data-testid^='todays-lesson-']")].map((row) => row.dataset.testid.replace("todays-lesson-", ""));
  expect(ids).toEqual(["early", "gone", "stop", "late"]);
  expect(screen.getByTestId("todays-lesson-early")).toHaveTextContent(/9:00\sAM/);
  expect(screen.getByTestId("todays-lesson-early")).toHaveTextContent("Completed");
  expect(screen.getByTestId("todays-lesson-gone")).toHaveTextContent("Cancelled");
  expect(screen.getByTestId("todays-lesson-stop")).toHaveTextContent("Stopped");
  expect(screen.getByTestId("todays-lesson-late")).toHaveTextContent("Scheduled");
  expect(screen.getByTestId("todays-lesson-late")).toHaveTextContent("Bay");
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked/);
});

test("five are shown, and the rest of the day's are counted", async () => {
  lessonsAnswer = () => Promise.resolve({ data: Array.from({ length: 8 }, (_, n) => lesson(`l${n}`, `2026-11-23T1${n}:00:00Z`)) });
  show();
  await settle();
  expect(card().querySelectorAll("[data-testid^='todays-lesson-']")).toHaveLength(5);
  expect(screen.getByTestId("todays-lessons-more")).toHaveTextContent("and 3 more lessons today");
});

test("no lessons today is said only when the read answered", async () => {
  show();
  await settle();
  expect(card()).toHaveTextContent("No lessons today.");
});

test.each([[{}], [[null]], [["x"]]])("a lessons answer in the wrong shape %p is a failed read, never 'no lessons'", async (data) => {
  lessonsAnswer = () => Promise.resolve({ data });
  show();
  await settle();
  expect(within(card()).getByRole("alert")).toHaveTextContent("Today's lessons could not be loaded.");
  expect(card()).not.toHaveTextContent("No lessons today");
});

test("without the barn's own date there is no 'today': the card asks nothing and says it could not load", async () => {
  dayAnswer = () => Promise.resolve({ data: { groups: {} } });     // no local_date
  show();
  await settle();
  expect(lessonsCall()).toBeUndefined();
  expect(within(card()).getByRole("alert")).toHaveTextContent("Today's lessons could not be loaded.");
});

test("a failed lessons read can be tried again", async () => {
  let calls = 0;
  lessonsAnswer = () => (++calls === 1 ? Promise.reject({ response: { status: 500 } })
    : Promise.resolve({ data: [lesson("l1", "2026-11-23T16:00:00Z")] }));
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(screen.getByTestId("todays-lesson-l1")).toBeInTheDocument();
});

test("a refused lessons read hides the card", async () => {
  lessonsAnswer = () => Promise.reject({ response: { status: 403 } });
  show();
  await settle();
  expect(screen.queryByTestId("todays-lessons-card")).toBeNull();
});
