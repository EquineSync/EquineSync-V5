import React from "react";
import { webcrypto } from "crypto";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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
// What the real routes returned: backend/tests/test_participant_acknowledge.py keeps this file true.
import routes from "./__fixtures__/participant_acknowledge_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
const BARN = routes.corrected.context.barn_id;
const NAME = "Acknowledge this version";
const mid = routes.corrected.conversation_id;
let thread;
function mount(root = mid) { return render(<MemoryRouter initialEntries={[`/messaging?conversation=${root}`]}><ParticipantInbox /></MemoryRouter>); }
beforeEach(() => {
  jest.clearAllMocks();
  mockGuardLeave.mockImplementation(action => action());
  mockActor = { id: "owner-1", role: "horse_owner", barn_id: BARN }; mockRestore = null; mockReady = true; mockRecoveryOptions = undefined; mockReviewed = false; mockRetained = false;
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  thread = clone(routes.corrected);
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return Promise.resolve({ data: { scope: "ordinary_addressed", state: "loaded", items: [clone(thread)], next_cursor: null } });
    if (url === "/messages/conversation") return Promise.resolve({ data: clone(thread) });
    if (url === "/recovery-drafts") return Promise.resolve({ data: { drafts: [], has_more: false, next_after: null } });
    throw new Error("Unrecognized read " + url);
  });
});
const button = () => screen.findByRole("button", { name: NAME });

test("a reader of a corrected message can acknowledge that wording, and it shows without a reload", async () => {
  api.post.mockResolvedValue({ data: {} });
  mount();
  fireEvent.click(await button());
  await screen.findByTestId(`participant-acknowledged-${mid}`);
  expect(api.post).toHaveBeenCalledWith(`/messages/${mid}/read`, { expected_version: routes.corrected.messages[0].correction.version }, { _expectedUser: "owner-1", _expectedBarn: BARN });
  expect(screen.queryByRole("button", { name: NAME })).toBeNull();
  expect(api.get.mock.calls.filter(([url]) => url === "/messages/conversation")).toHaveLength(1);
});

test("the reply box stays usable after acknowledging", async () => {
  api.post.mockResolvedValue({ data: {} });
  mount();
  fireEvent.click(await button());
  await screen.findByTestId(`participant-acknowledged-${mid}`);
  expect(screen.getByLabelText("Your reply")).toBeEnabled();
  expect(screen.queryByText(/needs current conversation review/)).toBeNull();
});

test("someone who already acknowledged this version sees that, with no button", async () => {
  thread = clone(routes.acknowledged);
  mount();
  expect(await screen.findByTestId(`participant-acknowledged-${mid}`)).toHaveTextContent("You acknowledged this version.");
  expect(screen.queryByRole("button", { name: NAME })).toBeNull();
});

test("the author of the message is not asked to acknowledge it", async () => {
  thread = clone(routes.author);
  mount(thread.conversation_id);
  await screen.findByTestId(`participant-lineage-${thread.conversation_id}`);
  expect(screen.queryByRole("button", { name: NAME })).toBeNull();
  expect(screen.queryByText("You acknowledged this version.")).toBeNull();
});

test("a message never corrected has no button", async () => {
  thread = clone(routes.corrected);
  delete thread.messages[0].correction;
  thread.capabilities.acknowledge = false;
  mount();
  await screen.findByTestId("participant-conversation");
  await screen.findByLabelText("Your reply");
  expect(screen.queryByRole("button", { name: NAME })).toBeNull();
});

test("in a conversation with corrections from both people, only the other person's gets the button", async () => {
  const [root] = routes.corrected.messages;
  const mine = { ...clone(routes.author.messages[0]), id: "reply-1", parent_message_id: mid };
  thread.messages = [clone(root), mine];
  mount();
  await button();
  expect(screen.getAllByRole("button", { name: NAME })).toHaveLength(1);
  expect(screen.queryByTestId("participant-acknowledge-reply-1")).toBeNull();
});

test("a screen newer than the backend offers nothing the backend has not said it can do", async () => {
  delete thread.messages[0].correction.acknowledged;
  thread.capabilities.acknowledge = false;
  mount();
  await screen.findByTestId(`participant-lineage-${mid}`);
  expect(screen.queryByRole("button", { name: NAME })).toBeNull();
});

