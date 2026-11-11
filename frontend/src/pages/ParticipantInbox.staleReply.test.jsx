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
const V = "a".repeat(64), V2 = "b".repeat(64);
const dto = (root = "root", extra = {}) => ({ conversation_id: root, root_message_id: root, context: { barn_id: "barn", label: "Cedar" }, context_version: V,
 participants: [{ name: "Trainer", is_self: false }, { name: "Owner", is_self: true }], messages: [{ id: root, author: { name: "Trainer", is_self: false }, subject: "Plan", body: "Authorized private content", created_at: "2026-10-19T01:00:00Z", state: "stored", attachments: [] }], capabilities: { reply: true, acknowledge: false, download_attachments: false }, ...extra });
let thread, drafts;
const reply = () => screen.getByLabelText("Your reply");
const read = async () => { await act(async () => { window.dispatchEvent(new Event("focus")); }); };
function mount() { return render(<MemoryRouter initialEntries={["/messaging?conversation=root"]}><ParticipantInbox /></MemoryRouter>); }
beforeEach(() => {
  jest.clearAllMocks();
  mockGuardLeave.mockImplementation(action => action());
  mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" }; mockRestore = null; mockReady = true; mockRecoveryOptions = undefined; mockReviewed = false; mockRetained = false;
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); mockDispatch.mockResolvedValue(true); mockInspect.mockResolvedValue({ state: "prepared" });
  thread = dto(); drafts = { drafts: [], has_more: false, next_after: null };
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return Promise.resolve({ data: { scope: "ordinary_addressed", state: "loaded", items: [thread], next_cursor: null } });
    if (url === "/messages/conversation") return Promise.resolve({ data: thread });
    if (url === "/recovery-drafts") return Promise.resolve({ data: drafts });
    throw new Error("Unrecognized read " + url);
  });
});
const corrected = () => { thread = { ...dto(), context_version: V2 }; };

test("an empty reply box moves to the corrected version on the next read, and can reply", async () => {
  mount();
  await screen.findByText("Authorized private content");
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
  corrected();
  await read();
  await waitFor(() => expect(mockRecoveryOptions.sourceVersion).toBe(V2));
  expect(reply()).toBeEnabled();
  expect(screen.queryByText(/needs current conversation review/)).toBeNull();
});

test("words in the box stay where they are: they aren't moved to wording they weren't written against", async () => {
  mount();
  await screen.findByText("Authorized private content");
  fireEvent.change(reply(), { target: { value: "Words I typed" } });
  corrected();
  await read();
  await screen.findByText(/needs current conversation review/);
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
  expect(reply()).toHaveValue("Words I typed");
});

test("a real held draft still holds the box, whatever the version", async () => {
  mount();
  await screen.findByText("Authorized private content");
  drafts = { ...drafts, held_drafts: true };
  corrected();
  await read();
  await screen.findByText(/A retained reply needs current access/);
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});

test("a retained private copy on this device isn't left behind", async () => {
  mockRetained = true;
  mount();
  await screen.findByText("Authorized private content");
  corrected();
  await read();
  await screen.findByText(/needs current conversation review/);
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});

test("a preserved file with no text isn't left behind", async () => {
  mockRestore = { form: { body: "", attachment_ids: ["file-1"] }, pendingCreate: null };
  mount();
  await screen.findByText("Authorized private content");
  corrected();
  await read();
  await screen.findByText(/This saved reply includes retained files/);
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});

test("a send still being confirmed isn't left behind", async () => {
  mockRestore = { form: { body: "", attachment_ids: [] }, pendingCreate: { state: "prepared", request_id: "req-1", body: "Sent words", parent_message_id: "root", expected_context_version: V, attachment_ids: [] } };
  mount();
  await screen.findByText("Authorized private content");
  corrected();
  await read();
  await screen.findByText("Authorized private content");
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});

test("before recovery has answered, nothing is assumed to be empty", async () => {
  mockReady = false;
  mount();
  await screen.findByText("Authorized private content");
  corrected();
  await read();
  await screen.findByText("Authorized private content");
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});

test("another saved reply waiting for review keeps the box where it is", async () => {
  const later = { id: "m2", parent_message_id: "root", author: { name: "Trainer", is_self: false }, subject: "", body: "Later", created_at: "2026-10-19T02:00:00Z", state: "stored", attachments: [] };
  thread = { ...dto(), messages: [...dto().messages, later] };
  mount();
  await screen.findByText("Later");
  expect(mockRecoveryOptions.recordId).toBe("m2");
  drafts = { ...drafts, drafts: [{ draft_id: "other-saved", subject_id: "root", record_id: "root", source_version: V2 }] };
  thread = { ...thread, context_version: V2 };
  await read();
  await screen.findByText("Later");
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});

test("a completed reply this page hasn't reviewed keeps the box where it is: review comes first", async () => {
  mount();
  await screen.findByText("Authorized private content");
  drafts = { ...drafts, drafts: [{ draft_id: "done-elsewhere", subject_id: "root", record_id: "root", source_version: V, completed_reply: true }] };
  thread = { ...dto(), context_version: V2 };
  await read();
  await screen.findByText("Authorized private content");
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});

test("if replies aren't available the box isn't moved", async () => {
  mount();
  await screen.findByText("Authorized private content");
  thread = { ...dto(), context_version: V2, capabilities: { ...dto().capabilities, reply: false } };
  await read();
  await screen.findByText("Authorized private content");
  expect(mockRecoveryOptions.sourceVersion).toBe(V);
});
