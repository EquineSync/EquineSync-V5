import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { AuthProvider, useAuth } from "../context/AuthContext";
import { api, tokens, sessionIdentity } from "../lib/api";
import OfficialRecordsSection from "./OfficialRecordsSection";

jest.mock("../lib/writeQueue", () => ({ setWriteQueueContext: jest.fn() }));
jest.mock("../native/pushRegistration", () => ({ registerNativePush: jest.fn(), disableNativePush: jest.fn(async () => {}) }));
jest.mock("../native/storeBilling", () => ({ configureStoreBilling: jest.fn(), logOutStoreBilling: jest.fn(async () => {}) }));
jest.mock("../lib/analytics", () => ({ EVENTS: {}, resetAnalytics: jest.fn(), setRoleContext: jest.fn(), track: jest.fn() }));

const actor = { id: "anchor-user", role: "barn_manager", barn_id: "anchor-barn" };
const row = { id: "saved-target", name: "Authorized saved feed", category: "feed", review_status: "official_saved" };
const hash = `#ai-official-record-${row.id}`;
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const records = rows => ({ data: { records: rows } });
let scroll;
let oldScroll;
function ProtectedRecords() {
  const auth = useAuth();
  if (auth.loading) return <p>Checking current account</p>;
  if (!auth.user) return <p>Sign in</p>;
  return <main data-testid="protected-main" style={{ overflowY: "auto", height: 300 }}><OfficialRecordsSection refreshKey="first" /></main>;
}
const mountAuthorized = () => render(<AuthProvider><ProtectedRecords /></AuthProvider>);
const changeHash = value => act(() => {
  window.history.replaceState(null, "", `/ai-automation${value}`);
  window.dispatchEvent(new HashChangeEvent("hashchange"));
});
beforeEach(() => {
  window.history.replaceState(null, "", "/ai-automation");
  localStorage.clear(); tokens.clear(); sessionIdentity.set(null);
  tokens.set({ token: "synthetic-access", refresh_token: "synthetic-refresh" });
  oldScroll = HTMLElement.prototype.scrollIntoView;
  scroll = jest.fn(); HTMLElement.prototype.scrollIntoView = scroll;
  jest.spyOn(api, "get").mockImplementation(url => Promise.resolve(url === "/auth/me" ? { data: actor } : records([])));
});
afterEach(() => {
  jest.restoreAllMocks(); HTMLElement.prototype.scrollIntoView = oldScroll;
  window.history.replaceState(null, "", "/");
  document.documentElement.style.visibility = "";
});

test("deep-link reload waits for authorized delayed records then scrolls once to its rendered card", async () => {
  window.history.replaceState(null, "", `/ai-automation${hash}`);
  const pending = deferred();
  api.get.mockImplementation(url => Promise.resolve(url === "/auth/me" ? { data: actor } : url.includes("inventory_supply") ? pending.promise : records([])));
  mountAuthorized(); await screen.findByTestId("protected-main");
  expect(screen.queryByTestId(`ai-official-record-${row.id}`)).not.toBeInTheDocument();
  expect(scroll).not.toHaveBeenCalled();
  await act(async () => pending.resolve(records([row])));
  const target = await screen.findByTestId(`ai-official-record-${row.id}`);
  expect(scroll).toHaveBeenCalledTimes(1);
  expect(scroll.mock.instances[0]).toBe(target);
  expect(scroll).toHaveBeenCalledWith({ block: "start", behavior: "auto" });
});

test("fragment popstate keeps auth revalidation and restores the target only after the new protected tree loads", async () => {
  api.get.mockImplementation(url => Promise.resolve(url === "/auth/me" ? { data: actor } : records(url.includes("inventory_supply") ? [row] : [])));
  mountAuthorized(); await screen.findByTestId(`ai-official-record-${row.id}`);
  const oldMain = screen.getByTestId("protected-main");
  const authRead = deferred(); const recordRead = deferred();
  api.get.mockImplementation(url => url === "/auth/me" ? authRead.promise : url.includes("inventory_supply") ? recordRead.promise : Promise.resolve(records([])));
  // Deterministic equivalent of the fragment history event; JSDOM does not prove native viewport movement.
  act(() => { window.history.replaceState(null, "", `/ai-automation${hash}`); window.dispatchEvent(new PopStateEvent("popstate")); });
  expect(screen.getByText("Checking current account")).toBeVisible();
  expect(oldMain).not.toBeInTheDocument();
  expect(scroll).not.toHaveBeenCalled();
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/auth/me")).toHaveLength(2));
  await act(async () => authRead.resolve({ data: actor }));
  await screen.findByTestId("protected-main");
  expect(screen.getByTestId("protected-main")).not.toBe(oldMain);
  expect(scroll).not.toHaveBeenCalled();
  await act(async () => recordRead.resolve(records([row])));
  const target = await screen.findByTestId(`ai-official-record-${row.id}`);
  expect(scroll.mock.instances).toEqual([target]);
});

test("hash changes reach loaded cards but incidental refreshes do not pull the reader back", async () => {
  const second = { ...row, id: "saved-second", name: "Authorized broom" };
  api.get.mockImplementation(url => Promise.resolve(records(url.includes("inventory_supply") ? [row, second] : [])));
  const view = render(<OfficialRecordsSection refreshKey="one" />);
  await screen.findAllByTestId(`ai-official-record-${row.id}`);
  changeHash(hash); expect(scroll).toHaveBeenCalledTimes(1);
  view.rerender(<OfficialRecordsSection refreshKey="two" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(4));
  await act(async () => {});
  expect(scroll).toHaveBeenCalledTimes(1);
  changeHash(`#ai-official-record-${second.id}`); expect(scroll).toHaveBeenCalledTimes(2);
  changeHash(hash); expect(scroll).toHaveBeenCalledTimes(3);
});

test("missing or unrelated fragments cannot target matching elements outside authorized records", async () => {
  const outside = document.createElement("div"); outside.id = `ai-official-record-${row.id}`; document.body.append(outside);
  try {
    const view = render(<OfficialRecordsSection refreshKey="empty" />);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    changeHash(hash); changeHash("#unrelated"); changeHash("#ai-official-record-%ZZ");
    expect(scroll).not.toHaveBeenCalled();
    view.unmount();
  } finally { outside.remove(); }
});

test("an expired context cannot finish an old record load or scroll its former target", async () => {
  window.history.replaceState(null, "", `/ai-automation${hash}`);
  const oldRead = deferred();
  api.get.mockImplementation(() => oldRead.promise);
  const old = render(<OfficialRecordsSection refreshKey="old-account" />);
  old.unmount();
  api.get.mockResolvedValue(records([]));
  render(<OfficialRecordsSection refreshKey="new-account" />);
  await act(async () => oldRead.resolve(records([row])));
  expect(screen.queryByTestId(`ai-official-record-${row.id}`)).not.toBeInTheDocument();
  expect(scroll).not.toHaveBeenCalled();
});
