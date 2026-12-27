// #1587 PR 5b (IDENTITY_FEATURES=terms_hold): a person with no Terms agreement on record agrees before they continue.
// /auth/me says the hold applies (terms_status.held); every signed-in route guard renders its page through TermsGate,
// which shows the agreement in the page's place. The person can still open their data (export, sign out everywhere,
// delete the account) and sign out. Agreeing ends the hold on the same session, opens the page they were on, and sends
// the work their device saved meanwhile (the real write queue here; only the network is mocked).
import React, { useState } from "react";
import fs from "fs";
import path from "path";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TermsGate, { TERMS_REREAD_GIVE_UP_MS } from "./TermsGate";
import AgreeTerms, { AGREE_HELD_SIGN_OUT_FAILED, AGREE_HELD_YOUR_DATA, AGREE_HELD_YOUR_DATA_IN_APP } from "../pages/AgreeTerms";
import { BirthdateGate } from "./BirthdateRequiredStep";
import { Dialog, DialogContent, DialogTitle } from "./ui/dialog";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { TERMS_HOLD_EVENT, TERMS_HOLD_REFUSAL, TERMS_HOLD_WAITING } from "../lib/termsHold";
import { api } from "../lib/api";
import * as wq from "../lib/writeQueue";
import { webcrypto } from "crypto";
import { TextEncoder, TextDecoder } from "util";
import { TaskCompletionProtection } from "../lib/taskCompletionProtection";
import { importDraftKey } from "../lib/protectedDraftJournal";

jest.mock("../context/AuthContext", () => {
  const R = require("react");
  const context = R.createContext(null);
  return { __context: context, useAuth: () => R.useContext(context) };
});
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, tokens: { set: jest.fn() } }));
const mockNative = jest.fn(() => false);
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative() }));
const { __context: AuthContext } = require("../context/AuthContext");

const CURRENT = { terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION };
const HELD = { state: "none", ...CURRENT, held: true };
const AGREED = { state: "current", ...CURRENT, held: false };
const logout = jest.fn();
const reread = jest.fn();

function Signed({ initial, after, children }) {
  const [user, setUser] = useState(initial);
  const refreshMe = async () => {
    const pending = reread();
    if (pending && typeof pending.then === "function") await pending;
    const next = after(user);
    setUser(next);
    return next;
  };
  return <AuthContext.Provider value={{ user, logout, refreshMe }}>{children}</AuthContext.Provider>;
}

const open = (terms_status, { at = "/dashboard", after = (u) => u } = {}) => render(
  <MemoryRouter initialEntries={[at]}>
    <Signed initial={{ id: "u1", barn_id: "b1", role: "barn_manager", ...(terms_status ? { terms_status } : {}) }} after={after}>
      <TermsGate><div data-testid="the-page">Page</div></TermsGate>
    </Signed>
  </MemoryRouter>,
);
const agree = () => {
  fireEvent.click(screen.getByTestId("agree-terms"));
  fireEvent.click(screen.getByTestId("agree-privacy"));
  fireEvent.click(screen.getByTestId("agree-submit"));
};

let store;
// A daily check is stored encrypted under its horse's key (FF-39-R003); the key the server would release is stood in.
Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;
let keyStub;
afterEach(() => keyStub.mockRestore());
beforeEach(() => {
  keyStub = jest.spyOn(TaskCompletionProtection.prototype, "openKey").mockImplementation(async function (subject) {
    return { key: await importDraftKey(Buffer.alloc(32, 5).toString("base64")),
      binding: { draft_id: "fixture-" + subject, user_id: this.userId, barn_id: this.barnId, subject_id: subject } };
  });
  api.post.mockReset(); api.get.mockReset(); logout.mockReset(); reread.mockReset(); mockNative.mockReturnValue(false);
  store = {};
  wq.__setStorageForTests(() => ({
    get length() { return Object.keys(store).length; },
    key: (i) => Object.keys(store)[i] ?? null,
    getItem: (k) => store[k] ?? null,
    setItem: (k, v) => { store[k] = v; },
    removeItem: (k) => { delete store[k]; },
  }));
  wq.setWriteQueueContext({ id: "u1", barn_id: "b1" });
  wq.clearAll();
});

