// FF-28-R010 PR 2 (live, Q31): a participant's saved reply lists the files it kept, each can be removed, and Send works
// again once none is left. This form can't send files, so a kept file always holds Send (FF-28-AC010: "send held until
// removed/replaced; nothing auto-sent"). The server half is pinned in backend/tests/test_ff28_r010_reply_kept_files.py.
import React from "react";
import { webcrypto } from "crypto";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
let mockActor, mockRestore, mockReady, mockRecoveryOptions;
const mockPreserve = jest.fn(), mockComplete = jest.fn(), mockDispatch = jest.fn(), mockInspect = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor?.barn_id }, SESSION_INVALIDATED_EVENT: "test-session-invalidated" }));
jest.mock("../lib/recoveryLifecycle", () => ({ sealRecovery: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: options => {
  const React = require("react"); mockRecoveryOptions = options;
  const [opened, setOpened] = React.useState(!mockRestore);
  React.useEffect(() => { if (mockRestore) options.onRestore(mockRestore); setOpened(true); }, []);
  return { guardLocalLeave: action => action(), completionReviewed: false, retainedCopies: false, ready: mockReady && opened, status: mockReady ? "ready" : "preparing", preserve: mockPreserve, complete: mockComplete, dispatchPreparedReply: mockDispatch, inspectPreparedReply: mockInspect };
} }));
import ParticipantInbox from "./ParticipantInbox";
import { api } from "../lib/api";

const V = "a".repeat(64), V2 = "b".repeat(64);
const dto = (extra = {}) => ({ conversation_id: "root", root_message_id: "root", context: { barn_id: "barn", label: "Cedar" }, context_version: V,
  participants: [{ name: "Trainer", is_self: false }, { name: "Owner", is_self: true }],
  messages: [{ id: "root", author: { name: "Trainer", is_self: false }, subject: "Plan", body: "Authorized private content", created_at: "2026-10-19T01:00:00Z", state: "stored", attachments: [] }],
  capabilities: { reply: true, acknowledge: false, download_attachments: false }, ...extra });
const receipt = { state: "completed", result: { id: "reply-1", conversation_id: "root", parent_message_id: "root" }, outcome: "stored_in_app", notification: { status: "not_emitted" }, external_channels: "not_requested" };
let descriptors;
const mount = () => render(<MemoryRouter initialEntries={["/messaging?conversation=root"]}><ParticipantInbox /></MemoryRouter>);
const kept = (ids, extra = {}) => { mockRestore = { form: { body: "Words kept with the files", attachment_ids: ids }, pendingCreate: null, ...extra }; };
const list = () => screen.getByTestId("participant-reply-kept-files");

beforeEach(() => {
  jest.clearAllMocks(); mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" }; mockRestore = null; mockReady = true; mockRecoveryOptions = undefined;
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: webcrypto });
  mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); mockDispatch.mockResolvedValue(true); mockInspect.mockResolvedValue({ state: "prepared" });
  descriptors = [];
  api.get.mockImplementation(url => {
    if (url === "/messages/inbox") return Promise.resolve({ data: { scope: "ordinary_addressed", state: "loaded", items: [dto()], next_cursor: null } });
    if (url === "/messages/conversation") return Promise.resolve({ data: dto() });
    if (url === "/recovery-drafts") return Promise.resolve({ data: { drafts: descriptors, has_more: false, next_after: null } });
    if (url === "/messages/conversation/reply-receipts") return Promise.resolve({ data: receipt });
    throw new Error("Unrecognized read " + url);
  });
  api.post.mockResolvedValue({ data: receipt });
});

test("each kept file is listed and removed one by one, and Send works once none is left", async () => {
  kept(["file-a", "file-b"]); mount();
  await screen.findByDisplayValue("Words kept with the files");
  expect(within(list()).getByText("This saved reply keeps 2 files. Files can't be sent from this reply form, so remove them to send your reply. Removing a file sends nothing.")).toBeVisible();
  expect(within(list()).getAllByRole("listitem").map(li => li.textContent)).toEqual(["Kept file 1Remove kept file 1", "Kept file 2Remove kept file 2"]);
  expect(screen.getByRole("button", { name: "Send reply" })).toBeDisabled();

  await userEvent.click(screen.getByRole("button", { name: "Remove kept file 1" }));
  expect(mockRecoveryOptions.value.form).toEqual({ body: "Words kept with the files", attachment_ids: ["file-b"] });
  expect(within(list()).getByText("This saved reply keeps 1 file. Files can't be sent from this reply form, so remove it to send your reply. Removing a file sends nothing.")).toBeVisible();
  expect(within(list()).getAllByRole("listitem").map(li => li.textContent)).toEqual(["Kept fileRemove the kept file"]);
  expect(screen.getByRole("button", { name: "Remove the kept file" })).toHaveFocus();
  expect(screen.getByRole("button", { name: "Send reply" })).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();

  await userEvent.click(screen.getByRole("button", { name: "Remove the kept file" }));
  expect(screen.queryByTestId("participant-reply-kept-files")).toBeNull();
  expect(screen.getByLabelText("Your reply")).toHaveFocus();
  expect(screen.getByLabelText("Your reply")).toHaveValue("Words kept with the files");
  expect(mockRecoveryOptions.value.form).toEqual({ body: "Words kept with the files", attachment_ids: [] });
  expect(api.post).not.toHaveBeenCalled();

  await userEvent.click(screen.getByRole("button", { name: "Send reply" }));
  await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][1]).toMatchObject({ body: "Words kept with the files", attachment_ids: [] });
});

test("a send held by its kept file says why, and nothing is sent", async () => {
  kept(["file-a"]); mount();
  await screen.findByDisplayValue("Words kept with the files");
  fireEvent.submit(screen.getByTestId("participant-reply-form"));
  expect(await screen.findByText("Remove the files this saved reply keeps before sending it.")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled(); expect(mockPreserve).not.toHaveBeenCalled();
});

test("the files of a reply whose send isn't confirmed yet can't be removed", async () => {
  kept(["file-a"], { pendingCreate: { request_id: "original-request-7", state: "unknown" } }); mount();
  await screen.findByRole("button", { name: "Check original reply" });
  expect(screen.getByRole("button", { name: "Remove the kept file" })).toBeDisabled();
  expect(mockRecoveryOptions.value.form.attachment_ids).toEqual(["file-a"]);
});

test("the files of a reply that needs current conversation review can't be removed from it", async () => {
  descriptors = [{ draft_id: "saved", subject_id: "root", record_id: "root", source_version: V2 }];
  kept(["file-a"]); mount();
  await screen.findByDisplayValue("Words kept with the files");
  expect(screen.queryByRole("button", { name: "Send reply" })).toBeNull();
  expect(screen.getByRole("button", { name: "Remove the kept file" })).toBeDisabled();
  expect(mockRecoveryOptions.value.form.attachment_ids).toEqual(["file-a"]);
});

test("a reply with no kept files shows no file list", async () => {
  kept([]); mount();
  await screen.findByDisplayValue("Words kept with the files");
  expect(screen.queryByTestId("participant-reply-kept-files")).toBeNull();
  expect(screen.getByRole("button", { name: "Send reply" })).toBeEnabled();
});
