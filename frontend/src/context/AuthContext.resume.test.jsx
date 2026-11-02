import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AuthProvider, useAuth } from "./AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import Login from "../pages/Login";
import { InputRecoveryProvider, useInputRecovery } from "./InputRecoveryContext";
import { registerRecoveryLifecycle } from "../lib/recoveryLifecycle";

jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));

const a = { id: "a", full_name: "Bailey", role: "barn_owner", barn_id: "barn-a" };
const b = { id: "b", full_name: "Alex", role: "horse_owner", barn_id: "barn-a" };
let auth;
function ProtectedProof() {
  auth = useAuth();
  if (auth.loading) return <p>Confirming account</p>;
  if (!auth.user) return <p>Sign in</p>;
  return <><p>{auth.user.full_name} private page</p><output data-testid="barn">{auth.user.barn_id}</output></>;
}
const mount = () => render(<AuthProvider><ProtectedProof /></AuthProvider>);
const defer = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
// FF-39-R005: an answer from the server versus no answer at all.
const refusal = status => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status } });
const noAnswer = () => Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" });
const back = () => window.dispatchEvent(new PopStateEvent("popstate", { state: { idx: 1 } }));
// A JWT-shaped access token whose payload names its person ("sub"); unsigned, as the client never verifies.
const jwtFor = (sub) => `h.${btoa(JSON.stringify({ sub })).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_")}.s`;
const persisted = type => { const event = new Event(type); Object.defineProperty(event, "persisted", { value: true }); return event; };
beforeEach(() => {
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "access-a", refresh_token: "refresh-a" });
  jest.spyOn(api, "get").mockResolvedValue({ data: a });
});
afterEach(() => { jest.restoreAllMocks(); document.documentElement.style.visibility = ""; });

test("persisted page restoration removes the former account until fresh authority returns", async () => {
  const seal = jest.fn(async () => true), remove = registerRecoveryLifecycle({ seal });
  const pending = defer();
  try {
    mount(); await screen.findByText("Bailey private page");
    api.get.mockImplementationOnce(() => pending.promise);
    localStorage.setItem("equine_token", "access-b");
    localStorage.setItem("equine_refresh_token", "refresh-b");
    act(() => { window.dispatchEvent(persisted("pageshow")); });
    expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
    expect(screen.getByText("Confirming account")).toBeVisible();
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    expect(seal).toHaveBeenCalled();
    await act(async () => pending.resolve({ data: b }));
    expect(screen.getByText("Alex private page")).toBeVisible();
    expect(sessionIdentity.get()?.userId).toBe("b");
    expect(tokens.getAccess()).toBe("access-b");
  } finally { remove(); }
});

test("cross-tab auth storage change clears stale UI; unrelated storage does not revalidate", async () => {
  mount(); await screen.findByText("Bailey private page");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "unrelated", newValue: "x" })));
  expect(api.get).toHaveBeenCalledTimes(1);
  const pending = defer(); api.get.mockImplementationOnce(() => pending.promise);
  localStorage.setItem("equine_token", "access-b");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_token", newValue: "access-b" })));
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => pending.resolve({ data: b }));
  expect(screen.getByText("Alex private page")).toBeVisible();
});

test.each(["resolve", "reject"])("late initial account %s cannot replace or clear a later signed-in session", async kind => {
  const pending = defer(); api.get.mockImplementationOnce(() => pending.promise);
  mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  act(() => { tokens.set({ token: "access-b", refresh_token: "refresh-b" }); auth.setSession(b); });
  await act(async () => { if (kind === "resolve") pending.resolve({ data: a }); else pending.reject(new Error("old failure")); });
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  expect(screen.getByText("Alex private page")).toBeVisible();
  expect(tokens.getAccess()).toBe("access-b");
});

