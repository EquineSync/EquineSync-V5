// FF-42-R004 (bounded support mode): every admin page shows a session bar, with when this privileged session
// ends as the server reported it (local time with its zone) and an End Session button that signs out (which
// revokes the privileged-session row on the server: backend/tests/test_admin_support_session_ff42.py SB-3).
// Only the Assist pages, which are read-only and audit every read, say "Support access"; a person opened there
// is named with the reason that was sent with the read. A past time is never left up: when it comes the shell
// asks the server again, and a refused poll ends the session on screen. A session that does not end today names
// the weekday it ends on.
import fs from "fs";
import path from "path";
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

let mockUser;
const mockLogout = jest.fn();
jest.mock("../../lib/api", () => ({
  activeBarn: { get: () => null, set: jest.fn() },
  api: { get: jest.fn(), post: jest.fn(), interceptors: { response: { use: jest.fn(() => 7), eject: jest.fn() } } },
  parseDate: (iso) => new Date(iso),
}));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, loading: false, logout: mockLogout }) }));
jest.mock("./AdminSidebar", () => () => <nav data-testid="sidebar" />);
jest.mock("./AdminTopbar", () => () => <header data-testid="topbar" />);
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../../lib/api";
import useProtectedDraft from "../../hooks/useProtectedDraft";
import AdminLayout from "./AdminLayout";
import AdminAssist from "./AdminAssist";
import { sessionEndsText } from "./SupportSessionBanner";

const PLATFORM = { id: "es-platform", role: "horse_owner", platform_role: "super_admin", email: "p@equinesync.test",
  privileged_session: { ok: true, code: null } };
const ENDS = "2026-12-24T15:40:00+00:00";
const HEALTHY = { status: "ok", audit: { degraded: false, failures_in_window: 0, window_seconds: 600 } };
const draft = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (f) => f() };
const shownTime = (iso, timeZone) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZoneName: "short", timeZone });

// Every page under the admin layout in App.js, read from the route table itself so a page added later is covered.
const ADMIN_PAGES = (() => {
  const app = fs.readFileSync(path.join(__dirname, "../../App.js"), "utf8");
  const start = app.indexOf('<Route path="/admin/portal" element={<AdminLayout />}>');
  const block = app.slice(start, app.indexOf("</Route>", start));
  return [...block.matchAll(/<Route path="([^"]+)"/g)].map((m) => m[1]).filter((p) => p !== "/admin/portal");
})();

let health;
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = PLATFORM;
  mockLogout.mockResolvedValue(true);
  useProtectedDraft.mockImplementation(() => draft);
  health = () => Promise.resolve({ data: { ...HEALTHY, session: { expires_at: ENDS, ends_by: "idle" } } });
  api.get.mockImplementation((url) => {
    if (url === "/admin/portal/health") return health();
    return Promise.resolve({ data: { items: [] } });
  });
});
afterEach(() => { jest.useRealTimers(); });
// The banner compares the end with today, so a test that reads the line sets today.
const clockAt = (when) => {
  jest.useFakeTimers({ doNotFake: ["nextTick", "setImmediate", "queueMicrotask"] });
  jest.setSystemTime(when);
};

const showAt = (page, element = <div data-testid="page-body">{page}</div>) => render(
  <MemoryRouter initialEntries={[`/admin/portal/${page}`]}>
    <Routes>
      <Route path="/admin/portal" element={<AdminLayout />}>
        <Route path={page} element={element} />
      </Route>
    </Routes>
  </MemoryRouter>,
);

test("the route table lists the admin pages this test walks", () => {
  expect(ADMIN_PAGES).toEqual(expect.arrayContaining(["dashboard", "users", "billing", "assist", "audit-logs"]));
  expect(ADMIN_PAGES.length).toBeGreaterThanOrEqual(20);
});

test.each(ADMIN_PAGES)("%s shows the session bar with the server's end time and End Session", async (page) => {
  clockAt(new Date(Date.parse(ENDS) - 10 * 60000));   // ten minutes before the end, the same day
  showAt(page);
  const banner = await screen.findByTestId("admin-support-banner");
  const ends = await screen.findByTestId("admin-support-ends");
  expect(ends).toHaveAttribute("data-expires-at", ENDS);
  expect(ends).toHaveTextContent(`Session ends at ${shownTime(ENDS)} (30 minutes after your last action).`);
  expect(screen.getByTestId("admin-support-end-session")).toHaveTextContent("End Session");
  if (page === "assist") {
    expect(screen.getByTestId("admin-support-read-only")).toHaveTextContent("Support access: read-only. Every read is audited.");
  } else {
    // Off Assist the page may change things, so the bar claims nothing about what it is.
    expect(screen.queryByTestId("admin-support-read-only")).toBeNull();
    expect(banner).not.toHaveTextContent(/support access|read-only|every read is audited/i);
  }
});

