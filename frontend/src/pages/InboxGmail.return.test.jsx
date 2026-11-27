// FF-05-R005 (R005-A): a Gmail sign-in started from guided migration comes back to it. Only the name of a known
// place is ever kept or followed, never an address, so a stored value can't send the person anywhere else.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import InboxGmail, { InboxGmailCallback } from "./InboxGmail";
import { api } from "../lib/api";
import { rememberGmailReturn, takeGmailReturn } from "../lib/inboxGmail";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() } }));

const KEY = "equinesync.inbox_gmail.return";
function Where() { const l = useLocation(); return <p data-testid="where">{l.pathname}{l.search} {l.state?.notice || ""}</p>; }
const callback = (query) => render(
  <MemoryRouter initialEntries={[`/settings/inbox/gmail/callback${query}`]}>
    <Routes>
      <Route path="/settings/inbox/gmail/callback" element={<><InboxGmailCallback /><Where /></>} />
      <Route path="*" element={<Where />} />
    </Routes>
  </MemoryRouter>);
const CODE = `?code=abc&state=${"s".repeat(20)}`;

beforeEach(() => { jest.clearAllMocks(); window.sessionStorage.clear(); api.post.mockResolvedValue({ data: { connection: { id: "inbox_1", status: "active" } } }); });

test("a sign-in started from guided migration returns to Setup, and the place is used once", async () => {
  rememberGmailReturn("migration");
  callback(CODE);
  // Setup's guide reads the connection itself and says so; the one-time notice is the Gmail import page's.
  await waitFor(() => expect(screen.getByTestId("where").textContent.trim()).toBe("/setup/facility"));
  expect(api.post.mock.calls).toEqual([["/inbox/gmail/connect/complete", { code: "abc", state: "s".repeat(20) }]]);
  expect(window.sessionStorage.getItem(KEY)).toBeNull();
});

test("a sign-in started from the Gmail import page returns there, as before", async () => {
  callback(CODE);
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/settings/inbox/gmail Gmail is connected (read-only)."));
});

test.each(["/admin", "https://evil.example/", "//evil.example", "constructor", "__proto__"])(
  "a stored value that isn't a known place (%s) is never followed", async (stored) => {
    window.sessionStorage.setItem(KEY, stored);
    callback(CODE);
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/settings/inbox/gmail Gmail is connected (read-only)."));
    expect(window.sessionStorage.getItem(KEY)).toBeNull();
  });

test("only a known place is ever remembered", () => {
  rememberGmailReturn("/admin"); expect(window.sessionStorage.getItem(KEY)).toBeNull();
  rememberGmailReturn("constructor"); expect(window.sessionStorage.getItem(KEY)).toBeNull();
  rememberGmailReturn("migration"); expect(window.sessionStorage.getItem(KEY)).toBe("migration");
  expect(takeGmailReturn()).toBe("/setup/facility"); expect(takeGmailReturn()).toBeNull();
});

test("a refused sign-in connects nothing, forgets the place and offers the way back to Setup", async () => {
  rememberGmailReturn("migration");
  callback("?error=access_denied");
  expect(await screen.findByText("You didn't allow access, so nothing was connected.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to setup" })).toHaveAttribute("href", "/setup/facility");
  expect(api.post).not.toHaveBeenCalled();
  expect(window.sessionStorage.getItem(KEY)).toBeNull();
});

test("a sign-in the server can't confirm stays on the callback page with the way back to Setup", async () => {
  rememberGmailReturn("migration");
  api.post.mockRejectedValue({ response: { data: { detail: "That sign-in has expired; start again." } } });
  callback(CODE);
  expect(await screen.findByText("That sign-in has expired; start again.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to setup" })).toHaveAttribute("href", "/setup/facility");
  expect(screen.getByTestId("where")).toHaveTextContent(/^\/settings\/inbox\/gmail\/callback/);
});

test("without a remembered place the callback page offers only the Gmail import page, as before", async () => {
  callback("?error=access_denied");
  expect(await screen.findByText("You didn't allow access, so nothing was connected.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to Gmail import" })).toHaveAttribute("href", "/settings/inbox/gmail");
  expect(screen.queryByRole("link", { name: "Back to setup" })).not.toBeInTheDocument();
});

test("a sign-in started from the Gmail import page forgets a place remembered by an earlier, unfinished one", async () => {
  rememberGmailReturn("migration");                                            // started from Setup, then abandoned at Google
  api.get.mockImplementation(async (url) => ({ data: url === "/inbox/gmail/capabilities" ? { available: true, can_connect: true, connection: null, clients: { web: true, ios: false }, limits: {} } : {} }));
  api.post.mockResolvedValue({ data: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" } });
  const assign = jest.fn(); const original = window.location;
  delete window.location; window.location = { ...original, assign };
  try {
    render(<MemoryRouter><InboxGmail /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=1"));
    expect(window.sessionStorage.getItem(KEY)).toBeNull();
  } finally { window.location = original; }
});
