// FF-01-R006 (R006-1c-3): the overview's "Updated" badge tells its time on the clock the overview was counted on, the
// zone GET /dashboard/summary names.
// Lead's record (23 Nov 2026): "LastSyncedBadge barn clock goes to R006-1c."
// The lead's ruling on the overview's zone (#1770, choice A): "A badge must name the clock of the data it dates, and the
// overview's data is the summary's, so it should not borrow from another read that can fail on its own." And: "The
// read-count test stays."
// A summary with no zone (an API older than the field; the page and the API deploy apart) leaves the badge on the
// viewer's clock, and it says so ("your time"), never a bare HH:MM.
// The real badge; the clock is pinned (modern fake timers), and the barn zone and instant read the same on any machine.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard";
import { api } from "../lib/api";

let mockActor;
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => "synthetic-barn" },
  sessionIdentity: { version: () => 1, get: () => ({ userId: "synthetic-manager", barnId: "synthetic-barn" }), credentialsCurrent: () => true },
  parseDate: (value) => new Date(value),
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({ __esModule: true, default: () => null, walkthroughSeen: () => true }));

const LOADED = "2026-10-21T12:00:00.000Z";
const HOUR = 3_600_000;
const words = (text) => text.replace(/\s+/g, " ").trim();
let summary;
let barnDay;
const settle = async () => { await act(async () => {}); };
const reads = (path) => api.get.mock.calls.filter(([called]) => called === path).length;

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  jest.setSystemTime(new Date(LOADED));
  mockActor = { id: "synthetic-manager", role: "barn_manager", barn_id: "synthetic-barn" };
  summary = { total_horses: 2, timezone: "America/Chicago" };
  // The barn-day read names another zone, so a badge that took its zone from it would show.
  barnDay = () => Promise.resolve({ data: { timezone: "America/Denver", local_date: "2026-10-21", groups: {} } });
  api.get.mockImplementation((path) => {
    if (path === "/tasks") return Promise.resolve({ data: { items: [] } });
    if (path === "/dashboard/summary") return Promise.resolve({ data: summary });
    if (path === "/onboarding/steps") return Promise.resolve({ data: { steps: [] } });
    if (path === "/onboarding/progress") return Promise.resolve({ data: { completed: false, percent: 40, steps: {} } });
    if (path === "/subscriptions/me") return Promise.resolve({ data: {} });
    if (path === "/dashboard/readiness") return Promise.resolve({ data: { as_of: LOADED, areas: {
      billing: { state: "unavailable", words: "Payout setup not finished", source: "stripe_connect", as_of: LOADED },
      documents: { state: "unavailable", words: "Not set up", source: "docusign", as_of: LOADED },
      permissions: { state: "unavailable", words: "Not tracked yet", source: "platform", as_of: LOADED } }, counts: {} } });
    if (path === "/tasks/today") return barnDay();
    if (path === "/lessons") return Promise.resolve({ data: [] });
    if (path === "/messages/unread-summary") return Promise.resolve({ data: { count: 0, latest: [], as_of: LOADED } });
    throw new Error(`Unexpected GET ${path}`);
  });
});
afterEach(() => { jest.useRealTimers(); });

// The overview loads at LOADED; two hours later the badge's own 30-second tick shows the time of that load.
async function twoHoursLater() {
  render(<MemoryRouter><Dashboard /></MemoryRouter>);
  await settle(); await settle();
  expect(words(screen.getByTestId("dashboard-last-synced").textContent)).toBe("Overview · Updated just now");
  jest.setSystemTime(new Date(Date.parse(LOADED) + 2 * HOUR));
  act(() => { jest.advanceTimersByTime(30_000); });
  return words(screen.getByTestId("dashboard-last-synced").textContent);
}

test("over an hour later the badge tells the overview's time on the clock the summary names", async () => {
  expect(await twoHoursLater()).toBe("Overview · Updated 7:00 AM CT");
  // The page reads the barn's day once, as it did before the badge named its clock; a refresh of the overview adds none.
  expect(reads("/tasks/today")).toBe(1);
  await act(async () => { fireEvent.click(screen.getByTestId("dashboard-last-synced")); });
  await settle();
  expect(reads("/dashboard/summary")).toBe(2);
  expect(reads("/tasks/today")).toBe(1);
});

test("when the barn-day read fails, the badge still tells the overview's time on the summary's clock", async () => {
  barnDay = () => Promise.reject(Object.assign(new Error("Request failed with status code 500"), { response: { status: 500 } }));
  expect(await twoHoursLater()).toBe("Overview · Updated 7:00 AM CT");
  expect(reads("/tasks/today")).toBe(1);
});

test("a summary that names no zone leaves the badge on the viewer's clock, and it says so", async () => {
  summary = { total_horses: 2 };
  const viewers = words(new Date(LOADED).toLocaleString([], { hour: "numeric", minute: "2-digit" }));
  expect(await twoHoursLater()).toBe(`Overview · Updated ${viewers}, your time`);
});
