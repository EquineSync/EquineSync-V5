// FF-27 D5 (PROVIDER_FEATURES=directory_shares): an owner, rider or guardian reads the listing a message shares as the
// server reads it now: the listing's card, or one sentence once it has left the directory. Without one, as before.
import React from "react";
import { webcrypto } from "crypto";
import { render, screen } from "@testing-library/react";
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
// A real conversation the routes returned (backend/tests/test_ff28_r009_ack_required.py keeps this file true).
import routes from "./__fixtures__/ack_required_routes.json";

const clone = value => JSON.parse(JSON.stringify(value));
const mid = routes.conversation_asked.conversation_id;
const SHOWN = { state: "shown", listing_id: "pls_0123456789abcdef01234567", category: "farrier", display_name: "Steady Shoeing",
  service_area_states: ["KY", "TN"] };
let thread;
function mount() { return render(<MemoryRouter initialEntries={[`/messaging?conversation=${mid}`]}><ParticipantInbox /></MemoryRouter>); }
beforeEach(() => {
  jest.clearAllMocks();
  mockActor = { id: "aunt-1", role: "parent", barn_id: routes.conversation_asked.context.barn_id };
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  thread = clone(routes.conversation_asked);
  delete thread.messages[0].acknowledgment;
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return Promise.resolve({ data: { scope: "ordinary_addressed", state: "loaded", items: [clone(thread)], next_cursor: null } });
    if (url === "/messages/conversation") return Promise.resolve({ data: clone(thread) });
    if (url === "/recovery-drafts") return Promise.resolve({ data: { drafts: [], has_more: false, next_after: null } });
    throw new Error("Unrecognized read " + url);
  });
});

test("a message that shares a listing shows it as the directory shows it now", async () => {
  thread.messages[0].shared_listing = SHOWN;
  mount();
  const card = await screen.findByTestId(`participant-shared-listing-${mid}`);
  expect(card).toHaveTextContent("Shared Listing");
  expect(card).toHaveTextContent("Steady Shoeing");
  expect(card).toHaveTextContent("Farrier");
  expect(card).toHaveTextContent("Service area (states): KY, TN");
});

test("once the listing has left the directory, the message says so in one sentence", async () => {
  thread.messages[0].shared_listing = { state: "hidden", message: "This listing is no longer in the directory." };
  mount();
  expect(await screen.findByTestId(`participant-shared-listing-${mid}`)).toHaveTextContent(/^This listing is no longer in the directory\.$/);
  expect(screen.queryByText("Shared Listing")).toBeNull();
});

test("a message that shares nothing reads as before", async () => {
  mount();
  expect(await screen.findByText(thread.messages[0].body)).toBeInTheDocument();
  expect(screen.queryByTestId(`participant-shared-listing-${mid}`)).toBeNull();
});
