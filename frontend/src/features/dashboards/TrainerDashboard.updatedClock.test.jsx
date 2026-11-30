// FF-01-R006 (R006-1c-3): the trainer center's "Updated" badge tells its time on the clock of the barn the center reads,
// with the zone from the center's own answer.
// Lead's record (23 Nov 2026): "LastSyncedBadge barn clock goes to R006-1c."
// The lead's R006-1c rulings (28 Nov 2026): "TRAINER ZONE: one backend field on /trainer/operating-center's answer, the
// zone of the barn the center reads."
// The lead's later ruling on the center's zone (#1770, choice B): "the badge names the clock the data was computed on
// ... So the center's timezone is never null". The center always names a zone. The answer with no zone below is the page's own fallback, for an API
// older than the field (the page and the API deploy apart): the viewer's clock, and the badge says so ("your time").
// The real badge; the clock is pinned (modern fake timers), and the barn zone and instant read the same on any machine.
// The page's panels are stood in for; any read other than the center's is refused, so a card that reads for itself
// shows nothing.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TrainerDashboard from "./TrainerDashboard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer-1", role: "trainer", barn_id: "barn-1" } }) }));
jest.mock("../../components/TrustWorkflowPanel", () => () => null);
jest.mock("../../components/TrainerWorkflowPanel", () => () => null);
jest.mock("../../components/ConnectStatusPanel", () => () => null);
jest.mock("../../components/TrainerConnectionsCard", () => () => null);
jest.mock("../../components/TurnoutDesigneesCard", () => () => null);
jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));

const LOADED = "2026-11-09T17:00:00.000Z";
const HOUR = 3_600_000;
const words = (text) => text.replace(/\s+/g, " ").trim();
const center = (extra) => ({ trainer: { id: "trainer-1", name: "Avery Trainer" }, counts: {}, assigned_horses: [], riders: [],
  upcoming_lessons: [], recent_training: [], active_plans: [], ...extra });
let answer;

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  jest.setSystemTime(new Date(LOADED));
  api.get.mockImplementation((path) => (path === "/trainer/operating-center" ? Promise.resolve({ data: answer })
    : Promise.reject(Object.assign(new Error("Request failed with status code 404"), { response: { status: 404 } }))));
});
afterEach(() => { jest.useRealTimers(); });

// The center answers at LOADED; two hours later the badge's own 30-second tick shows the time of that answer.
async function twoHoursLater() {
  await act(async () => { render(<MemoryRouter><TrainerDashboard /></MemoryRouter>); });
  await act(async () => {});
  expect(words(screen.getByTestId("dashboard-last-synced").textContent)).toBe("Updated just now");
  jest.setSystemTime(new Date(Date.parse(LOADED) + 2 * HOUR));
  act(() => { jest.advanceTimersByTime(30_000); });
  return words(screen.getByTestId("dashboard-last-synced").textContent);
}

test("over an hour later the badge tells the center's time on the barn's clock, from the zone in the center's answer", async () => {
  answer = center({ timezone: "America/Denver" });
  expect(await twoHoursLater()).toBe("Updated 10:00 AM MT");
  expect(api.get.mock.calls.filter(([path]) => path === "/tasks/today")).toHaveLength(0);
});

test.each([["absent", {}], ["null", { timezone: null }]])(
  "a center answer with no zone (%s) leaves the badge on the viewer's clock, and it says so", async (_name, extra) => {
    answer = center(extra);
    const viewers = words(new Date(LOADED).toLocaleString([], { hour: "numeric", minute: "2-digit" }));
    expect(await twoHoursLater()).toBe(`Updated ${viewers}, your time`);
  });
