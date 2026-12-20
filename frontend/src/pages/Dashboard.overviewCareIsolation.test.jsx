import React from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Dashboard from "./Dashboard";
import { api, sessionIdentity } from "../lib/api";

let mockActor;
let mockBarn;
let mockSessionVersion;
let mockSessionIdentity;
let mockCredentialsCurrent;
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => mockBarn },
  sessionIdentity: {
    version: () => mockSessionVersion,
    get: () => mockSessionIdentity,
    credentialsCurrent: () => mockCredentialsCurrent,
  },
  parseDate: (value) => new Date(value),
}));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/useSubscriptionUsage", () => ({ useSubscriptionUsage: () => ({ usage: null }) }));
jest.mock("../components/FounderWalkthrough", () => ({
  __esModule: true, default: () => <div data-testid="summary-walkthrough" />, walkthroughSeen: () => true,
}));
jest.mock("../components/FacilityReadinessPanel", () => () => <div data-testid="summary-readiness" />);
// R003-3: the viewer's own day reads its own sources (its tests are in components/dashboard); this file is the overview.
jest.mock("../components/dashboard/TodayForYou", () => () => null);
jest.mock("../components/dashboard/SetupConciergeCard", () => () => <div data-testid="summary-setup" />);
jest.mock("../components/dashboard/EmptyBarnCard", () => () => <div data-testid="summary-empty-barn" />);
jest.mock("../components/OperationalProofPanel", () => () => <div data-testid="summary-proof" />);

const START = "2026-10-21T12:00:00.000Z";
const LATER = "2026-10-21T12:05:00.000Z";
const summary = { total_horses: 2 };
const visit = (id = "visit-a") => ({
  id, title: `Synthetic ${id}`, category: "vet", status: "pending",
  scheduled_at: "2026-10-22T12:00:00.000Z",
});
const visitDay = () => new Date(visit().scheduled_at).toLocaleDateString(undefined, {
  weekday: "short", month: "short", day: "numeric",
});
const response = (items) => ({ data: { items } });
const httpError = (status) => Object.assign(new Error("Synthetic HTTP failure"), { response: { status } });
const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const shell = () => <MemoryRouter><Dashboard /></MemoryRouter>;
const settle = async () => { await act(async () => {}); };
const care = () => within(screen.getByTestId("upcoming-care-card"));
const checkedAt = () => screen.queryByTestId("upcoming-care-card")?.querySelector("time")?.dateTime;
const fullRetry = async () => {
  fireEvent.click(screen.getByTestId("dashboard-summary-retry"));
  await settle();
};
const expectSummaryGated = () => {
  for (const id of ["dashboard-last-synced", "operations-card", "stat-horses", "stat-revenue",
    "tile-feed", "tile-meds", "summary-readiness", "summary-setup", "summary-empty-barn",
    "summary-proof", "summary-walkthrough", "walkthrough-launch"]) {
    expect(screen.queryByTestId(id)).not.toBeInTheDocument();
  }
  expect(screen.queryByText(/All on schedule/)).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Home" })).not.toBeInTheDocument();
};
const expectClosed = () => {
  expect({
    titles: screen.queryAllByText(/Synthetic /).map((node) => node.textContent),
    scheduledDates: screen.queryAllByText(visitDay()).map((node) => node.textContent),
    checkedAt: checkedAt(),
  }).toEqual({ titles: [], scheduledDates: [], checkedAt: undefined });
  expect(screen.queryByText(/quiet stretch/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("upcoming-care-card")).not.toBeInTheDocument();
};
let readTasks;
let readSummary;

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers("modern");
  jest.setSystemTime(new Date(START));
  mockBarn = "synthetic-barn-a";
  mockActor = { id: "synthetic-manager", role: "barn_manager", barn_id: mockBarn };
  mockSessionVersion = 1;
  mockSessionIdentity = { userId: mockActor.id, barnId: mockBarn };
  mockCredentialsCurrent = true;
  readTasks = () => Promise.resolve(response([visit()]));
  readSummary = () => Promise.reject(httpError(503));
  api.get.mockImplementation((path) => {
    if (path === "/tasks") return readTasks();
    if (path === "/dashboard/summary") return readSummary();
    if (path === "/onboarding/steps") return Promise.resolve({ data: { steps: [] } });
    if (path === "/onboarding/progress" || path === "/subscriptions/me") return Promise.resolve({ data: {} });
    throw new Error(`Unexpected GET ${path}`);
  });
});
afterEach(() => {
  try {
    cleanup();
    jest.runAllTicks();
    expect(jest.getTimerCount()).toBe(0);
    for (const method of ["post", "put", "patch", "delete"]) expect(api[method]).not.toHaveBeenCalled();
  } finally {
    jest.restoreAllMocks();
    jest.useRealTimers();
  }
});