test.each([
  ["no terms status (switch off)", undefined],
  ["no hold (hold switch off)", { state: "none", ...CURRENT }],
  ["not held", { state: "none", ...CURRENT, held: false }],
  ["an earlier version: a reminder elsewhere", { state: "older", ...CURRENT, held: false }],
  ["a child's own login", { state: "not_asked", ...CURRENT, held: false }],
])("%s: the page shows as before", (_, status) => {
  open(status);
  expect(screen.getByTestId("the-page")).toBeInTheDocument();
  expect(screen.queryByTestId("terms-gate")).toBeNull();
});

test("held: the agreement takes the page's place, both boxes unticked, with the person's data and sign-out", () => {
  open(HELD);
  expect(screen.queryByTestId("the-page")).toBeNull();
  expect(screen.getByTestId("terms-gate")).toBeInTheDocument();
  expect(screen.getByTestId("agree-terms")).not.toBeChecked();
  expect(screen.getByTestId("agree-privacy")).not.toBeChecked();
  expect(screen.getByTestId("agree-terms-link")).toHaveAttribute("href", "/terms");
  expect(screen.getByTestId("agree-privacy-link")).toHaveAttribute("href", "/privacy");
  expect(AGREE_HELD_YOUR_DATA).toBe("You can still download your data, sign out everywhere or delete your account.");
  expect(screen.getByTestId("agree-held-your-data")).toHaveTextContent(AGREE_HELD_YOUR_DATA);
  expect(screen.getByTestId("agree-your-data-link")).toHaveAttribute("href", "/settings/your-data");
  fireEvent.click(screen.getByTestId("agree-sign-out"));
  expect(logout).toHaveBeenCalledTimes(1);
});

test.each([
  ["no agreement, hold switch off", { state: "none", ...CURRENT }],
  ["an earlier version", { state: "older", ...CURRENT, held: false }],
])("the agreement page's own extras are only for a held person: %s", (_, terms_status) => {
  render(
    <MemoryRouter initialEntries={["/agree"]}>
      <Signed initial={{ id: "u1", barn_id: "b1", role: "barn_manager", terms_status }} after={(u) => u}>
        <AgreeTerms />
      </Signed>
    </MemoryRouter>,
  );
  expect(screen.getByTestId("agree-form")).toBeInTheDocument();           // the page itself, asking
  expect(screen.queryByTestId("agree-held-your-data")).toBeNull();
  expect(screen.queryByTestId("agree-sign-out")).toBeNull();
});

test.each(["/agree", "/settings/your-data"])("held, %s still opens", (at) => {
  open(HELD, { at });
  expect(screen.getByTestId("the-page")).toBeInTheDocument();
});

test("agreeing ends the hold on this session and opens the page, with no new sign-in", async () => {
  api.post.mockResolvedValueOnce({ data: { terms_status: AGREED } });
  open(HELD, { after: (u) => ({ ...u, terms_status: AGREED }) });
  agree();
  await waitFor(() => expect(screen.getByTestId("the-page")).toBeInTheDocument());
  expect(api.post).toHaveBeenCalledWith("/auth/terms/accept", { accept_terms: true, accept_privacy: true, ...CURRENT });
  expect(reread).toHaveBeenCalled();
  expect(logout).not.toHaveBeenCalled();
});

test("work the device saved while the person was held sends once they agree (the real write queue)", async () => {
  let agreed = false;
  api.post.mockImplementation(async (url) => {
    if (url === "/auth/terms/accept") { agreed = true; return { data: { terms_status: AGREED } }; }
    if (!agreed) throw Object.assign(new Error("HTTP 403"), { response: { status: 403, data: { detail: TERMS_HOLD_REFUSAL } } });
    return { status: 200, data: { ok: true, id: "hdcl_9" } };
  });
  const id = await wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "water", status: "ok" }, meta: { horse_id: "h1" } });
  await act(async () => { await wq.processQueue(); });
  expect(wq.load().find((x) => x.id === id)).toMatchObject({ state: "queued", error: TERMS_HOLD_WAITING });
  open(HELD, { after: (u) => ({ ...u, terms_status: AGREED }) });
  agree();
  await waitFor(() => expect(wq.load().find((x) => x.id === id).state).toBe("synced"));
  const sends = api.post.mock.calls.filter(([url]) => url === "/horse-ledger/h1/daily-checks");
  expect(sends).toHaveLength(2);                            // refused once by the hold, then sent once
  expect(sends[1][1].client_write_id).toBe(sends[0][1].client_write_id);
});

