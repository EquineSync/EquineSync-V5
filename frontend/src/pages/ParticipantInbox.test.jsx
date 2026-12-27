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
const receipt = (root = "root", parent = "root") => ({ state: "completed", result: { id: "reply-1", conversation_id: root, parent_message_id: parent }, outcome: "stored_in_app", notification: { status: "not_emitted" }, external_channels: "not_requested" });
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
let thread, descriptors, listResult, getDetail, getDrafts;
function mount(path = "/messaging?conversation=root") { return render(<MemoryRouter initialEntries={[path]}><ParticipantInbox /></MemoryRouter>); }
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
async function enter(text = "An explicit adult reply") { await screen.findByText("Authorized private content"); fireEvent.change(screen.getByLabelText("Your reply"), { target: { value: text } }); }

test("renders actual current safe conversation and never staff controls, acknowledgement or file actions", async () => {
 mount(); await screen.findByText("Authorized private content"); expect(screen.getByText("Cedar · Trainer, You")).toBeVisible();
 expect(screen.getByLabelText("Your reply")).toBeEnabled(); expect(screen.queryByText("New Message")).toBeNull(); expect(screen.queryByText("Acknowledge")).toBeNull();
 expect(api.post).not.toHaveBeenCalled(); expect(api.get.mock.calls.filter(([u]) => u === "/messages/conversation")[0][1]).toMatchObject({ _expectedUser: "owner", _expectedBarn: "barn", params: { conversation_id: "root" } });
});
test.each(["horse_owner", "parent", "rider"])("%s uses only server-advertised reply capability", async role => {
 mockActor.role = role; thread = dto("root", { capabilities: { reply: false, acknowledge: false, download_attachments: false } }); mount();
 await screen.findByText("Authorized private content"); expect(screen.queryByRole("button", { name: "Send reply" })).toBeNull(); expect(screen.getByText(/Replies are not available/)).toBeVisible();
 expect(mockRecoveryOptions).toBeUndefined(); expect(api.post).not.toHaveBeenCalled();
});
test("one deliberate reply maps completed/result and retains exact immutable payload with no visibility or audience", async () => {
 mount(); await enter(); await userEvent.click(screen.getByRole("button", { name: "Send reply" }));
 await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1));
 expect(api.post).toHaveBeenCalledTimes(1); expect(api.post).toHaveBeenCalledWith("/messages/conversation/replies", { request_id: expect.any(String), parent_message_id: "root", expected_context_version: V, body: "An explicit adult reply", attachment_ids: [] }, expect.objectContaining({ params: { conversation_id: "root" }, _expectedUser: "owner", _expectedBarn: "barn" }));
 expect(mockPreserve.mock.calls[0][0].pendingCreate.request_id).toBe(api.post.mock.calls[0][1].request_id);
 expect(mockPreserve).toHaveBeenCalledWith({ form: { body: "An explicit adult reply", attachment_ids: [] }, pendingCreate: { request_id: expect.any(String), state: "prepared" } }, { accountAcknowledgement: true, participantPreparation: true });
});
test.each([undefined, 403, 404, 409, 503])("uncertain reply result %s retains original action and only GET checks, never POST replay", async status => {
 api.post.mockRejectedValue(status ? { response: { status } } : new Error("response lost")); mount(); await enter("Keep exact private input");
 await userEvent.click(screen.getByRole("button", { name: "Send reply" })); await screen.findByRole("button", { name: "Check original reply" });
 expect(screen.getByLabelText("Your reply")).toHaveValue("Keep exact private input"); expect(screen.getByLabelText("Your reply")).toBeDisabled();
 await userEvent.click(screen.getByRole("button", { name: "Check original reply" })); await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1));
 expect(api.post).toHaveBeenCalledTimes(1); expect(api.get.mock.calls.find(([u]) => u === "/messages/conversation/reply-receipts")[1].params.request_id).toBe(api.post.mock.calls[0][1].request_id); expect(api.get).toHaveBeenCalledWith("/messages/conversation/reply-receipts", expect.objectContaining({ params: { conversation_id: "root", request_id: expect.any(String) } }));
});
test("unconfirmed/foreign receipt does not clear the private pending draft", async () => {
 api.post.mockResolvedValue({ data: receipt("other") }); mount(); await enter(); await userEvent.click(screen.getByRole("button", { name: "Send reply" }));
 await screen.findByRole("button", { name: "Check original reply" }); expect(mockComplete).not.toHaveBeenCalled(); expect(screen.getByLabelText("Your reply")).toHaveValue("An explicit adult reply");
});
test("double click while private preservation is pending has one eventual explicit POST", async () => {
 const preserving = deferred(); mockPreserve.mockImplementation(() => preserving.promise); mount(); await enter();
 const send = screen.getByRole("button", { name: "Send reply" }); fireEvent.click(send); fireEvent.click(send); expect(api.post).not.toHaveBeenCalled();
 await act(async () => preserving.resolve(true)); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
});
test("existing original parent/version pending draft recovers after committed response loss without new send", async () => {
 descriptors = [{ draft_id: "saved-draft", subject_id: "root", record_id: "root", source_version: V }];
 thread = dto("root", { context_version: V2, messages: [...dto().messages, { id: "reply-1", parent_message_id: "root", author: { name: "Owner", is_self: true }, subject: "Plan", body: "Recorded reply", created_at: "2026-10-19T02:00:00Z", state: "stored", attachments: [] }] });
 mockRestore = { form: { body: "Original private pending text", attachment_ids: [] }, pendingCreate: { request_id: "original-request-42", state: "unknown" } };
 mount(); await screen.findByRole("button", { name: "Check original reply" });
 expect(mockRecoveryOptions).toMatchObject({ subjectId: "root", recordId: "root", sourceVersion: V });
 expect(screen.getByLabelText("Your reply")).toHaveValue("Original private pending text"); expect(api.post).not.toHaveBeenCalled();
 await userEvent.click(screen.getByRole("button", { name: "Check original reply" })); await waitFor(() => expect(mockComplete).toHaveBeenCalled());
 expect(api.get.mock.calls.find(([u]) => u === "/messages/conversation/reply-receipts")[1].params.request_id).toBe("original-request-42"); expect(api.post).not.toHaveBeenCalled();
});
test("stale unsent binding and retained files are neither silently migrated nor discarded", async () => {
 descriptors = [{ draft_id: "saved", subject_id: "root", record_id: "root", source_version: V2 }];
 mockRestore = { form: { body: "Retain old text", attachment_ids: ["private-file"] }, pendingCreate: null }; mount();
 await screen.findByDisplayValue("Retain old text"); expect(screen.queryByRole("button", { name: "Send reply" })).toBeNull(); expect(screen.getByText(/This saved reply keeps 1 file\./)).toBeVisible(); expect(screen.getByRole("button", { name: "Remove the kept file" })).toBeDisabled();
 expect(mockRecoveryOptions.sourceVersion).toBe(V2); expect(mockComplete).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});
