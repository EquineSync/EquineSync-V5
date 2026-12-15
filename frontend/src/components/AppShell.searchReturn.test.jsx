// FF-01-R004 / FF-01-AC004: "Same-name H-Cedar accessible and H-Oak denied; query Valencia. Search and open
// accessible result, then return. Only H-Cedar is returned; query remains Valencia; no Oak match/count; failed
// fetch says Could not search instead of No results."
// The query is kept for the return only while the same person, barn and session hold (A2); any change drops it.
// "Only H-Cedar is returned" is the server's: /horses lists the active barn only (test_4e_isolation_core.py,
// test_horses_list_isolation_both_directions). The client adds no record and shows no count; see the real-Back file too.
import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { activeBarn, api, sessionIdentity, subscribeAuthorityChanges, tokens } from "../lib/api";
import AppShell from "./AppShell";

let mockAuth, mockSubscriptions;
jest.mock("../context/AuthContext", () => ({ useAuth: () => mockAuth }));
jest.mock("../lib/api", () => {
  const real = jest.requireActual("../lib/api");
  return { ...real, api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() }, subscribeAuthorityChanges: jest.fn() };
});
jest.mock("../lib/recoveryLifecycle", () => ({ sealRecovery: jest.fn(), requestRecoveryLeave: jest.fn(), registerRecoveryLifecycle: jest.fn() }));
jest.mock("./Sidebar", () => () => <aside>Sidebar</aside>);
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("./MissingAgesPrompt", () => () => null);
jest.mock("../lib/roleNavigation", () => ({ getRoleNavigation: () => [{ items: [{ label: "Valencia Schedule", to: "/arena-schedule" }] }] }));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const cedarBarn = { barn_id: "barn-cedar", name: "Cedar Barn", role: "trainer", home: true, active: true };
const oakBarn = { barn_id: "barn-oak", name: "Oak Barn", role: "trainer" };
const morgan = (barns = [cedarBarn, oakBarn]) => ({ id: "morgan", barn_id: "barn-cedar", barn_name: "Cedar Barn", role: "trainer", barns });
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const Back = () => { const navigate = useNavigate(); return <>
  <button type="button" onClick={() => navigate(-1)}>Test back</button>
  <button type="button" onClick={() => navigate(1)}>Test forward</button>
</>; };
const view = () => render(<MemoryRouter initialEntries={["/dashboard/trainer"]}><AppShell /><Location /><Back /></MemoryRouter>);
const box = () => screen.getByTestId("global-search");
const type = (text) => { fireEvent.focus(box()); fireEvent.change(box(), { target: { value: text } }); };
const tick = async (ms = 180) => { await act(async () => { jest.advanceTimersByTime(ms); }); };
const back = () => fireEvent.click(screen.getByRole("button", { name: "Test back" }));
// The server's list for Morgan in Cedar.
const cedarHorses = (path) => Promise.resolve({ data: path === "/horses" ? [{ id: "h-cedar", name: "Valencia", breed: "Andalusian" }] : [] });

beforeEach(() => {
  jest.useFakeTimers("modern");
  jest.clearAllMocks();
  mockSubscriptions = [];
  subscribeAuthorityChanges.mockImplementation((listener) => {
    const unsubscribe = jest.fn(jest.requireActual("../lib/api").subscribeAuthorityChanges(listener));
    mockSubscriptions.push(unsubscribe);
    return unsubscribe;
  });
  localStorage.clear();
  tokens.set({ token: "synthetic-access", refresh_token: "synthetic-refresh" });
  mockAuth = { user: morgan(), loading: false };
  sessionIdentity.set(mockAuth.user);
  api.get.mockImplementation(cedarHorses);
});
afterEach(() => {
  try {
    cleanup();
    jest.runAllTicks();
    expect(jest.getTimerCount()).toBe(0);
    for (const verb of ["post", "put", "patch", "delete"]) expect(api[verb]).not.toHaveBeenCalled();
  } finally {
    jest.useRealTimers();
    localStorage.clear();
    sessionIdentity.set(null);
  }
});

