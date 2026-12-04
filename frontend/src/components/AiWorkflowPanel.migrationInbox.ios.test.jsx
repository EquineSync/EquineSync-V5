// FF-05-R005 (R005-A): Connect Gmail in guided migration follows the same device rules as the Gmail import page
// (lib/inboxGmail.js startGmailConnect). In the iOS app Google opens in the system browser sheet and the page stays;
// the place to come back to is remembered only once the sheet has opened. The Android app can't sign in here yet.
// When Google returns to the app, Setup finishes the sign-in itself, with no route change: a route change would be
// stopped by Setup's unsaved-input guard, and "Stay" there would drop Google's single-use code.
import React from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiWorkflowPanel from "./AiWorkflowPanel";
import NativeGmailReturn from "./NativeGmailReturn";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, preserve: jest.fn(), complete: jest.fn(), guardLeave: (fn) => fn() }) }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));
let mockClient = "ios";
const mockOpen = jest.fn(async () => true);
const SCHEME = "com.googleusercontent.apps.488320470089-v6a14mf2h2gnovra3677e6o305tnbc1b";
jest.mock("../native/gmailSignIn", () => ({
  IOS_RETURN_SCHEME: "com.googleusercontent.apps.488320470089-v6a14mf2h2gnovra3677e6o305tnbc1b",
  gmailSignInClient: () => mockClient,
  openGoogleSignIn: (...args) => mockOpen(...args),
  listenForGmailReturn: async (fn) => { mockReturn = fn; return () => { mockReturn = null; }; },
}));
let mockReturn = null;

const KEY = "equinesync.inbox_gmail.return";
const CAPS = { available: true, can_connect: true, connection: null, clients: { web: true, ios: true }, ios_return_scheme: SCHEME };
const GOOGLE = "https://accounts.google.com/o/oauth2/v2/auth?client_id=ios";
let assign; let original;
const start = async (caps = CAPS) => {
  api.get.mockResolvedValue({ data: caps });
  render(<AiWorkflowPanel guidedMigration />);
  const note = await screen.findByTestId("migration-inbox");
  await act(async () => { fireEvent.click(within(note).getByRole("button", { name: "Connect Gmail" })); });   // the start has settled
  return note;
};

beforeEach(() => {
  jest.clearAllMocks(); window.sessionStorage.clear(); mockClient = "ios"; mockOpen.mockResolvedValue(true); mockReturn = null;
  api.post.mockResolvedValue({ data: { authorization_url: GOOGLE } });
  assign = jest.fn(); original = window.location; delete window.location; window.location = { ...original, assign };
});
afterEach(() => { window.location = original; });

test("in the iOS app Connect Gmail opens Google in the system browser sheet, stays on Setup and remembers to come back", async () => {
  const note = await start();
  await waitFor(() => expect(mockOpen).toHaveBeenCalledWith(GOOGLE));
  expect(api.post.mock.calls).toEqual([["/inbox/gmail/connect/start", { client: "ios" }]]);
  await waitFor(() => expect(window.sessionStorage.getItem(KEY)).toBe("migration"));
  expect(assign).not.toHaveBeenCalled();
  await waitFor(() => expect(within(note).getByRole("button", { name: "Connect Gmail" })).toBeEnabled());   // the page stays usable
});

test("when the iOS sheet can't open, the guide says so and remembers nothing", async () => {
  mockOpen.mockResolvedValue(false);
  const note = await start();
  expect(await within(note).findByRole("alert")).toHaveTextContent("Gmail sign-in could not be started.");
  expect(window.sessionStorage.getItem(KEY)).toBeNull(); expect(assign).not.toHaveBeenCalled();
});

test.each([
  ["the server has no iOS sign-in set up", { ...CAPS, clients: { web: true, ios: false } }, "Gmail sign-in from the iOS app isn't set up here yet. Connect from the EquineSync website instead."],
  ["the server's return scheme isn't this app's", { ...CAPS, ios_return_scheme: "com.googleusercontent.apps.other" }, "This version of the app can't sign in to Gmail with this server. Update the app, or connect from the EquineSync website."],
])("in the iOS app, when %s, nothing is started", async (_why, caps, words) => {
  const note = await start(caps);
  expect(await within(note).findByRole("alert")).toHaveTextContent(words);
  expect(api.post).not.toHaveBeenCalled(); expect(mockOpen).not.toHaveBeenCalled(); expect(window.sessionStorage.getItem(KEY)).toBeNull();
});

test("in the Android app Connect Gmail points to the website and starts nothing", async () => {
  mockClient = null;
  const note = await start();
  expect(await within(note).findByRole("alert")).toHaveTextContent("On Android, connect Gmail from the EquineSync website for now.");
  expect(api.post).not.toHaveBeenCalled(); expect(mockOpen).not.toHaveBeenCalled(); expect(window.sessionStorage.getItem(KEY)).toBeNull();
});

// The app as it is mounted: the return listener beside the routes, Setup's guide on its own route.
function Where() { const l = useLocation(); return <p data-testid="where">{l.pathname}{l.search}</p>; }
const STATE = "s".repeat(20);
const DONE = { data: { connection: { id: "inbox_1", account_email: "office@gmail.example", status: "active", scope: "https://www.googleapis.com/auth/gmail.readonly" } } };
const tree = (guide) => (
  <MemoryRouter initialEntries={["/setup/facility"]}>
    <NativeGmailReturn />
    <Routes>
      <Route path="/setup/facility" element={<>{guide && <AiWorkflowPanel guidedMigration />}<input aria-label="Barn name" /><Where /></>} />
      <Route path="*" element={<Where />} />
    </Routes>
  </MemoryRouter>);