test("recovery outage holds replies while authorized conversation reading still works", async () => {
 getDrafts = () => Promise.reject({ response: { status: 503 } }); mount(); await screen.findByText("Authorized private content");
 expect(screen.getByText(/Saved replies could not be checked/)).toBeVisible(); expect(screen.queryByRole("button", { name: "Send reply" })).toBeNull();
});
test("current detail refusal and late prior actor response never expose old content", async () => {
 const late = deferred(); getDetail = () => late.promise; const view = mount();
 await waitFor(() => expect(api.get).toHaveBeenCalledWith("/messages/conversation", expect.anything()));
 mockActor = { id: "other", barn_id: "new-barn", role: "parent" }; listResult = { scope: "ordinary_addressed", state: "empty", items: [], next_cursor: null }; getDetail = () => Promise.reject({ response: { status: 403 } });
 view.rerender(<MemoryRouter initialEntries={["/messaging?conversation=root"]}><ParticipantInbox /></MemoryRouter>);
 await screen.findByText(/This conversation is unavailable/); await act(async () => late.resolve({ data: dto() }));
 expect(screen.queryByText("Authorized private content")).toBeNull(); expect(screen.queryByLabelText("Your reply")).toBeNull(); expect(sealRecovery).toHaveBeenCalled();
});
test("focus revalidation temporarily removes body, preserves mounted unsent text and does not send", async () => {
 mount(); await enter("Unsent across a read"); const late = deferred(); getDetail = () => late.promise;
 fireEvent.focus(window); await waitFor(() => expect(screen.queryByText("Authorized private content")).toBeNull()); expect(screen.queryByLabelText("Your reply")).toBeNull();
 await act(async () => late.resolve({ data: thread })); await screen.findByDisplayValue("Unsent across a read"); expect(api.post).not.toHaveBeenCalled();
});
test("failed load is error/retry rather than empty and can recover", async () => {
 getDetail = () => Promise.reject(new Error("offline")); mount(); await screen.findByRole("button", { name: "Retry conversation" }); expect(screen.queryByLabelText("Your reply")).toBeNull();
 getDetail = () => Promise.resolve({ data: thread }); await userEvent.click(screen.getByRole("button", { name: "Retry conversation" })); await screen.findByText("Authorized private content");
});
test("wrong DTO facility/root is never rendered as a valid reply destination", async () => {
 thread = dto("foreign"); mount(); await screen.findByRole("button", { name: "Retry conversation" }); expect(screen.queryByText("Authorized private content")).toBeNull(); expect(api.post).not.toHaveBeenCalled();
});
test("query roots preserve exact reserved/slash ids", async () => {
 const root = '$$ROOT/a?b#c%é'; thread = dto(root); listResult = { scope: "ordinary_addressed", state: "loaded", items: [thread], next_cursor: null };
 mount('/messaging?'+new URLSearchParams({ conversation: root })); await screen.findByText("Authorized private content");
 expect(api.get).toHaveBeenCalledWith("/messages/conversation", expect.objectContaining({ params: { conversation_id: root } }));
});
test("duplicate opaque root parameters are rejected without choosing a peer conversation", async () => {
 mount('/messaging?conversation=one&conversation=two'); await screen.findByText(/This conversation link is unavailable/);
 expect(api.get.mock.calls.some(([u]) => u === "/messages/conversation")).toBe(false);
});
test("no acknowledgment/read mutation or external control is offered on opening", async () => {
 thread = dto("root", { messages: [{ ...dto().messages[0], body: '<script>alert("x")</script>', attachments: [{ id: "f", filename: "private.pdf" }] }] }); mount();
 expect(await screen.findByText('<script>alert("x")</script>')).toBeVisible(); expect(document.querySelector("script")).toBeNull();
 expect(screen.getByText(/private.pdf/)).toBeVisible(); expect(screen.queryByRole("button", { name: /private.pdf/ })).toBeNull(); expect(api.post).not.toHaveBeenCalled();
});
test("FF-31-R002 PR C: a withheld file shows in words, with no name", async () => {
 thread = dto("root", { messages: [{ ...dto().messages[0], attachments: [{ id: "f", filename: "plan.pdf" }, { id: "g", withheld: true }] }] }); mount();
 expect(await screen.findByText(/plan\.pdf, File withheld\./)).toBeVisible();
});
test("bounded saved-reply pagination reaches original-context draft before offering fresh reply", async () => {
 const call = jest.fn(); getDrafts = config => { call(config.params); return Promise.resolve({ data: config.params.after ? { drafts: [{ draft_id: "old", subject_id: "root", record_id: "root", source_version: V }], has_more: false, next_after: null } : { drafts: [], has_more: true, next_after: "page-next" } }); };
 mockRestore = { form: { body: "Original pending", attachment_ids: [] }, pendingCreate: { request_id: "saved-request-1", state: "unknown" } };mount(); await screen.findByRole("button", { name: "Check original reply" });
 expect(call).toHaveBeenCalledWith({ adapter: "participant_reply", subject_id: "root", device_check: true, after: "page-next" }); expect(api.post).not.toHaveBeenCalled();
});

