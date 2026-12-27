// FF-28-R008 (COMMS_FEATURES=contact_blocks): block the author of a message you received, from the thread. The thread
// offers it only when the route says so (capabilities.block), asks once before blocking, and says whom you've blocked.
// The server decides who can be blocked, and its words say why not.
import React from "react";
import { webcrypto } from "crypto";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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
// What the real routes returned: backend/tests/test_ff28_r008_block_writers.py keeps this file true.
import routes from "./__fixtures__/contact_block_thread_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
const mid = routes.conversation_offered.conversation_id;
const name = routes.blocked.block.name;
const OPEN = `Block ${name}`;
const CONFIRM = `Yes, block ${name}`;
const refused = (status, detail) => ({ response: { status, data: detail === undefined ? {} : { detail } } });
let thread;
function mount() { return render(<MemoryRouter initialEntries={[`/messaging?conversation=${mid}`]}><ParticipantInbox /></MemoryRouter>); }
const message = () => screen.getByText(thread.messages[0].body).closest("li");
beforeEach(() => {
  jest.clearAllMocks();
  mockActor = { id: "owner", role: "horse_owner", barn_id: routes.conversation_offered.context.barn_id };
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  thread = clone(routes.conversation_offered);
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return Promise.resolve({ data: { scope: "ordinary_addressed", state: "loaded", items: [clone(thread)], next_cursor: null } });
    if (url === "/messages/conversation") return Promise.resolve({ data: clone(thread) });
    if (url === "/recovery-drafts") return Promise.resolve({ data: { drafts: [], has_more: false, next_after: null } });
    throw new Error("Unrecognized read " + url);
  });
});

test("a message you received offers Block, which asks first and says what a block does", async () => {
  mount();
  await screen.findByText(thread.messages[0].body);
  await userEvent.click(within(message()).getByRole("button", { name: OPEN }));
  // The card's words (BlockedPeopleCard): what a block does, in this barn only, and who can always reach you.
  const question = screen.getByText(new RegExp(`^Block ${name}\\? Someone you block can't start a conversation or reply to you in this barn\\.`));
  expect(question).toHaveFocus();
  expect(question).toHaveTextContent("Barn owners and managers, and trainers who work with you or your horse, can always "
    + "reach you.");
  expect(api.post).not.toHaveBeenCalled();
});

test("confirming blocks the author once, reads the thread again, and says so where focus moves", async () => {
  mount();
  await userEvent.click(await screen.findByRole("button", { name: OPEN }));
  let finish;
  api.post.mockReturnValue(new Promise(resolve => { finish = resolve; }));
  const yes = screen.getByRole("button", { name: CONFIRM });
  await userEvent.click(yes);
  await userEvent.click(yes);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/contact-blocks", { conversation_id: mid, message_id: thread.messages[0].id }, expect.anything());
  thread = clone(routes.conversation_blocked);
  await act(async () => { finish({ data: clone(routes.blocked) }); });
  const notice = await screen.findByText(`You blocked ${name}.`);
  expect(notice).toHaveFocus();
  expect(within(notice).getByRole("link", { name: "See who you've blocked" })).toHaveAttribute("href", "/settings/blocked-people");
  expect(within(message()).getByText(`You've blocked ${name}.`)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: OPEN })).not.toBeInTheDocument();
});

test("blocking a service provider also says their visit and invoice updates still come", async () => {
  // POST /contact-blocks answers provider: true for a provider's own message (the real answer: routes.blocked_provider).
  mount();
  await userEvent.click(await screen.findByRole("button", { name: OPEN }));
  api.post.mockResolvedValue({ data: clone(routes.blocked_provider) });
  thread = clone(routes.conversation_blocked);
  await userEvent.click(screen.getByRole("button", { name: CONFIRM }));
  const notice = await screen.findByText(`You blocked ${name}. You'll still get updates about your horse's visits and invoices.`);
  expect(notice).toHaveFocus();
  expect(notice).toHaveAttribute("role", "status");
  expect(within(notice).getByRole("link", { name: "See who you've blocked" })).toHaveAttribute("href", "/settings/blocked-people");
  // Anyone else's block says only whom you blocked (the test above, whose answer has no provider).
  expect(routes.blocked.provider).toBeUndefined();
});

test("a thread from someone you've already blocked says so, with no Block", async () => {
  thread = clone(routes.conversation_blocked);
  mount();
  expect(await screen.findByText(`You've blocked ${name}.`)).toBeInTheDocument();
  expect(within(message()).getByRole("link", { name: "See who you've blocked" })).toHaveAttribute("href", "/settings/blocked-people");
  expect(screen.queryByRole("button", { name: OPEN })).not.toBeInTheDocument();
});