test("a refusal by the hold on a session that didn't know re-reads the account once, and the agreement shows", async () => {
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  open({ state: "none", ...CURRENT, held: false }, { after: (u) => ({ ...u, terms_status: HELD }) });
  expect(screen.getByTestId("the-page")).toBeInTheDocument();
  act(() => { window.dispatchEvent(new Event(TERMS_HOLD_EVENT)); window.dispatchEvent(new Event(TERMS_HOLD_EVENT)); });
  await waitFor(() => expect(screen.getByTestId("terms-gate")).toBeInTheDocument());
  expect(reread).toHaveBeenCalledTimes(1);
  clock.mockReturnValue(start + 60_000);
  act(() => { window.dispatchEvent(new Event(TERMS_HOLD_EVENT)); });   // already showing: nothing more to read
  expect(reread).toHaveBeenCalledTimes(1);
  clock.mockRestore();
});

test("coming back to a held tab twice at once reads the account once", async () => {
  let release;
  open(HELD, { after: (u) => u });
  reread.mockImplementation(() => new Promise((resolve) => { release = resolve; }));
  act(() => { window.dispatchEvent(new Event("focus")); window.dispatchEvent(new Event("focus")); });
  expect(reread).toHaveBeenCalledTimes(1);
  await act(async () => { release(); });
});

test("every signed-in route guard renders through the gate: the app's guard and the admin portal", () => {
  const app = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
  const protectedGuard = app.slice(app.indexOf("const Protected ="), app.indexOf("const RoleProtected"));
  expect(protectedGuard).toContain("return <BirthdateGate><TermsGate>{children}</TermsGate></BirthdateGate>;");
  const admin = fs.readFileSync(path.join(__dirname, "..", "pages", "admin", "AdminLayout.jsx"), "utf8");
  expect(admin).toContain("return <BirthdateGate><TermsGate><AdminPortalLayout /></TermsGate></BirthdateGate>;");
});

test("in the app, the extras say where the data can be downloaded: the app can't save files", () => {
  mockNative.mockReturnValue(true);
  open(HELD);
  expect(AGREE_HELD_YOUR_DATA_IN_APP).toBe("You can still sign out everywhere or delete your account. To download your data, sign in on the web.");
  expect(screen.getByTestId("agree-held-your-data")).toHaveTextContent(AGREE_HELD_YOUR_DATA_IN_APP);
  expect(screen.getByTestId("agree-your-data-link")).toHaveAttribute("href", "/settings/your-data");
});

test("a sign-out that fails says so", async () => {
  logout.mockRejectedValueOnce(new Error("sealing failed"));
  open(HELD);
  fireEvent.click(screen.getByTestId("agree-sign-out"));
  expect(await screen.findByTestId("agree-sign-out-error")).toHaveTextContent(AGREE_HELD_SIGN_OUT_FAILED);
  expect(AGREE_HELD_SIGN_OUT_FAILED).toBe("Could not sign out. Please try again.");
});

