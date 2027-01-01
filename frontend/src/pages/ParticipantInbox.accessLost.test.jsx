// FF-31-R006 PR 1 (founder F-4 via the lead's Q23): a message.received notice opens /messaging?conversation=<id>, and
// after the reader loses access (they leave the barn, their membership ends, or they are taken off the conversation)
// that link opens a safe state. The owner page says in words that the conversation is unavailable (its own wording,
// kept: the lead's Q5), shows none of it, doesn't retry by itself, and the rest of Messages still works. A conversation
// already open is cleared when a read of it is refused. main already does this; these tests pin it.
import React from "react";
import { webcrypto } from "crypto";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor?.barn_id }, SESSION_INVALIDATED_EVENT: "test-session-invalidated" }));
jest.mock("../lib/recoveryLifecycle", () => ({ sealRecovery: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  guardLocalLeave: action => action(), completionReviewed: false, retainedCopies: false, ready: true, status: "ready",
  preserve: jest.fn(), complete: jest.fn(), dispatchPreparedReply: jest.fn(), inspectPreparedReply: jest.fn() }) }));
import ParticipantInbox from "./ParticipantInbox";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";

const UNAVAILABLE = "This conversation is unavailable in your current account or facility. Return to Messages or confirm your access.";
const SUBJECT = "Saddle fitting Friday", BODY = "Private body: the fitter comes at nine", FILE = "fitting-notes.pdf";
const thread = (root, subject, body, author, files = []) => ({ conversation_id: root, root_message_id: root,
  context: { barn_id: "barn", label: "Willow Run" }, context_version: "a".repeat(64),
  participants: [{ name: author, is_self: false }, { name: "Owner", is_self: true }],
  messages: [{ id: root, author: { name: author, is_self: false }, subject, body, created_at: "2026-12-20T09:00:00Z", state: "stored", attachments: files }],
  capabilities: { reply: true, acknowledge: false, download_attachments: false } });
const ROOT = () => thread("root", SUBJECT, BODY, "Tess Trainer", [{ id: "file-1", filename: FILE }]);
const OTHER = () => thread("other", "Turnout times", "Another conversation, still theirs", "Nora Manager");
const page = items => Promise.resolve({ data: { scope: "ordinary_addressed", state: items.length ? "loaded" : "empty", items, next_cursor: null } });
const refusal = status => Promise.reject({ response: { status, data: { detail: "This conversation is unavailable." } } });
let listed, opened;
const conversationReads = () => api.get.mock.calls.filter(([url]) => url === "/messages/conversation").length;
async function mount(url = "/messaging?conversation=root") {
  await act(async () => { render(<MemoryRouter initialEntries={[url]}><ParticipantInbox /></MemoryRouter>); });
}
async function settle() { for (let i = 0; i < 5; i += 1) await act(async () => {}); }
function assertShowsNoneOfIt() {
  expect(screen.queryByText(BODY)).toBeNull();
  expect(screen.queryByText(SUBJECT)).toBeNull();
  expect(screen.queryByText(new RegExp(FILE))).toBeNull();
  expect(screen.queryByText(/Tess Trainer/)).toBeNull();
  expect(screen.queryByLabelText("Your reply")).toBeNull();
}
function assertSaysUnavailable() {
  const conversation = within(screen.getByTestId("participant-conversation"));
  expect(conversation.queryByRole("alert")?.textContent).toBe(UNAVAILABLE);
  expect(conversation.queryByRole("button", { name: "Retry conversation" })).not.toBeNull();
  expect(conversation.queryByRole("link", { name: "Back to Messages" })?.getAttribute("href")).toBe("/messaging");
}
function assertInboxStays() {
  // The list of conversations is still there and still works: the conversation they can read opens from it.
  expect(screen.queryByRole("heading", { name: "Conversations" })).not.toBeNull();
  expect(screen.queryByRole("link", { name: /Turnout times/ })?.getAttribute("href")).toBe("/messaging?conversation=other");
}

beforeEach(() => {
  jest.clearAllMocks();
  mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  listed = () => page([ROOT(), OTHER()]);
  opened = () => Promise.resolve({ data: ROOT() });
  api.post.mockResolvedValue({ data: {} });
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return listed();
    if (url === "/messages/conversation") return opened();
    if (url === "/recovery-drafts") return Promise.resolve({ data: { drafts: [], has_more: false, next_after: null } });
    throw new Error("Unrecognized read " + url);
  });
});

test.each([403, 404])("a notice's link to a conversation refused with %s says so in words and shows none of it; the inbox stays", async status => {
  listed = () => page([OTHER()]);
  opened = () => refusal(status);
  await mount();
  await waitFor(() => expect(conversationReads()).toBe(1));
  await settle();
  assertShowsNoneOfIt();
  assertSaysUnavailable();
  assertInboxStays();
  expect(sealRecovery).toHaveBeenCalled();
  expect(conversationReads()).toBe(1);   // no retry by itself
});

test.each([403, 404])("a conversation already open is cleared when a read of it is refused with %s, and the inbox stays", async status => {
  await mount();
  expect(await screen.findByText(BODY)).toBeVisible();
  expect(screen.getByText(new RegExp(FILE))).toBeVisible();
  // Access ends: the next read of the conversation is refused, and the inbox lists only what is still theirs.
  listed = () => page([OTHER()]);
  opened = () => refusal(status);
  await act(async () => { fireEvent.focus(window); });   // the page reads both again when it is shown again
  await waitFor(() => expect(conversationReads()).toBe(2));
  await settle();
  assertShowsNoneOfIt();
  assertSaysUnavailable();
  assertInboxStays();
  expect(sealRecovery).toHaveBeenCalled();
  expect(conversationReads()).toBe(2);   // the one read it was shown again for, and no retry by itself
});
