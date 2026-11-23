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
import TodaysLessonsCard from "./TodaysLessonsCard";

const DAY = { timezone: "America/Denver", local_date: "2026-11-23", groups: {} };
// start_at is the server's barn-read start (GET /lessons?day=), here the same as the stored one unless a test says.
const lesson = (id, start_time, extra = {}) => ({ id, start_time, start_at: start_time, rider_name: `Rider ${id}`,
  trainer_name: "Coach", ...extra });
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

test("the barn's own date is sent whatever the browser's zone: a barn already on the next day", async () => {
  // Noon UTC on the 23rd is the 23rd in every browser zone from UTC-12 to UTC+11, while Kiritimati (UTC+14) is already
  // on the 24th: only the server's barn date can give "2026-11-24".
  jest.useFakeTimers();
  jest.setSystemTime(new Date("2026-11-23T12:00:00Z"));
  dayAnswer = () => Promise.resolve({ data: { timezone: "Pacific/Kiritimati", local_date: "2026-11-24", groups: {} } });
  show();
  await settle();
  expect(lessonsCall()[1].params).toEqual({ day: "2026-11-24" });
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

// Review round 1.
test("Try again after a failed day read reads the barn's day again, then the lessons", async () => {
  let dayCalls = 0;
  dayAnswer = () => (++dayCalls === 1 ? Promise.reject({ response: { status: 500 } }) : Promise.resolve({ data: DAY }));
  lessonsAnswer = () => Promise.resolve({ data: [lesson("l1", "2026-11-23T16:00:00Z", { start_at: "2026-11-23T16:00:00Z" })] });
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  await settle();
  expect(api.get.mock.calls.filter(([path]) => path === "/tasks/today")).toHaveLength(2);
  expect(screen.getByTestId("todays-lesson-l1")).toBeInTheDocument();
});

test("a refused day read hides the card", async () => {
  dayAnswer = () => Promise.reject({ response: { status: 403 } });
  show();
  await settle();
  expect(screen.queryByTestId("todays-lessons-card")).toBeNull();
});

test("a lessons retry in flight says so and cannot be pressed twice", async () => {
  let calls = 0;
  lessonsAnswer = () => (++calls === 1 ? Promise.reject({ response: { status: 500 } }) : new Promise(() => {}));
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
});

test("lessons sort by when they start, whatever form each start was stored in, and a naive one is barn time", async () => {
  // As the Lessons page writes (Z), as the calendar import writes (barn offset) and naive (barn time); the server
  // gives each as the barn reads it, in start_at.
  // The naive 17:30 is 00:30Z on the 24th in Denver; read in UTC or any American zone it would sort before z_late
  // (23:45Z), so the order holds the barn-read start on any machine.
  lessonsAnswer = () => Promise.resolve({ data: [
    lesson("offset_late", "2026-11-23T20:00:00-07:00", { start_at: "2026-11-23T20:00:00-07:00" }),
    lesson("z_mid", "2026-11-23T16:00:00Z", { start_at: "2026-11-23T16:00:00Z" }),
    lesson("naive", "2026-11-23T17:30:00", { start_at: "2026-11-23T17:30:00-07:00" }),
    lesson("z_next_utc", "2026-11-24T01:00:00Z", { start_at: "2026-11-24T01:00:00Z" }),
    lesson("z_late", "2026-11-23T23:45:00Z", { start_at: "2026-11-23T23:45:00Z" }),
  ] });
  show();
  await settle();
  const ids = [...card().querySelectorAll("[data-testid^='todays-lesson-']")].map((row) => row.dataset.testid.replace("todays-lesson-", ""));
  expect(ids).toEqual(["z_mid", "z_late", "naive", "z_next_utc", "offset_late"]);
  expect(screen.getByTestId("todays-lesson-naive")).toHaveTextContent(/5:30\sPM/);
});

test("a date alone says its time is to be confirmed, as the family screens do, and comes after the timed lessons", async () => {
  lessonsAnswer = () => Promise.resolve({ data: [lesson("date_only", "2026-11-23", { start_at: "2026-11-23" }),
    lesson("timed", "2026-11-23T16:00:00Z", { start_at: "2026-11-23T16:00:00Z" })] });
  show();
  await settle();
  const ids = [...card().querySelectorAll("[data-testid^='todays-lesson-']")].map((row) => row.dataset.testid.replace("todays-lesson-", ""));
  expect(ids).toEqual(["timed", "date_only"]);
  expect(screen.getByTestId("todays-lesson-date_only")).toHaveTextContent("Time to be confirmed");
});

test("a start that cannot be read says so, never a guessed time", async () => {
  // The lead (23 Nov 2026): "an unparseable one as unreadable, never a guessed time".
  lessonsAnswer = () => Promise.resolve({ data: [lesson("bad", "2026-11-23Tgarbage", { start_at: "2026-11-23Tgarbage" })] });
  show();
  await settle();
  expect(screen.getByTestId("todays-lesson-bad")).toHaveTextContent("Start time could not be read");
  expect(screen.getByTestId("todays-lesson-bad")).not.toHaveTextContent("Time to be confirmed");
});

test("a retry of the barn's day in flight says so on this card too", async () => {
  let dayCalls = 0;
  dayAnswer = () => (++dayCalls === 1 ? Promise.reject({ response: { status: 500 } }) : new Promise(() => {}));
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
});

test("a lessons answer with no barn-read start is a failed read (a server without the day filter)", async () => {
  lessonsAnswer = () => Promise.resolve({ data: [lesson("old", "2026-11-23T16:00:00Z", { start_at: undefined })] });
  show();
  await settle();
  expect(within(card()).getByRole("alert")).toHaveTextContent("Today's lessons could not be loaded.");
});

test("a lesson waiting for review, or ridden on a substitute, says so", async () => {
  lessonsAnswer = () => Promise.resolve({ data: [
    lesson("review", "2026-11-23T16:00:00Z", { start_at: "2026-11-23T16:00:00Z", completion_review: { reason: "safety_stop" } }),
    lesson("sub", "2026-11-23T17:00:00Z", { start_at: "2026-11-23T17:00:00Z", substitution_state: "substituted" }),
  ] });
  show();
  await settle();
  expect(screen.getByTestId("todays-lesson-review")).toHaveTextContent("Review needed");
  expect(screen.getByTestId("todays-lesson-sub")).toHaveTextContent("Substituted");
});

// CodeRabbit (#1691).
test("a failed lessons read shows when it was tried, and keeps it while trying again", async () => {
  let calls = 0;
  lessonsAnswer = () => (++calls === 1 ? Promise.reject({ response: { status: 500 } }) : new Promise(() => {}));
  show();
  await settle();
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
});

test("a barn day answered without its date, tried again, keeps its failed state and time while the retry is out", async () => {
  let dayCalls = 0;
  dayAnswer = () => (++dayCalls === 1 ? Promise.resolve({ data: { groups: {} } }) : new Promise(() => {}));
  show();
  await settle();
  fireEvent.click(within(card()).getByRole("button", { name: "Try again" }));
  await settle();
  expect(within(card()).getByRole("button", { name: "Trying again…" })).toBeDisabled();
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
});

test("a failed barn day read shows when it was tried on the lessons card", async () => {
  dayAnswer = () => Promise.reject({ response: { status: 500 } });
  show();
  await settle();
  expect(within(card()).getByRole("alert")).toHaveTextContent("Today's lessons could not be loaded.");
  expect(screen.getByTestId("todays-lessons-as-of")).toHaveTextContent(/Checked \d/);
});

test("a lessons answer overtaken by a newer read of the same day is dropped", async () => {
  let stale;
  let calls = 0;
  lessonsAnswer = () => (++calls === 1 ? new Promise((resolve) => { stale = resolve; })
    : Promise.resolve({ data: [lesson("fresh", "2026-11-23T16:00:00Z")] }));
  const answered = { status: "answered", data: DAY, at: "2026-11-23T15:00:00Z" };
  const at = (today) => <MemoryRouter><TodaysLessonsCard today={today} onRetryDay={() => {}} /></MemoryRouter>;
  const view = render(at(answered));
  await settle();
  view.rerender(at({ status: "loading" }));       // the barn's day is read again...
  await settle();
  view.rerender(at({ ...answered }));             // ...and gives the same day
  await settle();
  expect(screen.getByTestId("todays-lesson-fresh")).toBeInTheDocument();
  await act(async () => { stale({ data: [lesson("stale", "2026-11-23T16:00:00Z")] }); });
  expect(screen.getByTestId("todays-lesson-fresh")).toBeInTheDocument();
  expect(screen.queryByTestId("todays-lesson-stale")).toBeNull();
});
