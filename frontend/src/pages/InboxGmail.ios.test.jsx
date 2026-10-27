import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import InboxGmail from "./InboxGmail";
import NativeGmailReturn from "../components/NativeGmailReturn";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), delete: jest.fn() } }));
let mockClient = "ios";
let mockReturn = null;
const mockOpen = jest.fn(async () => true);
jest.mock("../native/gmailSignIn", () => ({
  gmailSignInClient: () => mockClient,
  openGoogleSignIn: (...a) => mockOpen(...a),
  listenForGmailReturn: async (fn) => { mockReturn = fn; return () => { mockReturn = null; }; },
}));

const CAPS = { available: true, can_connect: true, recurrence_job_enabled: false, connection: null, limits: {} };
const serve = (caps) => api.get.mockImplementation(async (url) => {
  if (url === "/inbox/gmail/capabilities") return { data: caps };
  return { data: {} };
});
function Where() { const l = useLocation(); return <p data-testid="where">{l.pathname}{l.search}</p>; }

beforeEach(() => { jest.clearAllMocks(); mockClient = "ios"; mockReturn = null; });

test("in the iOS app, sign-in starts with the iOS client and opens Google in the system browser sheet", async () => {
  serve({ ...CAPS, clients: { web: true, ios: true } });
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

test("in the Android app, sign-in points to the website and starts nothing", async () => {
  mockClient = null;
  serve({ ...CAPS, clients: { web: true, ios: true } });
  render(<MemoryRouter><InboxGmail /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "Connect Gmail" }));
  expect(await screen.findByText(/On Android, connect Gmail from the EquineSync website/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a system browser that can't open is reported", async () => {
  serve({ ...CAPS, clients: { web: true, ios: true } });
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
  mockReturn({ code: "c1", state: "s1", error: null });
  await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/settings/inbox/gmail/callback?code=c1&state=s1"));
});
