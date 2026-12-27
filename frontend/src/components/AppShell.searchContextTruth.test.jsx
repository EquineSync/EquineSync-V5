import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { activeBarn, api, sessionIdentity, subscribeAuthorityChanges, tokens } from "../lib/api";
import AppShell from "./AppShell";

let mockAuth, mockSubscriptions, mockBeforeSubscribe;
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../lib/api", () => {
  const real = jest.requireActual("../lib/api");
  return {
    ...real,
    api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
    subscribeAuthorityChanges: jest.fn(),
  };
});
jest.mock("../lib/recoveryLifecycle", () => ({ sealRecovery: jest.fn(), requestRecoveryLeave: jest.fn(), registerRecoveryLifecycle: jest.fn() }));
jest.mock("./Sidebar", () => () => <aside>Sidebar</aside>);
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
// The in-app AI assistant reads whether the account may use it; these tests count the search's own reads.
jest.mock("./assistant", () => ({ AssistantProvider: ({ children }) => children, AssistantDock: () => null }));
jest.mock("./MissingAgesPrompt", () => () => null);
jest.mock("../lib/roleNavigation", () => ({ getRoleNavigation: user => [{ items: user?.role === "trainer" ? [{ label: "AI Assistant", to: "/ai-automation" }] : [] }] }));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const actor = (id = "actor-a", barn_id = "barn-a") => ({ id, barn_id, role: "trainer" });
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const shell = () => <MemoryRouter initialEntries={["/dashboard/trainer"]}><AppShell /><Location /></MemoryRouter>;
const tick = async (ms = 180) => { await act(async () => { jest.advanceTimersByTime(ms); }); };
const query = (text = "Daisy") => fireEvent.change(screen.getByTestId("global-search"), { target: { value: text } });
const row = () => screen.queryByRole("button", { name: /Daisy/ });
const result = title => ({ data: [{ id: title, name: title }] });
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
// R004-2 (lead, 22 Nov 2026, RQ5): a trainer reads horses, the day's work and documents (never /owners or /riders,
// whose pages refuse a trainer). Each read's own empty shape.
const EMPTY = { "/horses": [], "/tasks/today": { groups: {} },
  "/feature-modules/health-documents": { records: [] }, "/feature-modules/forms-signatures": { records: [] } };
const empty = path => (path in EMPTY ? EMPTY[path] : []);
const READS = Object.keys(EMPTY).length;
const populate = title => api.get.mockImplementation(path => Promise.resolve(path === "/horses" ? result(title) : { data: empty(path) }));
const realTimeout = window.setTimeout;

beforeEach(() => {
  jest.useFakeTimers("modern");
  jest.clearAllMocks();
  mockSubscriptions = [];
  mockBeforeSubscribe = null;
  // CRA resets mock implementations before each test; retain the real producer lifecycle.
  subscribeAuthorityChanges.mockImplementation(listener => {
    const before = mockBeforeSubscribe;
    mockBeforeSubscribe = null;
    before?.();
    const unsubscribe = jest.fn(jest.requireActual("../lib/api").subscribeAuthorityChanges(listener));
    mockSubscriptions.push(unsubscribe);
    return unsubscribe;
  });
  localStorage.clear();
  tokens.set({ token: "synthetic-access", refresh_token: "synthetic-refresh" });
  mockAuth = { user: actor(), loading: false };
  sessionIdentity.set(mockAuth.user);
  populate("Daisy old");
});
afterEach(() => {
  try {
    cleanup();
    for (const unsubscribe of mockSubscriptions) expect(unsubscribe).toHaveBeenCalledTimes(1);
    jest.runAllTicks();
    expect(jest.getTimerCount()).toBe(0);
    for (const verb of ["post", "put", "patch", "delete"]) expect(api[verb]).not.toHaveBeenCalled();
  } finally {
    jest.restoreAllMocks();
    jest.useRealTimers();
    expect(window.setTimeout).toBe(realTimeout);
    localStorage.clear();
    sessionIdentity.set(null);
  }
});
async function settled() { const view = render(shell()); query(); await tick(); expect(row()).toHaveTextContent("Daisy old"); return view; }

test("A2-U01 silent identity clearing removes settled rows before the mutator returns to its caller", async () => {
  await settled();
  let visibleAtReturn;
  act(() => { sessionIdentity.set(null); visibleAtReturn = Boolean(row()); });
  expect(visibleAtReturn).toBe(false);
  expect(screen.getByTestId("global-search")).toHaveValue("Daisy");
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  await tick();
  expect(api.get).toHaveBeenCalledTimes(READS);
});

test("A2-U02 token clear hides settled rows even when identity version and credential comparison stay equal", async () => {
  await settled();
  const identity = sessionIdentity.get(), version = sessionIdentity.version();
  let visibleAtReturn;
  act(() => { tokens.clear(); visibleAtReturn = Boolean(row()); });
  expect(sessionIdentity.get()).toBe(identity);
  expect(sessionIdentity.version()).toBe(version);
  expect(sessionIdentity.credentialsCurrent()).toBe(true);
  expect(visibleAtReturn).toBe(false);
  await tick();
  expect(api.get).toHaveBeenCalledTimes(READS);
});