test("the end time is shown with its time zone", async () => {
  showAt("dashboard");
  const ends = await screen.findByTestId("admin-support-ends");
  const zone = new Intl.DateTimeFormat([], { timeZoneName: "short" }).formatToParts(new Date(ENDS)).find((x) => x.type === "timeZoneName").value;
  expect(ends.textContent).toContain(zone);
});

test("the end time comes from the server, not the browser clock", async () => {
  jest.useFakeTimers({ doNotFake: ["nextTick", "setImmediate", "queueMicrotask"] });
  jest.setSystemTime(new Date("2026-12-24T09:00:00Z"));
  showAt("dashboard");
  const ends = await screen.findByTestId("admin-support-ends");
  const before = ends.textContent;
  expect(before).toContain(shownTime(ENDS));
  act(() => { jest.setSystemTime(new Date("2026-12-24T14:00:00Z")); });   // still before the end time
  expect(screen.getByTestId("admin-support-ends").textContent).toBe(before);
  // The next poll carries a later time (activity moved it on the server); the banner follows the server.
  health = () => Promise.resolve({ data: { ...HEALTHY, session: { expires_at: "2026-12-24T16:10:00+00:00", ends_by: "absolute" } } });
  await act(async () => { jest.advanceTimersByTime(60000); });
  await waitFor(() => expect(screen.getByTestId("admin-support-ends")).toHaveAttribute("data-expires-at", "2026-12-24T16:10:00+00:00"));
  expect(screen.getByTestId("admin-support-ends")).toHaveTextContent("(12 hours after sign-in)");
});

test("a session that ends after midnight names the day it ends", async () => {
  const end = new Date(2026, 11, 25, 1, 15).toISOString();   // Friday 1:15 AM, local time
  clockAt(new Date(2026, 11, 24, 20, 0));                     // Thursday 8:00 PM, local time
  health = () => Promise.resolve({ data: { ...HEALTHY, session: { expires_at: end, ends_by: "absolute" } } });
  showAt("dashboard");
  const ends = await screen.findByTestId("admin-support-ends");
  expect(ends).toHaveTextContent(`Session ends Friday at ${shownTime(end)} (12 hours after sign-in).`);
});

test("a session that ends later the same day names no day", async () => {
  const end = new Date(2026, 11, 24, 23, 30).toISOString();  // Thursday 11:30 PM, local time
  clockAt(new Date(2026, 11, 24, 23, 0));
  showAt("users");
  health = () => Promise.resolve({ data: { ...HEALTHY, session: { expires_at: end, ends_by: "idle" } } });
  await act(async () => { jest.advanceTimersByTime(60000); });
  await waitFor(() => expect(screen.getByTestId("admin-support-ends")).toHaveAttribute("data-expires-at", end));
  expect(screen.getByTestId("admin-support-ends"))
    .toHaveTextContent(`Session ends at ${shownTime(end)} (30 minutes after your last action).`);
  expect(screen.getByTestId("admin-support-ends")).not.toHaveTextContent(/day at/);
});

test("midnight starts the next day: an end at 12:00 AM names its day", () => {
  const now = new Date(2026, 11, 25, 23, 59);                 // Friday 11:59 PM, local time
  const end = new Date(2026, 11, 26, 0, 0).toISOString();     // Saturday 12:00 AM
  expect(sessionEndsText(end, now)).toBe(`Session ends Saturday at ${shownTime(end)}`);
  expect(sessionEndsText(new Date(2026, 11, 25, 23, 59, 30).toISOString(), now))
    .toBe(`Session ends at ${shownTime(new Date(2026, 11, 25, 23, 59, 30).toISOString())}`);
});

test("the days compared are the operator's local days, not UTC days", () => {
  const zone = "America/Chicago";   // UTC-6 in December
  // 5:00 PM and 7:00 PM CST on Thursday: the same day in Chicago, though 7:00 PM CST is already Friday in UTC.
  expect(sessionEndsText("2026-12-25T01:00:00Z", new Date("2026-12-24T23:00:00Z"), zone))
    .toBe(`Session ends at ${shownTime("2026-12-25T01:00:00Z", zone)}`);
  // 11:30 PM CST Thursday to 12:30 AM CST Friday: one UTC day (05:30Z and 06:30Z), but the next day in Chicago.
  expect(sessionEndsText("2026-12-25T06:30:00Z", new Date("2026-12-25T05:30:00Z"), zone))
    .toBe(`Session ends Friday at ${shownTime("2026-12-25T06:30:00Z", zone)}`);
});

