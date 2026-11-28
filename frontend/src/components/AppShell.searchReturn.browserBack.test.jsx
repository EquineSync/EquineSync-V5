// FF-01-R004 / FF-01-AC004 (#1727) through a Back delivered the way a browser delivers it.
// A browser calls one popstate listener, runs the microtasks that listener queued, and only then calls the next
// (the script stack is empty between the listeners of an event the browser itself fires), with window.event still
// the popstate. React Router's listener was added first and starts the route change as a transition; React renders
// a popstate transition, and runs its effects, at once in that microtask. So the shell is shown the returned
// history entry under the session confirmed before the Back, and only then does AuthContext's listener clear the
// person and take the shell away until /auth/me answers. jsdom calls every listener in one go, so the real-Back
// file never sees that order: there the shell is already gone when the route changes. Here the test hands the
// popstate over the browser's way.
// Real: AuthProvider, BrowserRouter, AppShell and its search, the api client's session identity and tokens.
// Stand-ins: the popstate delivery, the network (api.get), the shell's side panels, and native and analytics hooks.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn(), enqueue: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));
jest.mock("./Sidebar", () => () => <aside>Sidebar</aside>);
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("./MissingAgesPrompt", () => () => null);
jest.mock("./RiderBirthdatePrompt", () => () => null);
jest.mock("./ConnectionBanner", () => () => null);
jest.mock("../lib/roleNavigation", () => ({ getRoleNavigation: () => [{ items: [] }] }));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ ...jest.requireActual("../lib/nativeShell"), isNativeShell: () => false, nativePlatform: () => "web" }));
jest.setTimeout(20000);

// Every popstate listener the app adds is held here, in the order it was added, and jsdom is given none of them.
// This is in place before the app's modules load (they are required below, not imported), so none is missed.
const popstateListeners = [];
const nativeAdd = window.addEventListener;
const nativeRemove = window.removeEventListener;
const captures = (options) => options === true || Boolean(options && options.capture);
window.addEventListener = function addEventListener(type, listener, options) {
  if (type !== "popstate") return nativeAdd.call(this, type, listener, options);
  if (!popstateListeners.some((held) => held.listener === listener && held.capture === captures(options))) {
    popstateListeners.push({ listener, capture: captures(options) });
  }
  return undefined;
};
window.removeEventListener = function removeEventListener(type, listener, options) {
  if (type !== "popstate") return nativeRemove.call(this, type, listener, options);
  const at = popstateListeners.findIndex((held) => held.listener === listener && held.capture === captures(options));
  if (at >= 0) popstateListeners.splice(at, 1);
  return undefined;
};

const { BrowserRouter, Route, Routes, useNavigate } = require("react-router-dom");
const { AuthProvider, useAuth } = require("../context/AuthContext");
const { activeBarn, api, sessionIdentity, tokens } = require("../lib/api");
const AppShell = require("./AppShell").default;
// The listeners added as the app's modules loaded, before any router or provider was on the page.
const addedAsTheAppLoaded = popstateListeners.length;

// Everything queued as a microtask runs, and no timer or scheduler task does: Node runs a nextTick callback
// queued from a microtask only once the microtask queue is empty.
const microtaskCheckpoint = async () => {
  await Promise.resolve();
  await new Promise((done) => process.nextTick(done));
};

// One popstate as a browser delivers it: capture listeners first, a microtask checkpoint after each listener, and
// window.event the popstate throughout. React schedules as it does in the app (no act scope), as RTL's waitFor does.
async function deliverAsABrowser(event) {
  const ownEvent = Object.getOwnPropertyDescriptor(window, "event");
  const actEnvironment = globalThis.IS_REACT_ACT_ENVIRONMENT;
  Object.defineProperty(window, "event", { configurable: true, get: () => event });
  globalThis.IS_REACT_ACT_ENVIRONMENT = false;
  try {
    const order = [...popstateListeners.filter((held) => held.capture), ...popstateListeners.filter((held) => !held.capture)];
    for (const held of order) {
      if (!popstateListeners.includes(held)) continue;
      held.listener.call(window, event);
      await microtaskCheckpoint();
    }
  } finally {
    globalThis.IS_REACT_ACT_ENVIRONMENT = actEnvironment;
    if (ownEvent) Object.defineProperty(window, "event", ownEvent); else delete window.event;
  }
}