test.each(["selected barn", "confirmed home barn", "actor", "confirmation version", "validation", "invalidation"])("A2-U03 %s change invalidates settled rows for unchanged query", async kind => {
  const view = await settled();
  let visibleAtReturn;
  act(() => {
    if (kind === "selected barn") activeBarn.set("barn-b");
    if (kind === "confirmed home barn") sessionIdentity.set(actor("actor-a", "barn-b"));
    if (kind === "actor") sessionIdentity.set(actor("actor-b"));
    if (kind === "confirmation version") sessionIdentity.set(actor());
    if (kind === "validation") sessionIdentity.beginValidation();
    if (kind === "invalidation") sessionIdentity.invalidate(false);
    visibleAtReturn = Boolean(row());
  });
  expect(visibleAtReturn).toBe(false);
  populate("Daisy current");
  if (["actor", "confirmed home barn"].includes(kind)) {
    mockAuth = { user: actor(kind === "actor" ? "actor-b" : "actor-a", kind === "confirmed home barn" ? "barn-b" : "barn-a"), loading: false };
    view.rerender(shell());
  }
  await tick();
  if (["validation", "invalidation"].includes(kind)) {
    expect(row()).not.toBeInTheDocument();
    expect(api.get).toHaveBeenCalledTimes(READS);
  } else {
    expect(row()).toHaveTextContent("Daisy current");
    expect(api.get).toHaveBeenCalledTimes(2 * READS);
  }
});

test("A2-U04 ordinary token rotation and redundant signals preserve rows without another request", async () => {
  await settled(); const before = row();
  act(() => {
    tokens.set({ token: "synthetic-rotated", refresh_token: "synthetic-rotated-refresh" });
    tokens.set({}); activeBarn.clear();
  });
  expect(row()).toBe(before);
  await tick(); expect(api.get).toHaveBeenCalledTimes(READS);
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
  expect(screen.getByTestId("global-search-results").outerHTML).not.toContain("synthetic-rotated");
});

test("A2-U05 a context change at179ms cancels the old dispatch and gives the new context its own180ms", async () => {
  render(shell()); query(); await tick(179);
  act(() => activeBarn.set("barn-b"));
  await tick(1); expect(api.get).not.toHaveBeenCalled();
  await tick(178); expect(api.get).not.toHaveBeenCalled();
  await tick(1); expect(api.get.mock.calls).toEqual(Object.keys(EMPTY).map(path => [path]));
});

test.each(["resolve", "reject"])("A2-U06 late old-context %s cannot install rows or error in the new context", async outcome => {
  const old = deferred();
  api.get.mockReturnValue(old.promise);
  render(shell()); query(); await tick();
  populate("Daisy current"); act(() => activeBarn.set("barn-b")); await tick();
  await act(async () => { if (outcome === "resolve") old.resolve(result("Daisy old")); else old.reject(new Error("old denied")); });
  expect(row()).toHaveTextContent("Daisy current");
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
});

test("A2-U07 selected-barn A-to-B-to-A cannot revive old settled results", async () => {
  await settled(); const version = sessionIdentity.version();
  act(() => { activeBarn.set("barn-b"); activeBarn.clear(); });
  expect(sessionIdentity.version()).toBe(version);
  expect(row()).not.toBeInTheDocument();
  populate("Daisy fresh A"); await tick();
  expect(row()).toHaveTextContent("Daisy fresh A");
});

test.each(["click", "Enter"])("A2-U08 activation %s rechecks getters even before a missing cross-document signal", async action => {
  await settled();
  localStorage.removeItem("equine_token");
  if (action === "click") fireEvent.click(row());
  else fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Enter" });
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/trainer");
  expect(row()).not.toBeInTheDocument();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
});

test.each(["dispatch", "settlement"])("A2-U09 %s rechecks public getters without relying solely on notifications", async stage => {
  const pending = deferred(); api.get.mockReturnValue(pending.promise);
  render(shell()); query();
  if (stage === "settlement") await tick();
  localStorage.removeItem("equine_token");
  if (stage === "dispatch") { await tick(); expect(api.get).not.toHaveBeenCalled(); }
  else { await act(async () => pending.resolve(result("Daisy forbidden"))); expect(row()).not.toBeInTheDocument(); }
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("global-search-loading")).not.toBeInTheDocument();
});

test.each(["loading", "missing identity", "missing token", "different actor", "credentials mismatch", "getter throws"])("A2-U10 %s fails closed without requesting entities or claiming empty", async kind => {
  if (kind === "loading") mockAuth.loading = true;
  if (kind === "missing identity") sessionIdentity.set(null);
  if (kind === "missing token") tokens.clear();
  if (kind === "different actor") sessionIdentity.set(actor("someone-else"));
  if (kind === "credentials mismatch") localStorage.setItem("equine_token", "unconfirmed");
  if (kind === "getter throws") jest.spyOn(tokens, "getAccess").mockImplementation(() => { throw new Error("storage unavailable"); });
  render(shell()); query("AI"); await tick();
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /AI Assistant/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/ai-automation");
});

