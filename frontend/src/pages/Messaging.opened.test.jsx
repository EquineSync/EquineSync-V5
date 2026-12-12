// FF-28-R009 PR 1 (dormant, COMMS_FEATURES=opened_state): the staff conversation view records a first open of each
// wording a reader didn't send, and every message says who opened it, apart from who acknowledged it. The server
// carries opened_by only while the switch is on, so without it nothing is posted and no line shows.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

let mockUser;
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn-a" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockDraft = {};
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { _expectedUser: "viewer", _expectedBarn: "barn-a" };
  return { __esModule: true, default: (options) => { mockDraft.onLock = options.onLock; return { requestContext, recovery: { ready: true }, busy: false, pending: false }; } };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, clearDisplay: () => {} }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);
jest.mock("../components/MessageOutcomes", () => () => null);

import { toast } from "sonner";
import { api } from "../lib/api";
import Messaging from "./Messaging";
// What the real routes returned: backend/tests/test_ff28_r009_opened_state.py keeps this file true. One message from
// trainer-1, corrected once; owner-1 opened the first wording and mgr the second.
import routes from "./__fixtures__/opened_state_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
const MID = routes.staff_conversation.messages[0].id;
const ROLES = { "trainer-1": "trainer", mgr: "barn_manager", "owner-1": "horse_owner", "groom-1": "groom" };
const withoutOpens = row => { const { opened_by, ...rest } = row; return rest; };
const opens = () => api.post.mock.calls.filter(([path]) => path.endsWith("/opened"));

function serve({ conversation = clone(routes.staff_conversation), inbox = clone(routes.staff_list) } = {}) {
  api.get.mockImplementation((path) => {
    if (path === "/messages") return Promise.resolve({ data: inbox });
    if (path.endsWith("/conversation")) return typeof conversation?.then === "function" ? conversation : Promise.resolve({ data: conversation });
    return Promise.resolve({ data: [] });
  });
}

async function open(url, as = "groom-1") {
  mockUser = { id: as, role: ROLES[as], full_name: as };
  await act(async () => {
    render(<MemoryRouter initialEntries={[url]}><Routes><Route path="/messaging" element={<Messaging />} /></Routes></MemoryRouter>);
  });
}

beforeEach(() => { jest.clearAllMocks(); api.post.mockResolvedValue({ data: routes.opened }); });

test("opening a conversation records the reader's open of the wording on screen", async () => {
  serve();
  await open(`/messaging?conversation=${MID}`);
  await screen.findByTestId(`conversation-message-row-${MID}`);
  expect(opens()).toEqual([[`/messages/${encodeURIComponent(MID)}/opened`, { expected_version: 2 }, { _expectedUser: "viewer", _expectedBarn: "barn-a" }]]);
});

test("someone who opened only an earlier wording opens the current one", async () => {
  serve();
  await open(`/messaging?conversation=${MID}`, "owner-1");
  await screen.findByTestId(`conversation-message-row-${MID}`);
  expect(opens()).toEqual([[`/messages/${encodeURIComponent(MID)}/opened`, { expected_version: 2 }, expect.anything()]]);
});

test("nothing is posted for the reader's own message", async () => {
  serve();
  await open(`/messaging?conversation=${MID}`, "trainer-1");
  await screen.findByTestId(`conversation-message-row-${MID}`);
  expect(opens()).toEqual([]);
});

test("nothing is posted for a wording the reader already opened", async () => {
  serve();
  await open(`/messaging?conversation=${MID}`, "mgr");
  await screen.findByTestId(`conversation-message-row-${MID}`);
  expect(opens()).toEqual([]);
});

test("a second read of the same conversation posts nothing more", async () => {
  serve();
  await open(`/messaging?conversation=${MID}`);
  await screen.findByTestId(`conversation-message-row-${MID}`);
  // Acknowledging reads the conversation again; the open on this page already went.
  await act(async () => { screen.getByTestId(`conversation-message-ack-${MID}`).click(); });
  await act(async () => {});
  expect(api.get.mock.calls.filter(([path]) => path.endsWith("/conversation")).length).toBeGreaterThanOrEqual(2);
  expect(opens()).toHaveLength(1);
});

test("loading the inbox records nothing", async () => {
  serve();
  await open("/messaging");
  expect(await screen.findByTestId(`message-row-${MID}`)).toBeInTheDocument();
  expect(opens()).toEqual([]);
});

test("switched off, the server sends no opened_by: nothing is posted and no line or note shows", async () => {
  const conversation = clone(routes.staff_conversation);
  conversation.messages = conversation.messages.map(withoutOpens);
  serve({ conversation, inbox: clone(routes.staff_list).map(withoutOpens) });
  await open(`/messaging?conversation=${MID}`);
  await screen.findByTestId(`conversation-message-row-${MID}`);
  expect(opens()).toEqual([]);
  expect(screen.queryByTestId(`conversation-message-opened-by-${MID}`)).not.toBeInTheDocument();
  expect(screen.queryByTestId(`message-opened-by-${MID}`)).not.toBeInTheDocument();
  expect(screen.queryByTestId("message-conversation-opens-note")).not.toBeInTheDocument();
});