test.each(["overview-first", "care-first"])("T01 baseline: initial overview503/care200 %s preserves independent care", async (order) => {
  const overview = deferred();
  const tasks = deferred();
  readSummary = () => overview.promise;
  readTasks = () => tasks.promise;
  render(shell());
  const rejectOverview = async () => act(async () => overview.reject(httpError(503)));
  const resolveCare = async () => act(async () => tasks.resolve(response([visit()])));
  if (order === "overview-first") await rejectOverview();
  else await resolveCare();
  expectClosed();
  if (order === "overview-first") await resolveCare();
  else await rejectOverview();
  expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(care().getByText(visitDay())).toBeInTheDocument();
  expect(checkedAt()).toBe(START);
  expectSummaryGated();
  expect(api.get.mock.calls.map(([path]) => path)).toEqual([
    "/dashboard/summary", "/onboarding/progress", "/onboarding/steps", "/tasks",
  ]);
});

test.each([408, 429, 500, 502, 503, 504])("T02 structured transient HTTP %s permits independent care", async (status) => {
  readSummary = () => Promise.reject(httpError(status));
  render(shell());
  await settle();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(checkedAt()).toBe(START);
  expectSummaryGated();
});

test.each(["ERR_NETWORK", "ECONNABORTED", "ETIMEDOUT"])("T02 structured Axios %s permits independent care", async (code) => {
  readSummary = () => Promise.reject(Object.assign(new Error("Synthetic transport"), {
    isAxiosError: true, code, request: {},
  }));
  render(shell());
  await settle();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(checkedAt()).toBe(START);
  expectSummaryGated();
});

test.each([
  ["bare network message", new Error("Network Error")],
  ["generic error", new Error("Synthetic failure")],
  ["null error", null], ["missing error", undefined],
  ["unclassified object", {}], ["string status", { response: { status: "503" } }],
  ["unrecognized status", httpError(418)],
  ["bare code", { code: "ERR_NETWORK" }],
  ["missing dispatch", { isAxiosError: true, code: "ETIMEDOUT" }],
  ["cancellation", { isAxiosError: true, code: "ERR_CANCELED", request: {} }],
  ["contradictory response", { isAxiosError: true, code: "ERR_NETWORK", request: {}, response: {} }],
])("T02 ambiguous %s stays closed across a later transient retry", async (_label, error) => {
  readSummary = () => Promise.reject(error);
  render(shell());
  await settle();
  expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
  expectClosed();
  readSummary = () => Promise.reject(httpError(503));
  await fullRetry();
  expectClosed();
  expectSummaryGated();
});

test("T03 only successful empty care is a quiet stretch", async () => {
  readTasks = () => Promise.resolve(response([]));
  render(shell());
  await settle();
  expect(care().getByText(/quiet stretch/)).toBeInTheDocument();
  expect(checkedAt()).toBe(START);
  expect(care().queryByRole("button")).not.toBeInTheDocument();
  expectSummaryGated();
});

test.each([undefined, {}, { items: null }, { items: [{}] }, { items: [null] }])(
  "T03 malformed care %p remains unavailable", async (data) => {
    readTasks = () => Promise.resolve({ data });
    render(shell());
    await settle();
    expect(care().getByText(/Upcoming visits unavailable/)).toBeInTheDocument();
    expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
    expect(checkedAt()).toBeUndefined();
    expectSummaryGated();
  },
);

