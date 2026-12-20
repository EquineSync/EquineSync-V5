// FF-28-R001 Unread (inside COMMS_FEATURES=messages_navigation, with opened_state on too): the participant inbox read as
// Unread asks the server for only the conversations with a message this reader was sent and hasn't opened, and says so
// in its heading, its empty state and a page with none among the rows it read.
import React from "react";
import { webcrypto } from "crypto";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
let mockActor, mockRestore, mockReady, mockRecoveryOptions, mockReviewed, mockRetained;
const mockGuardLeave = jest.fn(action => action());
const mockPreserve = jest.fn(), mockComplete = jest.fn(), mockDispatch = jest.fn(), mockInspect = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor?.barn_id }, SESSION_INVALIDATED_EVENT: "test-session-invalidated" }));
jest.mock("../lib/recoveryLifecycle", () => ({ sealRecovery: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => {
  const React = require("react"); mockRecoveryOptions = options;
  const [opened, setOpened] = React.useState(!mockRestore);
  React.useEffect(() => { if (mockRestore) options.onRestore(mockRestore); setOpened(true); }, []);
  return { guardLocalLeave: mockGuardLeave, completionReviewed: mockReviewed, retainedCopies: mockRetained, ready: mockReady && opened, status: mockReady ? "ready" : "preparing", preserve: mockPreserve, complete: mockComplete, dispatchPreparedReply: mockDispatch, inspectPreparedReply: mockInspect };
} }));
import ParticipantInbox from "./ParticipantInbox";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";
const V = "a".repeat(64);
const dto = (root = "root", extra = {}) => ({ conversation_id: root, root_message_id: root, context: { barn_id: "barn", label: "Cedar" }, context_version: V,
 participants: [{ name: "Trainer", is_self: false }, { name: "Owner", is_self: true }], messages: [{ id: root, author: { name: "Trainer", is_self: false }, subject: "Plan", body: "Authorized private content", created_at: "2026-10-19T01:00:00Z", state: "stored", attachments: [] }], capabilities: { reply: true, acknowledge: false, download_attachments: false }, ...extra });
const receipt = (root = "root", parent = "root") => ({ state: "completed", result: { id: "reply-1", conversation_id: root, parent_message_id: parent }, outcome: "stored_in_app", notification: { status: "not_emitted" }, external_channels: "not_requested" });
let thread, descriptors, listResult, getDetail, getDrafts;
function mount(path, view) { return render(<MemoryRouter initialEntries={[path]}><ParticipantInbox view={view} /></MemoryRouter>); }
beforeEach(() => {
 jest.clearAllMocks(); mockGuardLeave.mockImplementation(action => action()); mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" }; mockRestore = null; mockReady = true; mockRecoveryOptions = undefined; mockReviewed = false; mockRetained = false;
 Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
 mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); mockDispatch.mockResolvedValue(true); mockInspect.mockResolvedValue({state:"prepared"});
 thread = dto(); descriptors = []; listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null };
 getDetail = () => Promise.resolve({ data: thread }); getDrafts = () => Promise.resolve({ data: { drafts: descriptors, has_more: false, next_after: null } });
 api.get.mockImplementation((url, config) => {
  if (url === "/messages/inbox") return Promise.resolve({ data: listResult });
  if (url === "/messages/conversation") return getDetail(config);
  if (url === "/recovery-drafts") return getDrafts(config);
  if (url === "/messages/conversation/reply-receipts") return Promise.resolve({ data: receipt() });
  throw new Error("Unrecognized read "+url);
 });
 api.post.mockResolvedValue({ data: receipt() });
});
const listParams = () => api.get.mock.calls.filter(([url]) => url === "/messages/inbox").map(([, config]) => config.params);

test("read as Unread, it asks the server for unread conversations only, and says so", async () => {
  mount("/messaging/unread", "unread");
  expect(await screen.findByRole("heading", { name: "Unread messages" })).toBeInTheDocument();
  expect(await screen.findByText("Plan")).toBeInTheDocument();
  expect(listParams()[0]).toEqual({ limit: 25, view: "unread" });
});

