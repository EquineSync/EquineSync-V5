// FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): an owner, rider or guardian is asked to acknowledge a message the
// staff sent asking for it. The control reads in words, posts the wording on screen, and shows it was done without a
// reload. A message that doesn't ask offers nothing, as before.
import React from "react";
import { webcrypto } from "crypto";
import { render, screen } from "@testing-library/react";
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
// What the real routes returned: backend/tests/test_ff28_r009_ack_required.py keeps this file true.
import routes from "./__fixtures__/ack_required_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
const BUTTON = "Acknowledge";
const mid = routes.conversation_asked.conversation_id;
let thread;
function mount() { return render(<MemoryRouter initialEntries={[`/messaging?conversation=${mid}`]}><ParticipantInbox /></MemoryRouter>); }
beforeEach(() => {
  jest.clearAllMocks();
  mockActor = { id: "owner-1", role: "horse_owner", barn_id: routes.conversation_asked.context.barn_id };
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  thread = clone(routes.conversation_asked);
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return Promise.resolve({ data: { scope: "ordinary_addressed", state: "loaded", items: [clone(thread)], next_cursor: null } });
    if (url === "/messages/conversation") return Promise.resolve({ data: clone(thread) });
    if (url === "/recovery-drafts") return Promise.resolve({ data: { drafts: [], has_more: false, next_after: null } });
    throw new Error("Unrecognized read " + url);
  });
});

test("a message that asks offers Acknowledge, posts the wording on screen, and shows it was done", async () => {
  mount();
  expect(await screen.findByText("The sender asked you to acknowledge this message.")).toBeInTheDocument();
  api.post.mockImplementation(async () => { thread = clone(routes.conversation_acknowledged); return { data: {} }; });
  await userEvent.click(screen.getByRole("button", { name: BUTTON }));
  expect(api.post).toHaveBeenCalledWith(`/messages/${encodeURIComponent(mid)}/read`, { expected_version: 1 }, expect.anything());
  expect(await screen.findByText("You acknowledged this message.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: BUTTON })).toBeNull();
});

test("a message that doesn't ask offers nothing, as before", async () => {
  delete thread.messages[0].acknowledgment;
  thread.capabilities.acknowledge = false;
  mount();
  expect(await screen.findByText(thread.messages[0].body)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: BUTTON })).toBeNull();
  expect(screen.queryByText(/asked you to acknowledge/)).toBeNull();
});

test("an acknowledgment that couldn't be saved says so and keeps the button", async () => {
  mount();
  await screen.findByRole("button", { name: BUTTON });
  api.post.mockRejectedValue({ response: { status: 422 } });
  await userEvent.click(screen.getByRole("button", { name: BUTTON }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Your acknowledgment was not saved. Try again.");
  expect(screen.getByRole("button", { name: BUTTON })).toBeInTheDocument();
});