// The staging walk: a barn manager with one barn and no stored active-barn value, on /today.
const barn = { barn_id: "barn-synthetic", name: "Synthetic Test Barn", role: "barn_manager", home: true, active: true };
const manager = { id: "manager", full_name: "Synthetic Barn Manager", role: "barn_manager", barn_id: "barn-synthetic",
  barn_name: "Synthetic Test Barn", barns: [barn] };
let me;
// What was put on screen, in order: a page, or the "Loading…" of a session being confirmed.
let shown;
function Gate() {
  // The app's Protected: nothing private renders while the session is being confirmed.
  const { user, loading } = useAuth();
  if (loading) { shown.push("Loading…"); return <p>Loading…</p>; }
  if (!user) return <p>Sign in</p>;
  return <AppShell />;
}
function Page({ name, children }) {
  shown.push(name);
  return <><p>{name}</p>{children}</>;
}
function HorsePage() {
  const navigate = useNavigate();
  return <Page name="Horse page"><button type="button" onClick={() => navigate("/owners")}>Open owners</button></Page>;
}
const view = () => render(<BrowserRouter><AuthProvider><Routes><Route element={<Gate />}>
  <Route path="/today" element={<Page name="Today page" />} />
  <Route path="/horses/:id" element={<HorsePage />} />
  <Route path="/owners" element={<Page name="Owners page" />} />
</Route></Routes></AuthProvider></BrowserRouter>);
const box = () => screen.getByTestId("global-search");

// Every source a barn manager searches answers, each with its real empty shape; only the horse matches.
const EMPTY_OBJECTS = { "/tasks/today": { groups: {} }, "/feature-modules/health-documents": { records: [] },
  "/feature-modules/forms-signatures": { records: [] }, "/document-signatures/requests": { requests: [] } };
const answerFor = (path) => {
  if (path === "/horses") return { data: [{ id: "h-care", name: "Care smoke horse" }] };
  return { data: path in EMPTY_OBJECTS ? EMPTY_OBJECTS[path] : [] };
};
// The network never answers inside the event that asked: /auth/me answers on a later task, or when released.
let answerMe;
beforeEach(() => {
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "access-manager", refresh_token: "refresh-manager" });
  window.history.replaceState(null, "", "/today");
  me = manager;
  shown = [];
  answerMe = () => new Promise((later) => setTimeout(later, 0));
  jest.spyOn(api, "get").mockImplementation(async (path) => {
    if (path !== "/auth/me") return answerFor(path);
    await answerMe();
    return { data: me };
  });
});
afterEach(() => { jest.restoreAllMocks(); document.documentElement.style.visibility = ""; tokens.clear(); sessionIdentity.set(null); });

const meCalls = () => api.get.mock.calls.filter(([path]) => path === "/auth/me").length;
const careSmoke = () => screen.findByRole("button", { name: /Care smoke horse\s*Horse record/ });
async function openCareSmoke() {
  view();
  expect(await screen.findByText("Today page")).toBeVisible();
  // As the walker saw: no active-barn value is stored.
  expect(activeBarn.get()).toBeNull();
  fireEvent.focus(box()); fireEvent.change(box(), { target: { value: "Care smoke" } });
  const result = await careSmoke();
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
  fireEvent.click(result);
  expect(await screen.findByText("Horse page")).toBeVisible();
  expect(box()).toHaveValue("");
}
// The Back itself. jsdom moves the history and fires its popstate on a timer; this listener is the only one on
// jsdom's own list, and hands the event to the browser's delivery.
async function deliverBack() {
  shown.length = 0;
  const event = await new Promise((heard) => {
    nativeAdd.call(window, "popstate", heard, { once: true });
    window.history.back();
  });
  await deliverAsABrowser(event);
}
// The browser's order, checked on every Back: the page comes back under the session from before the Back, and
// then the re-confirmation takes the shell away.
const expectShownThenTakenAway = (page) => {
  const order = shown.filter((name, at) => name !== shown[at - 1]);
  expect(order.slice(0, 2)).toEqual([page, "Loading…"]);
};
async function browserBack(page = "Today page") {
  const before = meCalls();
  await deliverBack();
  expectShownThenTakenAway(page);
  await waitFor(() => expect(meCalls()).toBe(before + 1));
  expect(await screen.findByText(page)).toBeVisible();
}