test("separate explicit actions use distinct UUIDs and preserve each original identity before POST", async () => {
 mount(); await enter("First deliberately sent reply"); await userEvent.click(screen.getByRole("button", { name: "Send reply" }));
 await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1)); await waitFor(() => expect(screen.getByLabelText("Your reply")).toBeEnabled());
 fireEvent.change(screen.getByLabelText("Your reply"), { target: { value: "Second deliberate reply" } }); await userEvent.click(screen.getByRole("button", { name: "Send reply" }));
 await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2)); const ids = api.post.mock.calls.map(([,body]) => body.request_id);
 expect(ids[0]).toMatch(/^[0-9a-f-]{36}$/); expect(ids[1]).not.toBe(ids[0]); expect(mockPreserve.mock.calls.map(([p]) => p.pendingCreate.request_id)).toEqual(ids);
});
test("a current-root stale-owned-draft hold allows read but never fresh source migration or POST", async () => {
 getDrafts = () => Promise.resolve({ data: { drafts: [], held_drafts: true, has_more: false, next_after: null } }); mount();
 await screen.findByText("Authorized private content"); expect(screen.getByText(/retained reply needs current access/)).toBeVisible();
 expect(screen.queryByLabelText("Your reply")).toBeNull(); expect(mockRecoveryOptions).toBeUndefined(); expect(api.post).not.toHaveBeenCalled();
});
test("completed metadata alone never offers another reply without decrypt-and-branch review", async () => {
 descriptors = [{ draft_id: "completed", subject_id: "root", record_id: "root", source_version: V2, completed_reply: true }]; mount();
 await screen.findByText("Authorized private content"); expect(screen.queryByRole("button", { name: "Start another reply" })).toBeNull(); expect(api.post).not.toHaveBeenCalled();
});
test("verified completed own copy permits only explicit current-parent new editor and sends nothing automatically", async () => {
 mockReviewed = true; descriptors = [{ draft_id: "completed", subject_id: "root", record_id: "root", source_version: V, completed_reply: true }];
 thread = dto("root", { context_version: V2, messages: [...dto().messages, { id: "reply-1", parent_message_id: "root", author: { name: "Owner", is_self: true }, subject: "Plan", body: "Recorded reply", created_at: "2026-10-19T02:00:00Z", state: "stored", attachments: [] }] });
 mount(); await screen.findByRole("button", { name: "Start another reply" }); expect(mockRecoveryOptions).toMatchObject({ recordId: "root", sourceVersion: V, reviewCompletion: true });
 expect(screen.getByText(/Your earlier reply is recorded/)).toBeVisible();
 expect(screen.queryByText(/This saved reply needs current conversation review/)).toBeNull();
 expect(api.post).not.toHaveBeenCalled(); await userEvent.click(screen.getByRole("button", { name: "Start another reply" }));
 await waitFor(() => expect(mockRecoveryOptions).toMatchObject({ recordId: "reply-1", sourceVersion: V2 })); expect(api.post).not.toHaveBeenCalled(); expect(mockComplete).not.toHaveBeenCalled();
});
test("an unresolved stale copy still requires conversation review and cannot send", async () => {
 descriptors = [{ draft_id: "stale", subject_id: "root", record_id: "root", source_version: V }];
 mockRestore = { form: { body: "Keep this unresolved private input", attachment_ids: [] }, pendingCreate: null };
 thread = dto("root", { context_version: V2, messages: [...dto().messages, { id: "reply-1", parent_message_id: "root", author: { name: "Owner", is_self: true }, subject: "Plan", body: "A different recorded reply", created_at: "2026-10-19T02:00:00Z", state: "stored", attachments: [] }] });
 mount(); await screen.findByDisplayValue("Keep this unresolved private input");
 expect(screen.getByText(/This saved reply needs current conversation review/)).toBeVisible();
 expect(screen.getByLabelText("Your reply")).toBeDisabled();
 expect(screen.queryByText(/Your earlier reply is recorded/)).toBeNull();
 expect(screen.queryByRole("button", { name: "Start another reply" })).toBeNull();
 expect(api.post).not.toHaveBeenCalled(); expect(mockComplete).not.toHaveBeenCalled();
});
test.each([["unreviewed", false, false], ["retained", true, true]])("a completed binding with %s copies keeps review held without claiming the reply was unsent", async (_kind, reviewed, retained) => {
 mockReviewed = reviewed; mockRetained = retained;
 descriptors = [{ draft_id: "completed-held", subject_id: "root", record_id: "root", source_version: V, completed_reply: true }];
 thread = dto("root", { context_version: V2, messages: [...dto().messages, { id: "reply-1", parent_message_id: "root", author: { name: "Owner", is_self: true }, subject: "Plan", body: "A recorded reply", created_at: "2026-10-19T02:00:00Z", state: "stored", attachments: [] }] });
 mount(); await screen.findByText(/Retained private copies still need review before another reply/);
 expect(screen.queryByText(/it has not been sent or moved/)).toBeNull();
 expect(screen.getByLabelText("Your reply")).toBeDisabled();
 expect(screen.queryByRole("button", { name: "Start another reply" })).toBeNull();
 if (retained) expect(screen.getByRole("button", { name: "Review retained copies" })).toBeVisible();
 expect(api.post).not.toHaveBeenCalled(); expect(mockComplete).not.toHaveBeenCalled();
});
test.each(["pending", "retained"])("%s private branch cannot be bypassed by completion metadata", async kind => {
 mockReviewed = true; mockRetained = kind === "retained"; descriptors = [{ draft_id: "completed", subject_id: "root", record_id: "root", source_version: V2, completed_reply: true }];
 if (kind === "pending") mockRestore = { form: { body: "Keep incomplete original", attachment_ids: ["private-file"] }, pendingCreate: { request_id: "original-pending-1", state: "unknown" } };
 mount(); await screen.findByText("Authorized private content"); expect(screen.queryByRole("button", { name: "Start another reply" })).toBeNull(); expect(api.post).not.toHaveBeenCalled();
});
test.each(["empty", "context_required", "partial_page"])("list state %s is truthful and no send/read mutation occurs", async state => {
 listResult = { scope: "ordinary_addressed", state, items: [], next_cursor: state === "partial_page" ? "opaque-next" : null }; mount("/messaging");
 const expected = state === "empty" ? /No authorized conversations/ : state === "context_required" ? /Choose an authorized facility/ : /More records need to be checked/;
 expect(await screen.findByText(expected)).toBeVisible(); expect(api.post).not.toHaveBeenCalled(); expect(api.get.mock.calls.some(([u]) => u === "/messages/conversation")).toBe(false);
});
test("session invalidation removes loaded conversation and private editor immediately", async () => {
 mount(); await enter("Private unsent"); fireEvent(window, new Event("test-session-invalidated"));
 expect(screen.queryByText("Authorized private content")).toBeNull(); expect(screen.queryByLabelText("Your reply")).toBeNull(); expect(api.post).not.toHaveBeenCalled();
});


