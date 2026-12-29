import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ loading: false, user: { id: "synthetic", role: "trainer" } }) }));
jest.mock("./Sidebar", () => () => <aside>Sidebar</aside>);
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
// The in-app AI assistant reads whether the account may use it; these tests count the search's own reads.
jest.mock("./assistant", () => ({ AssistantProvider: ({ children }) => children, AssistantDock: () => null }));
jest.mock("./MissingAgesPrompt", () => () => null);
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), put: jest.fn(), delete: jest.fn() },
  // Explicit confirmed synthetic authority for this existing role/navigation fixture.
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
  activeBarn: { get: () => null },
}));
jest.mock("../lib/roleNavigation", () => ({ getRoleNavigation: () => [{ items: [{ label: "AI Assistant", to: "/ai-automation" }] }] }));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const open = () => render(<MemoryRouter initialEntries={["/dashboard/trainer"]}><AppShell /><Location /></MemoryRouter>);
const search = value => fireEvent.change(screen.getByTestId("global-search"), { target: { value } });
const tick = async (ms = 180) => { await act(async () => { jest.advanceTimersByTime(ms); }); };
const horse = (id, name) => ({ id, name });
// R004-2 (lead, 22 Nov 2026, RQ5): a trainer searches horses, the day's work and documents; /owners and /riders
// refuse a trainer, so neither is read. Each read's own empty shape.
const EMPTY = { "/horses": [], "/tasks/today": { groups: {} },
  "/feature-modules/health-documents": { records: [] }, "/feature-modules/forms-signatures": { records: [] } };
const empty = path => (path in EMPTY ? EMPTY[path] : []);
const routes = Object.keys(EMPTY);
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const realSetTimeout = window.setTimeout;
beforeEach(() => {
  jest.useFakeTimers("modern");
  jest.resetAllMocks();
  api.get.mockImplementation(path => Promise.resolve({ data: empty(path) }));
});
afterEach(() => {
  try {
    cleanup();
    jest.runAllTicks();
    expect(jest.getTimerCount()).toBe(0);
    for (const method of ["post", "patch", "put", "delete"]) expect(api[method]).not.toHaveBeenCalled();
  } finally {
    jest.useRealTimers();
    expect(window.setTimeout).toBe(realSetTimeout);
  }
});