test("AC004 through a browser's Back (#1727): the query and its results return once the session is confirmed again", async () => {
  await openCareSmoke();
  await browserBack();
  expect(window.location.pathname).toBe("/today");
  await waitFor(() => expect(box()).toHaveValue("Care smoke"));
  expect(box()).toHaveFocus();
  expect(await careSmoke()).toBeVisible();
  expect(api.get.mock.calls.filter(([path]) => path === "/horses")).toHaveLength(2);
  expect(activeBarn.get()).toBeNull();
});

test("AC004 through a browser's Back: the kept query hears the Back before the route changes, even if its listener was added after the router's", async () => {
  await openCareSmoke();
  // As if the shell's code had loaded after the router was already listening.
  popstateListeners.push(...popstateListeners.splice(0, addedAsTheAppLoaded));
  await browserBack();
  await waitFor(() => expect(box()).toHaveValue("Care smoke"));
});

test("a browser's Back to another history entry finds the search empty and does not use the query up", async () => {
  await openCareSmoke();
  fireEvent.click(screen.getByRole("button", { name: "Open owners" }));
  expect(await screen.findByText("Owners page")).toBeVisible();
  await browserBack("Horse page");
  expect(box()).toHaveValue("");
  expect(screen.queryByTestId("global-search-results")).not.toBeInTheDocument();
  await browserBack("Today page");
  await waitFor(() => expect(box()).toHaveValue("Care smoke"));
});

test("A2 through a browser's Back: if the confirmed session is now another person, the search is empty", async () => {
  await openCareSmoke();
  // Another person signs in on these credentials (another tab) before the return.
  me = { ...manager, id: "riley", full_name: "Riley Fox" };
  await browserBack();
  expect(sessionIdentity.get()?.userId).toBe("riley");
  expect(box()).toHaveValue("");
  expect(screen.queryByTestId("global-search-results")).not.toBeInTheDocument();
});

test("A2 through a browser's Back: the same person now homed in another barn gets an empty search", async () => {
  await openCareSmoke();
  me = { ...manager, barn_id: "barn-other", barn_name: "Other Barn", barns: [{ ...barn, barn_id: "barn-other", name: "Other Barn" }] };
  await browserBack();
  expect(sessionIdentity.get()?.barnId).toBe("barn-other");
  expect(box()).toHaveValue("");
});

test("A2 through a browser's Back: a different active barn chosen before the return gets an empty search", async () => {
  await openCareSmoke();
  act(() => activeBarn.set("barn-other"));
  await browserBack();
  expect(box()).toHaveValue("");
});

test("A2 through a browser's Back: a barn chosen while the session is being re-confirmed (shell down) still empties the search", async () => {
  await openCareSmoke();
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  answerMe = () => held;
  await deliverBack();
  expectShownThenTakenAway("Today page");
  expect(await screen.findByText("Loading…")).toBeVisible();
  // Another tab switches barn while this one is re-confirming. The shell was shown this page before the
  // re-confirmation and is down now: the kept query's own watch has to see the change.
  act(() => {
    activeBarn.set("barn-other");
    window.dispatchEvent(new StorageEvent("storage", { key: "equine_active_barn", newValue: "barn-other" }));
  });
  await act(async () => { release(); });
  expect(await screen.findByText("Today page")).toBeVisible();
  expect(box()).toHaveValue("");
});