test("the weekday named is the operator's, in a zone ahead of UTC too", () => {
  // Tokyo (UTC+9): 8:00 PM Thursday to 1:15 AM Friday. 16:15Z is still Thursday in UTC; the bar names Friday.
  expect(sessionEndsText("2026-12-24T16:15:00Z", new Date("2026-12-24T11:00:00Z"), "Asia/Tokyo"))
    .toBe(`Session ends Friday at ${shownTime("2026-12-24T16:15:00Z", "Asia/Tokyo")}`);
});

test("the weekday is English whatever language the browser is set to", () => {
  // A browser set to German: every date formatted in "the browser's language" ([]) comes out in German.
  const original = Date.prototype.toLocaleDateString;
  const spy = jest.spyOn(Date.prototype, "toLocaleDateString").mockImplementation(function (locales, options) {
    return original.call(this, Array.isArray(locales) && locales.length === 0 ? "de-DE" : locales, options);
  });
  try {
    expect(new Date(2026, 11, 25).toLocaleDateString([], { weekday: "long" })).toBe("Freitag");   // the stand-in works
    const now = new Date(2026, 11, 24, 20, 0);
    expect(sessionEndsText(new Date(2026, 11, 25, 1, 15).toISOString(), now)).toMatch(/^Session ends Friday at /);
  } finally {
    spy.mockRestore();
  }
});

test("until the server has said, the banner says it does not know the end time", async () => {
  health = () => Promise.resolve({ data: HEALTHY });
  showAt("users");
  expect(await screen.findByTestId("admin-support-ends-unknown")).toHaveTextContent("Session end time not read yet.");
  expect(screen.queryByTestId("admin-support-ends")).toBeNull();
});

test("a failed read before any answer says the end time is unknown", async () => {
  health = () => Promise.reject(new Error("synthetic health failure"));
  showAt("users");
  await waitFor(() => expect(screen.getByTestId("admin-support-ends-unknown"))
    .toHaveTextContent("Session end time unknown: the server could not be read."));
});

describe("when the end time comes", () => {
  const LATER = "2026-12-24T16:10:00+00:00";
  const at = (iso) => { jest.useFakeTimers({ doNotFake: ["nextTick", "setImmediate", "queueMicrotask"] }); jest.setSystemTime(new Date(iso)); };
  const healthCalls = () => api.get.mock.calls.filter(([u]) => u === "/admin/portal/health").length;

  test("the shell asks the server again and shows the later time activity moved it to", async () => {
    at("2026-12-24T15:39:30Z");
    showAt("users");
    await screen.findByTestId("admin-support-ends");
    expect(healthCalls()).toBe(1);
    let answer;
    health = () => new Promise((resolve) => { answer = resolve; });
    await act(async () => { jest.advanceTimersByTime(29 * 1000); });
    expect(healthCalls()).toBe(1);
    await act(async () => { jest.advanceTimersByTime(1000); });
    expect(healthCalls()).toBe(2);   // at 15:40 itself, 30 seconds before the next 60-second poll
    expect(screen.queryByTestId("admin-support-ends")).toBeNull();   // the past time is not left up
    expect(screen.getByTestId("admin-support-ends-checking")).toHaveTextContent("Session time is up: checking with the server.");
    await act(async () => { answer({ data: { ...HEALTHY, session: { expires_at: LATER, ends_by: "idle" } } }); });
    expect(screen.getByTestId("admin-support-ends")).toHaveAttribute("data-expires-at", LATER);
  });

  test("a refused answer replaces the time with Session ended and a way to sign in", async () => {
    at("2026-12-24T15:30:00Z");
    showAt("users");
    await screen.findByTestId("admin-support-ends");
    health = () => Promise.reject({ response: { status: 403, headers: {}, data: { detail: "Privileged session ended: sign in again" } } });
    await act(async () => { jest.advanceTimersByTime(10 * 60 * 1000); });
    await act(async () => { await Promise.resolve(); });
    expect(screen.queryByTestId("admin-support-ended")).not.toBeNull();
    expect(screen.getByTestId("admin-support-ended")).toHaveTextContent("Session ended: sign in again");
    expect(screen.queryByTestId("admin-support-ends")).toBeNull();
    expect(screen.queryByTestId("admin-support-end-session")).toBeNull();
    fireEvent.click(screen.getByTestId("admin-support-sign-in-again"));
    expect(mockLogout).toHaveBeenCalledTimes(1);
  });
});