// Setup with the sheet open: Connect Gmail was pressed and Google is showing.
const sheetOpen = async () => {
  api.get.mockResolvedValue({ data: CAPS });
  render(tree(true));
  const note = await screen.findByTestId("migration-inbox");
  await act(async () => { fireEvent.click(within(note).getByRole("button", { name: "Connect Gmail" })); });
  expect(window.sessionStorage.getItem(KEY)).toBe("migration");
  await waitFor(() => expect(mockReturn).toBeTruthy());
  api.post.mockClear();
  return note;
};

test("Google's return to the iOS app is finished on Setup itself: one completion, no route change, and the guide then says Gmail is connected", async () => {
  const note = await sheetOpen();
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = () => resolve(DONE); }));
  await act(async () => { mockReturn({ code: "abc", state: STATE, error: null }); });
  expect(within(note).getByRole("status")).toHaveTextContent("Finishing Gmail sign-in…");
  expect(within(note).getByRole("button", { name: "Connect Gmail" })).toBeDisabled();   // not started twice while finishing
  await act(async () => { finish(); });
  expect(note).toHaveTextContent("Gmail is connected (read-only) as office@gmail.example");
  expect(within(note).getByRole("status")).toHaveTextContent("Gmail is connected (read-only).");
  expect(within(note).getByRole("status")).toHaveFocus();                      // the button that held focus is gone
  expect(within(note).queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
  expect(api.post.mock.calls).toEqual([["/inbox/gmail/connect/complete", { code: "abc", state: STATE }]]);
  expect(api.get).toHaveBeenCalledTimes(1);                                    // the answer names the connection: nothing is read again
  expect(screen.getByTestId("where")).toHaveTextContent(/^\/setup\/facility$/);   // never left Setup, so its unsaved input is untouched
  expect(window.sessionStorage.getItem(KEY)).toBeNull();
});

test("a sign-in refused in the iOS sheet says so on Setup and completes nothing", async () => {
  const note = await sheetOpen();
  await act(async () => { mockReturn({ code: null, state: null, error: "access_denied" }); });
  expect(within(note).getByRole("alert")).toHaveTextContent("You didn't allow access, so nothing was connected.");
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("where")).toHaveTextContent(/^\/setup\/facility$/);
  expect(within(note).getByRole("button", { name: "Connect Gmail" })).toBeEnabled();
  expect(window.sessionStorage.getItem(KEY)).toBeNull();
});

test("a return without a code says the sign-in didn't finish", async () => {
  const note = await sheetOpen();
  await act(async () => { mockReturn({ code: null, state: STATE, error: null }); });
  expect(within(note).getByRole("alert")).toHaveTextContent("Gmail sign-in didn't finish, so nothing was connected.");
  expect(api.post).not.toHaveBeenCalled();
});

test("a sign-in the server can't confirm says so on Setup, which still offers Connect Gmail", async () => {
  const note = await sheetOpen();
  api.post.mockRejectedValue({ response: { data: { detail: "That sign-in has expired; start again." } } });
  await act(async () => { mockReturn({ code: "abc", state: STATE, error: null }); });
  expect(await within(note).findByRole("alert")).toHaveTextContent("That sign-in has expired; start again.");
  expect(within(note).getByRole("status")).toBeEmptyDOMElement();
  expect(within(note).getByRole("button", { name: "Connect Gmail" })).toBeEnabled();
  expect(screen.getByTestId("where")).toHaveTextContent(/^\/setup\/facility$/);
});

test("a return from a sign-in that didn't start on Setup goes to the callback page, though the guide is on screen", async () => {
  api.get.mockResolvedValue({ data: CAPS });
  render(tree(true));
  await screen.findByTestId("migration-inbox");
  await waitFor(() => expect(mockReturn).toBeTruthy());
  await act(async () => { mockReturn({ code: "abc", state: STATE, error: null }); });   // nothing remembered: started on the Gmail import page
  expect(screen.getByTestId("where")).toHaveTextContent(`/settings/inbox/gmail/callback?code=abc&state=${STATE}`);
  expect(api.post).not.toHaveBeenCalled();
});

test("with Setup's guide no longer on screen, the return goes to the callback page and the place is left for it to follow", async () => {
  api.get.mockResolvedValue({ data: CAPS });
  const view = render(tree(true));
  await screen.findByTestId("migration-inbox");
  await waitFor(() => expect(mockReturn).toBeTruthy());
  window.sessionStorage.setItem(KEY, "migration");                             // a sign-in started here…
  view.rerender(tree(false));                                                  // …and the guide then left the screen
  expect(screen.queryByTestId("migration-inbox")).not.toBeInTheDocument();
  await act(async () => { mockReturn({ code: "abc", state: STATE, error: null }); });
  expect(screen.getByTestId("where")).toHaveTextContent(`/settings/inbox/gmail/callback?code=abc&state=${STATE}`);
  expect(window.sessionStorage.getItem(KEY)).toBe("migration");
  expect(api.post).not.toHaveBeenCalled();
});

test("finishing a sign-in doesn't take focus from a field the person moved to meanwhile", async () => {
  const note = await sheetOpen();
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = () => resolve(DONE); }));
  await act(async () => { mockReturn({ code: "abc", state: STATE, error: null }); });
  screen.getByLabelText("Barn name").focus();                                  // typing in Setup while it finishes
  await act(async () => { finish(); });
  expect(within(note).getByRole("status")).toHaveTextContent("Gmail is connected (read-only).");
  expect(screen.getByLabelText("Barn name")).toHaveFocus();
});