async function openValencia() {
  view(); type("Valencia"); await tick();
  const results = screen.getByTestId("global-search-results");
  expect(screen.getAllByTestId("global-search-result-horse")).toHaveLength(1);
  // No total of any kind is shown.
  expect(results).not.toHaveTextContent(/\d+\s+(results?|matches|horses?)/i);
  fireEvent.click(screen.getByRole("button", { name: /Valencia\s*Andalusian/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/horses/h-cedar");
  expect(box()).toHaveValue("");
}

test("AC004: after opening the accessible result, returning keeps the query and shows the same results again", async () => {
  await openValencia();
  back();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/trainer");
  expect(box()).toHaveValue("Valencia");
  expect(box()).toHaveFocus();
  expect(screen.getByTestId("global-search-results")).toBeInTheDocument();
  await tick();
  expect(screen.getAllByTestId("global-search-result-horse")).toHaveLength(1);
  expect(api.get.mock.calls.filter(([path]) => path === "/horses")).toHaveLength(2);
});

test("AC004: the results name the barn they come from", async () => {
  view(); type("Valencia"); await tick();
  expect(screen.getByTestId("global-search-context")).toHaveTextContent("Searching in Cedar Barn");
});

test("AC004: when every record search fails, it says it could not search, never that there are no results", async () => {
  api.get.mockRejectedValue(new Error("unavailable"));
  view(); type("Zz"); await tick();
  // R004-2: the copy names what a trainer searches (horses, the day's work and documents).
  expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent("Could not search horses, work or documents. Try again.");
  expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();
  expect(screen.getByTestId("global-search-results")).not.toHaveTextContent(/No (matches|results)/);
});

test("AC004: when only some record searches fail, the found records stay and the message says some were not searched", async () => {
  api.get.mockImplementation((path) => (path === "/horses" ? cedarHorses(path) : Promise.reject(new Error("unavailable"))));
  view(); type("Valencia"); await tick();
  expect(screen.getAllByTestId("global-search-result-horse")).toHaveLength(1);
  expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent("Some records could not be searched. Try again for missing records.");
});

test("a page result keeps the query for the return too", async () => {
  view(); type("Valencia"); await tick();
  fireEvent.click(screen.getByRole("button", { name: /Valencia Schedule/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/arena-schedule");
  back();
  expect(box()).toHaveValue("Valencia");
});

test("A2: a barn change between opening and returning drops the kept query", async () => {
  await openValencia();
  act(() => activeBarn.set("barn-oak"));
  back();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/trainer");
  expect(box()).toHaveValue("");
  expect(screen.queryByTestId("global-search-results")).not.toBeInTheDocument();
});

test("A2: a barn change and back again before returning still drops the kept query", async () => {
  await openValencia();
  act(() => activeBarn.set("barn-oak"));
  act(() => activeBarn.set("barn-cedar"));
  back();
  expect(box()).toHaveValue("");
});

test("A2: a different person signed in before the return gets an empty search", async () => {
  const shown = view();
  type("Valencia"); await tick();
  fireEvent.click(screen.getByRole("button", { name: /Valencia\s*Andalusian/ }));
  const other = { id: "riley", barn_id: "barn-cedar", barn_name: "Cedar Barn", role: "trainer", barns: [cedarBarn] };
  act(() => { mockAuth = { user: other, loading: false }; sessionIdentity.set(other); });
  shown.rerender(<MemoryRouter initialEntries={["/dashboard/trainer"]}><AppShell /><Location /><Back /></MemoryRouter>);
  back();
  expect(box()).toHaveValue("");
});

test("A2: a signed-out session before the return gets an empty search", async () => {
  await openValencia();
  act(() => tokens.clear());
  back();
  expect(box()).toHaveValue("");
});

test("A2: signing out and back in as the same person before the return still gets an empty search", async () => {
  await openValencia();
  act(() => tokens.clear());
  act(() => { tokens.set({ token: "synthetic-access-2", refresh_token: "synthetic-refresh-2" }); sessionIdentity.set(mockAuth.user); });
  back();
  expect(box()).toHaveValue("");
});

test("the kept query comes back once: a later return to the same page finds the search empty", async () => {
  await openValencia();
  back();
  expect(box()).toHaveValue("Valencia");
  fireEvent.keyDown(box(), { key: "Escape" });
  expect(box()).toHaveValue("");
  fireEvent.click(screen.getByRole("button", { name: "Test forward" }));
  expect(screen.getByTestId("location")).toHaveTextContent("/horses/h-cedar");
  back();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/trainer");
  expect(box()).toHaveValue("");
});