test("unresolved separate same-root descriptor cannot be bypassed by reviewing a completed copy", async () => {
 mockReviewed = true; descriptors = [
  { draft_id: "completed", subject_id: "root", record_id: "root", source_version: V2, completed_reply: true },
  { draft_id: "unresolved", subject_id: "root", record_id: "root", source_version: V },
 ]; mount(); await screen.findByRole("button", { name: "Continue saved reply 1" });
 await userEvent.click(screen.getByRole("button", { name: "Continue saved reply 1" }));
 await screen.findByLabelText("Your reply"); expect(screen.queryByRole("button", { name: "Start another reply" })).toBeNull();
 expect(api.post).not.toHaveBeenCalled(); expect(mockComplete).not.toHaveBeenCalled();
});


test("all completed saved copies require individual branch review before explicit current-version editor", async () => {
 mockReviewed = true; const V3 = "c".repeat(64); descriptors = [
  { draft_id: "completed-first", subject_id: "root", record_id: "root", source_version: V, completed_reply: true },
  { draft_id: "completed-second", subject_id: "root", record_id: "reply-1", source_version: V2, completed_reply: true },
 ]; thread = dto("root", { context_version: V3, messages: [...dto().messages,
  { id: "reply-1", parent_message_id: "root", author: { name: "Owner", is_self: true }, subject: "Plan", body: "First recorded reply", created_at: "2026-10-19T02:00:00Z", state: "stored", attachments: [] },
  { id: "reply-2", parent_message_id: "reply-1", author: { name: "Owner", is_self: true }, subject: "Plan", body: "Second recorded reply", created_at: "2026-10-19T03:00:00Z", state: "stored", attachments: [] },
 ] }); mount(); await screen.findByRole("button", { name: "Continue saved reply 1" });
 await userEvent.click(screen.getByRole("button", { name: "Continue saved reply 1" })); await screen.findByRole("button", { name: "Review other saved replies" });
 expect(screen.queryByRole("button", { name: "Start another reply" })).toBeNull();
 await userEvent.click(screen.getByRole("button", { name: "Review other saved replies" })); expect(mockGuardLeave).toHaveBeenCalledTimes(1);
 await userEvent.click(screen.getByRole("button", { name: "Continue saved reply 2" }));
 await userEvent.click(await screen.findByRole("button", { name: "Start another reply" }));
 await waitFor(() => expect(mockRecoveryOptions).toMatchObject({ recordId: "reply-2", sourceVersion: V3 })); expect(api.post).not.toHaveBeenCalled(); expect(mockComplete).not.toHaveBeenCalled();
});
test("declined save-before-leave cannot switch away from an unresolved saved reply", async () => {
 mockGuardLeave.mockImplementation(() => false); descriptors = [
  { draft_id: "one", subject_id: "root", record_id: "root", source_version: V },
  { draft_id: "two", subject_id: "root", record_id: "root", source_version: V2 },
 ]; mockRestore = { form: { body: "Private original pending input", attachment_ids: ["kept-file"] }, pendingCreate: { request_id: "original-command", state: "unknown" } };
 mount(); await userEvent.click(await screen.findByRole("button", { name: "Continue saved reply 1" })); await screen.findByDisplayValue("Private original pending input");
 await userEvent.click(screen.getByRole("button", { name: "Review other saved replies" })); expect(mockGuardLeave).toHaveBeenCalledTimes(1);
 expect(screen.queryByRole("button", { name: "Continue saved reply 2" })).toBeNull(); expect(screen.getByLabelText("Your reply")).toHaveValue("Private original pending input");
 expect(mockComplete).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});