test("A1-U01 old entity is removed immediately and Enter cannot select it for a new query", async () => {
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/horses" ? [horse("d", "Daisy"), horse("m", "Maple")] : empty(path) }));
  open(); search("Daisy"); await tick();
  expect(screen.getByRole("button", { name: /Daisy/ })).toBeInTheDocument();
  search("Maple");
  expect(screen.queryByRole("button", { name: /Daisy/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("global-search-loading")).toBeInTheDocument();
  fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Enter" });
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/trainer");
  await tick();
  fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Enter" });
  expect(screen.getByTestId("location")).toHaveTextContent("/horses/m");
  expect(screen.queryByTestId("global-search-results")).not.toBeInTheDocument();
});

test.each(["resolve", "reject"])("A1-U02 late old-query %s cannot replace new results or status", async outcome => {
  const old = deferred(); let batches = 0;
  api.get.mockImplementation(path => {
    if (path !== "/horses") return Promise.resolve({ data: empty(path) });
    return ++batches === 1 ? old.promise : Promise.resolve({ data: [horse("m", "Maple")] });
  });
  open(); search("Daisy"); await tick(); search("Maple"); await tick();
  await act(async () => { if (outcome === "resolve") old.resolve({ data: [horse("d", "Daisy")] }); else old.reject(new Error("old unavailable")); });
  expect(screen.getByRole("button", { name: /Maple/ })).toBeInTheDocument();
  expect(screen.queryByText("Daisy")).not.toBeInTheDocument();
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
});

test("A1-U03 repeated query uses the latest generation, not an earlier matching query", async () => {
  const old = deferred(); let batches = 0;
  api.get.mockImplementation(path => {
    if (path !== "/horses") return Promise.resolve({ data: empty(path) });
    batches += 1;
    return batches === 1 ? old.promise : Promise.resolve({ data: [horse("new", batches === 2 ? "Maple" : "Daisy current")] });
  });
  open(); search("Daisy"); await tick(); search("Maple"); await tick(); search("Daisy");
  await act(async () => { old.resolve({ data: [horse("old", "Daisy old")] }); });
  expect(screen.queryByRole("button", { name: /Daisy old|Maple/ })).not.toBeInTheDocument();
  await tick();
  fireEvent.click(screen.getByRole("button", { name: /Daisy current/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/horses/new");
});

test.each(["short", "escape", "unmount"])("A1-U03 %s cancels pending debounce without dispatch", async action => {
  const view = open(); search("Daisy"); await tick(179);
  if (action === "short") search("D");
  else if (action === "escape") fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Escape" });
  else view.unmount();
  await tick();
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByTestId("global-search-results")).not.toBeInTheDocument();
});

test.each(["short", "escape", "unmount"])("A1-U03 %s fences an already dispatched result", async action => {
  const pending = deferred(); api.get.mockReturnValue(pending.promise);
  const view = open(); search("Daisy"); await tick();
  if (action === "short") search("D");
  else if (action === "escape") fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Escape" });
  else view.unmount();
  await act(async () => { pending.resolve({ data: [horse("old", "Daisy old")] }); });
  expect(screen.queryByTestId("global-search-results")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(routes.length);
});

test.each([null, {}, undefined, "", 0])("A1-U04 malformed collection %p is unavailable, never true empty", async data => {
  api.get.mockResolvedValue({ data });
  open(); search("zzzz"); await tick();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
});

test("A1-U05 every read answering validly empty shows true no-matches after settlement", async () => {
  open(); search("zzzz");
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
  await tick();
  expect(screen.getByTestId("global-search-empty")).toHaveTextContent("No matches");
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
});

test.each(["malformed", "rejected"])("A1-U06 %s source keeps a successful entity usable with a failure notice", async outcome => {
  api.get.mockImplementation(path => path === "/horses" ? Promise.resolve({ data: [horse("d", "Daisy")] })
    : outcome === "malformed" ? Promise.resolve({ data: {} }) : Promise.reject(new Error("Unavailable")));
  open(); search("Daisy"); await tick();
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Daisy/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/horses/d");
});

test.each(["loading", "failure"])("A1-U07 current authorized page stays selectable during entity %s", async state => {
  api.get.mockRejectedValue(new Error("Unavailable"));
  open(); search("AI");
  if (state === "failure") { await tick(); expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument(); }
  fireEvent.keyDown(screen.getByTestId("global-search"), { key: "Enter" });
  expect(screen.getByTestId("location")).toHaveTextContent("/ai-automation");
});

test("A1-U08 debounce is exactly 180ms and sends only the role's own one-argument GETs", async () => {
  open(); search("zz"); await tick(179);
  expect(api.get).not.toHaveBeenCalled();
  await tick(1);
  expect(api.get.mock.calls).toEqual(routes.map(path => [path]));
  expect(screen.getByTestId("global-search-empty")).toBeInTheDocument();
});

test("A1-U09 whitespace/case normalization is preserved, with 3 horses at most (R004-2, RQ4)", async () => {
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/horses" ? Array.from({ length: 8 }, (_, i) => horse(String(i), `Daisy ${i}`)) : empty(path) }));
  open(); search("  DAISY  "); await tick();
  expect(screen.getAllByTestId("global-search-result-horse")).toHaveLength(3);
  expect(screen.getAllByTestId("global-search-result-horse")[0]).toHaveTextContent("Daisy 0");
});

test.each(["click", "Enter"])("A1-U10 input change followed immediately by %s cannot select the previous entity", async action => {
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/horses" ? [horse("d", "Daisy"), horse("m", "Maple")] : empty(path) }));
  open(); search("Daisy"); await tick();
  const previous = screen.getByRole("button", { name: /Daisy/ });
  const input = screen.getByTestId("global-search");
  act(() => {
    fireEvent.change(input, { target: { value: "Maple" } });
    if (action === "click") fireEvent.click(previous);
    else fireEvent.keyDown(input, { key: "Enter" });
  });
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/trainer");
  await tick();
  expect(screen.getByRole("button", { name: /Maple/ })).toBeInTheDocument();
});