test("a poll refused with the session header ends the shell, so no time is left up", async () => {
  showAt("billing");
  await screen.findByTestId("admin-support-ends");
  health = () => Promise.reject({ response: { status: 403, headers: { "x-privileged-session": "expired_idle" }, data: { detail: "x" } } });
  const [onRefused] = api.interceptors.response.use.mock.calls[0].slice(1);
  await act(async () => { await health().catch((e) => onRefused(e).catch(() => {})); });
  expect(await screen.findByTestId("admin-session-ended")).toHaveAttribute("data-code", "expired_idle");
  expect(screen.queryByTestId("admin-support-ends")).toBeNull();
});

test("End Session signs out through the ordinary lifecycle, once", async () => {
  let finish;
  mockLogout.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  showAt("billing");
  const button = await screen.findByTestId("admin-support-end-session");
  fireEvent.click(button);
  expect(mockLogout).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(button).toBeDisabled());
  expect(button).toHaveTextContent("Ending Session…");
  fireEvent.click(button);
  expect(mockLogout).toHaveBeenCalledTimes(1);
  await act(async () => { finish(true); });
  await waitFor(() => expect(button).not.toBeDisabled());
});

test("a sign-out the shell refuses keeps the banner up with the reason", async () => {
  mockLogout.mockResolvedValue(false);
  showAt("billing");
  fireEvent.click(await screen.findByTestId("admin-support-end-session"));
  expect(await screen.findByTestId("admin-support-end-session-error"))
    .toHaveTextContent("This sign-in could not be ended yet. Finish or save what you were doing, then try again.");
});

describe("a person opened in Assist", () => {
  const ACCOUNT = { decision: "FD-2026-09-09-31", user: { id: "own-1", email: "owner@example.test", full_name: "Owner One", role: "horse_owner" },
    barn: null, memberships: [], horses: { owned: [], followed: [] }, grants: { held: [], issued: [] }, custodian_removals: [], invoices: [],
    support_tickets: [], notifications_count: 0, recent_audit: [], includes_minor_data: false, label: null };
  const HORSE = { decision: "FD-2026-09-09-31", horse: { id: "h-1", name: "Juniper", barn_id: "barn-1", status: "active" }, barn: null,
    owner: { id: "own-1", full_name: "Owner One" }, trainer: null, ledger: { horse_id: "h-1", sections: [] }, grants: [],
    custodian_removals: [], service_requests: [], includes_minor_data: false };
  const open = (kind, id, reason, ref = "") => {
    fireEvent.change(screen.getByTestId("assist-kind"), { target: { value: kind } });
    fireEvent.change(screen.getByTestId("assist-target-id"), { target: { value: id } });
    fireEvent.change(screen.getByTestId("assist-reason"), { target: { value: reason } });
    fireEvent.change(screen.getByTestId("assist-case-ref"), { target: { value: ref } });
    fireEvent.click(screen.getByTestId("assist-open-submit"));
  };
  beforeEach(() => {
    api.get.mockImplementation((url) => {
      if (url === "/admin/portal/health") return health();
      if (url === "/admin/portal/assist/accounts/own-1") return Promise.resolve({ data: ACCOUNT });
      if (url === "/admin/portal/assist/horses/h-1") return Promise.resolve({ data: HORSE });
      if (url === "/admin/break-glass/grants") return Promise.resolve({ data: { items: [], count: 0 } });
      return Promise.resolve({ data: { items: [] } });
    });
  });

  test("is named in the banner with the reason and case reference sent with the read", async () => {
    showAt("assist", <AdminAssist />);
    await screen.findByTestId("admin-support-ends");
    expect(screen.queryByTestId("admin-support-subject")).toBeNull();
    open("accounts", "own-1", "Owner asked for help with billing", "TCK-42");
    const subject = await screen.findByTestId("admin-support-subject");
    expect(subject).toHaveTextContent("Viewing Owner One. Reason given: Owner asked for help with billing (case TCK-42).");
    // Typing a new reason does not change what this read was opened for.
    fireEvent.change(screen.getByTestId("assist-reason"), { target: { value: "Something else entirely" } });
    expect(screen.getByTestId("admin-support-subject")).toHaveTextContent("Reason given: Owner asked for help with billing");
  });

  test("a horse opened next is not a person, so the banner names no one", async () => {
    showAt("assist", <AdminAssist />);
    open("accounts", "own-1", "Owner asked for help");
    await screen.findByTestId("admin-support-subject");
    open("horses", "h-1", "Checking the horse record");
    await screen.findByTestId("assist-horse");
    expect(screen.queryByTestId("admin-support-subject")).toBeNull();
  });
});
