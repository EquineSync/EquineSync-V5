import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard";
import { api } from "../lib/api";

let mockActor;
let mockBarn;
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => mockBarn },
  parseDate: (value) => new Date(value),
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({
  __esModule: true, default: () => null, walkthroughSeen: () => true,
}));
jest.mock("../components/FacilityReadinessPanel", () => () => null);
jest.mock("../components/dashboard/SetupConciergeCard", () => () => null);

const START = "2026-10-21T12:00:00.000Z";
const LATER = "2026-10-21T12:05:00.000Z";
const summary = { total_horses: 2 };
const visit = (id, extra = {}) => ({
  id, title: `Synthetic ${id}`, category: "vet", status: "pending",
  scheduled_at: "2026-10-22T12:00:00.000Z", ...extra,
});
const response = (items) => ({ data: { items } });
const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const shell = () => <MemoryRouter><Dashboard /></MemoryRouter>;
const settle = async () => { await act(async () => {}); };
const care = () => within(screen.getByTestId("upcoming-care-card"));
const checkedAt = () => screen.getByTestId("upcoming-care-card").querySelector("time")?.dateTime;
const refresh = async () => {
  fireEvent.click(screen.getByTestId("dashboard-last-synced"));
  await settle();
};
let readTasks;
let readSummary;

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
  jest.setSystemTime(new Date(START));
  mockBarn = "synthetic-barn-a";
  mockActor = { id: "synthetic-manager", role: "barn_manager", barn_id: mockBarn };
  readTasks = () => Promise.resolve(response([visit("visit-a")]));
  readSummary = () => Promise.resolve({ data: summary });
  api.get.mockImplementation((path) => {
    if (path === "/tasks") return readTasks();
    if (path === "/dashboard/summary") return readSummary();
    if (path === "/onboarding/steps") return Promise.resolve({ data: { steps: [] } });
    if (path === "/onboarding/progress" || path === "/subscriptions/me") return Promise.resolve({ data: {} });
    throw new Error(`Unexpected GET ${path}`);
  });
});
afterEach(() => {
  for (const method of ["post", "put", "patch", "delete"]) expect(api[method]).not.toHaveBeenCalled();
  jest.useRealTimers();
});

