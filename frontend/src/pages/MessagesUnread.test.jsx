// FF-28-R001 Unread (inside COMMS_FEATURES=messages_navigation, with opened_state on too): /messaging/unread shows the
// reader's own inbox, staff or participant, read as Unread. Where Unread isn't offered, the address goes to /messaging.
import React from "react";
import fs from "fs";
import path from "path";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import MessagesUnread from "./MessagesUnread";
import { resetMessageViews } from "../lib/messageViews";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("./Messaging", () => ({ view }) => <p>Staff inbox, view {String(view)}</p>);
jest.mock("./ParticipantInbox", () => ({ view }) => <p>Participant inbox, view {String(view)}</p>);
jest.mock("./Broadcasts", () => ({ BroadcastsLink: () => null }));

let views;
beforeEach(() => {
  jest.clearAllMocks();
  resetMessageViews();
  views = () => Promise.resolve({ data: { views: ["all", "unread", "drafts"] } });
  api.get.mockImplementation((url) => (url === "/messages/views" ? views() : Promise.reject(new Error(`unexpected ${url}`))));
});
const show = () => render(<MemoryRouter initialEntries={["/messaging/unread"]}><Routes>
  <Route path="/messaging/unread" element={<MessagesUnread />} />
  <Route path="/messaging" element={<p>The inbox</p>} />
</Routes></MemoryRouter>);

test("App serves Unread at /messaging/unread", () => {
  const app = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
  expect(app).toContain('<Route path="/messaging/unread" element={<MessagesUnread />} />');
});

test.each([["barn_manager", "Staff inbox, view unread"], ["groom", "Staff inbox, view unread"],
  ["horse_owner", "Participant inbox, view unread"], ["parent", "Participant inbox, view unread"]])(
  "a %s sees their own inbox read as Unread", async (role, shown) => {
    mockUser = { id: `u-${role}`, role, barn_id: "barn" };
    show();
    expect(await screen.findByText(shown)).toBeInTheDocument();
  });

test.each([
  ["the switch is off", () => Promise.reject({ response: { status: 404 } })],
  ["Unread isn't offered (opened_state off)", () => Promise.resolve({ data: { views: ["all", "drafts"] } })],
])("where %s, it goes to /messaging", async (_why, answer) => {
  mockUser = { id: "u-owner", role: "horse_owner", barn_id: "barn" };
  views = answer;
  show();
  expect(await screen.findByText("The inbox")).toBeInTheDocument();
});

test("a failed check says so, with Retry, rather than leaving the page", async () => {
  mockUser = { id: "u-mgr", role: "barn_manager", barn_id: "barn" };
  views = () => Promise.reject({ response: { status: 500 } });
  show();
  expect(await screen.findByRole("alert")).toHaveTextContent("Messages couldn't be checked.");
  views = () => Promise.resolve({ data: { views: ["all", "unread", "drafts"] } });
  // A touch target at least 44px each way.
  expect(screen.getByRole("button", { name: "Retry" }).className).toEqual(expect.stringMatching(/min-h-\[44px\].*min-w-\[44px\]/));
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Staff inbox, view unread")).toBeInTheDocument();
});

// CodeRabbit on #1995: asked again once the account is read again (resetMessageViews), a page already showing keeps
// showing until the answer comes, so a reply being written in the inbox isn't unmounted while the views are re-checked.
test("asked again once the account is read again, the inbox stays mounted until the answer, then follows it", async () => {
  mockUser = { id: "u-mgr", role: "barn_manager", barn_id: "barn" };
  show();
  expect(await screen.findByText("Staff inbox, view unread")).toBeInTheDocument();
  let answer;
  views = () => new Promise((resolve) => { answer = resolve; });
  await act(async () => { resetMessageViews(); });
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(answer).toEqual(expect.any(Function));   // asked again, and not yet answered
  expect(screen.queryByRole("status")).not.toBeInTheDocument();   // no "Checking…"
  expect(screen.getByText("Staff inbox, view unread")).toBeInTheDocument();
  await act(async () => { answer({ data: { views: ["all", "drafts"] } }); });
  expect(await screen.findByText("The inbox")).toBeInTheDocument();   // Unread no longer offered
});

test("a re-check that fails leaves the page showing what it showed", async () => {
  mockUser = { id: "u-mgr", role: "barn_manager", barn_id: "barn" };
  show();
  expect(await screen.findByText("Staff inbox, view unread")).toBeInTheDocument();
  views = () => Promise.reject({ response: { status: 500 } });
  await act(async () => { resetMessageViews(); });
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByText("Staff inbox, view unread")).toBeInTheDocument();
});