test("restored page with no current credentials does not revive cached account or call logout", async () => {
  mount(); await screen.findByText("Bailey private page");
  localStorage.removeItem("equine_token"); localStorage.removeItem("equine_refresh_token");
  act(() => window.dispatchEvent(persisted("pageshow")));
  await screen.findByText("Sign in");
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("pagehide blanks the cached document and lets private input enqueue before sealing", async () => {
  const order = [], seal = jest.fn(async () => { order.push("seal"); return true; });
  const remove = registerRecoveryLifecycle({ seal });
  const flush = () => order.push("local encrypted input enqueued");
  try {
    mount(); await screen.findByText("Bailey private page");
    window.addEventListener("pagehide", flush);
    act(() => window.dispatchEvent(persisted("pagehide")));
    expect(document.documentElement.style.visibility).toBe("hidden");
    await act(async () => Promise.resolve());
    expect(order).toEqual(["local encrypted input enqueued", "seal"]);
    const adapter = jest.fn();
    await expect(api.post("/invoices", {}, { adapter })).rejects.toThrow(/Confirm/);
    expect(adapter).not.toHaveBeenCalled();
    act(() => window.dispatchEvent(persisted("pageshow")));
    expect(screen.getByText("Confirming account")).toBeVisible();
    await screen.findByText("Bailey private page");
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(document.documentElement.style.visibility).toBe("");
  } finally { remove(); window.removeEventListener("pagehide", flush); }
});

test.each(["resolve", "reject"])("a superseded resume %s cannot replace the newly validated account", async kind => {
  mount(); await screen.findByText("Bailey private page");
  const old = defer(), latest = defer();
  api.get.mockImplementationOnce(() => old.promise).mockImplementationOnce(() => latest.promise);
  act(() => window.dispatchEvent(persisted("pageshow")));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  localStorage.setItem("equine_token", "access-b"); localStorage.setItem("equine_refresh_token", "refresh-b");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_token" })));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  await act(async () => latest.resolve({ data: b }));
  expect(screen.getByText("Alex private page")).toBeVisible();
  await act(async () => { if (kind === "resolve") old.resolve({ data: a }); else old.reject(new Error("old failure")); });
  expect(screen.getByText("Alex private page")).toBeVisible();
  expect(tokens.getAccess()).toBe("access-b");
});

test("ordinary same-session credential rotation can finish account validation", async () => {
  const pending = defer(); api.get.mockImplementationOnce(() => pending.promise);
  mount(); await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await act(async () => {
    tokens.set({ token: "rotated-a", refresh_token: "rotated-refresh-a" });
    pending.resolve({ data: a });
  });
  expect(screen.getByText("Bailey private page")).toBeVisible();
  expect(tokens.getAccess()).toBe("rotated-a");
});

test("an older refreshMe reply cannot overwrite a later account", async () => {
  mount(); await screen.findByText("Bailey private page");
  const pending = defer(); api.get.mockImplementationOnce(() => pending.promise);
  let result;
  act(() => { result = auth.refreshMe(); });
  act(() => { tokens.set({ token: "access-b", refresh_token: "refresh-b" }); auth.setSession(b); });
  await act(async () => pending.resolve({ data: a }));
  expect(await result).toBeNull();
  expect(screen.getByText("Alex private page")).toBeVisible();
});

test("late logout cannot clear another account's already completed sign-in", async () => {
  mount(); await screen.findByText("Bailey private page");
  const pending = defer(); jest.spyOn(api, "post").mockImplementationOnce(() => pending.promise);
  let result;
  act(() => { result = auth.logout(); });
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  act(() => { tokens.set({ token: "access-b", refresh_token: "refresh-b" }); auth.setSession(b); });
  await act(async () => pending.resolve({ data: { ok: true } }));
  expect(await result).toBe(false);
  expect(tokens.getAccess()).toBe("access-b");
  expect(screen.getByText("Alex private page")).toBeVisible();
});

test.each(["login", "verifyMfa"])("a delayed %s cannot replace a newer confirmed session", async method => {
  mount(); await screen.findByText("Bailey private page");
  const pending = defer(); jest.spyOn(api, "post").mockImplementationOnce(() => pending.promise);
  let result;
  act(() => { result = auth[method]("synthetic", "synthetic").catch(error => error); });
  act(() => { tokens.set({ token: "access-b", refresh_token: "refresh-b" }); auth.setSession(b); });
  await act(async () => pending.resolve({ data: { user: a, token: "late-a", refresh_token: "late-refresh-a" } }));
  expect((await result).message).toContain("session changed");
  expect(tokens.getAccess()).toBe("access-b");
  expect(screen.getByText("Alex private page")).toBeVisible();
});

test("an active-barn storage change validates the new context before restoring the same actor", async () => {
  mount(); await screen.findByText("Bailey private page");
  const pending = defer(); api.get.mockImplementationOnce(() => pending.promise);
  localStorage.setItem("equine_active_barn", "barn-b");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_active_barn" })));
  expect(screen.queryByTestId("barn")).not.toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => pending.resolve({ data: { ...a, barn_id: "barn-b" } }));
  expect(screen.getByTestId("barn")).toHaveTextContent("barn-b");
  expect(sessionIdentity.get()?.barnId).toBe("barn-b");
});

test("current validation failure removes the old account and its credentials", async () => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(refusal(401));
  act(() => window.dispatchEvent(persisted("pageshow")));
  await screen.findByText("Sign in");
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  expect(tokens.getAccess()).toBeNull(); expect(tokens.getRefresh()).toBeNull();
  expect(sessionIdentity.get()).toBeNull();
});

