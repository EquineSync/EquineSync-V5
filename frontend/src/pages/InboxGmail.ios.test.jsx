import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import InboxGmail from "./InboxGmail";
import NativeGmailReturn from "../components/NativeGmailReturn";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() } }));
let mockClient = "ios";
let mockReturn = null;
let mockListens = 0;
const mockOpen = jest.fn(async () => true);
const SCHEME = "com.googleusercontent.apps.488320470089-v6a14mf2h2gnovra3677e6o305tnbc1b";
jest.mock("../native/gmailSignIn", () => ({
  IOS_RETURN_SCHEME: "com.googleusercontent.apps.488320470089-v6a14mf2h2gnovra3677e6o305tnbc1b",
  gmailSignInClient: () => mockClient,
  openGoogleSignIn: (...a) => mockOpen(...a),
  listenForGmailReturn: async (fn) => { mockListens += 1; mockReturn = fn; return () => { mockReturn = null; }; },
}));

const CAPS = { available: true, can_connect: true, recurrence_job_enabled: false, connection: null, limits: {} };
const serve = (caps) => api.get.mockImplementation(async (url) => {
  if (url === "/inbox/gmail/capabilities") return { data: caps };
  return { data: {} };
});
function Where() { const l = useLocation(); return <p data-testid="where">{l.pathname}{l.search}</p>; }

beforeEach(() => { jest.clearAllMocks(); mockClient = "ios"; mockReturn = null; mockListens = 0; });

test("in the iOS app, sign-in starts with the iOS client and opens Google in the system browser sheet", async () => {
  serve({ ...CAPS, clients: { web: true, ios: true }, ios_return_scheme: SCHEME });
  api.post.mockResolvedValue({ data: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?client_id=ios" } });
  const assign = jest.fn();
  const original = window.location;
  delete window.location; window.location = { ...original, assign };
  try {
    render(<MemoryRouter><InboxGmail /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
    await waitFor(() => expect(mockOpen).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?client_id=ios"));
    expect(api.post).toHaveBeenCalledWith("/inbox/gmail/connect/start", { client: "ios" });
    expect(assign).not.toHaveBeenCalled();
  } finally { window.location = original; }
});

test("in the iOS app without an iOS client configured, it says so and starts nothing", async () => {
  serve({ ...CAPS, clients: { web: true, ios: false } });
  render(<MemoryRouter><InboxGmail /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
  expect(await screen.findByText(/isn't set up here yet/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("an iOS client whose return scheme this build doesn't register starts nothing", async () => {
  serve({ ...CAPS, clients: { web: true, ios: true }, ios_return_scheme: "com.googleusercontent.apps.999-other" });
  render(<MemoryRouter><InboxGmail /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
  expect(await screen.findByText(/This version of the app can't sign in to Gmail/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  expect(mockOpen).not.toHaveBeenCalled();
});

test("in the Android app, sign-in points to the website and starts nothing", async () => {
  mockClient = null;
  serve({ ...CAPS, clients: { web: true, ios: true }, ios_return_scheme: SCHEME });
  render(<MemoryRouter><InboxGmail /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
  expect(await screen.findByText(/On Android, connect Gmail from the EquineSync website/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a system browser that can't open is reported", async () => {
  serve({ ...CAPS, clients: { web: true, ios: true }, ios_return_scheme: SCHEME });
  api.post.mockResolvedValue({ data: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth" } });
  mockOpen.mockResolvedValueOnce(false);
  render(<MemoryRouter><InboxGmail /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
  expect(await screen.findByText("Gmail sign-in could not be started.")).toBeInTheDocument();
});

test("Google's return to the app goes to the in-app callback with code and state", async () => {
  render(<MemoryRouter initialEntries={["/dashboard"]}><NativeGmailReturn />
    <Routes><Route path="*" element={<Where />} /></Routes></MemoryRouter>);
  await waitFor(() => expect(mockReturn).toBeTruthy());
  act(() => mockReturn({ code: "c1", state: "s1", error: null }));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/settings/inbox/gmail/callback?code=c1&state=s1"));
});

test("the return listener is registered once, not again on every page change", async () => {
  let go = null;
  function Nav() { go = useNavigate(); return null; }
  render(<MemoryRouter initialEntries={["/dashboard"]}><Nav /><NativeGmailReturn />
    <Routes><Route path="*" element={<Where />} /></Routes></MemoryRouter>);
  await waitFor(() => expect(mockReturn).toBeTruthy());
  act(() => go("/horses"));
  act(() => go("/settings"));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/settings"));
  expect(mockListens).toBe(1);
  act(() => mockReturn({ code: "c9", state: "s9", error: null }));
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/settings/inbox/gmail/callback?code=c9&state=s9"));
});
