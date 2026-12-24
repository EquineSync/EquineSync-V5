// FF-28-R001 Unread (inside COMMS_FEATURES=messages_navigation, with opened_state on too): the staff inbox read as
// Unread asks the server for only the messages this reader was sent and hasn't opened, and says so in its heading and
// its empty state.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", full_name: "Viewing Manager" } }) }));
const mockDraft = {};
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { _expectedUser: "manager", _expectedBarn: "barn" };
  return { __esModule: true, default: (options) => { mockDraft.onLock = options.onLock; mockDraft.onSuccess = options.onSuccess;
    return { requestContext, recovery: { ready: true }, busy: false, pending: Boolean(mockDraft.pending) }; } };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, clearDisplay: () => {} }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);
jest.mock("../components/MessageOutcomes", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

const EMPTY = "No messages yet.";
const message = (id, extra = {}) => ({ id, subject: `Subject ${id}`, body: `Body ${id}`, from_user_id: "owner", from_name: "Olive Owner",
  visibility: "staff_only", created_at: "2026-11-01", attachments: [], read_by: [], ...extra });

const listCalls = () => api.get.mock.calls.filter(([path]) => path === "/messages");
const show = (view) => render(<MemoryRouter initialEntries={["/messaging"]}><Routes>
  <Route path="/messaging" element={<Messaging view={view} />} /></Routes></MemoryRouter>);

test("read as Unread, it asks for unread messages only, and lists what comes back", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")] : [] }));
  show("unread");
  expect(await screen.findByText("Subject m1")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Unread Messages" })).toBeInTheDocument();
  expect(listCalls()[0][1]).toEqual(expect.objectContaining({ params: { view: "unread" }, _expectedUser: "manager" }));
});

test("with nothing unread it says so, never that there are no messages", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: [] }));
  show("unread");
  expect(await screen.findByText("No unread messages.")).toBeInTheDocument();
  expect(screen.queryByText(EMPTY)).toBeNull();
});

test("without a view the inbox is read as before", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: [] }));
  show(undefined);
  expect(await screen.findByText(EMPTY)).toBeInTheDocument();
  expect(listCalls()[0][1]).not.toHaveProperty("params");
  expect(screen.getByRole("heading", { name: "Inbox" })).toBeInTheDocument();
});

test("each unread message opens its conversation, staying in Unread", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")] : [] }));
  show("unread");
  expect(await screen.findByRole("link", { name: "Open conversation: Subject m1" })).toHaveAttribute("href", "/messaging/unread?conversation=m1");
});

test("a message with a blank subject is named as having none, so each link says where it goes", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1", { subject: "   " }), message("m2", { subject: null })] : [] }));
  show("unread");
  const links = await screen.findAllByRole("link", { name: "Open conversation: no subject" });
  expect(links.map((link) => link.getAttribute("href"))).toEqual(["/messaging/unread?conversation=m1", "/messaging/unread?conversation=m2"]);
});

test("the inbox as before has no such link", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")] : [] }));
  show(undefined);
  await screen.findByText("Subject m1");
  expect(screen.queryByRole("link", { name: /Open conversation/ })).toBeNull();
});

test("a conversation opened from Unread goes back to Unread, and Unread is read again once, when its opens are recorded", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")]
    : path === "/messages/m1/conversation" ? { messages: [message("m1", { opened_by: [] }), message("m2", { opened_by: [] })] } : [] }));
  api.post.mockResolvedValue({ data: { recorded: true } });
  render(<MemoryRouter initialEntries={["/messaging/unread?conversation=m1"]}><Routes>
    <Route path="/messaging/unread" element={<Messaging view="unread" />} /></Routes></MemoryRouter>);
  expect(await screen.findByRole("link", { name: "Back to Unread Messages" })).toHaveAttribute("href", "/messaging/unread");
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages/m2/opened", { expected_version: 1 }, expect.anything()));
  await waitFor(() => expect(listCalls()).toHaveLength(2));
  await new Promise((r) => setTimeout(r, 20));
  expect(listCalls()).toHaveLength(2);   // once for the conversation, not once per message
});