test("a fresh signed-out page keeps public reads available without an auth request", async () => {
  tokens.clear(); sessionIdentity.set(null); api.get.mockRestore();
  const adapter = jest.fn(async config => ({ data: { public: true }, status: 200, statusText: "OK", headers: {}, config }));
  let result;
  function PublicProof() {
    React.useEffect(() => { result = api.get("/billing/plans-public", { adapter }).catch(error => error); }, []);
    return <ProtectedProof />;
  }
  render(<AuthProvider><PublicProof /></AuthProvider>);
  await screen.findByText("Sign in");
  expect((await result).data).toEqual({ public: true });
  expect(adapter).toHaveBeenCalledTimes(1);
});

test("Back through a login history entry validates the current actor before any cached profile renders", async () => {
  mount(); await screen.findByText("Bailey private page");
  const pending = defer(); api.get.mockImplementationOnce(() => pending.promise);
  // A restored document can retain a former React tree while the API session
  // has already observed the account used by another current document.
  tokens.set({ token: "access-b", refresh_token: "refresh-b" });
  sessionIdentity.set(b);
  act(() => window.dispatchEvent(new PopStateEvent("popstate", { state: { idx: 1 } })));
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  expect(screen.getByText("Confirming account")).toBeVisible();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => pending.resolve({ data: b }));
  expect(screen.getByText("Alex private page")).toBeVisible();
  expect(sessionIdentity.get()?.userId).toBe("b");
});

test("identity reads after history traversal request an uncached current response", async () => {
  mount(); await screen.findByText("Bailey private page");
  const first = api.get.mock.calls[0];
  act(() => window.dispatchEvent(new PopStateEvent("popstate", { state: { idx: 1 } })));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await screen.findByText("Bailey private page");
  const second = api.get.mock.calls[1];
  expect(first[0]).toBe("/auth/me"); expect(second[0]).toBe("/auth/me");
  expect(first[1]?.headers?.["Cache-Control"]).toBe("no-cache, no-store");
  expect(second[1]?.params?._session_check).toEqual(expect.any(String));
  expect(second[1]?.params?._session_check).not.toBe(first[1]?.params?._session_check);
});


test("actual Router Back from an old login entry cannot combine the cached profile with current billing", async () => {
  window.history.replaceState({ idx: 0 }, "", "/login");
  function Panel() {
    const value = useAuth();
    if (value.loading) return <p>Checking before navigation</p>;
    return <><p>{value.user?.full_name || "No actor"}</p><Routes>
      <Route path="/login" element={<Login />} />
      <Route path="*" element={<p>Current protected route</p>} />
    </Routes></>;
  }
  render(<BrowserRouter><AuthProvider><InputRecoveryProvider><Panel /></InputRecoveryProvider></AuthProvider></BrowserRouter>);
  await screen.findByText("Bailey");
  await waitFor(() => expect(window.location.pathname).toBe("/dashboard/facility"));
  const pending = defer(); api.get.mockImplementationOnce(() => pending.promise);
  tokens.set({ token: "access-b", refresh_token: "refresh-b" }); sessionIdentity.set(b);
  // Browser traversal changes the URL and dispatches popstate; it need not
  // emit persisted pageshow for this document's retained login entry.
  act(() => { window.history.replaceState({ idx: 0 }, "", "/login"); window.dispatchEvent(new PopStateEvent("popstate", { state: { idx: 0 } })); });
  expect(screen.queryByText("Bailey")).not.toBeInTheDocument();
  expect(screen.getByText("Checking before navigation")).toBeVisible();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await act(async () => pending.resolve({ data: { ...b, role_intake_completed: true } }));
  await waitFor(() => expect(window.location.pathname).toBe("/dashboard/owner"));
  expect(screen.getByText("Alex")).toBeVisible();
});