test("T04 care-only retry performs one GET, disables while pending, then restores its own freshness", async () => {
  readTasks = () => Promise.reject(httpError(503));
  render(shell());
  await settle();
  expect(care().getByText(/Upcoming visits unavailable/)).toBeInTheDocument();
  expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
  expect(checkedAt()).toBeUndefined();
  const retry = deferred();
  readTasks = () => retry.promise;
  api.get.mockClear();
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  const button = care().getByRole("button", { name: "Retrying upcoming visits…" });
  expect(button).toBeDisabled();
  fireEvent.click(button);
  expect(care().getByRole("status")).toHaveTextContent("Checking upcoming visits");
  // FF-01-R003 (AC003): open care visits, however old, filtered by the server before its limit.
  expect(api.get.mock.calls).toEqual([["/tasks", {
    _expectedUser: mockActor.id, _expectedBarn: mockBarn,
    params: { categories: "vet,farrier,rehab", open_only: true, order: "urgency", end: "2026-10-28T12:00:00.000Z", limit: 200 },
  }]]);
  jest.setSystemTime(new Date(LATER));
  await act(async () => retry.resolve(response([visit("recovered")])));
  expect(care().getByText("Synthetic recovered")).toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
  expect(care().queryByRole("button")).not.toBeInTheDocument();
  await act(async () => jest.advanceTimersByTime(60000));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
  expectSummaryGated();
});

test("T05 full retry preserves stale care truth on transient failure then restores one ordinary care card", async () => {
  render(shell());
  await settle();
  readTasks = () => Promise.reject(httpError(503));
  jest.setSystemTime(new Date(LATER));
  api.get.mockClear();
  await fullRetry();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(care().getByRole("status")).toHaveTextContent("may be out of date");
  expect(checkedAt()).toBe(START);
  expect(api.get.mock.calls.map(([path]) => path)).toEqual([
    "/dashboard/summary", "/onboarding/progress", "/onboarding/steps", "/tasks",
  ]);
  expectSummaryGated();
  readSummary = () => Promise.resolve({ data: summary });
  readTasks = () => Promise.resolve(response([visit("recovered")]));
  await fullRetry();
  expect(screen.queryByTestId("dashboard-summary-error")).not.toBeInTheDocument();
  expect(screen.getAllByTestId("upcoming-care-card")).toHaveLength(1);
  expect(care().getByText("Synthetic recovered")).toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
  expect(screen.getByTestId("stat-horses")).toHaveTextContent("2");
  expect(screen.getByTestId("dashboard-last-synced")).toHaveTextContent("Overview · Updated just now");
});

const denials = [
  ...[401, 403, 404].map((status) => [`HTTP${status}`, httpError(status)]),
  ...[
    "The signed-in session changed in another tab. Reload to confirm your access.",
    "Confirm the current signed-in session before continuing.",
    "This request belongs to an earlier confirmed session.",
    "This saved work belongs to another session.",
    "The queued work belongs to another active barn.",
    "The response belongs to an earlier session or barn.",
    "The request belongs to an earlier session or barn.",
  ].map((message) => [message, new Error(message)]),
  ["sessionChanged with503", Object.assign(httpError(503), { sessionChanged: true })],
  ["context marker with503", Object.assign(httpError(503), { message: "The queued work belongs to another active barn." })],
];
test.each(denials.flatMap(([name, error]) => ["overview-first", "care-first"].map((order) => [name, order, error])))(
  "T06 overview denial %s %s stays closed through503/tasks200 and recovers only on authorized overview", async (_name, order, error) => {
    const overview = deferred();
    const tasks = deferred();
    readSummary = () => overview.promise;
    readTasks = () => tasks.promise;
    render(shell());
    const rejectOverview = async () => act(async () => overview.reject(error));
    const resolveCare = async () => act(async () => tasks.resolve(response([visit()])));
    if (order === "overview-first") { await rejectOverview(); await resolveCare(); }
    else { await resolveCare(); await rejectOverview(); }
    expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
    expectClosed();
    readSummary = () => Promise.reject(httpError(503));
    readTasks = () => Promise.resolve(response([visit("later-success")]));
    await fullRetry();
    expectClosed();
    expectSummaryGated();
    readSummary = () => Promise.resolve({ data: summary });
    readTasks = () => Promise.resolve(response([visit("authorized-recovery")]));
    await fullRetry();
    expect(care().getByText("Synthetic authorized-recovery")).toBeInTheDocument();
    expect(screen.getAllByTestId("upcoming-care-card")).toHaveLength(1);
    expect(screen.queryByText("Synthetic visit-a")).not.toBeInTheDocument();
  },
);