test("if the message changed meanwhile, it reads the current wording and says so", async () => {
  api.post.mockRejectedValue({ response: { status: 409 } });
  mount();
  const first = await button();
  thread.messages[0].body = "The newest wording";
  fireEvent.click(first);
  expect(await screen.findByText("The newest wording")).toBeInTheDocument();
  expect(screen.getByText("This message changed. Read the current wording, then acknowledge it.")).toBeInTheDocument();
  api.post.mockResolvedValue({ data: {} });
  fireEvent.click(await button());
  await screen.findByTestId(`participant-acknowledged-${mid}`);
  expect(screen.queryByText(/This message changed/)).toBeNull();
});

test("before the click the page doesn't claim the sender already knows", async () => {
  mount();
  await button();
  expect(screen.getByText("The sender will see that you acknowledged this version.")).toBeInTheDocument();
  expect(screen.queryByText("You acknowledged this version.")).toBeNull();
});

test("keyboard users land on the confirmation, and it is announced", async () => {
  api.post.mockResolvedValue({ data: {} });
  mount();
  (await button()).focus();
  fireEvent.click(document.activeElement);
  const done = await screen.findByTestId(`participant-acknowledged-${mid}`);
  expect(done).toHaveAttribute("role", "status");
  await waitFor(() => expect(document.activeElement).toBe(done));
});

test("opening a message already acknowledged takes no focus", async () => {
  thread = clone(routes.acknowledged);
  mount();
  await screen.findByTestId(`participant-acknowledged-${mid}`);
  expect(document.activeElement).not.toBe(screen.getByTestId(`participant-acknowledged-${mid}`));
});

test.each([
  ["a lost answer can't say it wasn't saved", { message: "Network Error" }, "We could not confirm your acknowledgment. Try again."],
  ["nor can a server fault, which can follow a saved write", { response: { status: 502 } }, "We could not confirm your acknowledgment. Try again."],
  ["a plain refusal can", { response: { status: 422 } }, "Your acknowledgment was not saved. Try again."],
])("%s, and either can be tried again", async (_, failure, words) => {
  api.post.mockRejectedValueOnce(failure);
  api.post.mockResolvedValueOnce({ data: {} });
  mount();
  fireEvent.click(await button());
  expect(await screen.findByRole("alert")).toHaveTextContent(words);
  fireEvent.click(await button());
  await screen.findByTestId(`participant-acknowledged-${mid}`);
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("a person who lost access loses the conversation too, and private text is sealed", async () => {
  api.post.mockRejectedValue({ response: { status: 404 } });
  mount();
  const target = await button();
  const body = thread.messages[0].body;
  api.get.mockImplementation(url => (url === "/recovery-drafts" ? Promise.resolve({ data: { drafts: [], has_more: false, next_after: null } }) : Promise.reject({ response: { status: 404 } })));
  fireEvent.click(target);
  expect(await screen.findByRole("alert")).toHaveTextContent("This conversation is unavailable");
  expect(sealRecovery).toHaveBeenCalled();
  expect(screen.queryByText(body)).toBeNull();
  expect(screen.queryByLabelText("Your reply")).toBeNull();
});

test("once access is back and the conversation reads, the old refusal is gone", async () => {
  api.post.mockRejectedValue({ response: { status: 404 } });
  mount();
  const target = await button();
  const open = api.get.getMockImplementation();
  api.get.mockImplementation(url => (url === "/messages/conversation" ? Promise.reject({ response: { status: 404 } }) : open(url)));
  fireEvent.click(target);
  await screen.findByRole("button", { name: "Retry conversation" });
  api.get.mockImplementation(open);
  fireEvent.click(screen.getByRole("button", { name: "Retry conversation" }));
  await screen.findByTestId(`participant-lineage-${mid}`);
  expect(screen.queryByText(/This conversation is unavailable/)).toBeNull();
});

test("a notice lasts one read: the next read of the conversation clears it", async () => {
  api.post.mockRejectedValue({ response: { status: 409 } });
  mount();
  fireEvent.click(await button());
  await screen.findByText(/This message changed/);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await screen.findByTestId(`participant-lineage-${mid}`);
  expect(screen.queryByText(/This message changed/)).toBeNull();
});

test("refused, but the conversation still reads: the reason stays on screen", async () => {
  api.post.mockRejectedValue({ response: { status: 403 } });
  mount();
  fireEvent.click(await button());
  expect(await screen.findByText(/This conversation is unavailable/)).toBeInTheDocument();
  await screen.findByTestId(`participant-lineage-${mid}`);
});

test("a repeat click sends one request", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  mount();
  const target = await button();
  fireEvent.click(target);
  fireEvent.click(target);
  await act(async () => { finish({ data: {} }); });
  expect(api.post).toHaveBeenCalledTimes(1);
});