test("a dirty Back Stay decision keeps its actor and input without starting auth revalidation", async () => {
  window.history.replaceState({ idx: 2 }, "", "/editor");
  const go = jest.spyOn(window.history, "go").mockImplementation(() => {});
  const flush = jest.fn(async () => true);
  function Draft() {
    const recovery = useInputRecovery();
    React.useEffect(() => recovery.register("private", { label: "Unsent local text", dirty: () => true, flush, discard: jest.fn(), submit: jest.fn() }), [recovery]);
    return <input aria-label="Unsent local text" defaultValue="still here" />;
  }
  function Guarded() { const value=useAuth(); return value.loading ? <p>Checking identity</p> : <><p>{value.user?.full_name}</p><Draft /></>; }
  render(<BrowserRouter><AuthProvider><InputRecoveryProvider><Guarded /></InputRecoveryProvider></AuthProvider></BrowserRouter>);
  await screen.findByText("Bailey");
  const pop = idx => { window.history.replaceState({ idx }, "", idx===2?"/editor":"/previous"); window.dispatchEvent(new PopStateEvent("popstate", {state:{idx}})); };
  act(() => pop(1)); expect(go).toHaveBeenCalledWith(1);
  act(() => pop(2)); expect(screen.getByRole("alertdialog")).toBeVisible();
  fireEvent.click(screen.getByText("Stay"));
  expect(screen.getByText("Bailey")).toBeVisible();
  expect(screen.getByLabelText("Unsent local text")).toHaveValue("still here");
  expect(api.get).toHaveBeenCalledTimes(1); expect(flush).not.toHaveBeenCalled();
});

test("an unanswered identity check on Back keeps the confirmed account, its credentials and its queue, then confirms on reconnect", async () => {
  const { setWriteQueueContext } = jest.requireMock("../lib/writeQueue");
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(noAnswer());
  act(() => back());
  expect(await screen.findByText("Bailey private page")).toBeVisible();
  expect(tokens.getAccess()).toBe("access-a"); expect(tokens.getRefresh()).toBe("refresh-a");
  expect(sessionIdentity.get()?.userId).toBe("a");
  expect(setWriteQueueContext.mock.calls.at(-1)[0]?.id).toBe("a");
  api.get.mockResolvedValueOnce({ data: a });
  await act(async () => { window.dispatchEvent(new Event("online")); });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  expect(screen.getByText("Bailey private page")).toBeVisible();
  expect(sessionIdentity.get()?.userId).toBe("a");
});

test.each([
  ["a timeout", () => Object.assign(new Error("timeout of 10000ms exceeded"), { code: "ECONNABORTED" })],
  ["a rate limit", () => refusal(429)],
  ["a server fault", () => refusal(503)],
])("%s on the identity check keeps the session", async (_label, failure) => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(failure());
  act(() => window.dispatchEvent(persisted("pageshow")));
  expect(await screen.findByText("Bailey private page")).toBeVisible();
  expect(tokens.getAccess()).toBe("access-a"); expect(sessionIdentity.get()?.userId).toBe("a");
});

test.each([401, 403])("a %s on the identity check ends the session", async status => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(refusal(status));
  act(() => back());
  await screen.findByText("Sign in");
  expect(tokens.getAccess()).toBeNull(); expect(tokens.getRefresh()).toBeNull();
  expect(sessionIdentity.get()).toBeNull();
});

test("an unanswered check after another tab changed the credentials shows no cached account and keeps the new credentials", async () => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(noAnswer());
  localStorage.setItem("equine_token", "access-b"); localStorage.setItem("equine_refresh_token", "refresh-b");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_token", newValue: "access-b" })));
  await screen.findByText("Sign in");
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  expect(tokens.getAccess()).toBe("access-b"); expect(sessionIdentity.get()).toBeNull();
});

test("an unanswered check never restores an account whose credentials now belong to someone else", async () => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(noAnswer());
  tokens.set({ token: "access-b", refresh_token: "refresh-b" }); sessionIdentity.set(b);
  act(() => back());
  await screen.findByText("Sign in");
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  expect(tokens.getAccess()).toBe("access-b"); expect(sessionIdentity.get()).toBeNull();
});