test.each(["credentials", "version", "identity", "workspace"])(
  "T07 care-first then %s change before overview503 exposes no title/date/freshness", async (change) => {
    const overview = deferred();
    readSummary = () => overview.promise;
    render(shell());
    await settle(); // care has already passed its original B1 authority check
    expectClosed();
    if (change === "credentials") mockCredentialsCurrent = false;
    if (change === "version") mockSessionVersion += 1;
    if (change === "identity") mockSessionIdentity = null;
    if (change === "workspace") mockBarn = "synthetic-barn-b";
    await act(async () => overview.reject(httpError(503)));
    expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
    expectClosed();
    expectSummaryGated();
  },
);

test.each(["identity", "actor", "workspace", "version", "credentials"])(
  "T07 invalid initial %s authority cannot qualify fallback", async (kind) => {
    if (kind === "identity") mockSessionIdentity = null;
    if (kind === "actor") mockSessionIdentity = { ...mockSessionIdentity, userId: "someone-else" };
    if (kind === "workspace") mockSessionIdentity = { ...mockSessionIdentity, barnId: null };
    if (kind === "workspace") mockBarn = null; // the React actor's barn is not confirmed authority
    if (kind === "version") mockSessionVersion = undefined;
    if (kind === "credentials") mockCredentialsCurrent = false;
    render(shell());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
    expectClosed();
  },
);

test.each(["get", "version", "credentialsCurrent"])("T07 care-first then missing authority interface %s stays closed", async (method) => {
  const original = sessionIdentity[method];
  const overview = deferred();
  readSummary = () => overview.promise;
  render(shell());
  await settle();
  try {
    sessionIdentity[method] = undefined;
    await act(async () => overview.reject(httpError(503)));
    expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
    expectClosed();
  } finally { sessionIdentity[method] = original; }
});

test("T07 entirely unavailable authority interface never opens fallback", async () => {
  const module = require("../lib/api");
  const original = module.sessionIdentity;
  try {
    module.sessionIdentity = undefined;
    render(shell());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("Overview unavailable");
    expectClosed();
  } finally { module.sessionIdentity = original; }
});

test("T07 confirmed individual workspace with null barn remains eligible", async () => {
  mockBarn = null;
  mockActor = { id: "synthetic-individual", role: "owner" };
  mockSessionIdentity = { userId: mockActor.id, barnId: null };
  render(shell());
  await settle();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  expect(checkedAt()).toBe(START);
  expect(api.get.mock.calls.find(([path]) => path === "/tasks")[1]).toMatchObject({
    _expectedUser: mockActor.id, _expectedBarn: null,
  });
  expectSummaryGated();
});

test("T07 render rechecks credentials after fallback was already visible", async () => {
  const view = render(shell());
  await settle();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  mockCredentialsCurrent = false;
  view.rerender(shell());
  expectClosed();
});

test("T07 same-actor revalidation needs a new qualifying overview attempt, even after a successful care-only retry", async () => {
  readTasks = () => Promise.reject(httpError(503));
  render(shell());
  await settle();
  expect(care().getByText(/Upcoming visits unavailable/)).toBeInTheDocument();
  mockSessionVersion += 1;
  readTasks = () => Promise.resolve(response([visit("new-session")]));
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  await settle();
  expectClosed();
  await fullRetry();
  expect(care().getByText("Synthetic new-session")).toBeInTheDocument();
  expectSummaryGated();
});

