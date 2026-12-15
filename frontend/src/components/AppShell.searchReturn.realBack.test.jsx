// FF-01-R004 / FF-01-AC004 through a real Back. In the app every Back is a popstate: AuthContext clears the person
// and the shell unmounts ("Loading…") until /auth/me answers again. The kept query has to outlive that, and come
// back only if the confirmed session is still the same person in the same barn (A2).
// Real: AuthProvider, BrowserRouter, AppShell and its search, the api client's session identity and tokens.
// Stand-ins: the network (api.get), the shell's side panels, and native and analytics hooks.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { activeBarn, api, sessionIdentity, tokens } from "../lib/api";
import AppShell from "./AppShell";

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

const cedar = { barn_id: "barn-cedar", name: "Cedar Barn", role: "trainer", home: true, active: true };
const morgan = { id: "morgan", full_name: "Morgan Lee", role: "trainer", barn_id: "barn-cedar", barn_name: "Cedar Barn", barns: [cedar] };
let me;
function Gate() {
  // The app's Protected: nothing private renders while the session is being confirmed.
  const { user, loading } = useAuth();
  if (loading) return <p>Loading…</p>;
  if (!user) return <p>Sign in</p>;
  return <AppShell />;
}
const view = () => render(<BrowserRouter><AuthProvider><Routes><Route element={<Gate />}>
  <Route path="/dashboard/trainer" element={<p>Home page</p>} />
  <Route path="/horses/:id" element={<p>Horse page</p>} />
</Route></Routes></AuthProvider></BrowserRouter>);
const box = () => screen.getByTestId("global-search");

// R004-2: a trainer also searches the day's work and documents; those reads answer objects, each with its real empty
// shape, so the AC004 journey runs with every source answering.
const EMPTY_OBJECTS = { "/tasks/today": { groups: {} }, "/feature-modules/health-documents": { records: [] },
  "/feature-modules/forms-signatures": { records: [] } };
const emptyAnswer = (path) => ({ data: path in EMPTY_OBJECTS ? EMPTY_OBJECTS[path] : [] });
beforeEach(() => {
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "access-morgan", refresh_token: "refresh-morgan" });
  window.history.replaceState(null, "", "/dashboard/trainer");
  me = morgan;
  jest.spyOn(api, "get").mockImplementation(async (path) => {
    if (path === "/auth/me") return { data: me };
    if (path === "/horses") return { data: [{ id: "h-cedar", name: "Valencia", breed: "Andalusian" }] };
    return emptyAnswer(path);
  });
});
afterEach(() => { jest.restoreAllMocks(); document.documentElement.style.visibility = ""; tokens.clear(); sessionIdentity.set(null); });

const meCalls = () => api.get.mock.calls.filter(([path]) => path === "/auth/me").length;
async function openValencia() {
  view();
  expect(await screen.findByText("Home page")).toBeVisible();
  fireEvent.focus(box()); fireEvent.change(box(), { target: { value: "Valencia" } });
  const valencia = await screen.findByRole("button", { name: /Valencia\s*Andalusian/ });
  // Every source answered, so nothing reads as "could not be searched".
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
  fireEvent.click(valencia);
  expect(await screen.findByText("Horse page")).toBeVisible();
  expect(box()).toHaveValue("");
}
async function goBack() {
  const before = meCalls();
  act(() => { window.history.back(); });
  // The Back re-confirms the session: the shell goes away until /auth/me answers again.
  await waitFor(() => expect(meCalls()).toBe(before + 1));
  expect(await screen.findByText("Home page")).toBeVisible();
}

test("AC004 through a real Back: once the session is confirmed again, the query and its results return", async () => {
  await openValencia();
  await goBack();
  await waitFor(() => expect(box()).toHaveValue("Valencia"));
  expect(box()).toHaveFocus();
  expect(await screen.findByRole("button", { name: /Valencia\s*Andalusian/ })).toBeVisible();
  expect(api.get.mock.calls.filter(([path]) => path === "/horses")).toHaveLength(2);
});

test("A2 through a real Back: if the confirmed session is now another person, the search is empty", async () => {
  await openValencia();
  // Another person signs in on these credentials (another tab) before the return.
  me = { id: "riley", full_name: "Riley Fox", role: "trainer", barn_id: "barn-cedar", barn_name: "Cedar Barn", barns: [cedar] };
  await goBack();
  expect(sessionIdentity.get()?.userId).toBe("riley");
  expect(box()).toHaveValue("");
  expect(screen.queryByTestId("global-search-results")).not.toBeInTheDocument();
});

test("A2 through a real Back: the same person now homed in another barn gets an empty search", async () => {
  await openValencia();
  me = { ...morgan, barn_id: "barn-elm", barn_name: "Elm Barn", barns: [{ ...cedar, barn_id: "barn-elm", name: "Elm Barn" }] };
  await goBack();
  expect(sessionIdentity.get()?.barnId).toBe("barn-elm");
  expect(box()).toHaveValue("");
});

test("A2 through a real Back: a different active barn chosen before the return gets an empty search", async () => {
  await openValencia();
  act(() => activeBarn.set("barn-oak"));
  await goBack();
  expect(box()).toHaveValue("");
});

test("A2 through a real Back: a barn chosen while the session is being re-confirmed (shell down) still empties the search", async () => {
  await openValencia();
  let answer;
  const held = new Promise((resolve) => { answer = resolve; });
  api.get.mockImplementation(async (path) => {
    if (path === "/auth/me") { await held; return { data: me }; }
    if (path === "/horses") return { data: [{ id: "h-cedar", name: "Valencia", breed: "Andalusian" }] };
    return emptyAnswer(path);
  });
  act(() => { window.history.back(); });
  expect(await screen.findByText("Loading…")).toBeVisible();
  // Another tab switches to Oak while this one is re-confirming. No shell is listening now: only the check at
  // the return can see it. (The storage event is how another tab's change arrives; it starts a fresh check.)
  act(() => {
    activeBarn.set("barn-oak");
    window.dispatchEvent(new StorageEvent("storage", { key: "equine_active_barn", newValue: "barn-oak" }));
  });
  await act(async () => { answer(); });
  expect(await screen.findByText("Home page")).toBeVisible();
  expect(box()).toHaveValue("");
});

test("A2: a page that leaves (pagehide) takes the kept query with it", async () => {
  await openValencia();
  act(() => { window.dispatchEvent(new Event("pagehide")); });
  await goBack();
  expect(box()).toHaveValue("");
});