test("with blocking off, a thread offers nothing new", async () => {
  delete thread.capabilities.block;
  mount();
  expect(await screen.findByText(thread.messages[0].body)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Block / })).not.toBeInTheDocument();
});

test("your own message offers no Block", async () => {
  thread.messages[0].author.is_self = true;
  mount();
  expect(await screen.findByText(thread.messages[0].body)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Block / })).not.toBeInTheDocument();
});

test("someone who can't be blocked is refused in the server's words, and nothing else changes", async () => {
  mount();
  await userEvent.click(await screen.findByRole("button", { name: OPEN }));
  api.post.mockRejectedValue(refused(409, routes.refused_staff.detail));
  await userEvent.click(screen.getByRole("button", { name: CONFIRM }));
  expect(await within(message()).findByRole("alert")).toHaveTextContent(routes.refused_staff.detail.message);
  expect(api.get.mock.calls.filter(([url]) => url === "/messages/conversation")).toHaveLength(1);
  expect(screen.getByRole("button", { name: CONFIRM })).toBeInTheDocument();
});

test("a block that isn't confirmed says so in the server's words, reads the thread again, and links to the list", async () => {
  mount();
  await userEvent.click(await screen.findByRole("button", { name: OPEN }));
  const words = "We couldn't confirm that change. Check your blocked list before trying again.";
  api.post.mockRejectedValue(refused(503, { code: "CONTACT_BLOCK_UNCONFIRMED", message: words }));
  await userEvent.click(screen.getByRole("button", { name: CONFIRM }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(words);
  expect(alert).toHaveFocus();
  expect(within(alert).getByRole("link", { name: "See who you've blocked" })).toHaveAttribute("href", "/settings/blocked-people");
  expect(api.get.mock.calls.filter(([url]) => url === "/messages/conversation")).toHaveLength(2);
});

test("a block whose answer never arrives says it isn't confirmed and reads the thread again", async () => {
  // CodeRabbit on #2075: with no answer the block may have been made, so it isn't said to have failed.
  mount();
  await userEvent.click(await screen.findByRole("button", { name: OPEN }));
  api.post.mockRejectedValue(new Error("Network Error"));
  await userEvent.click(screen.getByRole("button", { name: CONFIRM }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("We couldn't confirm that change. Check your blocked list before trying again.");
  expect(alert).not.toHaveTextContent("couldn't be blocked");
  expect(api.get.mock.calls.filter(([url]) => url === "/messages/conversation")).toHaveLength(2);
});

test("a block made while the thread can't be read again is said once it reads", async () => {
  // CodeRabbit on #2075: a failed reread doesn't lose what the block did; Retry shows it, and focus moves to it.
  mount();
  await userEvent.click(await screen.findByRole("button", { name: OPEN }));
  let reads = 0;
  const plain = api.get.getMockImplementation();
  api.get.mockImplementation(url => {
    if (url === "/messages/conversation" && reads++ === 0) return Promise.reject({ response: { status: 500 } });
    return plain(url);
  });
  thread = clone(routes.conversation_blocked);
  api.post.mockResolvedValue({ data: clone(routes.blocked) });
  await userEvent.click(screen.getByRole("button", { name: CONFIRM }));
  const retry = await screen.findByRole("button", { name: "Retry conversation" });
  expect(screen.queryByText(`You blocked ${name}.`)).not.toBeInTheDocument();
  await userEvent.click(retry);
  const notice = await screen.findByText(`You blocked ${name}.`);
  expect(notice).toHaveFocus();
  expect(within(notice).getByRole("link", { name: "See who you've blocked" })).toBeInTheDocument();
});

test("a block answered 404 says blocking isn't available here", async () => {
  mount();
  await userEvent.click(await screen.findByRole("button", { name: OPEN }));
  api.post.mockRejectedValue(refused(404, "Not Found"));
  await userEvent.click(screen.getByRole("button", { name: CONFIRM }));
  expect(await within(message()).findByRole("alert")).toHaveTextContent("Blocking isn't available here.");
});

test("Cancel closes the question and returns focus to Block", async () => {
  mount();
  const open = await screen.findByRole("button", { name: OPEN });
  await userEvent.click(open);
  expect(open).toHaveAttribute("aria-expanded", "true");
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("button", { name: CONFIRM })).not.toBeInTheDocument();
  expect(open).toHaveFocus();
  expect(open).toHaveAttribute("aria-expanded", "false");
});