test("T07 newly confirmed authority can recover a denial only with a fresh overview attempt and fresh care", async () => {
  readSummary = () => Promise.reject(httpError(403));
  const view = render(shell());
  await settle();
  expectClosed();
  mockSessionVersion += 1;
  mockSessionIdentity = { ...mockSessionIdentity };
  view.rerender(shell());
  expectClosed();
  readSummary = () => Promise.reject(httpError(503));
  const currentCare = deferred();
  readTasks = () => currentCare.promise;
  await fullRetry();
  expectClosed();
  jest.setSystemTime(new Date(LATER));
  await act(async () => currentCare.resolve(response([visit("new-confirmation")])));
  expect(care().getByText("Synthetic new-confirmation")).toBeInTheDocument();
  expect(screen.queryByText("Synthetic visit-a")).not.toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
});

test("T07 invalid attempt authority cannot clear its denial by merely restoring credentials", async () => {
  mockCredentialsCurrent = false;
  readSummary = () => Promise.reject(httpError(403));
  render(shell());
  await settle();
  expectClosed();
  mockCredentialsCurrent = true; // no new confirmed session/version
  readSummary = () => Promise.reject(httpError(503));
  readTasks = () => Promise.resolve(response([visit("still-denied")]));
  await fullRetry();
  expectClosed();
  expectSummaryGated();
  readSummary = () => Promise.resolve({ data: summary });
  readTasks = () => Promise.resolve(response([visit("authorized-overview")]));
  await fullRetry();
  expect(care().getByText("Synthetic authorized-overview")).toBeInTheDocument();
  expect(screen.queryByText("Synthetic still-denied")).not.toBeInTheDocument();
});

test.each(["actor", "barn", "role", "platform_role"])("T07 %s remount fences old overview denial and care success", async (dimension) => {
  const oldOverview = deferred();
  const oldCare = deferred();
  readSummary = () => oldOverview.promise;
  readTasks = () => oldCare.promise;
  const view = render(shell());
  if (dimension === "actor") mockActor = { ...mockActor, id: "synthetic-new-manager" };
  if (dimension === "barn") {
    mockBarn = "synthetic-barn-b";
    mockActor = { ...mockActor, barn_id: mockBarn };
  }
  if (dimension === "role") mockActor = { ...mockActor, role: "admin" };
  if (dimension === "platform_role") mockActor = { ...mockActor, platform_role: "support" };
  mockSessionVersion += 1;
  mockSessionIdentity = { userId: mockActor.id, barnId: mockBarn };
  readSummary = () => Promise.reject(httpError(503));
  readTasks = () => Promise.resolve(response([visit("current-context")]));
  view.rerender(shell());
  expectClosed();
  await settle();
  expect(care().getByText("Synthetic current-context")).toBeInTheDocument();
  const currentTime = checkedAt();
  await act(async () => {
    oldOverview.reject(httpError(403));
    oldCare.resolve(response([visit("old-context")]));
  });
  expect(care().getByText("Synthetic current-context")).toBeInTheDocument();
  expect(screen.queryByText("Synthetic old-context")).not.toBeInTheDocument();
  expect(checkedAt()).toBe(currentTime);
});