test("initial care failure is unavailable, with a bounded GET-only retry that restores visits", async () => {
  readTasks = () => Promise.reject(new Error("Synthetic unavailable"));
  render(shell());
  await settle();
  expect(care().getByText(/Upcoming visits unavailable/)).toBeInTheDocument();
  expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
  expect(checkedAt()).toBeUndefined();
  expect(screen.getByTestId("dashboard-last-synced")).toHaveTextContent("Overview · Updated just now");

  api.get.mockClear();
  const retry = deferred();
  readTasks = () => retry.promise;
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  expect(care().getByRole("button", { name: "Retrying upcoming visits…" })).toBeDisabled();
  expect(care().getByRole("status")).toHaveTextContent("Checking upcoming visits");
  expect(api.get.mock.calls).toEqual([["/tasks", {
    _expectedUser: "synthetic-manager", _expectedBarn: "synthetic-barn-a",
    params: { start: START, end: "2026-10-28T12:00:00.000Z", limit: 200 },
  }]]);
  jest.setSystemTime(new Date(LATER));
  await act(async () => retry.resolve(response([visit("recovered")])));
  expect(care().getByText("Synthetic recovered")).toBeInTheDocument();
  expect(care().queryByRole("button")).not.toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("failed refresh retains prior visits and their successful-read time throughout loading and failure", async () => {
  render(shell());
  await settle();
  expect(checkedAt()).toBe(START);
  const pending = deferred();
  readTasks = () => pending.promise;
  jest.setSystemTime(new Date(LATER));
  await refresh();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(care().getByRole("status")).toHaveTextContent("Showing last successful visit data while checking");
  expect(checkedAt()).toBe(START);
  await act(async () => pending.reject(new Error("Synthetic failed refresh")));
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(care().getByRole("status")).toHaveTextContent("may be out of date");
  expect(checkedAt()).toBe(START);
  expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
});

test("a previous empty success cannot masquerade as current empty while checking or after failure", async () => {
  readTasks = () => Promise.resolve(response([]));
  render(shell());
  await settle();
  expect(care().getByText(/quiet stretch/)).toBeInTheDocument();
  const pending = deferred();
  readTasks = () => pending.promise;
  await refresh();
  expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
  await act(async () => pending.reject(new Error("Synthetic failed refresh")));
  expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
  expect(checkedAt()).toBe(START);
});

test("successful empty retry removes retained visits and clears the unavailable state", async () => {
  render(shell());
  await settle();
  readTasks = () => Promise.reject(new Error("Synthetic failed refresh"));
  await refresh();
  readTasks = () => Promise.resolve(response([]));
  jest.setSystemTime(new Date(LATER));
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  await settle();
  expect(care().getByText(/quiet stretch/)).toBeInTheDocument();
  expect(care().queryByText("Synthetic visit-a")).not.toBeInTheDocument();
  expect(care().queryByText(/Couldn't refresh/)).not.toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
});

test.each([undefined, {}, { items: null }, { items: {} }, { items: [{}] }, { items: [null] }])(
  "malformed fulfilled care payload %p is unavailable, not an empty schedule", async (data) => {
    readTasks = () => Promise.resolve({ data });
    render(shell());
    await settle();
    expect(care().getByText(/Upcoming visits unavailable/)).toBeInTheDocument();
    expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
    expect(checkedAt()).toBeUndefined();
  },
);

test("a failed care retry stays bounded and leaves the last success time unchanged", async () => {
  render(shell());
  await settle();
  readTasks = () => Promise.reject(new Error("Synthetic failed read"));
  await refresh();
  api.get.mockClear();
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  await settle();
  await act(async () => jest.advanceTimersByTime(60000));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(care().getByRole("button", { name: "Retry upcoming visits" })).toBeEnabled();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(checkedAt()).toBe(START);
});

test("summary failure with care success preserves the overview time and advances only care freshness", async () => {
  render(shell());
  await settle();
  jest.setSystemTime(new Date(LATER));
  readSummary = () => Promise.reject(new Error("Synthetic overview failure"));
  readTasks = () => Promise.resolve(response([visit("new-care")]));
  await refresh();
  expect(screen.getByText(/Overview refresh failed/)).toBeInTheDocument();
  expect(screen.getByTestId("dashboard-last-synced")).toHaveTextContent("Overview · Updated 5m ago");
  expect(care().getByText("Synthetic new-care")).toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
});

test.each(["barn", "actor", "role"])("%s change hides old care immediately and fences its late response", async (dimension) => {
  const view = render(shell());
  await settle();
  const old = deferred();
  readTasks = () => old.promise;
  await refresh();
  const current = deferred();
  readTasks = () => current.promise;
  if (dimension === "barn") {
    mockBarn = "synthetic-barn-b";
    mockActor = { ...mockActor, barn_id: mockBarn };
  } else if (dimension === "actor") mockActor = { ...mockActor, id: "synthetic-new-manager" };
  else mockActor = { ...mockActor, role: "admin" };
  view.rerender(shell());
  expect(screen.queryByText("Synthetic visit-a")).not.toBeInTheDocument();
  expect(screen.queryByTestId("upcoming-care-card")).not.toBeInTheDocument();
  await act(async () => current.resolve(response([visit("current-context")])));
  const currentTime = checkedAt();
  await act(async () => old.resolve(response([visit("old-context")])));
  expect(care().getByText("Synthetic current-context")).toBeInTheDocument();
  expect(care().queryByText(/Synthetic (visit-a|old-context)/)).not.toBeInTheDocument();
  expect(checkedAt()).toBe(currentTime);
  expect(api.get.mock.calls.filter(([path]) => path === "/tasks").at(-1)[1]).toMatchObject({
    _expectedUser: mockActor.id, _expectedBarn: mockBarn,
  });
});

test.each(["resolve", "reject"])("older care retry %s cannot replace a newer successful full refresh", async (completion) => {
  readTasks = () => Promise.reject(new Error("Synthetic initial failure"));
  render(shell());
  await settle();
  const old = deferred();
  readTasks = () => old.promise;
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  jest.setSystemTime(new Date(LATER));
  readTasks = () => Promise.resolve(response([visit("newest")]));
  await refresh();
  expect(checkedAt()).toBe(LATER);
  await act(async () => old[completion](completion === "resolve"
    ? response([visit("older")]) : new Error("Synthetic old failure")));
  expect(care().getByText("Synthetic newest")).toBeInTheDocument();
  expect(care().queryByText("Synthetic older")).not.toBeInTheDocument();
  expect(care().queryByRole("button")).not.toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
});

test("old retry completion cannot settle a newer pending read", async () => {
  readTasks = () => Promise.reject(new Error("Synthetic initial failure"));
  render(shell());
  await settle();
  const old = deferred();
  readTasks = () => old.promise;
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  const current = deferred();
  readTasks = () => current.promise;
  await refresh();
  await act(async () => old.resolve(response([visit("older")])));
  expect(care().queryByText("Synthetic older")).not.toBeInTheDocument();
  expect(care().getByRole("button", { name: "Retrying upcoming visits…" })).toBeDisabled();
  await act(async () => current.resolve(response([visit("newest")])));
  expect(care().getByText("Synthetic newest")).toBeInTheDocument();
});

test("existing category and outcome filtering is preserved", async () => {
  readTasks = () => Promise.resolve(response([
    visit("vet"), visit("farrier", { category: "farrier" }), visit("rehab", { category: "rehab" }),
    visit("completed", { status: "completed" }), visit("skipped", { status: "skipped" }),
    visit("cancelled", { status: "cancelled" }), visit("feed", { category: "feed" }),
  ]));
  render(shell());
  await settle();
  expect(care().getAllByRole("listitem")).toHaveLength(3);
  for (const id of ["vet", "farrier", "rehab"]) expect(care().getByText(`Synthetic ${id}`)).toBeInTheDocument();
  for (const id of ["completed", "skipped", "cancelled", "feed"]) expect(care().queryByText(`Synthetic ${id}`)).not.toBeInTheDocument();
});


test("a slow care response cannot make the earlier overview read look freshly received", async () => {
  const pending = deferred();
  readTasks = () => pending.promise;
  render(shell());
  await settle();
  jest.setSystemTime(new Date(LATER));
  await act(async () => pending.resolve(response([visit("slow-care")])));
  expect(screen.getByTestId("dashboard-last-synced")).toHaveTextContent("Overview · Updated 5m ago");
  expect(checkedAt()).toBe(LATER);
});


test("malformed refresh records preserve the previous visit snapshot and freshness", async () => {
  render(shell());
  await settle();
  jest.setSystemTime(new Date(LATER));
  readTasks = () => Promise.resolve(response([{}]));
  await refresh();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(care().getByRole("status")).toHaveTextContent("may be out of date");
  expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
  expect(checkedAt()).toBe(START);
});