test("with nothing unread it says so, never that there are no conversations", async () => {
  listResult = { scope: "ordinary_addressed", state: "empty", items: [], next_cursor: null };
  mount("/messaging/unread", "unread");
  expect(await screen.findByText("No unread conversations.")).toBeInTheDocument();
  expect(screen.queryByText("No authorized conversations in this context yet.")).toBeNull();
});

test("a page with none unread among the rows read says so, and Show more reads on as Unread", async () => {
  listResult = { scope: "ordinary_addressed", state: "partial_page", items: [], next_cursor: "next-page" };
  mount("/messaging/unread", "unread");
  expect(await screen.findByText("None of the conversations checked so far are unread. Show more to check older ones.")).toBeInTheDocument();
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null };
  fireEvent.click(screen.getByRole("button", { name: "Show more conversations" }));
  expect(await screen.findByText("Plan")).toBeInTheDocument();
  expect(listParams()[1]).toEqual({ limit: 25, view: "unread", cursor: "next-page" });
});

test("without a view the inbox is read as before", async () => {
  mount("/messaging", undefined);
  expect(await screen.findByRole("heading", { name: "Messages" })).toBeInTheDocument();
  expect(listParams()[0]).toEqual({ limit: 25 });
});

test("an unread conversation opens within Unread, and its page goes back to Unread", async () => {
  mount("/messaging/unread", "unread");
  expect(await screen.findByRole("link", { name: /Plan/ })).toHaveAttribute("href", "/messaging/unread?conversation=root");
});

test("a conversation opened from Unread goes back to Unread, and Unread is read again once, when its opens are recorded", async () => {
  thread = { ...dto(), capabilities: { ...dto().capabilities, record_open: true } };
  thread.messages[0].opened = false;
  api.post.mockResolvedValue({ data: { recorded: true } });
  mount("/messaging/unread?conversation=root", "unread");
  expect(await screen.findByRole("link", { name: "Back to unread messages" })).toHaveAttribute("href", "/messaging/unread");
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages/root/opened", { expected_version: 1 }, expect.anything()));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages/root/opened", { expected_version: 1 }, expect.anything()));
  await waitFor(() => expect(listParams()).toHaveLength(2));
  await new Promise((r) => setTimeout(r, 20));
  expect(listParams()).toHaveLength(2);   // once for the conversation, not once per message
});

test("an open that never answers holds back reading Unread again for at most 15 seconds", async () => {
  jest.useFakeTimers();
  try {
    thread = { ...dto(), capabilities: { ...dto().capabilities, record_open: true } };
    thread.messages = [{ ...thread.messages[0], opened: false },
      { ...thread.messages[0], id: "second", parent_message_id: "root", opened: false, created_at: "2026-10-19T02:00:00Z" }];
    api.post.mockImplementation((path) => (path === "/messages/second/opened" ? new Promise(() => {}) : Promise.resolve({ data: { recorded: true } })));
    mount("/messaging/unread?conversation=root", "unread");
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/messages/second/opened", { expected_version: 1 }, expect.anything()));
    const before = listParams().length;
    await act(async () => { jest.advanceTimersByTime(13000); });
    expect(listParams()).toHaveLength(before);
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(listParams()).toHaveLength(before + 1);
  } finally {
    jest.useRealTimers();
  }
});

test("an open recorded only after 15 seconds still reads Unread again, once", async () => {
  jest.useFakeTimers();
  try {
    thread = { ...dto(), capabilities: { ...dto().capabilities, record_open: true } };
    thread.messages[0].opened = false;
    api.post.mockImplementation(() => new Promise((resolve) => setTimeout(() => resolve({ data: { recorded: true } }), 20000)));
    mount("/messaging/unread?conversation=root", "unread");
    await waitFor(() => expect(api.post).toHaveBeenCalled());
    const before = listParams().length;
    await act(async () => { jest.advanceTimersByTime(16000); });
    expect(listParams()).toHaveLength(before);
    await act(async () => { jest.advanceTimersByTime(5000); });
    expect(listParams()).toHaveLength(before + 1);
    await act(async () => { jest.advanceTimersByTime(30000); });
    expect(listParams()).toHaveLength(before + 1);
  } finally {
    jest.useRealTimers();
  }
});