test("A2-U11 same actor React authorization change clears prior rows without trusting object reference", async () => {
  const view = await settled();
  // R004-2: a role that still searches horses (a rider no longer does: /horses/:id refuses a rider).
  mockAuth.user.role = "groom";
  view.rerender(shell());
  expect(row()).not.toBeInTheDocument();
  populate("Daisy renewed"); await tick(); expect(row()).toHaveTextContent("Daisy renewed");
});

test("A2-U12 transition between render and subscription is detected after registration", async () => {
  mockBeforeSubscribe = () => tokens.clear();
  render(shell()); query(); await tick();
  expect(row()).not.toBeInTheDocument(); expect(api.get).not.toHaveBeenCalled();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
});

test("A2-U13 unmount unsubscribes and old pending work cannot affect a remounted shell", async () => {
  const old = deferred(); api.get.mockReturnValue(old.promise);
  const view = render(shell()); query(); await tick(); view.unmount();
  expect(mockSubscriptions[0]).toHaveBeenCalledTimes(1);
  act(() => sessionIdentity.set(actor())); populate("Daisy remounted");
  render(shell()); query(); await tick();
  await act(async () => old.resolve(result("Daisy old")));
  expect(row()).toHaveTextContent("Daisy remounted");
  expect(subscribeAuthorityChanges).toHaveBeenCalledTimes(2);
});

test("A2-U14 nested transition before the consumer listener observes final authority, never the outer state", async () => {
  let nested = false;
  const unsubscribe = jest.requireActual("../lib/api").subscribeAuthorityChanges(() => {
    if (!nested && activeBarn.get() === "barn-b") { nested = true; tokens.clear(); }
  });
  try {
    await settled(); let visibleAtReturn;
    act(() => { activeBarn.set("barn-b"); visibleAtReturn = Boolean(row()); });
    expect(visibleAtReturn).toBe(false); await tick(); expect(api.get).toHaveBeenCalledTimes(READS);
    expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  } finally { unsubscribe(); }
});

test("A2-U15 nested transition after the consumer listener cannot restore the outer context", async () => {
  await settled(); let nested = false;
  const unsubscribe = jest.requireActual("../lib/api").subscribeAuthorityChanges(() => {
    if (!nested && activeBarn.get() === "barn-b") { nested = true; activeBarn.clear(); }
  });
  try {
    act(() => activeBarn.set("barn-b")); expect(row()).not.toBeInTheDocument();
    populate("Daisy final A"); await tick(); expect(row()).toHaveTextContent("Daisy final A");
  } finally { unsubscribe(); }
});

test("A2-U16 same-object role change updates page search authorization", () => {
  const view = render(shell()); query("AI");
  expect(screen.getByRole("button", { name: /AI Assistant/ })).toBeInTheDocument();
  mockAuth.user.role = "rider"; view.rerender(shell());
  expect(screen.queryByRole("button", { name: /AI Assistant/ })).not.toBeInTheDocument();
});

test("A2-U17 getter failure during notification hides prior data and can recover on confirmed observation", async () => {
  await settled();
  const access = jest.spyOn(tokens, "getAccess").mockImplementation(() => { throw new Error("storage unavailable"); });
  let visibleAtReturn;
  act(() => { activeBarn.clear(); visibleAtReturn = Boolean(row()); });
  expect(visibleAtReturn).toBe(false);
  access.mockRestore(); populate("Daisy recovered");
  act(() => activeBarn.clear()); await tick();
  expect(row()).toHaveTextContent("Daisy recovered");
});

test("A2-U18 a prior partial-failure status is cleared for the next context", async () => {
  api.get.mockImplementation(path => path === "/horses" ? Promise.resolve(result("Daisy old")) : Promise.reject(new Error("old unavailable")));
  render(shell()); query(); await tick();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  populate("Daisy current"); act(() => activeBarn.set("barn-b"));
  expect(row()).not.toBeInTheDocument();
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
  expect(screen.getByTestId("global-search-loading")).toBeInTheDocument();
  await tick(); expect(row()).toHaveTextContent("Daisy current");
});

test("A2-U19 StrictMode setup-cleanup-setup retains one working subscription and no timer leak", async () => {
  const view = render(<React.StrictMode>{shell()}</React.StrictMode>);
  query(); await tick(); expect(row()).toHaveTextContent("Daisy old");
  expect(api.get).toHaveBeenCalledTimes(READS);
  expect(mockSubscriptions).toHaveLength(2);
  expect(mockSubscriptions[0]).toHaveBeenCalledTimes(1);
  expect(mockSubscriptions[1]).not.toHaveBeenCalled();
  view.unmount();
  act(() => tokens.clear());
  expect(mockSubscriptions[1]).toHaveBeenCalledTimes(1);
});

test("A2-U20 a getter failure discovered by activation hides settled rows without a notification", async () => {
  await settled();
  jest.spyOn(tokens, "getAccess").mockImplementation(() => { throw new Error("storage unavailable"); });
  fireEvent.click(row());
  expect(row()).not.toBeInTheDocument();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/trainer");
});