test("a date of birth is asked before the agreement, and the agreement follows once it is saved", async () => {
  api.post.mockResolvedValueOnce({ data: { ok: true } });
  render(
    <MemoryRouter initialEntries={["/dashboard"]}>
      <Signed initial={{ id: "u1", barn_id: "b1", role: "barn_manager", birthdate_required: true, terms_status: HELD }}
        after={(u) => ({ ...u, birthdate_required: false })}>
        <BirthdateGate><TermsGate><div data-testid="the-page">Page</div></TermsGate></BirthdateGate>
      </Signed>
    </MemoryRouter>,
  );
  expect(screen.getByTestId("birthdate-required-step")).toBeInTheDocument();
  expect(screen.queryByTestId("terms-gate")).toBeNull();
  fireEvent.change(screen.getByTestId("birthdate-required-input"), { target: { value: "1990-02-03" } });
  fireEvent.click(screen.getByTestId("birthdate-required-save"));
  fireEvent.click(screen.getByTestId("birthdate-required-confirm-save"));
  expect(await screen.findByTestId("terms-gate")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/me/birthdate", { birthdate: "1990-02-03" });
});

function PageWithDialog() {
  return (
    <div data-testid="the-page">
      <Dialog open>
        <DialogContent data-testid="page-dialog"><DialogTitle>Edit</DialogTitle>Half a note</DialogContent>
      </Dialog>
    </div>
  );
}

test("a hold found mid-session takes the page's place, an open dialog with it, and the agreement can be used", async () => {
  // Kept underneath instead, a dialog's portal stayed over the agreement and couldn't be closed (second review, H-A).
  api.post.mockResolvedValueOnce({ data: { terms_status: AGREED } });
  let next = HELD;
  render(
    <MemoryRouter initialEntries={["/dashboard"]}>
      <Signed initial={{ id: "u1", barn_id: "b1", role: "barn_manager", terms_status: { state: "none", ...CURRENT, held: false } }}
        after={(u) => { const t = next; next = AGREED; return { ...u, terms_status: t }; }}>
        <TermsGate><PageWithDialog /></TermsGate>
      </Signed>
    </MemoryRouter>,
  );
  expect(screen.getByTestId("page-dialog")).toBeInTheDocument();
  act(() => { window.dispatchEvent(new Event(TERMS_HOLD_EVENT)); });
  expect(await screen.findByTestId("terms-gate")).toBeInTheDocument();
  expect(screen.queryByTestId("the-page")).toBeNull();
  expect(screen.queryByTestId("page-dialog")).toBeNull();
  agree();
  await waitFor(() => expect(screen.getByTestId("the-page")).toBeInTheDocument());
});

// Later than anything the queue wrote: its own order counter only grows, and by small steps. Shown on an incident that
// older app queued readable (one this version queues is stored encrypted, FF-39-R003): the statuses that app recorded
// before this version seals it in place keep counting, while its status for an entry this version sealed would not.
const queuedByAnOlderApp = (id) => {
  store[`${wq.__queueStorageKeyForTests()}${id}`] = JSON.stringify({ type: "command", id, eventId: id, order: 1, item: {
    id, kind: "incident", method: "post", path: "/incidents", body: { type: "injury", title: "Cut", client_write_id: id },
    meta: { horse_id: "h1" }, state: "queued", attempts: 0, nextAttemptAt: 0, enqueuedAt: new Date().toISOString(),
    error: null } });
  return id;
};
let olderAppOrder = 6e15;
const storedByAnOlderApp = (id, change) => {
  olderAppOrder += 1e9;
  const key = `${wq.__queueStorageKeyForTests()}older-app-${olderAppOrder}`;
  store[key] = JSON.stringify({ type: "event", id, eventId: key, order: olderAppOrder,
    change: { ...wq.load().find((x) => x.id === id), ...change } });
};

test("an app that opens with the account not held sends what an older app stored as refused by the hold", async () => {
  // The older app had no gate and said to agree on the web; once updated, this app never sees the hold lift.
  const id = queuedByAnOlderApp("older-incident-3");
  storedByAnOlderApp(id, { state: "failed", error: TERMS_HOLD_REFUSAL, errorStatus: 403, authorityDenied: true });
  api.post.mockResolvedValueOnce({ status: 200, data: { ok: true, id: "hdcl_3" } });
  open(AGREED);
  await waitFor(() => expect(wq.load().find((x) => x.id === id).state).toBe("synced"));
});

test("with the hold switch off the gate leaves the queue alone", async () => {
  const id = queuedByAnOlderApp("older-incident-4");
  storedByAnOlderApp(id, { state: "failed", error: TERMS_HOLD_REFUSAL, errorStatus: 403, authorityDenied: true });
  open({ state: "current", ...CURRENT });                                  // no "held": the hold switch is off
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  expect(wq.load().find((x) => x.id === id).state).toBe("failed");
  expect(api.post).not.toHaveBeenCalled();
});

test("agreeing lifts the gate at once, even when reading the account again fails, and the work goes", async () => {
  let agreed = false;
  api.post.mockImplementation(async (url) => {
    if (url === "/auth/terms/accept") { agreed = true; return { data: { terms_status: AGREED } }; }
    if (!agreed) throw Object.assign(new Error("HTTP 403"), { response: { status: 403, data: { detail: TERMS_HOLD_REFUSAL } } });
    return { status: 200, data: { ok: true, id: "hdcl_8" } };
  });
  const id = await wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "rug", status: "ok" }, meta: { horse_id: "h1" } });
  await act(async () => { await wq.processQueue(); });
  reread.mockImplementation(() => Promise.reject(new Error("offline")));
  open(HELD, { after: (u) => u });                                       // the account read never comes back
  agree();
  await waitFor(() => expect(screen.getByTestId("the-page")).toBeInTheDocument());
  await waitFor(() => expect(wq.load().find((x) => x.id === id).state).toBe("synced"));
});