test("an open that never answers holds back reading Unread again for at most 15 seconds", async () => {
  jest.useFakeTimers();
  try {
    api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")]
      : path === "/messages/m1/conversation" ? { messages: [message("m1", { opened_by: [] }), message("m2", { opened_by: [] })] } : [] }));
    api.post.mockImplementation((path) => (path === "/messages/m2/opened" ? new Promise(() => {}) : Promise.resolve({ data: { recorded: true } })));
    render(<MemoryRouter initialEntries={["/messaging/unread?conversation=m1"]}><Routes>
      <Route path="/messaging/unread" element={<Messaging view="unread" />} /></Routes></MemoryRouter>);
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages/m2/opened", { expected_version: 1 }, expect.anything()));
    const before = listCalls().length;
    await act(async () => { jest.advanceTimersByTime(13000); });
    expect(listCalls()).toHaveLength(before);
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(listCalls()).toHaveLength(before + 1);
  } finally {
    jest.useRealTimers();
  }
});

test("opens recorded only after 15 seconds still read Unread again, once", async () => {
  jest.useFakeTimers();
  try {
    api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")]
      : path === "/messages/m1/conversation" ? { messages: [message("m1", { opened_by: [] }), message("m2", { opened_by: [] })] } : [] }));
    api.post.mockImplementation((path) => new Promise((resolve) => setTimeout(() => resolve({ data: { recorded: true } }),
      path === "/messages/m1/opened" ? 20000 : 22000)));
    render(<MemoryRouter initialEntries={["/messaging/unread?conversation=m1"]}><Routes>
      <Route path="/messaging/unread" element={<Messaging view="unread" />} /></Routes></MemoryRouter>);
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    const before = listCalls().length;
    await act(async () => { jest.advanceTimersByTime(16000); });
    expect(listCalls()).toHaveLength(before);
    await act(async () => { jest.advanceTimersByTime(5000); });
    expect(listCalls()).toHaveLength(before + 1);
    await act(async () => { jest.advanceTimersByTime(30000); });
    expect(listCalls()).toHaveLength(before + 1);
  } finally {
    jest.useRealTimers();
  }
});

test("closing the conversation before its opens are recorded still reads Unread again", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")]
    : path === "/messages/m1/conversation" ? { messages: [message("m1", { opened_by: [] })] } : [] }));
  let release;
  api.post.mockImplementation(() => new Promise((resolve) => { release = resolve; }));
  render(<MemoryRouter initialEntries={["/messaging/unread?conversation=m1"]}><Routes>
    <Route path="/messaging/unread" element={<Messaging view="unread" />} /></Routes></MemoryRouter>);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  fireEvent.click(screen.getByRole("link", { name: "Back to Unread Messages" }));
  await waitFor(() => expect(screen.queryByTestId("message-conversation")).toBeNull());
  const before = listCalls().length;
  await act(async () => { release({ data: { recorded: true } }); });
  await waitFor(() => expect(listCalls()).toHaveLength(before + 1));
});

test("leaving the page before its opens are recorded reads nothing more", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")]
    : path === "/messages/m1/conversation" ? { messages: [message("m1", { opened_by: [] })] } : [] }));
  let release;
  api.post.mockImplementation(() => new Promise((resolve) => { release = resolve; }));
  const { unmount } = render(<MemoryRouter initialEntries={["/messaging/unread?conversation=m1"]}><Routes>
    <Route path="/messaging/unread" element={<Messaging view="unread" />} /></Routes></MemoryRouter>);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const before = listCalls().length;
  unmount();
  release({ data: { recorded: true } });
  await new Promise((r) => setTimeout(r, 20));
  expect(listCalls()).toHaveLength(before);
});

