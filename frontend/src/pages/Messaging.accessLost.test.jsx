// FF-31-R006 PR 1 (founder F-4 via the lead's Q23): on the staff Messaging page, a message.received notice's link
// /messaging?conversation=<id> opens a safe state once the reader has lost access: the page says in words that the
// conversation isn't available here, shows none of it, doesn't retry by itself, and the inbox stays. A conversation
// already open is cleared when a read of it is refused. main already does this; these tests pin it. (What the page does
// when an action inside it is refused is the lead's Q3, a follow-up, and isn't pinned here.)
import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today", activeBarn: { get: () => "barn" } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "groom", role: "groom", full_name: "Gus Groom" } }) }));
jest.mock("../hooks/useCommunicationDraft", () => {
  const requestContext = { _expectedUser: "groom", _expectedBarn: "barn" };
  return { __esModule: true, default: () => ({ requestContext, recovery: { ready: true }, busy: false, pending: false }) };
});
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, clearDisplay: () => {} }) }));
jest.mock("../components/MessageCareRecipients", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

const UNAVAILABLE = "This conversation is not available here. It may be in another barn, or no longer shared with you.";
const SUBJECT = "Saddle fitting Friday", BODY = "Private body: the fitter comes at nine", FILE = "fitting-notes.pdf";
const message = (id, extra = {}) => ({ id, subject: `Subject ${id}`, body: `Body ${id}`, from_user_id: "manager", from_name: "Mara Manager",
  visibility: "staff_only", created_at: "2026-12-20", attachments: [], read_by: [], ...extra });
const ROOT = () => message("root", { subject: SUBJECT, body: BODY, from_user_id: "trainer", from_name: "Tess Trainer",
  attachments: [{ id: "file-1", filename: FILE }] });
const refusal = status => Promise.reject({ response: { status, data: { detail: "This conversation is not available here." } } });
let listed, opened;
const conversationReads = () => api.get.mock.calls.filter(([path]) => path === "/messages/root/conversation").length;

async function open(url = "/messaging?conversation=root") {
  await act(async () => {
    render(<MemoryRouter initialEntries={[url]}><Routes><Route path="/messaging" element={<Messaging />} /></Routes></MemoryRouter>);
  });
}
async function settle() { for (let i = 0; i < 5; i += 1) await act(async () => {}); }
function assertShowsNoneOfIt() {
  expect(screen.queryByTestId("conversation-message-row-root")).not.toBeInTheDocument();
  expect(screen.queryByText(BODY)).toBeNull();
  expect(screen.queryByText(SUBJECT)).toBeNull();
  expect(screen.queryByText(FILE)).toBeNull();
  expect(screen.queryByText(/Tess Trainer/)).toBeNull();
}
function assertSaysUnavailable() {
  expect(screen.queryByTestId("message-conversation-unavailable")?.textContent).toBe(UNAVAILABLE);
  expect(screen.queryByTestId("message-conversation-close")?.getAttribute("href")).toBe("/messaging");
}
function assertInboxStays() {
  const inbox = within(screen.getByTestId("messaging-inbox"));
  expect(inbox.queryByRole("heading", { name: "Inbox" })).not.toBeNull();
  expect(inbox.queryByTestId("message-row-notice")?.textContent).toContain("Body notice");   // what is still theirs
}

beforeEach(() => {
  jest.clearAllMocks();
  listed = () => Promise.resolve({ data: [ROOT(), message("notice")] });
  opened = () => Promise.resolve({ data: { conversation_id: "root", messages: [ROOT()] } });
  api.post.mockResolvedValue({ data: {} });
  api.get.mockImplementation(path => {
    if (path === "/messages") return listed();
    if (path === "/messages/root/conversation") return opened();
    return Promise.resolve({ data: [] });
  });
});

test.each([403, 404])("a notice's link to a conversation refused with %s says so in words and shows none of it; the inbox stays", async status => {
  listed = () => Promise.resolve({ data: [message("notice")] });
  opened = () => refusal(status);
  await open();
  await waitFor(() => expect(conversationReads()).toBe(1));
  await settle();
  assertShowsNoneOfIt();
  assertSaysUnavailable();
  assertInboxStays();
  expect(conversationReads()).toBe(1);   // no retry by itself
});

test.each([403, 404])("a conversation already open is cleared when a read of it is refused with %s, and the inbox stays", async status => {
  await open();
  expect(await screen.findByTestId("conversation-message-row-root")).toHaveTextContent(BODY);
  // The reader acknowledges it; access ends before the page reads it again, so that read is refused and the inbox
  // lists only what is still theirs.
  listed = () => Promise.resolve({ data: [message("notice")] });
  opened = () => refusal(status);
  await userEvent.click(screen.getByTestId("conversation-message-ack-root"));
  await waitFor(() => expect(conversationReads()).toBe(2));
  await settle();
  assertShowsNoneOfIt();
  assertSaysUnavailable();
  assertInboxStays();
  expect(conversationReads()).toBe(2);   // the read after the acknowledgment, and no retry by itself
});