test("a re-read that never answers is given up, so coming back can read again", () => {
  jest.useFakeTimers();
  try {
    reread.mockImplementation(() => new Promise(() => {}));
    open(HELD);
    act(() => { window.dispatchEvent(new Event("focus")); });
    act(() => { window.dispatchEvent(new Event("focus")); });
    expect(reread).toHaveBeenCalledTimes(1);
    act(() => { jest.advanceTimersByTime(TERMS_REREAD_GIVE_UP_MS); });
    act(() => { window.dispatchEvent(new Event("focus")); });
    expect(reread).toHaveBeenCalledTimes(2);
  } finally {
    jest.useRealTimers();
  }
});

test("switching back to the tab re-reads a held account too", async () => {
  open(HELD, { after: (u) => ({ ...u, terms_status: AGREED }) });
  act(() => { document.dispatchEvent(new Event("visibilitychange")); });
  await waitFor(() => expect(screen.getByTestId("the-page")).toBeInTheDocument());
  expect(reread).toHaveBeenCalledTimes(1);
});

test("agreeing elsewhere (another tab, another device, the web): coming back re-reads the account and sends the work", async () => {
  api.post.mockImplementation(async (url) => {
    if (reread.mock.calls.length < 2) throw Object.assign(new Error("HTTP 403"), { response: { status: 403, data: { detail: TERMS_HOLD_REFUSAL } } });
    return { status: 200, data: { ok: true, id: "hdcl_7" } };
  });
  const id = await wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "feed", status: "ok" }, meta: { horse_id: "h1" } });
  await act(async () => { await wq.processQueue(); });
  expect(wq.load().find((x) => x.id === id).state).toBe("queued");
  let reads = 0;
  open(HELD, { after: (u) => { reads += 1; return { ...u, terms_status: reads === 1 ? HELD : AGREED }; } });
  act(() => { window.dispatchEvent(new Event("focus")); });             // still held elsewhere
  await waitFor(() => expect(reread).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId("terms-gate")).toBeInTheDocument();
  act(() => { window.dispatchEvent(new Event("focus")); });             // agreed elsewhere meanwhile
  await waitFor(() => expect(screen.getByTestId("the-page")).toBeInTheDocument());
  await waitFor(() => expect(wq.load().find((x) => x.id === id).state).toBe("synced"));
  expect(api.post.mock.calls.filter(([url]) => url === "/auth/terms/accept")).toHaveLength(0);
});

test("when the account read still says not held, refusals re-read it at most every 30 seconds", async () => {
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  open({ state: "none", ...CURRENT, held: false });                     // e.g. API instances mid-deploy disagree
  act(() => { window.dispatchEvent(new Event(TERMS_HOLD_EVENT)); });
  await waitFor(() => expect(reread).toHaveBeenCalledTimes(1));
  await act(async () => {});
  act(() => { window.dispatchEvent(new Event(TERMS_HOLD_EVENT)); });
  await act(async () => {});
  expect(reread).toHaveBeenCalledTimes(1);
  clock.mockReturnValue(start + 30_000);
  act(() => { window.dispatchEvent(new Event(TERMS_HOLD_EVENT)); });
  await waitFor(() => expect(reread).toHaveBeenCalledTimes(2));
  clock.mockRestore();
});