test("two storage events from another tab's sign-in never hand the old account to the new credentials", async () => {
  mount(); await screen.findByText("Bailey private page");
  // Every identity check gets no answer; the first one is superseded by the next.
  api.get.mockRejectedValue(noAnswer());
  // Another tab's tokens.set writes both keys before this tab sees either event.
  localStorage.setItem("equine_token", "access-b"); localStorage.setItem("equine_refresh_token", "refresh-b");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_token", newValue: "access-b" })));
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_refresh_token", newValue: "refresh-b" })));
  await screen.findByText("Sign in");
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  expect(sessionIdentity.get()).toBeNull(); expect(sessionIdentity.boundUser()).toBeNull();
  expect(tokens.getAccess()).toBe("access-b");
});

test("a storage change then an unanswered Back never restores the old account", async () => {
  mount(); await screen.findByText("Bailey private page");
  // Every identity check gets no answer; the first one is superseded by the next.
  api.get.mockRejectedValue(noAnswer());
  localStorage.setItem("equine_token", "access-b"); localStorage.setItem("equine_refresh_token", "refresh-b");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_token", newValue: "access-b" })));
  act(() => back());
  await screen.findByText("Sign in");
  expect(sessionIdentity.get()).toBeNull(); expect(tokens.getAccess()).toBe("access-b");
});

test("an unanswered check after the active barn changed shows no cached account", async () => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(noAnswer());
  localStorage.setItem("equine_active_barn", "barn-b");
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_active_barn", newValue: "barn-b" })));
  await screen.findByText("Sign in");
  expect(screen.queryByTestId("barn")).not.toBeInTheDocument();
  expect(sessionIdentity.get()).toBeNull(); expect(tokens.getAccess()).toBe("access-a");
});

test("a later successful check drops the pending reconnect re-check", async () => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(noAnswer());
  act(() => back());
  expect(await screen.findByText("Bailey private page")).toBeVisible();
  act(() => window.dispatchEvent(persisted("pageshow")));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  await screen.findByText("Bailey private page");
  await act(async () => { window.dispatchEvent(new Event("online")); });
  expect(api.get).toHaveBeenCalledTimes(3);
});

test("credentials replaced by another tab while the check waits are never given the old account", async () => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockImplementationOnce(async () => {
    localStorage.setItem("equine_token", "access-b"); localStorage.setItem("equine_refresh_token", "refresh-b");
    throw noAnswer();
  }).mockRejectedValue(noAnswer());
  act(() => back());
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
  // The other tab's write reaches this tab as a storage event: a fresh check, still unanswered.
  act(() => window.dispatchEvent(new StorageEvent("storage", { key: "equine_token", newValue: "access-b" })));
  await screen.findByText("Sign in");
  expect(sessionIdentity.get()).toBeNull(); expect(tokens.getAccess()).toBe("access-b");
});

test("a stale active-barn refusal keeps the credentials", async () => {
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(Object.assign(new Error("Request failed with status code 403"),
    { response: { status: 403, data: { detail: "You are not a member of that barn" } } }));
  act(() => back());
  expect(await screen.findByText("Bailey private page")).toBeVisible();
  expect(tokens.getAccess()).toBe("access-a"); expect(tokens.getRefresh()).toBe("refresh-a");
});