test.each([129,256])("a valid %i-codepoint astral root remains readable without rejecting the whole Inbox page", async count => {
 const root = "🐴".repeat(count); thread = dto(root); listResult = { scope: "ordinary_addressed", state: "loaded", items: [dto("another-authorized-root"), thread], next_cursor: null };
 mount("/messaging?"+new URLSearchParams({ conversation: root }));
 expect(await screen.findByText("Authorized private content")).toBeVisible(); expect(screen.queryByRole("button", { name: "Retry Messages" })).toBeNull();
 expect(api.get).toHaveBeenCalledWith("/messages/conversation", expect.objectContaining({ params: { conversation_id: root } })); expect(api.post).not.toHaveBeenCalled();
});
test("FF-28-R011: a corrected message names the correction in text and keeps every earlier version readable", async () => {
 const versions = [{ version: 1, body: "First wording", at: "2026-10-19T00:30:00Z", reason: null }, { version: 2, body: "Second wording", at: "2026-10-19T00:45:00Z", reason: "Typo" }, { version: 3, body: "Authorized private content", at: "2026-10-19T01:00:00Z", reason: null }];
 thread = dto(); thread.messages[0].correction = { version: 3, corrected_at: "2026-10-19T01:00:00Z", versions };
 mount(); await screen.findByText("Authorized private content");
 const lineage = screen.getByTestId("participant-lineage-root"); expect(lineage).toHaveTextContent("version 3"); expect(screen.queryByText("First wording")).toBeNull();
 fireEvent.click(screen.getByRole("button", { name: "Show Earlier Versions" }));
 expect(screen.getByText("First wording")).toBeVisible(); expect(screen.getByText("Second wording")).toBeVisible(); expect(lineage).toHaveTextContent(/Version 2 · .* · Typo/);
 expect(api.post).not.toHaveBeenCalled();
});
test("FF-28-R011: an uncorrected message shows no correction label", async () => {
 mount(); await screen.findByText("Authorized private content"); expect(screen.queryByTestId("participant-lineage-root")).toBeNull(); expect(screen.queryByText(/Corrected/)).toBeNull();
});

test.each([["horse_owner", 1], ["parent", 0], ["rider", 0]])("%s: the box to start a conversation is asked for %i time(s)", async (role, reads) => {
  mockActor = { ...mockActor, role };
  mount("/messaging");
  await screen.findByRole("heading", { name: "Conversations" });
  expect(api.get.mock.calls.filter(([path]) => path === "/messages/owner-conversations/horses")).toHaveLength(reads);
});
