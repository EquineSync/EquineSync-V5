// FF-28-R009 PR 1 (dormant, COMMS_FEATURES=opened_state): the participant inbox's conversation view records a first
// open of each message the reader didn't send, once each shows it. The server says the switch is on with
// capabilities.record_open; without it nothing is posted. The list of conversations never posts.
import React from "react";
import { webcrypto } from "crypto";
import { act, render, screen } from "@testing-library/react";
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
// What the real routes returned: backend/tests/test_ff28_r009_opened_state.py keeps this file true.
import routes from "./__fixtures__/opened_state_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
const BARN = routes.participant.context.barn_id;
const MID = routes.participant.conversation_id;
const REQUEST = { _expectedUser: "owner-1", _expectedBarn: BARN };
let thread;
const opens = () => api.post.mock.calls.filter(([path]) => path.endsWith("/opened"));
const reads = () => api.get.mock.calls.filter(([path]) => path === "/messages/conversation");
async function mount(url = `/messaging?conversation=${MID}`) {
  await act(async () => { render(<MemoryRouter initialEntries={[url]}><ParticipantInbox /></MemoryRouter>); });
}
beforeEach(() => {
  jest.clearAllMocks();
  mockActor = { id: "owner-1", role: "horse_owner", barn_id: BARN };
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  thread = clone(routes.participant);
  api.post.mockResolvedValue({ data: routes.opened });
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return Promise.resolve({ data: { scope: "ordinary_addressed", state: "loaded", items: [clone(thread)], next_cursor: null } });
    if (url === "/messages/conversation") return Promise.resolve({ data: clone(thread) });
    if (url === "/recovery-drafts") return Promise.resolve({ data: { drafts: [], has_more: false, next_after: null } });
    throw new Error("Unrecognized read " + url);
  });
});

test("opening a conversation records the reader's open of the wording on screen", async () => {
  await mount();
  await screen.findByTestId("participant-conversation");
  await act(async () => {});
  expect(opens()).toEqual([[`/messages/${encodeURIComponent(MID)}/opened`, { expected_version: routes.participant.messages[0].correction.version }, REQUEST]]);
});

test("a message never corrected is opened as its first wording", async () => {
  delete thread.messages[0].correction;
  await mount();
  await act(async () => {});
  expect(opens()).toEqual([[`/messages/${encodeURIComponent(MID)}/opened`, { expected_version: 1 }, REQUEST]]);
});

test("the reader's own message is not posted", async () => {
  thread.messages[0].author = { ...thread.messages[0].author, is_self: true };
  await mount();
  await act(async () => {});
  expect(opens()).toEqual([]);
});

test("switched off, nothing is posted and no note shows", async () => {
  delete thread.capabilities.record_open;
  await mount();
  await screen.findByTestId("participant-conversation");
  await act(async () => {});
  expect(opens()).toEqual([]);
  expect(screen.queryByTestId("participant-opens-note")).toBeNull();
});

test("the list of conversations records nothing", async () => {
  await mount("/messaging");
  expect(await screen.findByText("Select a conversation to read its messages.")).toBeInTheDocument();
  expect(opens()).toEqual([]);
});

test("reading the conversation again posts nothing more", async () => {
  await mount();
  await act(async () => {});
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await act(async () => {});
  expect(reads().length).toBeGreaterThanOrEqual(2);
  expect(opens()).toHaveLength(1);
});

test("an open that failed is tried again on the next read, and says nothing", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 503 } });
  await mount();
  await act(async () => {});
  expect(opens()).toHaveLength(1);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(sealRecovery).not.toHaveBeenCalled();
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await act(async () => {});
  expect(opens()).toHaveLength(2);
});

test("the conversation says that opening it is recorded", async () => {
  await mount();
  expect(await screen.findByTestId("participant-opens-note")).toHaveTextContent(
    "Opening this conversation records that you opened the messages in it you didn't send. Others who can see those messages will see it.");
});

test("a message the reader already opened in this wording is not posted", async () => {
  thread.messages[0].opened = true;
  await mount();
  await screen.findByTestId("participant-conversation");
  await act(async () => {});
  expect(opens()).toEqual([]);
});

test("a refused open isn't tried again on this page", async () => {
  api.post.mockRejectedValue({ response: { status: 403 } });
  await mount();
  await act(async () => {});
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await act(async () => {});
  expect(reads().length).toBeGreaterThanOrEqual(2);
  expect(opens()).toHaveLength(1);
});

test("a message whose id no request can carry is skipped, and the rest still open", async () => {
  const odd = "\uD800";
  thread.messages.push({ ...clone(thread.messages[0]), id: odd, parent_message_id: MID, correction: undefined });
  await mount();
  await screen.findByTestId("participant-conversation");
  await act(async () => {});
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getAllByText(routes.participant.messages[0].body)).toHaveLength(2);
  expect(opens()).toEqual([[`/messages/${encodeURIComponent(MID)}/opened`, { expected_version: 2 }, REQUEST]]);
});