test("each message says who opened which wording, apart from who acknowledged it", async () => {
  serve();
  await open("/messaging", "trainer-1");
  expect(await screen.findByTestId(`message-opened-by-${MID}`)).toHaveTextContent("Opened by Owner-1 (an earlier version), Mgr");
  expect(screen.getByTestId(`message-read-by-${MID}`)).toHaveTextContent("Not yet acknowledged");
  expect(screen.getByTestId(`message-read-by-${MID}`)).not.toHaveTextContent("Opened");
});

test("the sender's message nobody opened says so", async () => {
  serve({ inbox: clone(routes.staff_list).map(row => ({ ...row, opened_by: [] })) });
  await open("/messaging", "trainer-1");
  expect(await screen.findByTestId(`message-opened-by-${MID}`)).toHaveTextContent("Not yet opened");
});

test("someone else's message nobody opened says nothing", async () => {
  serve({ inbox: clone(routes.staff_list).map(row => ({ ...row, opened_by: [] })) });
  await open("/messaging", "mgr");
  expect(await screen.findByTestId(`message-opened-by-${MID}`)).toHaveTextContent(/^$/);
});

test("the conversation says that opening it is recorded", async () => {
  serve();
  await open(`/messaging?conversation=${MID}`);
  expect(await screen.findByTestId("message-conversation-opens-note")).toHaveTextContent(
    "Opening this conversation records that you opened the messages in it you didn't send. Others who can see those messages will see it.");
});

test("a refused or failed open changes nothing on screen and reads nothing more", async () => {
  serve();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This message was just corrected. Open the current wording." } } });
  await open(`/messaging?conversation=${MID}`);
  await screen.findByTestId(`conversation-message-row-${MID}`);
  await act(async () => {});
  expect(opens()).toHaveLength(1);
  expect(toast.error).not.toHaveBeenCalled();
  expect(api.get.mock.calls.filter(([path]) => path.endsWith("/conversation"))).toHaveLength(1);
  expect(screen.getByTestId(`conversation-message-row-${MID}`)).toBeInTheDocument();
});

test("a session locked before the conversation arrives posts no open", async () => {
  let arrive;
  serve({ conversation: new Promise(resolve => { arrive = resolve; }) });
  await open(`/messaging?conversation=${MID}`);
  await act(async () => { mockDraft.onLock(); });
  await act(async () => { arrive({ data: clone(routes.staff_conversation) }); });
  expect(opens()).toEqual([]);
});

test("a session locked as the conversation arrives posts no open, even before the page redraws", async () => {
  let arrive;
  serve({ conversation: new Promise(resolve => { arrive = resolve; }) });
  await open(`/messaging?conversation=${MID}`);
  // The lock and the answer land together, before React commits the sealed page.
  await act(async () => { mockDraft.onLock(); arrive({ data: clone(routes.staff_conversation) }); });
  expect(opens()).toEqual([]);
  expect(screen.queryByTestId(`conversation-message-row-${MID}`)).not.toBeInTheDocument();
});

test("a refused open isn't tried again on this page; one that failed is, on the next read", async () => {
  serve();
  api.post.mockImplementation(path => path.endsWith("/opened")
    ? Promise.reject({ response: { status: 403 } }) : Promise.resolve({ data: {} }));
  await open(`/messaging?conversation=${MID}`);
  await screen.findByTestId(`conversation-message-row-${MID}`);
  await act(async () => { screen.getByTestId(`conversation-message-ack-${MID}`).click(); });
  await act(async () => {});
  expect(opens()).toHaveLength(1);
});

test("an open that failed without an answer is tried again on the next read", async () => {
  serve();
  api.post.mockImplementation(path => path.endsWith("/opened")
    ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: {} }));
  await open(`/messaging?conversation=${MID}`);
  await screen.findByTestId(`conversation-message-row-${MID}`);
  await act(async () => { screen.getByTestId(`conversation-message-ack-${MID}`).click(); });
  await act(async () => {});
  expect(opens()).toHaveLength(2);
});

test("recording an open never hides the conversation it was recorded for", async () => {
  const conversation = clone(routes.staff_conversation), odd = "\uD800";   // an id no request can carry
  conversation.messages[0].id = odd;
  serve({ conversation });
  await open(`/messaging?conversation=${MID}`);
  expect(await screen.findByTestId(`conversation-message-row-${odd}`)).toBeInTheDocument();
  expect(screen.queryByTestId("message-conversation-unavailable")).not.toBeInTheDocument();
  expect(opens()).toEqual([]);
});

test("an id no request can carry is skipped, and the rest of the conversation still opens", async () => {
  const conversation = clone(routes.staff_conversation), odd = "\uD800";
  conversation.messages = [{ ...conversation.messages[0], id: odd }, conversation.messages[0]];
  serve({ conversation });
  await open(`/messaging?conversation=${MID}`);
  await screen.findByTestId(`conversation-message-row-${MID}`);
  expect(opens()).toEqual([[`/messages/${encodeURIComponent(MID)}/opened`, { expected_version: 2 }, expect.anything()]]);
});

test("an open that throws as it is sent still leaves the conversation shown", async () => {
  serve();
  api.post.mockImplementation(path => { if (path.endsWith("/opened")) throw new Error("could not send"); return Promise.resolve({ data: {} }); });
  await open(`/messaging?conversation=${MID}`);
  expect(await screen.findByTestId(`conversation-message-row-${MID}`)).toBeInTheDocument();
  expect(screen.queryByTestId("message-conversation-unavailable")).not.toBeInTheDocument();
  expect(opens()).toHaveLength(1);
});