test("Unread no longer offered (404) says so, rather than that messages couldn't be loaded, and clears what was shown", async () => {
  let gone = false;
  api.get.mockImplementation((path) => (path === "/messages/m1/conversation" ? Promise.resolve({ data: { messages: [message("m1", { opened_by: [] })] } })
    : path !== "/messages" ? Promise.resolve({ data: [] })
    : gone ? Promise.reject({ response: { status: 404 } }) : Promise.resolve({ data: [message("m1")] })));
  let record;
  api.post.mockImplementation(() => new Promise((resolve) => { record = resolve; }));
  render(<MemoryRouter initialEntries={["/messaging/unread?conversation=m1"]}><Routes>
    <Route path="/messaging/unread" element={<Messaging view="unread" />} /></Routes></MemoryRouter>);
  await screen.findByTestId("message-row-m1");
  await waitFor(() => expect(record).toBeDefined());
  gone = true;
  await act(async () => { record({ data: { recorded: true } }); });
  // The reload after the open is refused: said in the status line that is always on the page, and the rows go.
  const notice = await screen.findByText("Unread messages aren't available now. Open All Messages from the menu.");
  expect(notice).toHaveAttribute("role", "status");
  expect(notice.className).toContain("empty:mb-0");   // the always-present status line, not a notice added with its text
  expect(screen.queryByTestId("message-row-m1")).toBeNull();
  expect(screen.queryByText("Messages couldn't be loaded. Nothing has been changed. Try again.")).toBeNull();
});

// Section 2 of #1701 comment 7667143793: Mark all as read.
const MARKED = "Everything in Unread when this list was loaded is now marked as read.";

test("Unread offers Mark all as read: once kept, Unread is read again, and with nothing left focus moves to the inbox heading", async () => {
  let marked = false;
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? (marked ? [] : [message("m1")]) : [],
    headers: path === "/messages" ? { "x-unread-as-of": "2026-12-13T15:00:00.000000+00:00" } : {} }));
  api.post.mockImplementation((path) => { if (path === "/messages/unread/mark-all-read") marked = true; return Promise.resolve({ data: {} }); });
  show("unread");
  const button = await screen.findByRole("button", { name: "Mark all as read" });
  button.focus();
  const before = listCalls().length;
  fireEvent.click(button);
  expect(await screen.findByText("No unread messages.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/messages/unread/mark-all-read", { as_of: "2026-12-13T15:00:00.000000+00:00" },
    expect.objectContaining({ _expectedUser: "manager", _expectedBarn: "barn" }));
  expect(listCalls()).toHaveLength(before + 1);
  expect(listCalls()[before][1]).toEqual(expect.objectContaining({ params: { view: "unread" } }));
  expect(screen.getByText(MARKED)).toHaveAttribute("role", "status");
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Inbox" })));
});

test("the inbox as before, and Unread with nothing in it, offer no Mark all as read", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")] : [] }));
  const { unmount } = show(undefined);
  await screen.findByText("Subject m1");
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
  unmount();
  api.get.mockImplementation(() => Promise.resolve({ data: [] }));
  show("unread");
  await screen.findByText("No unread messages.");
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
});

test("Unread that couldn't be read offers no Mark all as read", async () => {
  api.get.mockImplementation((path) => (path === "/messages" ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: [] })));
  show("unread");
  await screen.findByRole("button", { name: "Retry" });
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
});

test("a list read that says no time offers no Mark all as read", async () => {
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message("m1")] : [] }));
  show("unread");
  await screen.findByText("Subject m1");
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
});

test("a fresh read of the list replaces the time Mark all as read sends", async () => {
  // Marked once; the reload after it shows a newer message, read later: marking again names that later read.
  let later = false;
  const stamp = () => (later ? "2026-12-13T16:00:00.000000+00:00" : "2026-12-13T15:00:00.000000+00:00");
  api.get.mockImplementation((path) => Promise.resolve({ data: path === "/messages" ? [message(later ? "m2" : "m1")] : [],
    headers: path === "/messages" ? { "x-unread-as-of": stamp() } : {} }));
  api.post.mockImplementation(() => { later = true; return Promise.resolve({ data: {} }); });
  show("unread");
  await screen.findByText("Subject m1");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  await screen.findByText("Subject m2");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  expect(api.post.mock.calls.map(([, body]) => body)).toEqual([
    { as_of: "2026-12-13T15:00:00.000000+00:00" }, { as_of: "2026-12-13T16:00:00.000000+00:00" }]);
});