test("closing the conversation before its open is recorded still reads Unread again", async () => {
  thread = { ...dto(), capabilities: { ...dto().capabilities, record_open: true } };
  thread.messages[0].opened = false;
  let release;
  api.post.mockImplementation(() => new Promise((resolve) => { release = resolve; }));
  mount("/messaging/unread?conversation=root", "unread");
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  fireEvent.click(screen.getByRole("link", { name: "Back to unread messages" }));
  const before = listParams().length;
  release({ data: { recorded: true } });
  await waitFor(() => expect(listParams()).toHaveLength(before + 1));
});

test("leaving the page before its open is recorded reads nothing more", async () => {
  thread = { ...dto(), capabilities: { ...dto().capabilities, record_open: true } };
  thread.messages[0].opened = false;
  let release;
  api.post.mockImplementation(() => new Promise((resolve) => { release = resolve; }));
  const page = mount("/messaging/unread?conversation=root", "unread");
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const before = listParams().length;
  page.unmount();
  await act(async () => { release({ data: { recorded: true } }); });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
  expect(listParams()).toHaveLength(before);
});

test("Unread no longer offered (404) says so, and seals nothing", async () => {
  api.get.mockImplementation((url) => (url === "/messages/inbox" ? Promise.reject({ response: { status: 404 } }) : Promise.resolve({ data: {} })));
  mount("/messaging/unread", "unread");
  const notice = await screen.findByText("Unread messages aren't available now. Open All Messages from the menu.");
  // Said in Unread's status line, which is on the page before the answer comes, and with no Retry: a retry can't change it.
  expect(notice).toHaveAttribute("role", "status");
  expect(notice.className).toContain("empty:hidden");
  expect(screen.queryByRole("button", { name: "Retry Messages" })).toBeNull();
  expect(sealRecovery).not.toHaveBeenCalled();
});

// Section 2 of #1701 comment 7667143793: Mark all as read.
const MARKED = "Everything in Unread when this list was loaded is now marked as read.";