test("T07 unmount fences pending overview and care without starting another request", async () => {
  const overview = deferred();
  const tasks = deferred();
  readSummary = () => overview.promise;
  readTasks = () => tasks.promise;
  const view = render(shell());
  view.unmount();
  await act(async () => {
    overview.reject(httpError(503));
    tasks.resolve(response([visit("unmounted")]));
  });
  expect(screen.queryByTestId("dashboard-page")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(4);
});

test.each([401, 403, 404])("T08 care%s discards retained data and later transient retry cannot restore it", async (status) => {
  render(shell());
  await settle();
  expect(care().getByText("Synthetic visit-a")).toBeInTheDocument();
  readTasks = () => Promise.reject(httpError(status));
  await fullRetry();
  expect(care().getByText(/Upcoming visits unavailable/)).toBeInTheDocument();
  expect(screen.queryByText("Synthetic visit-a")).not.toBeInTheDocument();
  expect(checkedAt()).toBeUndefined();
  readTasks = () => Promise.reject(httpError(503));
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  await settle();
  expect(screen.queryByText("Synthetic visit-a")).not.toBeInTheDocument();
  expect(checkedAt()).toBeUndefined();
  expect(care().queryByText(/quiet stretch/)).not.toBeInTheDocument();
  readTasks = () => Promise.resolve(response([visit("newly-authorized-care")]));
  jest.setSystemTime(new Date(LATER));
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  await settle();
  expect(care().getByText("Synthetic newly-authorized-care")).toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
  expectSummaryGated();
});

test.each(["success", "denial"])("T09 old care-only %s cannot replace newer full-refresh data", async (completion) => {
  readTasks = () => Promise.reject(httpError(503));
  render(shell());
  await settle();
  const old = deferred();
  readTasks = () => old.promise;
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  jest.setSystemTime(new Date(LATER));
  readTasks = () => Promise.resolve(response([visit("newest")]));
  await fullRetry();
  await act(async () => completion === "success" ? old.resolve(response([visit("older")])) : old.reject(httpError(403)));
  expect(care().getByText("Synthetic newest")).toBeInTheDocument();
  expect(screen.queryByText("Synthetic older")).not.toBeInTheDocument();
  expect(checkedAt()).toBe(LATER);
  expect(care().queryByRole("button")).not.toBeInTheDocument();
});

test.each(["denied", "pending"])("T09 old care success cannot reopen newer %s full attempt", async (state) => {
  readTasks = () => Promise.reject(httpError(503));
  render(shell());
  await settle();
  const old = deferred();
  readTasks = () => old.promise;
  fireEvent.click(care().getByRole("button", { name: "Retry upcoming visits" }));
  const newer = deferred();
  readTasks = () => newer.promise;
  readSummary = () => Promise.reject(httpError(403));
  await fullRetry();
  if (state === "denied") await act(async () => newer.resolve(response([visit("newer-denied")])));
  await act(async () => old.resolve(response([visit("older")])));
  expectClosed();
  if (state === "pending") {
    expect(screen.getByTestId("dashboard-summary-retry")).toBeDisabled();
    await act(async () => newer.resolve(response([visit("newer-denied")])));
    expectClosed();
  }
});

test.each(["old-denial", "new-denial", "new-success"])("T09 overlapping full attempts fence %s settlement", async (scenario) => {
  render(shell());
  await settle();
  const oldOverview = deferred();
  const oldCare = deferred();
  let summaries = 0;
  let tasks = 0;
  readSummary = () => ++summaries === 1 ? oldOverview.promise
    : scenario === "new-denial" ? Promise.reject(httpError(403))
      : scenario === "new-success" ? Promise.resolve({ data: summary }) : Promise.reject(httpError(503));
  readTasks = () => ++tasks === 1 ? oldCare.promise : Promise.resolve(response([visit("newest")]));
  const button = screen.getByTestId("dashboard-summary-retry");
  // Two events before React commits disabled model overlapping dispatches;
  // ordinary disabled-button retry behavior is asserted separately in T04.
  act(() => {
    button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
  await settle();
  expect(summaries).toBe(2);
  expect(tasks).toBe(2);
  if (scenario === "new-denial") expectClosed();
  else expect(care().getByText("Synthetic newest")).toBeInTheDocument();
  const currentTime = checkedAt();
  await act(async () => {
    if (scenario === "new-denial") oldOverview.resolve({ data: summary });
    else oldOverview.reject(httpError(403));
    oldCare.resolve(response([visit("older")]));
  });
  if (scenario === "new-denial") {
    expectClosed();
    readSummary = () => Promise.reject(httpError(503));
    readTasks = () => Promise.resolve(response([visit("still-denied")]));
    await fullRetry();
    expectClosed();
  } else {
    expect(care().getByText("Synthetic newest")).toBeInTheDocument();
    expect(screen.queryByText("Synthetic older")).not.toBeInTheDocument();
    expect(checkedAt()).toBe(currentTime);
    if (scenario === "new-success") expect(screen.getByTestId("stat-horses")).toHaveTextContent("2");
    else expectSummaryGated();
  }
});