test("the reconnect re-check cannot cancel a sign-out in progress", async () => {
  const push = jest.requireMock("../native/pushRegistration");
  mount(); await screen.findByText("Bailey private page");
  api.get.mockRejectedValueOnce(noAnswer());
  act(() => back());   // arms the reconnect re-check
  expect(await screen.findByText("Bailey private page")).toBeVisible();
  jest.spyOn(api, "post").mockResolvedValue({ data: { ok: true } });
  const pending = defer(); push.disableNativePush.mockImplementationOnce(() => pending.promise);
  let result;
  act(() => { result = auth.logout(); });
  await waitFor(() => expect(push.disableNativePush).toHaveBeenCalled());
  await act(async () => { window.dispatchEvent(new Event("online")); });
  await act(async () => pending.resolve());
  expect(await result).toBe(true);
  expect(tokens.getAccess()).toBeNull(); expect(tokens.getRefresh()).toBeNull();
  expect(screen.getByText("Sign in")).toBeVisible();
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("after sign-out an unanswered check never brings the former account back", async () => {
  mount(); await screen.findByText("Bailey private page");
  jest.spyOn(api, "post").mockResolvedValue({ data: { ok: true } });
  await act(async () => { await auth.logout(); });
  await screen.findByText("Sign in");
  // Credentials bound to the same person again, without a confirmed account in this tab.
  tokens.set({ token: "access-a", refresh_token: "refresh-a" }); sessionIdentity.set({ id: "a", barn_id: "barn-a" });
  api.get.mockRejectedValueOnce(noAnswer());
  act(() => back());
  await screen.findByText("Sign in");
  expect(screen.queryByText("Bailey private page")).not.toBeInTheDocument();
});

test("sign-out turns push off while the identity is still confirmed, after stopping the queue", async () => {
  const push = jest.requireMock("../native/pushRegistration");
  const { setWriteQueueContext } = jest.requireMock("../lib/writeQueue");
  mount(); await screen.findByText("Bailey private page");
  jest.spyOn(api, "post").mockResolvedValue({ data: { ok: true } });
  let identityAtDisable = "unset", queueStopped = false;
  push.disableNativePush.mockImplementationOnce(async () => {
    identityAtDisable = sessionIdentity.get()?.userId;
    queueStopped = setWriteQueueContext.mock.calls.at(-1)[0] === null;
  });
  await act(async () => { expect(await auth.logout()).toBe(true); });
  expect(identityAtDisable).toBe("a");
  expect(queueStopped).toBe(true);
  expect(sessionIdentity.get()).toBeNull(); expect(tokens.getAccess()).toBeNull();
});

test("signup and invite acceptance register this device's push and billing identity for the confirmed person", async () => {
  const push = jest.requireMock("../native/pushRegistration");
  const billing = jest.requireMock("../native/storeBilling");
  mount(); await screen.findByText("Bailey private page");
  push.registerNativePush.mockClear(); billing.configureStoreBilling.mockClear();
  // As Signup and AcceptInvite do: store the server's tokens, then set the server's user.
  act(() => { tokens.set({ token: jwtFor("b"), refresh_token: "refresh-b" }); auth.setSession(b); });
  expect(screen.getByText("Alex private page")).toBeVisible();
  expect(push.registerNativePush).toHaveBeenCalledTimes(1);
  expect(billing.configureStoreBilling).toHaveBeenCalledWith("b");
});

test("setSession without a person registers nothing", async () => {
  const push = jest.requireMock("../native/pushRegistration");
  const billing = jest.requireMock("../native/storeBilling");
  mount(); await screen.findByText("Bailey private page");
  push.registerNativePush.mockClear(); billing.configureStoreBilling.mockClear();
  act(() => { auth.setSession(null); });
  expect(push.registerNativePush).not.toHaveBeenCalled();
  expect(billing.configureStoreBilling).not.toHaveBeenCalled();
});

test("setSession with no stored credentials registers nothing", async () => {
  const push = jest.requireMock("../native/pushRegistration");
  const billing = jest.requireMock("../native/storeBilling");
  mount(); await screen.findByText("Bailey private page");
  push.registerNativePush.mockClear(); billing.configureStoreBilling.mockClear();
  // A caller that skipped storing the response's tokens.
  act(() => { tokens.clear(); auth.setSession(b); });
  expect(push.registerNativePush).not.toHaveBeenCalled();
  expect(billing.configureStoreBilling).not.toHaveBeenCalled();
});

test.each([
  ["a leftover token issued to someone else", () => jwtFor("a")],
  ["a token that is not a JWT", () => "access-b"],
])("setSession with %s registers nothing", async (_label, token) => {
  const push = jest.requireMock("../native/pushRegistration");
  const billing = jest.requireMock("../native/storeBilling");
  mount(); await screen.findByText("Bailey private page");
  push.registerNativePush.mockClear(); billing.configureStoreBilling.mockClear();
  act(() => { tokens.set({ token: token(), refresh_token: "refresh-x" }); auth.setSession(b); });
  expect(push.registerNativePush).not.toHaveBeenCalled();
  expect(billing.configureStoreBilling).not.toHaveBeenCalled();
});