test("Unread offers Mark all as read: once kept, Unread is read again, and with nothing left focus moves to the list heading", async () => {
  listResult = { ...listResult, unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  const button = await screen.findByRole("button", { name: "Mark all as read" });
  button.focus();
  api.post.mockResolvedValue({ data: { marked_through: "2026-12-13T15:00:00.000000+00:00" } });
  listResult = { scope: "ordinary_addressed", state: "empty", items: [], next_cursor: null, unread_as_of: "2026-12-13T16:00:00.000000+00:00" };
  const before = listParams().length;
  fireEvent.click(button);
  expect(await screen.findByText("No unread conversations.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith("/messages/unread/mark-all-read", { as_of: "2026-12-13T15:00:00.000000+00:00" },
    { _expectedUser: "owner", _expectedBarn: "barn" });
  expect(listParams()).toHaveLength(before + 1);
  expect(listParams()[before]).toEqual({ limit: 25, view: "unread" });
  expect(screen.getByText(MARKED)).toHaveAttribute("role", "status");
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Conversations" })));
});

test("a page with none unread shown yet, but older conversations to check, still offers Mark all as read", async () => {
  listResult = { scope: "ordinary_addressed", state: "partial_page", items: [], next_cursor: "older", unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  expect(await screen.findByRole("button", { name: "Mark all as read" })).toBeInTheDocument();
});

test("All, and Unread with nothing unread, offer no Mark all as read", async () => {
  const { unmount } = mount("/messaging", undefined);
  await screen.findByText("Plan");
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
  unmount();
  listResult = { scope: "ordinary_addressed", state: "empty", items: [], next_cursor: null };
  mount("/messaging/unread", "unread");
  await screen.findByText("No unread conversations.");
  expect(screen.queryByRole("button", { name: "Mark all as read" })).toBeNull();
});

test("Show more keeps the first page's read time for Mark all as read", async () => {
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: "older", unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  await screen.findByText("Plan");
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto("root-2")], next_cursor: null, unread_as_of: "2026-12-13T15:30:00.000000+00:00" };
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Show more conversations" })); });
  api.post.mockResolvedValue({ data: {} });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  expect(api.post).toHaveBeenCalledWith("/messages/unread/mark-all-read", { as_of: "2026-12-13T15:00:00.000000+00:00" }, expect.anything());
});

test("a fresh read of the list replaces the time Mark all as read sends", async () => {
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null, unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  await screen.findByText("Plan");
  listResult = { ...listResult, unread_as_of: "2026-12-13T16:00:00.000000+00:00" };
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByText("Plan");
  api.post.mockResolvedValue({ data: {} });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  expect(api.post).toHaveBeenCalledWith("/messages/unread/mark-all-read", { as_of: "2026-12-13T16:00:00.000000+00:00" }, expect.anything());
});

// Review 3: a reload that briefly empties the list never takes away a failure that still stands.
test("a mark that failed is still said after the list is read again", async () => {
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null, unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  await screen.findByText("Plan");
  api.post.mockRejectedValue({ response: { status: 503 } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Messages couldn't be marked as read. Try again.");
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByRole("button", { name: "Mark all as read" });
  expect(screen.getByRole("alert")).toHaveTextContent("Messages couldn't be marked as read. Try again.");
});

test("a failure goes once a finished read leaves nothing to mark", async () => {
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null, unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  await screen.findByText("Plan");
  api.post.mockRejectedValue({ response: { status: 503 } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  await screen.findByRole("alert");
  listResult = { scope: "ordinary_addressed", state: "empty", items: [], next_cursor: null, unread_as_of: "2026-12-13T16:00:00.000000+00:00" };
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByText("No unread conversations.");
  expect(screen.queryByRole("alert")).toBeNull();
});

// Review 5: a failure that lands after a read that failed is still said: that read showed nothing either way.
test("a mark that fails after the list itself failed to read is said", async () => {
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null, unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  await screen.findByText("Plan");
  let fail;
  api.post.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  api.get.mockImplementation(url => (url === "/messages/inbox" ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: {} })));
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByRole("button", { name: "Retry Messages" });
  await act(async () => { fail({ response: { status: 503 } }); });
  expect(screen.getByText("Messages couldn't be marked as read. Try again.")).toBeInTheDocument();
});

test("a mark that fails after a finished read left nothing to mark says nothing", async () => {
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null, unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  await screen.findByText("Plan");
  let fail;
  api.post.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  listResult = { scope: "ordinary_addressed", state: "empty", items: [], next_cursor: null, unread_as_of: "2026-12-13T16:00:00.000000+00:00" };
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByText("No unread conversations.");
  await act(async () => { fail({ response: { status: 503 } }); });
  expect(screen.queryByText("Messages couldn't be marked as read. Try again.")).toBeNull();
});

test("a failure already said stays through a list read that fails", async () => {
  listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null, unread_as_of: "2026-12-13T15:00:00.000000+00:00" };
  mount("/messaging/unread", "unread");
  await screen.findByText("Plan");
  api.post.mockRejectedValue({ response: { status: 503 } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Mark all as read" })); });
  await screen.findByText("Messages couldn't be marked as read. Try again.");
  api.get.mockImplementation(url => (url === "/messages/inbox" ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: {} })));
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByRole("button", { name: "Retry Messages" });
  expect(screen.getByText("Messages couldn't be marked as read. Try again.")).toBeInTheDocument();
});
