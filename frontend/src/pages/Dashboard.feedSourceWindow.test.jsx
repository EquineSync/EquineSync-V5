import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import Dashboard from "./Dashboard";
import Feed from "./Feed";

jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "central-barn" } }),
}));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => "central-barn" },
  sessionIdentity: {
    version: () => 1,
    get: () => ({ userId: "manager", barnId: "central-barn" }),
    credentialsCurrent: () => true,
  },
}));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({
  __esModule: true, default: () => null, walkthroughSeen: () => true,
}));
jest.mock("../lib/taskSync", () => ({
  enqueueComplete: jest.fn(), enqueueSkip: jest.fn(), getPendingForTask: () => [],
  reconcileTurnoutForTask: jest.fn(), subscribeSyncState: () => () => {},
}));

const instant = "2026-11-29T01:00:00.000Z"; // 7 p.m. Saturday in America/Chicago.
const barnDay = { start: "2026-11-28T06:00:00.000Z", end: "2026-11-29T06:00:00.000Z" };
const tasks = [
  { id: "saturday-evening", title: "Saturday evening feed", scheduled_at: "2026-11-28T23:00:00.000Z" },
  { id: "sunday-morning", title: "Sunday morning feed", scheduled_at: "2026-11-29T13:00:00.000Z" },
].map((task) => ({ ...task, category: "feed", status: "scheduled", linked_horse_ids: [] }));
const answer = (data) => Promise.resolve({ data });

afterEach(() => jest.useRealTimers());

test("manager Feed tile opens the same barn day from a UTC browser at Central evening", async () => {
  jest.useFakeTimers();
  jest.setSystemTime(new Date(instant));
  expect(new Date().getTimezoneOffset()).toBe(0);
  api.get.mockImplementation((path) => {
    if (path === "/dashboard/summary") return answer({ feed_pending: 1, feed_today_total: 1 });
    if (path === "/tasks/today") return answer({ timezone: "America/Chicago", local_date: "2026-11-28", groups: {} });
    if (path.startsWith("/tasks?")) {
      const params = new URLSearchParams(path.split("?")[1]);
      if (params.get("barn_today") === "true") {
        return answer({ items: tasks.filter(({ scheduled_at }) => barnDay.start <= scheduled_at && scheduled_at < barnDay.end) });
      }
      const { start, end } = Object.fromEntries(params);
      return answer({ items: tasks.filter(({ scheduled_at }) => start <= scheduled_at && scheduled_at <= end) });
    }
    if (path === "/tasks" || path === "/onboarding/steps" || path === "/onboarding/progress") return answer({ items: [], steps: [] });
    if (path === "/horses" || path === "/lessons") return answer([]);
    if (path === "/messages/unread-summary") return answer({ count: 0, latest: [], as_of: instant });
    return answer({});
  });

  render(<MemoryRouter initialEntries={["/dashboard/manager"]}>
    <Routes>
      <Route path="/dashboard/manager" element={<Dashboard />} />
      <Route path="/feed" element={<Feed />} />
    </Routes>
  </MemoryRouter>);
  const tile = await screen.findByTestId("tile-feed");
  expect(await within(tile).findByText("of 1 meals today")).toBeVisible();
  expect(within(tile).getByText("1")).toBeVisible();
  fireEvent.click(tile);
  expect(await screen.findByRole("heading", { name: "Today's Feeding" })).toBeVisible();

  await waitFor(() => expect(api.get.mock.calls.filter(([path]) => path.startsWith("/tasks?category=feed&"))).toHaveLength(1));
  const [request] = api.get.mock.calls.find(([path]) => path.startsWith("/tasks?category=feed&"));
  expect(Object.fromEntries(new URLSearchParams(request.split("?")[1]))).toEqual({ category: "feed", barn_today: "true" });
  expect(await screen.findByTestId("feed-row-saturday-evening")).toBeVisible();
  expect(screen.queryByTestId("feed-row-sunday-morning")).not.toBeInTheDocument();
  for (const method of ["post", "put", "patch", "delete"]) expect(api[method]).not.toHaveBeenCalled();
});
