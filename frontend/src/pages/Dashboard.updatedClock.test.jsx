// FF-01-R006 (R006-1c-3): the overview's "Updated" badge tells its time on the barn's clock. The zone comes from the
// page's one read of the barn's day (GET /tasks/today), never from a second read of it.
// Lead's record, 23 Nov 2026, 22:08Z: "LastSyncedBadge barn clock goes to R006-1c."
// The lead, 28 Nov 2026, 22:32Z: "PROVIDER: the viewer's own zone, as barnTime does, and the badge says which clock it
// is ("your time"), never a bare HH:MM that could be read as the barn's."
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
let barnDay;
const settle = async () => { await act(async () => {}); };
const reads = (path) => api.get.mock.calls.filter(([called]) => called === path).length;

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  jest.setSystemTime(new Date(LOADED));
  mockActor = { id: "synthetic-manager", role: "barn_manager", barn_id: "synthetic-barn" };
  barnDay = () => Promise.resolve({ data: { timezone: "America/Chicago", local_date: "2026-10-21", groups: {} } });
  api.get.mockImplementation((path) => {
    if (path === "/tasks") return Promise.resolve({ data: { items: [] } });
    if (path === "/dashboard/summary") return Promise.resolve({ data: { total_horses: 2 } });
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

test("over an hour later the badge tells the overview's time on the barn's clock, from the one barn-day read", async () => {
  expect(await twoHoursLater()).toBe("Overview · Updated 7:00 AM CT");
  // The page reads the barn's day once, as it did before the badge took its zone; a refresh of the overview adds none.
  expect(reads("/tasks/today")).toBe(1);
  await act(async () => { fireEvent.click(screen.getByTestId("dashboard-last-synced")); });
  await settle();
  expect(reads("/dashboard/summary")).toBe(2);
  expect(reads("/tasks/today")).toBe(1);
});

test("when the barn-day read fails, the badge tells the viewer's time and says so, and nothing reads the day again", async () => {
  barnDay = () => Promise.reject(Object.assign(new Error("Request failed with status code 500"), { response: { status: 500 } }));
  const viewers = words(new Date(LOADED).toLocaleString([], { hour: "numeric", minute: "2-digit" }));
  expect(await twoHoursLater()).toBe(`Overview · Updated ${viewers}, your time`);
  expect(reads("/tasks/today")).toBe(1);
});
